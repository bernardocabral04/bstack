"""Testes offline de `project-v1`, com repositórios Git sintéticos numa pasta temporária."""

import base64
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import test_fleet_compute as base
from test_fleet_compute import EXTERNAL, PY, Canned, Refuse, TestRunner, ag, fc

RECEIPT = "c" * 64
ENV = {"PATH": os.environ["PATH"], "HOME": "/nonexistent", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "Teste", "GIT_COMMITTER_NAME": "Teste",
       "GIT_AUTHOR_EMAIL": "teste@example.invalid", "GIT_COMMITTER_EMAIL": "teste@example.invalid"}


class Projects(base.Base):
    files = {"README.md": "olá\n", "src/a.txt": "um\n", "src/b.txt": "dois\n", "src/fica.txt": "igual\n"}

    def setUp(self):
        super().setUp()
        self.addCleanup(os.umask, os.umask(0o077))  # como em fleet_compute.main
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.commit(self.files)
        self.results = self.tmp / "results"
        self.state = self.home / ".local/state/fleet/compute"
        self.commands = []

    def git(self, *args, data=None):
        return subprocess.run(["git", "-C", str(self.repo), *args], env=ENV, check=True, input=data,
                              capture_output=True).stdout.decode().strip()

    def commit(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-qm", "teste")
        self.revision = self.git("rev-parse", "HEAD")

    def approve(self, code, artifacts=(), changes=(), project=None, **entry):
        """Aprova `python -c CODE` e devolve o argv do pedido."""
        self.commands.append({"argv": [PY, "-I", "-c", code], "artifacts": list(artifacts),
                              "changes": list(changes)})
        self.sha = fc.digest(str(self.repo), self.revision)[0]["sha256"]
        demo = {"source": str(self.repo), "revision": self.revision, "sha256": self.sha,
                "commands": self.commands, **(project or {})}
        self.write_policy(**{"argv": "allowlist", "resultsDir": str(self.results),
                             "projects": {"demo": demo}, **entry})
        return ["project-v1", "demo", "sha256:" + self.sha, PY, "-I", "-c", code]

    def run_project(self, rid, argv, **fields):
        doc, _ = self.submit(rid, argv, receiptId=RECEIPT, **fields)
        self.assertIn(doc["status"], ("running", "succeeded", "failed"), doc)
        return self.wait(rid, receiptId=RECEIPT)

    def collect(self, rid, action="collect", **changes):
        return self.call(action, rid, **{"receiptId": RECEIPT, **changes})

    def leftovers(self):
        work = self.state / "work"
        return sorted(p.name for p in work.iterdir()) if work.exists() else []


class Results(Projects):
    def test_changes_artifacts_and_logs_are_collected_and_verified(self):
        argv = self.approve(
            "import os,pathlib as p\n"
            "p.Path('src/a.txt').write_text('mudou\\n'); p.Path('src/b.txt').unlink()\n"
            "p.Path('gen').mkdir(); p.Path('gen/n\"ovo é.bin').write_bytes(bytes(range(256)))\n"
            "p.Path('dist').mkdir(); p.Path('dist/app').write_text('bin'); os.chmod('dist/app',0o755)\n"
            "p.Path('solto.tmp').write_text('x'); print('feito')",
            artifacts=["dist/"], changes=["gen/"])
        before = self.git("rev-parse", "HEAD"), self.git("count-objects", "-v")
        final = self.run_project("res-1", argv)
        self.assertEqual((final["status"], final["exitCode"]), ("succeeded", 0))
        self.assertNotIn("result", final)
        self.assertEqual(self.leftovers(), [])
        doc, code = self.collect("res-1")
        res = doc["result"]
        self.assertEqual((code, doc["status"], res["status"]), (0, "succeeded", "collected"))
        self.assertEqual((res["changes"], res["artifacts"], res["omitted"]), (3, 1, 1))
        folder = Path(res["path"])
        manifest = json.loads((folder / "manifest.json").read_text())
        self.assertEqual([(c["path"], c["status"]) for c in manifest["changes"]],
                         [("src/a.txt", "M"), ("src/b.txt", "D"), ('gen/n"ovo é.bin', "A")])
        self.assertEqual(manifest["omitted"], ["solto.tmp"])
        self.assertEqual((folder / "log.txt").read_text(), "feito\n")
        self.assertEqual((folder / "artifacts/dist/app").stat().st_mode & 0o777, 0o700)
        for path in [folder, *folder.rglob("*")]:
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        # A recolha não escreve no repositório de origem. O patch reproduz a árvore exata.
        self.assertEqual(before, (self.git("rev-parse", "HEAD"), self.git("count-objects", "-v")))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.git("apply", "--index", "--binary", str(folder / "changes.patch"))
        self.assertEqual(self.git("write-tree"), res["tree"])

    def test_collect_and_discard_are_idempotent(self):
        argv = self.approve("open('src/a.txt','w').write('x')")
        self.run_project("idem", argv)
        self.assertEqual(self.collect("idem", "discard")[0]["reason"], "result_not_collected")
        first = self.collect("idem")[0]["result"]
        for action in ("collect", "discard"):
            lost = Canned(255, err="ssh: connect to host x port 22: Connection refused")
            doc, code = self.collect("idem", action, runner=lost)
            self.assertEqual((doc["status"], doc["reason"], code), ("uncertain", "unreachable", 5))
        self.assertEqual(self.collect("idem")[0]["result"], first)
        for _ in range(2):
            doc, code = self.collect("idem", "discard")
            self.assertEqual((doc["result"]["status"], code), ("discarded", 0))
        self.assertEqual(list((self.state / "results").iterdir()), [])
        self.assertEqual(self.collect("idem")[0]["result"], first)
        self.assertEqual(self.status("idem", receiptId=RECEIPT)["status"], "succeeded")
        shutil.rmtree(first["path"])
        self.assertEqual(self.collect("idem")[0]["result"],
                         {"status": "unavailable", "reason": "result_discarded"})

    def test_local_copy_is_checked_again(self):
        self.run_project("local", self.approve("open('out','w').write('x')", artifacts=["out"]))
        folder = Path(self.collect("local")[0]["result"]["path"])
        (folder / "artifacts/out").write_text("y")
        for action in ("collect", "discard"):
            doc, code = self.collect("local", action)
            self.assertEqual((doc["reason"], code), ("local_result_conflict", 3))
        self.assertEqual(len(list((self.state / "results").iterdir())), 1)

    def test_tampered_or_foreign_result_is_never_written(self):
        self.run_project("evil", self.approve("open('src/a.txt','w').write('x')"))
        sealed = self.state / "results" / ag.job_dir("", "evil").rsplit("/", 1)[1]
        good = json.loads((sealed / "manifest.json").read_text())
        identity = {"externalId": EXTERNAL, "bootId": base.BOOT_ID}

        def answer(content=b"x", **changes):
            raw = ag.canonical(dict(good, **changes))
            log = base64.b64encode(content).decode()
            body = ag.result("succeeded", "exited", identity, 0)
            body.update(receiptId=RECEIPT, result={
                "status": "sealed", "sha256": hashlib.sha256(raw).hexdigest(),
                "manifest": base64.b64encode(raw).decode(), "content": log})
            return Canned(0, ag.MARK + json.dumps(body))

        entry = dict(good["changes"][0], path="../fora")
        for case in (dict(changes=[entry]), dict(changes=[dict(entry, path=".git/config")]),
                     dict(changes=[dict(entry, path="novo", status="A")]), dict(tree="0" * 40),
                     dict(requestId="outro"), dict(receiptId="d" * 64), dict(revision="0" * 40),
                     dict(sourceSha256="0" * 64), dict(exitCode=1), dict(content=b"y"),
                     dict(content=b"x-extra"), dict(changes="x"), dict(omittedCount="x"),
                     dict(artifacts=[dict(entry, path="src/a.txt")])):
            doc, code = self.collect("evil", runner=answer(**case))
            self.assertEqual((doc["status"], doc["reason"], code),
                             ("uncertain", "result_unconfirmed", 5), case)
        doc, _ = self.collect("evil", runner=answer(argv=["project-v1", "demo", "sha256:" + self.sha, "sh"]))
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "project_command_not_allowed"))
        self.assertEqual(list(self.results.iterdir()), [])
        self.assertEqual(self.collect("evil", runner=answer())[0]["result"]["status"], "collected")

    def test_failed_command_still_returns_its_result(self):
        argv = self.approve("import sys; open('src/a.txt','w').write('x'); print('erro'); sys.exit(7)",
                            artifacts=["dist/app"])
        final = self.run_project("fail", argv)
        self.assertEqual((final["status"], final["reason"], final["exitCode"]), ("failed", "exit_nonzero", 7))
        doc, code = self.collect("fail")
        self.assertEqual((doc["exitCode"], doc["result"]["changes"], doc["result"]["missing"], code), (7, 1, 1, 0))

    def test_unsafe_or_oversized_results_are_refused(self):
        cases = {
            "artifact_missing": "pass",
            "result_too_large": "open('out','w').write('x'*5000)",
            "result_unsupported": "import os; os.symlink('/etc/passwd','out')",
            "result_sensitive": "open('out','w').write('-----BEGIN PRIVATE KEY-----')",
            "result_unreadable": "import os; os.chmod('src/a.txt', 0)",
        }
        for index, (reason, code) in enumerate(cases.items()):
            argv = self.approve(code, artifacts=["out"], resultBytes=4096)
            final = self.run_project(f"bad-{index}", argv)
            self.assertEqual((final["status"], final["reason"], final["exitCode"]), ("failed", reason, 0))
            res = self.collect(f"bad-{index}")[0]["result"]
            if reason != "artifact_missing":
                self.assertEqual(res, {"status": "unavailable", "reason": reason})
        self.assertEqual(self.leftovers(), [])
        # Uma pasta da revisão trocada por uma ligação não pode parecer uma remoção.
        argv = self.approve("import os,shutil; shutil.rmtree('src'); os.symlink('/tmp','src')")
        self.assertEqual(self.run_project("swap", argv)["reason"], "result_unsupported")

    def test_logs_are_bounded(self):
        argv = self.approve("for i in range(9000): print('linha', i)\nprint('FIM')",
                            logBytes=8192, logReplyBytes=2048)
        self.run_project("noisy", argv)
        folder = Path(self.collect("noisy")[0]["result"]["path"])
        log = (folder / "log.txt").read_bytes()
        self.assertEqual(len(log), 2048)
        self.assertTrue(log.endswith(b"FIM\n"))
        self.assertTrue(json.loads((folder / "manifest.json").read_text())["log"]["truncated"])

    def test_pending_results_block_new_projects(self):
        argv = self.approve("pass", keepResults=1)
        self.run_project("keep-1", argv)
        doc, code = self.submit("keep-2", argv, receiptId=RECEIPT)
        self.assertEqual((doc["reason"], code), ("results_full", 3))
        self.collect("keep-1")
        self.collect("keep-1", "discard")
        self.assertEqual(self.run_project("keep-2", argv)["status"], "succeeded")


class Isolation(Projects):
    def test_each_request_has_its_own_folder_and_environment(self):
        os.environ["CPA_POOL_KEY"] = "fake-secret-for-test"
        self.addCleanup(os.environ.pop, "CPA_POOL_KEY", None)
        argv = self.approve(
            "import json,os,pathlib as p\n"
            "assert not p.Path('src/marca').exists()\n"
            "p.Path('src/marca').write_text('x'); p.Path(os.environ['HOME'],'x').write_text('x')\n"
            "json.dump(dict(os.environ, CWD=os.getcwd()), open('env.json','w'))", artifacts=["env.json"])
        seen = []
        for rid in ("iso-1", "iso-2"):
            self.assertEqual(self.run_project(rid, argv)["status"], "succeeded")
            seen.append(json.loads((Path(self.collect(rid)[0]["result"]["path"]) /
                                    "artifacts/env.json").read_text()))
        for key in ("CWD", "HOME", "TMPDIR", "FLEET_PROJECT_RUN"):
            self.assertNotEqual(seen[0][key], seen[1][key])
        for env in seen:
            self.assertNotIn("fake-secret-for-test", json.dumps(env))
            self.assertTrue(env["HOME"].startswith(str(self.state / "work")))
            self.assertEqual(env["FLEET_PROJECT_REVISION"], self.revision)
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_two_jobs_run_together_and_a_third_waits(self):
        gate = self.tmp / "gate"
        argv = self.approve(
            f"import os,time,pathlib as p\nopen({str(self.work / 'ran')!r},'a').write('x')\n"
            f"while not p.Path({str(gate)!r}).exists(): time.sleep(.05)\n"
            "p.Path('src/a.txt').write_text(os.environ['FLEET_COMPUTE_REQUEST_ID'])")
        replies = {}

        def go(key, rid):
            replies[key] = self.submit(rid, argv, receiptId=RECEIPT)[0]

        # O mesmo ID chega duas vezes ao mesmo tempo e só corre uma vez.
        threads = [threading.Thread(target=go, args=(i, r)) for i, r in enumerate(("two-a", "two-a", "two-b"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual({r["status"] for r in replies.values()}, {"running"})
        self.assertEqual([self.status(r, receiptId=RECEIPT)["status"] for r in ("two-a", "two-b")], ["running"] * 2)
        self.assertEqual(self.submit("two-c", argv, receiptId=RECEIPT)[0]["reason"], "no_capacity")
        self.assertEqual(self.collect("two-a")[0]["result"], {"status": "pending"})
        gate.touch()
        patches = set()
        for rid in ("two-a", "two-b"):
            self.assertEqual(self.wait(rid, receiptId=RECEIPT)["status"], "succeeded")
            patch = (Path(self.collect(rid)[0]["result"]["path"]) / "changes.patch").read_text()
            self.assertIn("+" + rid, patch)
            patches.add(patch)
        self.assertEqual(len(patches), 2)
        self.assertEqual((self.work / "ran").read_text(), "xx")
        self.assertEqual(self.leftovers(), [])

    def test_detached_process_and_read_only_cache_are_cleaned(self):
        code = ("import os,subprocess,sys\n"
                "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],start_new_session=True)\n"
                "open('pid','w').write(str(c.pid))\n"
                "d=os.path.join(os.environ['HOME'],'cache'); os.mkdir(d); open(d+'/f','w').close(); os.chmod(d,0o500)")
        self.assertEqual(self.run_project("daemon", self.approve(code, artifacts=["pid"]))["status"], "succeeded")
        pid = int((Path(self.collect("daemon")[0]["result"]["path"]) / "artifacts/pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.leftovers(), [])
        self.assertTrue(self.record("daemon")["clean"])

    def test_time_limit_and_missing_program_leave_nothing(self):
        argv = self.approve("import time; time.sleep(60)", maxSeconds=1)
        final = self.run_project("slow", argv)
        self.assertEqual((final["status"], final["reason"]), ("failed", "time_limit"))
        self.commands.append({"argv": ["/nonexistent/tool"]})
        self.approve("pass")
        final = self.run_project("none", [*argv[:3], "/nonexistent/tool"])
        self.assertEqual((final["status"], final["reason"]), ("failed", "spawn_failed"))
        self.assertEqual(self.collect("none")[0]["result"], {"status": "unavailable", "reason": "no_result"})
        self.assertEqual(self.leftovers(), [])

    def test_interrupted_agent_stage_is_swept(self):
        argv = self.approve("pass")
        self.run_project("one", argv)
        orphan = self.state / "work/stage-999999-0123456789abcdef/src"
        orphan.mkdir(parents=True)
        self.run_project("two", argv)
        self.assertEqual(self.leftovers(), [])

    def eventually(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.02)
        self.fail("process transition not confirmed")

    def resolve(self, rid, *options):
        return fc.operator(["resolve", "worker-03", rid, "1", *options], self.policy, lambda *_: self.runner)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux subreaper")
    def test_no_seal_while_unmarked_descendant_can_still_write(self):
        gate = self.tmp / "release"
        ready = self.tmp / "ready"
        child = ("import pathlib,time\n"
                 f"pathlib.Path({str(ready)!r}).touch()\n"
                 "limit=time.monotonic()+15\n"
                 f"while time.monotonic()<limit and not pathlib.Path({str(gate)!r}).exists(): time.sleep(.02)\n"
                 "pathlib.Path('out').write_text('final')")
        argv = self.approve("import subprocess,sys,pathlib,time\n"
                            "pathlib.Path('out').write_text('partial')\n"
                            f"subprocess.Popen([sys.executable,'-I','-c',{child!r}],env={{}},"
                            "start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
                            f"while not pathlib.Path({str(ready)!r}).exists(): time.sleep(.02)",
                            artifacts=["out"])
        self.assertEqual(self.submit("hold", argv, receiptId=RECEIPT)[0]["status"], "running")
        record = self.record("hold")
        try:
            self.eventually(lambda: ready.exists() and not ag.alive(record["supervisorPid"],record["supervisorStart"]))
            self.assertEqual(self.status("hold",receiptId=RECEIPT)["status"], "running")
            self.assertEqual(self.collect("hold")[0]["result"], {"status": "pending"})
            self.assertEqual(len(self.leftovers()), 1)
            self.assertFalse(any((self.state/"results").iterdir()))
        finally:
            gate.touch()
        self.assertEqual(self.wait("hold",receiptId=RECEIPT)["status"], "succeeded")
        path = Path(self.collect("hold")[0]["result"]["path"])
        self.assertEqual((path/"artifacts/out").read_text(), "final")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux subreaper")
    def test_lost_supervisor_waits_for_detached_descendant_and_explicit_discard(self):
        gate = self.tmp / "release"
        ready = self.tmp / "detached"
        child = ("import os,pathlib,time\n"
                 f"pathlib.Path({str(ready)!r}).write_text(str(os.getpid()))\n"
                 "limit=time.monotonic()+15\n"
                 f"while time.monotonic()<limit and not pathlib.Path({str(gate)!r}).exists(): time.sleep(.02)")
        argv = self.approve("import subprocess,sys,time,pathlib\n"
                            "pathlib.Path('partial').write_text('not a complete result')\n"
                            f"subprocess.Popen([sys.executable,'-I','-c',{child!r}],env={{}},"
                            "start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n"
                            "time.sleep(15)", externalId=EXTERNAL, artifacts=["partial"])
        self.assertEqual(self.submit("lost", argv, receiptId=RECEIPT)[0]["status"], "running")
        record = self.record("lost")
        options = ("--receipt", RECEIPT, "--boot", base.BOOT_ID)
        self.eventually(lambda: ready.exists() and ready.read_text().isdigit())
        try:
            child_pid = int(ready.read_text())
            self.assertEqual(os.getsid(child_pid), child_pid)
            for key in ("observer", "supervisor", "job"):
                self.assertTrue(ag.alive(record[key+"Pid"],record[key+"Start"]))
            os.kill(record["supervisorPid"], signal.SIGKILL)
            self.eventually(lambda: not ag.alive(record["supervisorPid"],record["supervisorStart"]))
            self.assertEqual(self.resolve("lost", *options)[0]["status"], "uncertain")
            os.kill(record["jobPid"], signal.SIGKILL)
            self.eventually(lambda: not ag.alive(record["jobPid"],record["jobStart"]))
            self.assertTrue(ag.proc_start(child_pid))
            self.assertNotIn("terminalLoss", self.record("lost"))
            self.assertEqual(self.resolve("lost", *options)[0]["status"], "uncertain")
            doc, code = self.collect("lost")
            self.assertEqual((doc["status"], doc["reason"], code), ("uncertain", "supervisor_lost", 5))
            self.assertEqual(len(self.leftovers()), 1)
            self.assertEqual(ag.index(self.state, "active.json", []), ["lost"])
        finally:
            gate.touch()
        self.eventually(lambda: not ag.alive(record["observerPid"],record["observerStart"]))
        self.assertIsNone(ag.proc_start(child_pid))
        loss = self.record("lost")["terminalLoss"]
        self.assertEqual(self.resolve("lost")[1], 3)
        self.assertEqual(self.resolve("lost", "--receipt", "d"*64, "--boot", base.BOOT_ID)[1], 3)
        self.assertEqual(self.status("lost", receiptId=RECEIPT)["status"], "uncertain")
        doc, code = self.resolve("lost", *options)
        self.assertEqual((doc["status"], doc["reason"], doc["receiptId"], code),
                         ("failed", "operator_resolved", RECEIPT, 0))
        self.assertEqual(ag.index(self.state, "active.json", []), [])
        self.assertEqual(self.collect("lost")[0]["result"], dict(
            status="unavailable", reason="supervisor_lost", sha256=loss, sourceSha256=self.sha))
        self.assertFalse(self.results.exists())
        self.assertEqual(self.collect("lost", "discard")[0]["reason"], "result_not_collected")
        self.assertNotEqual(self.collect("lost", "discard", lossSha256="a"*64)[1], 0)
        self.assertEqual(len(self.leftovers()), 1)
        for _ in range(2):
            doc, code = self.collect("lost", "discard", lossSha256=loss)
            self.assertEqual((doc["status"], doc["result"], code),
                             ("failed", dict(status="discarded", sha256=loss), 0))
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(self.record("lost")["receiptId"], RECEIPT)

    def test_lost_observer_keeps_project_unresolved(self):
        argv = self.approve("import time; time.sleep(10)", externalId=EXTERNAL)
        self.assertEqual(self.submit("lost", argv, receiptId=RECEIPT)[0]["status"], "running")
        record = self.record("lost")
        for key in ("observer", "supervisor", "job"):
            if key == "observer" and "observerPid" not in record:
                continue
            pid, start = record[key+"Pid"], record[key+"Start"]
            self.assertTrue(ag.alive(pid, start))
            os.kill(pid, signal.SIGKILL)
            self.eventually(lambda: not ag.alive(pid, start))
        doc, code = self.resolve("lost", "--receipt", RECEIPT, "--boot", base.BOOT_ID)
        self.assertEqual((doc["status"],code), ("uncertain",3))
        self.assertNotIn("terminalLoss",self.record("lost"))
        self.assertEqual(len(self.leftovers()),1)
        self.assertEqual(ag.index(self.state, "active.json", []), ["lost"])

    def test_cut_client_does_not_repeat_the_work(self):
        argv = self.approve(f"open({str(self.work / 'ran')!r},'a').write('x')")
        cut = TestRunner(self.home, str(self.identity), pause=10, timeout=3)
        doc, code = self.submit("cut", argv, receiptId=RECEIPT, runner=cut)
        self.assertEqual((doc["status"], code), ("uncertain", 5))
        self.assertEqual(self.wait("cut", receiptId=RECEIPT)["status"], "succeeded")
        self.assertEqual(self.submit("cut", argv, receiptId=RECEIPT)[0]["status"], "succeeded")
        self.assertEqual((self.work / "ran").read_text(), "x")


class Policy(Projects):
    def refused(self, argv, reason, **fields):
        doc, code = self.submit("refused", argv, runner=Refuse(), receiptId=RECEIPT, **fields)
        self.assertEqual((doc["status"], doc["reason"], code), ("blocked", reason, 3), argv)

    def test_requests_outside_the_policy_never_reach_the_destination(self):
        good = self.approve("pass")
        self.refused([*good, "--extra"], "project_command_not_allowed")
        self.refused(good[:-1], "project_command_not_allowed")
        self.refused([*good[:3], "sh", "-c", "id"], "project_command_not_allowed")
        self.refused(good[:3], "project_not_allowed")
        self.refused(["project-v1", "outro", *good[2:]], "project_not_allowed")
        self.refused([*good[:2], "sha256:" + "0" * 64, *good[3:]], "project_digest_mismatch")
        self.refused([*good[:2], self.sha, *good[3:]], "project_digest_mismatch")
        self.refused(good[3:], "argv_not_allowed")
        # O modo `operator` não alarga os projetos, nem os cria.
        self.approve("pass2", argv="operator")
        self.refused([*good[:3], "sh"], "project_command_not_allowed")
        self.write_policy(argv="operator")
        self.refused(good, "project_not_allowed")
        self.assertFalse(self.state.exists())

    def test_revision_and_content_are_pinned(self):
        good = self.approve("pass")
        (self.repo / "README.md").write_text("alteração local\n")
        self.assertEqual(self.run_project("pinned", good)["status"], "succeeded")
        self.git("checkout", "--", ".")
        self.commit({"README.md": "nova\n"})
        old = self.revision
        self.approve("pass3")
        # Outra revisão com o resumo antigo, uma etiqueta e um ID abreviado não servem.
        self.refused(self.argv_with(revision=old, sha=good[2][7:]), "project_digest_mismatch")
        self.refused(self.argv_with(revision="0" * 40), "project_unavailable")
        self.assertEqual(fc.digest(str(self.repo), "HEAD")[0]["reason"], "revision_not_exact")
        # Um objeto substituído localmente não muda o conteúdo aprovado.
        blob = self.git("hash-object", "-w", "--stdin", data=b"trocado\n")
        self.git("replace", self.git("rev-parse", "HEAD:README.md"), blob)
        self.assertEqual(fc.digest(str(self.repo), self.revision)[0]["sha256"], self.sha)

    def argv_with(self, revision, sha=None):
        sha = sha or self.sha
        demo = {"source": str(self.repo), "revision": revision, "sha256": sha, "commands": self.commands}
        self.write_policy(argv="allowlist", resultsDir=str(self.results), projects={"demo": demo})
        return ["project-v1", "demo", "sha256:" + sha, *self.commands[0]["argv"]]

    def test_unsupported_sources_are_refused(self):
        for files, reason in (({"conf/.env": "X=1\n"}, "project_sensitive"),
                              ({"k.txt": "-----BEGIN RSA PRIVATE KEY-----\n"}, "project_sensitive"),
                              ({"big.txt": "x" * 9000}, "project_too_large")):
            self.commit(files)
            self.refused_source(reason)
            self.git("rm", "-qr", *files)
        os.symlink("/etc/passwd", self.repo / "link")
        self.commit({})
        self.refused_source("project_unsupported")

    def refused_source(self, reason):
        demo = {"source": str(self.repo), "revision": self.revision, "sha256": "a" * 64,
                "commands": [{"argv": ["true"]}]}
        self.write_policy(argv="allowlist", sourceBytes=4096, projects={"demo": demo})
        self.refused(["project-v1", "demo", "sha256:" + "a" * 64, "true"], reason)

    def test_destination_checks_the_source_again(self):
        argv = self.approve("pass")
        runner, send = TestRunner(self.home, str(self.identity)), TestRunner.run
        # O último caso só altera a revisão declarada. Os ficheiros e a árvore continuam coerentes.
        for change in (lambda p: p[:-1] + b"X", lambda p: p[:-1],
                       lambda p: p.replace(self.revision.encode(), b"0" * 40)):
            runner.run = lambda payload, timeout, c=change: send(runner, c(payload), timeout)
            doc, code = self.submit("changed", argv, runner=runner, receiptId=RECEIPT)
            self.assertEqual((doc["reason"], code), ("source_mismatch", 3))
        self.assertEqual(self.leftovers(), [])
        self.assertIsNone(self.record("changed"))

    def test_changed_command_with_the_same_id_conflicts(self):
        first, other = self.approve("pass"), self.approve("pass;pass")
        self.run_project("same", first)
        self.assertEqual(self.submit("same", other, receiptId=RECEIPT)[0]["reason"], "request_conflict")
        self.assertEqual(self.submit("same", first, receiptId="d" * 64)[0]["reason"], "request_conflict")

    def test_invalid_project_policy(self):
        good = {"source": "/a/b", "revision": "a" * 40, "sha256": "b" * 64, "commands": [{"argv": ["true"]}]}
        entry = self.entry(argv="allowlist", projects={"demo": good})
        self.assertIsNotNone(fc.parse_entry(entry))
        for change in ({"source": "a/b"}, {"source": "/a/../b"}, {"revision": "main"}, {"revision": "a" * 39},
                       {"sha256": "sha256:" + "b" * 64}, {"commands": []}, {"commands": [["true"]]},
                       {"commands": [{"argv": ["true"]}] * 2}, {"commands": [{"argv": []}]},
                       {"commands": [{"argv": ["true"], "artifacts": ["../x"]}]},
                       {"commands": [{"argv": ["true"], "artifacts": ["/x"]}]},
                       {"commands": [{"argv": ["true"], "changes": [".git/"]}]},
                       {"commands": [{"argv": ["true"], "changes": [""]}]},
                       {"commands": [{"argv": ["true"], "env": {}}]}, {"toolPath": ["bin"]}, {"shell": True}):
            bad = self.entry(argv="allowlist", projects={"demo": dict(good, **change)})
            self.assertIsNone(fc.parse_entry(bad), change)
        for change in ({"projects": {}}, {"projects": {"Demo": good}}, {"resultsDir": "x"}, {"keepResults": 0},
                       {"projects": {"demo": good}, "argv": "receipt-only", "externalId": EXTERNAL, "t3Base": "/t3"}):
            self.assertIsNone(fc.parse_entry(self.entry(**{"argv": "allowlist", **change})), change)
        self.assertIsNone(fc.parse_entry(self.entry(argv="allowlist")))

    def test_collect_needs_the_approved_digest_and_a_private_folder(self):
        self.run_project("pin", self.approve("pass"))
        self.results.mkdir(mode=0o700)
        self.results.chmod(0o755)
        self.assertEqual(self.collect("pin")[0]["reason"], "results_dir_unsafe")
        self.results.chmod(0o700)
        self.commit({"README.md": "nova\n"})
        self.approve("pass;pass")
        doc, code = self.collect("pin")
        self.assertEqual((doc["reason"], code), ("project_digest_mismatch", 3))
        self.assertEqual(self.collect("pin", receiptId="d" * 64)[0]["reason"], "receipt_unconfirmed")
        self.write_policy(argv="operator", resultsDir=str(self.results))
        self.submit("plain", [PY, "-c", "pass"])
        self.wait("plain")
        self.assertEqual(self.call("collect", "plain")[0]["result"], {"status": "unavailable", "reason": "not_project"})


class Trees(unittest.TestCase):
    def test_linux_leftovers_need_the_exact_mark(self):
        run = b"FLEET_PROJECT_RUN="
        environ = {"41": b"A=1\0" + run + b"abc\0", "42": run + b"abcd\0", "43": b"X=" + run + b"abc\0"}

        def read(path, mode):
            return io.BytesIO(environ[path.split("/")[2]])

        with mock.patch.object(ag.sys, "platform", "linux"), mock.patch.object(
                ag.os, "listdir", return_value=["self", *environ]), mock.patch.object(
                ag.os, "stat", return_value=mock.Mock(st_uid=os.geteuid())), mock.patch.object(
                ag, "open", read, create=True):
            self.assertEqual(ag.marked_processes("abc"), [41])

    def test_tree_id_matches_git(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for algorithm, bits in (("sha1", 40), ("sha256", 64)):
                repo = Path(tmp) / algorithm
                repo.mkdir()
                run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], env=ENV, check=True,  # noqa: E731
                                                capture_output=True).stdout.decode().strip()
                run("init", "-q", "--object-format=" + algorithm)
                files = {}
                for name in ("a", "a.b", "a-b/c", "ab/d/e", "é/ü", "a0"):
                    path = repo / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(name)
                    files[name] = ("100644", ag.git_hash("blob", name.encode(), bits))
                run("add", "-A")
                self.assertEqual(ag.git_tree(files, bits), run("write-tree"))

    def test_paths(self):
        for bad in ("", "/a", "a/", "a//b", "../a", "a/..", ".", ".git", "a/.GIT/b", "a\nb", "a\\b", "x" * 256, "\udce9", None):
            self.assertFalse(ag.safe_rel(bad), repr(bad))
        for good in ("a", "a/b c", ".gitignore", "é"):
            self.assertTrue(ag.safe_rel(good))


if __name__ == "__main__":
    unittest.main()
