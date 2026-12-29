"""Testes offline. Nenhum teste abre SSH, usa rede ou lê a identidade real da máquina.

O agente corre localmente num HOME temporário com uma identidade fictícia
(`fake_agent.py`). Os trabalhos são processos Python locais numa pasta temporária.
"""

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import agent as ag  # noqa: E402
import fleet_compute as fc  # noqa: E402

WRAPPER = str(Path(__file__).resolve().parent / "fake_agent.py")
MACHINE = "0123456789abcdef0123456789abcdef"
BOOT = "11111111-aaaa-4bbb-8ccc-000000000001"
EXTERNAL = ag.digest("h1-", "fleet-host-v1", MACHINE)
BOOT_ID = ag.digest("b1-", "fleet-boot-v1", MACHINE, BOOT)
OTHER = ag.digest("h1-", "fleet-host-v1", "f" * 32)
ENV = "env-worker-03"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyForTestsOnly0000000000000000000"
PY = sys.executable


class TestRunner(fc.LocalRunner):
    """O transporte local real, com o agente arrancado pela identidade fictícia.

    Corre o agente numa sessão própria. Ao expirar o prazo, mata o grupo inteiro, como
    acontece quando uma sessão SSH cai no destino.
    """

    def __init__(self, home, identity, pause=0, timeout=None):
        super().__init__(home)
        self.identity, self.pause, self.timeout = identity, pause, timeout
        self.calls = 0

    def command(self):
        return [PY, "-I", WRAPPER, self.identity, str(self.pause)]

    def run(self, payload, timeout):
        self.calls += 1
        env = {"PATH": "/usr/bin:/bin", "HOME": self.home, "LC_ALL": "C"}
        proc = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, cwd=self.home,
                                start_new_session=True)
        try:
            out, err = proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise
        return proc.returncode, out.decode(), err.decode()


class Refuse:
    """Transporte que falha o teste se for usado."""

    ssh = False

    def run(self, payload, timeout):
        raise AssertionError("o transporte não devia ser usado")


class Canned:
    """Simula respostas do SSH sem abrir ligações."""

    def __init__(self, code, out="", err="", ssh=True, raises=None):
        self.ssh, self.result, self.raises = ssh, (code, out, err), raises

    def run(self, payload, timeout):
        if self.raises:
            raise self.raises
        return self.result


class Base(unittest.TestCase):
    slots = 2
    extra = {}

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="fleet-compute-test-")))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.cfg = self.tmp / "cfg"
        for folder in (self.home, self.work, self.cfg):
            folder.mkdir(mode=0o700)
        self.identity = self.tmp / "identity.json"
        self.set_identity(BOOT)
        self.policy = self.cfg / "compute.json"
        self.write_policy()
        self.runner = TestRunner(self.home, str(self.identity))

    def tearDown(self):
        jobs = self.home / ".local/state/fleet/compute/jobs"
        for record in jobs.glob("*/job.json") if jobs.exists() else ():
            data = json.loads(record.read_text())
            for key in ("jobPid", "supervisorPid"):
                if data.get(key) and data.get("state") in ag.ACTIVE:
                    for kill in (os.killpg, os.kill):
                        try:
                            kill(data[key], signal.SIGKILL)
                        except OSError:
                            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_identity(self, boot, names=("worker-03",)):
        self.identity.write_text(json.dumps({"machine": MACHINE, "boot": boot,
                                             "names": list(names)}))

    def entry(self, **changes):
        entry = {"provider": "local", "target": "local", "hostname": "worker-03",
                 "environmentId": ENV, "workdir": str(self.work), "slots": self.slots,
                 "argv": "operator", **self.extra}
        entry.update(changes)
        return {k: v for k, v in entry.items() if v is not None}

    def write_policy(self, mode=0o600, **changes):
        data = {"version": 1, "targets": {"worker-03": self.entry(**changes)}}
        self.policy.write_text(json.dumps(data))
        self.policy.chmod(mode)

    def request(self, action, rid, argv=None, **changes):
        req = {"version": 1, "action": action, "requestId": rid, "name": "worker-03",
               "generation": 1, "environmentId": ENV, "externalId": EXTERNAL,
               "bootId": BOOT_ID}
        if argv is not None:
            req["argv"] = argv
        req.update(changes)
        return json.dumps(req).encode()

    def call(self, action, rid, argv=None, runner=None, **changes):
        runner = runner or self.runner
        return fc.handle(self.request(action, rid, argv, **changes), self.policy,
                         lambda name, entry: runner)

    def submit(self, rid, argv, **changes):
        return self.call("submit", rid, argv, **changes)

    def status(self, rid, **changes):
        return self.call("status", rid, **changes)[0]

    def wait(self, rid, seconds=15, **changes):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            doc = self.status(rid, **changes)
            if doc["status"] != "running":
                return doc
            time.sleep(0.1)
        self.fail(f"{rid} continua em execução")

    def script(self, code):
        return [PY, "-I", "-c", code]

    def counting(self, wait_for=None, code=0):
        """Trabalho que acrescenta uma linha a `count` e opcionalmente espera por um ficheiro."""
        body = "import os,time,sys\nopen('count','a').write(os.environ['FLEET_COMPUTE_REQUEST_ID']+'\\n')\n"
        if wait_for:
            body += f"while not os.path.exists({wait_for!r}): time.sleep(0.05)\n"
        body += f"sys.exit({code})\n"
        return self.script(body)

    def count(self):
        path = self.work / "count"
        return path.read_text().splitlines() if path.exists() else []

    def record(self, rid):
        return ag.load_record(str(self.home / ".local/state/fleet/compute"), rid)


class Lifecycle(Base):
    def test_receipt_only(self):
        receipt = "f" * 64
        args = self.counting()
        self.submit("only", args, receiptId=receipt)
        self.assertEqual(self.wait("only", receiptId=receipt)["status"], "succeeded")
        base = self.tmp / "t3"
        (base / "userdata").mkdir(parents=True)
        eid = base / "userdata/environment-id"
        eid.write_text(ENV)
        self.write_policy(argv="receipt-only", externalId=EXTERNAL, t3Base=str(base))
        self.assertEqual(self.status("only", receiptId=receipt)["status"], "succeeded")
        for action, argv, fields in [("submit", args, dict(receiptId=receipt)),
                                     ("logs", None, dict(receiptId=receipt)), ("status", None, {})]:
            self.assertEqual(self.call(action, "only", argv, runner=Refuse(), **fields)[1], 3)
        for args in (["resolve", "worker-03", "only", "1"], ["check", "worker-03"]):
            self.assertEqual(fc.operator(args, self.policy, lambda *_: Refuse())[1], 3)
        eid.write_text("changed")
        self.assertNotEqual(self.status("only", receiptId=receipt)["status"], "succeeded")
        eid.write_text(ENV)
        self.set_identity("changed")
        self.assertEqual(self.status("only", receiptId=receipt)["status"], "uncertain")
        self.assertEqual(self.count(), ["only"])

    def test_receipt_requires_observed_identity(self):
        receipt = "f" * 64
        for fields in ({}, dict(externalId=OTHER, bootId=BOOT_ID), dict(externalId=EXTERNAL)):
            answer = ag.MARK + json.dumps(dict(status="succeeded", reason="exited", exitCode=0,
                                                receiptId=receipt, **fields))
            doc, code = self.call("status", "only", runner=Canned(0, answer), receiptId=receipt)
            self.assertEqual((doc["status"], code), ("uncertain", 5))

    def test_receipt_must_match_the_admitted_operation(self):
        receipt = "f" * 64
        args = self.counting()
        doc, _ = self.submit("bound", args, receiptId=receipt)
        self.assertEqual(doc["receiptId"], receipt)
        self.assertEqual(self.wait("bound", receiptId=receipt)["status"], "succeeded")
        for action in ("status", "logs"):
            result, _ = self.call(action, "bound", receiptId=receipt)
            self.assertEqual(result["receiptId"], receipt)
            stale, code = self.call(action, "bound", receiptId="e" * 64)
            self.assertEqual((stale["status"], code), ("uncertain", 5))
            self.assertNotIn("logs", stale)
        self.assertEqual(self.submit("bound", args, receiptId="e" * 64)[1], 3)
        self.assertEqual(self.status("bound")["status"], "uncertain")
        self.assertEqual(self.count(), ["bound"])

    def test_missing_receipt_cannot_be_echoed_as_success(self):
        receipt = "a" * 64
        answer = ag.MARK + json.dumps(dict(status="succeeded", reason="exited", exitCode=0))
        result, code = self.call("status", "stale", runner=Canned(0, answer), receiptId=receipt)
        self.assertEqual((result["status"], code), ("uncertain", 5))
        self.assertNotIn("receiptId", result)
        for value in (None, "", 42, "a" * 65, "X" * 64):
            self.assertEqual(self.call("status", "bad", runner=Refuse(), receiptId=value)[1], 2)


    def test_submit_runs_once_and_resubmission_reconciles(self):
        doc, code = self.submit("job-1", self.counting())
        self.assertEqual(code, 0)
        self.assertIn(doc["status"], ("running", "succeeded"))
        self.assertEqual(doc["bootId"], BOOT_ID)
        self.assertEqual(doc["externalId"], EXTERNAL)
        final = self.wait("job-1")
        self.assertEqual((final["status"], final["exitCode"]), ("succeeded", 0))
        again, code = self.submit("job-1", self.counting())
        self.assertEqual((again["status"], code), ("succeeded", 0))
        self.assertEqual(self.count(), ["job-1"])
        self.assertEqual(set(final), {"version", "requestId", "name", "generation",
                                      "environmentId", "externalId", "bootId", "status",
                                      "reason", "exitCode"})

    def test_nonzero_exit_is_a_definite_failure(self):
        self.submit("job-2", self.counting(code=3))
        final = self.wait("job-2")
        self.assertEqual((final["status"], final["reason"], final["exitCode"]),
                         ("failed", "exit_nonzero", 3))
        self.assertEqual(self.call("status", "job-2")[1], 0)

    def test_missing_program_fails_without_holding_a_slot(self):
        doc, _ = self.submit("job-3", ["/nonexistent/fleet-tool"])
        final = doc if doc["status"] != "running" else self.wait("job-3")
        self.assertEqual((final["status"], final["reason"]), ("failed", "spawn_failed"))
        root = self.home / ".local/state/fleet/compute"
        self.assertEqual(json.loads((root / "active.json").read_text()), [])

    def test_same_id_with_other_argv_conflicts(self):
        self.submit("job-4", self.counting())
        self.wait("job-4")
        doc, code = self.submit("job-4", self.counting(code=1))
        self.assertEqual((doc["status"], doc["reason"], code), ("blocked", "request_conflict", 3))
        self.assertEqual(self.count(), ["job-4"])

    def test_unknown_id_is_not_a_failure(self):
        doc = self.status("never-sent")
        self.assertEqual((doc["status"], doc["reason"]), ("uncertain", "not_found"))
        self.assertEqual(doc["bootId"], BOOT_ID)

    def test_job_runs_in_workdir_with_minimal_environment(self):
        os.environ["CPA_POOL_KEY"] = "fake-secret-for-test"
        self.addCleanup(os.environ.pop, "CPA_POOL_KEY", None)
        code = "import os,json\njson.dump({'cwd':os.getcwd(),'env':dict(os.environ)},open('env.json','w'))"
        self.submit("job-env", self.script(code))
        self.assertEqual(self.wait("job-env")["status"], "succeeded")
        seen = json.loads((self.work / "env.json").read_text())
        self.assertEqual(seen["cwd"], str(self.work))
        allowed = {"PATH", "HOME", "LANG", "USER", "LOGNAME", "FLEET_COMPUTE_REQUEST_ID",
                   "FLEET_COMPUTE_NAME", "FLEET_COMPUTE_GENERATION",
                   "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
        self.assertLessEqual(set(seen["env"]), allowed)
        self.assertNotIn("fake-secret-for-test", json.dumps(seen))

    def test_state_is_private(self):
        self.submit("job-5", self.counting())
        self.wait("job-5")
        root = self.home / ".local/state/fleet/compute"
        for path in [root, *root.rglob("*")]:
            mode = stat.S_IMODE(path.lstat().st_mode)
            self.assertEqual(mode & 0o077, 0, str(path))

    def test_generation_fence(self):
        doc, _ = self.submit("gen-2", self.counting(), generation=2)
        self.assertIn(doc["status"], ("running", "succeeded"))
        doc, _ = self.submit("gen-1", self.counting(), generation=1)
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "stale_generation"))
        doc = self.status("gen-2", generation=3)
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "generation_mismatch"))
        self.wait("gen-2", generation=2)


class Limits(Base):
    slots = 1
    extra = {"maxSeconds": 1, "logBytes": 8192, "logReplyBytes": 2048, "keepLogs": 1}

    def test_timeout_kills_the_process_group(self):
        code = "import subprocess,sys,time\nsubprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\ntime.sleep(60)"
        self.submit("slow", self.script(code))
        final = self.wait("slow", seconds=20)
        self.assertEqual((final["status"], final["reason"]), ("failed", "time_limit"))
        self.assertEqual(final["exitCode"], 128 + signal.SIGTERM)
        record = self.record("slow")
        with self.assertRaises(ProcessLookupError):
            os.killpg(record["jobPid"], 0)

    def test_logs_are_bounded_and_keep_the_end(self):
        code = "import sys\nfor i in range(4000): print('line', i)\nprint('THE-END')"
        self.submit("noisy", self.script(code))
        self.wait("noisy")
        doc, code = self.call("logs", "noisy")
        self.assertEqual((doc["status"], code), ("succeeded", 0))
        self.assertLessEqual(len(doc["logs"].encode()), 2048)
        self.assertIn("THE-END", doc["logs"])
        folder = Path(ag.job_dir(str(self.home / ".local/state/fleet/compute"), "noisy"))
        self.assertLessEqual(sum(p.stat().st_size for p in folder.glob("log*")), 8192)

    def test_old_logs_expire_but_status_remains(self):
        for rid in ("first", "second"):
            self.submit(rid, self.script("print('hello')"))
            self.wait(rid)
        doc, _ = self.call("logs", "first")
        self.assertEqual((doc["status"], doc["reason"], doc["logs"]),
                         ("succeeded", "logs_expired", ""))
        self.assertIn("hello", self.call("logs", "second")[0]["logs"])
        self.assertEqual(self.status("first")["status"], "succeeded")


class Interruption(Base):
    slots = 1

    def setUp(self):
        super().setUp()
        self.write_policy(externalId=EXTERNAL)

    def test_client_cut_after_launch_keeps_job_and_never_repeats(self):
        cut = TestRunner(self.home, str(self.identity), pause=10, timeout=2)
        doc, code = self.submit("cut-1", self.counting(wait_for="release"), runner=cut)
        self.assertEqual((doc["status"], doc["reason"], code), ("uncertain", "timeout", 5))
        self.assertEqual(self.status("cut-1")["status"], "running")
        blocked, _ = self.submit("cut-other", self.counting())
        self.assertEqual(blocked["reason"], "no_capacity")
        again, _ = self.submit("cut-1", self.counting(wait_for="release"))
        self.assertEqual(again["status"], "running")
        (self.work / "release").touch()
        self.assertEqual(self.wait("cut-1")["status"], "succeeded")
        self.assertEqual(self.count(), ["cut-1"])

    def test_lost_supervisor_holds_slot_until_operator_resolves(self):
        self.submit("lost", self.counting(wait_for="never"))
        deadline = time.monotonic() + 5
        while not self.record("lost").get("jobPid") and time.monotonic() < deadline:
            time.sleep(0.05)
        record = self.record("lost")
        os.kill(record["supervisorPid"], signal.SIGKILL)
        time.sleep(0.3)
        doc = self.status("lost")
        self.assertEqual((doc["status"], doc["reason"]), ("uncertain", "supervisor_lost"))
        doc, _ = self.submit("next", self.counting())
        self.assertEqual(doc["reason"], "no_capacity")
        runner = lambda name, entry: self.runner  # noqa: E731
        doc, code = fc.operator(["resolve", "worker-03", "lost", "1"], self.policy, runner)
        self.assertEqual((doc["status"], doc["reason"], code), ("uncertain", "job_alive", 3))
        os.killpg(record["jobPid"], signal.SIGKILL)
        time.sleep(0.3)
        doc, code = fc.operator(["resolve", "worker-03", "lost", "1"], self.policy, runner)
        self.assertEqual((doc["status"], doc["reason"], code), ("failed", "operator_resolved", 0))
        self.assertEqual(self.status("lost")["reason"], "operator_resolved")
        doc, _ = self.submit("next", self.counting())
        self.assertIn(doc["status"], ("running", "succeeded"))

    def test_reboot_makes_unfinished_jobs_uncertain(self):
        self.submit("before", self.counting(wait_for="never"))
        self.set_identity("22222222-aaaa-4bbb-8ccc-000000000002")
        doc = self.status("before")
        self.assertEqual((doc["status"], doc["reason"]), ("uncertain", "interrupted"))
        self.assertNotEqual(doc["bootId"], BOOT_ID)
        doc, _ = self.submit("after", self.counting())
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "boot_mismatch"))


class Concurrency(Base):
    slots = 2

    def parallel(self, ids, argv):
        results = {}

        def go(index, rid):
            results[index] = self.submit(rid, argv)[0]

        threads = [threading.Thread(target=go, args=(i, rid)) for i, rid in enumerate(ids)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return [results[i] for i in range(len(ids))]

    def test_admission_never_exceeds_slots(self):
        ids = [f"many-{i}" for i in range(6)]
        results = self.parallel(ids, self.counting(wait_for="release"))
        running = [r for r in results if r["status"] == "running"]
        blocked = [r for r in results if r["status"] == "blocked"]
        self.assertEqual(len(running), 2)
        self.assertEqual({r["reason"] for r in blocked}, {"no_capacity"})
        self.assertEqual(len(blocked), 4)
        (self.work / "release").touch()
        for doc in running:
            self.assertEqual(self.wait(doc["requestId"])["status"], "succeeded")
        self.assertEqual(sorted(self.count()), sorted(r["requestId"] for r in running))

    def test_same_id_in_parallel_runs_once(self):
        results = self.parallel(["same"] * 6, self.counting(wait_for="release"))
        self.assertEqual({r["status"] for r in results}, {"running"})
        (self.work / "release").touch()
        self.wait("same")
        self.assertEqual(self.count(), ["same"])


class Admission(Base):
    def test_identity_and_hostname_are_checked_on_target(self):
        doc, code = self.submit("x", self.counting(), externalId=OTHER)
        self.assertEqual((doc["status"], doc["reason"], code), ("blocked", "identity_mismatch", 3))
        self.set_identity(BOOT, names=("other-host",))
        doc, _ = self.submit("x", self.counting())
        self.assertEqual(doc["reason"], "hostname_mismatch")
        self.assertEqual(self.count(), [])

    def test_pinned_identity_is_checked_before_contacting_target(self):
        self.write_policy(externalId=OTHER)
        doc, _ = self.submit("x", self.counting(), runner=Refuse())
        self.assertEqual(doc["reason"], "identity_mismatch")

    def test_environment_must_match_policy(self):
        doc, _ = self.submit("x", self.counting(), runner=Refuse(), environmentId="other-env")
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "environment_mismatch"))

    def test_workdir_must_exist_and_be_private(self):
        self.write_policy(workdir=str(self.tmp / "missing"))
        self.assertEqual(self.submit("a", self.counting())[0]["reason"], "workdir_missing")
        self.write_policy()
        self.work.chmod(0o777)
        self.assertEqual(self.submit("b", self.counting())[0]["reason"], "workdir_unsafe")
        self.work.chmod(0o700)
        link = self.tmp / "link"
        link.symlink_to(self.work)
        self.write_policy(workdir=str(link))
        self.assertEqual(self.submit("c", self.counting())[0]["reason"], "workdir_unsafe")

    def test_allowlist_requires_exact_argv(self):
        allowed = self.counting()
        self.write_policy(argv="allowlist", commands=[allowed])
        doc, _ = self.submit("a", [*allowed, "extra"], runner=Refuse())
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "argv_not_allowed"))
        doc, _ = self.submit("b", allowed)
        self.assertIn(doc["status"], ("running", "succeeded"))

    def test_operator_mode_refuses_shells(self):
        for argv in (["/bin/sh", "-c", "true"], ["bash"], ["/usr/bin/env", "sh"], ["sudo", "x"]):
            doc, _ = self.submit("s", argv, runner=Refuse())
            self.assertEqual(doc["reason"], "argv_not_allowed", argv)

    def test_operator_check_reports_identity(self):
        runner = lambda name, entry: self.runner  # noqa: E731
        doc, code = fc.operator(["check", "worker-03"], self.policy, runner)
        self.assertEqual((doc["status"], doc["reason"], code), ("ok", "ready", 0))
        self.assertEqual((doc["externalId"], doc["bootId"], doc["active"]), (EXTERNAL, BOOT_ID, 0))


SESSION = "cse_fake_session_for_tests"
T3_ENV = "33333333-2222-4333-8444-555555555555"
TASK = "44444444-2222-4333-8444-555555555555"
ANT_EXTERNAL = "ant-" + __import__("hashlib").sha256(SESSION.encode()).hexdigest()[:32]


class Cloud(Base):
    """Alvos cloud: identidade do fornecedor e do T3 comprovadas no destino."""

    def setUp(self):
        super().setUp()
        self.set_cloud([SESSION])
        self.t3 = self.home / ".local/share/fleet/worker-03-g1/t3"
        self.write_t3(self.t3, T3_ENV)
        self.write_policy(identity="anthropic", hostname=None, environmentId=T3_ENV)

    def set_cloud(self, sessions, boot=BOOT + "\n"):
        self.identity.write_text(json.dumps({"machine": MACHINE, "boot": boot,
                                             "names": ["random-vm"], "sessions": sessions}))

    def write_t3(self, base, env):
        (base / "userdata").mkdir(parents=True, exist_ok=True)
        (base / "userdata/environment-id").write_text(env + "\n")

    def ant(self, action, rid, argv=None, **changes):
        fields = {"externalId": ANT_EXTERNAL, "bootId": BOOT, "environmentId": T3_ENV}
        fields.update(changes)
        return self.call(action, rid, argv, **fields)

    def test_anthropic_session_and_t3_identity(self):
        doc, code = self.ant("submit", "ant-1", self.counting())
        self.assertIn(doc["status"], ("running", "succeeded"))
        self.assertEqual((doc["externalId"], doc["bootId"], code), (ANT_EXTERNAL, BOOT, 0))
        deadline = time.monotonic() + 10
        while self.ant("status", "ant-1")[0]["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.ant("status", "ant-1")[0]["status"], "succeeded")
        self.assertEqual(self.count(), ["ant-1"])

    def test_anthropic_refuses_unproven_or_other_identity(self):
        self.write_t3(self.t3, "99999999-2222-4333-8444-555555555555")
        self.assertEqual(self.ant("submit", "a", self.counting())[0]["reason"], "environment_mismatch")
        self.write_t3(self.t3, T3_ENV)
        self.set_cloud([])
        self.assertEqual(self.ant("submit", "a", self.counting())[0]["reason"],
                         "provider_identity_unavailable")
        self.set_cloud([SESSION, "cse_other"])
        self.assertEqual(self.ant("submit", "a", self.counting())[0]["reason"],
                         "provider_identity_ambiguous")
        self.set_cloud(["cse_other"])
        self.assertEqual(self.ant("submit", "a", self.counting())[0]["reason"], "identity_mismatch")
        self.set_cloud([SESSION])
        self.write_policy(identity="anthropic", hostname=None, environmentId=T3_ENV, hostId=OTHER)
        self.assertEqual(self.ant("submit", "a", self.counting())[0]["reason"], "host_mismatch")
        doc, _ = self.call("submit", "a", self.counting(), runner=Refuse(), environmentId=T3_ENV)
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "identity_kind_mismatch"))
        self.assertEqual(self.count(), [])

    def test_anthropic_reboot_uses_raw_boot_id(self):
        self.ant("submit", "ant-r", self.counting(wait_for="never"))
        self.set_cloud([SESSION], boot="22222222-aaaa-4bbb-8ccc-000000000002\n")
        doc = self.ant("status", "ant-r")[0]
        self.assertEqual((doc["status"], doc["reason"], doc["bootId"]),
                         ("uncertain", "interrupted", "22222222-aaaa-4bbb-8ccc-000000000002"))

    def test_openai_boot_digest_and_pinned_task(self):
        base = self.tmp / "codex/state"
        self.write_t3(base, T3_ENV)
        self.write_policy(identity="openai", hostname=None, environmentId=T3_ENV,
                          externalId=TASK, t3Base=str(base))
        boot = __import__("hashlib").sha256((BOOT + "\n").encode()).hexdigest()
        doc, _ = self.call("submit", "oai-1", self.counting(), externalId=TASK, bootId=boot,
                           environmentId=T3_ENV)
        self.assertIn(doc["status"], ("running", "succeeded"))
        self.assertEqual(doc["bootId"], boot)
        other = "55555555-2222-4333-8444-555555555555"
        doc, _ = self.call("submit", "oai-2", self.counting(), runner=Refuse(), externalId=other,
                           bootId=boot, environmentId=T3_ENV)
        self.assertEqual(doc["reason"], "identity_mismatch")
        self.write_policy(identity="openai", hostname=None, environmentId=T3_ENV, t3Base=str(base))
        doc, _ = self.call("submit", "oai-3", self.counting(), runner=Refuse(), externalId=TASK,
                           bootId=boot, environmentId=T3_ENV)
        self.assertEqual(doc["reason"], "config_invalid")


class Pieces(unittest.TestCase):
    def test_session_digest_reads_only_remote_claude_sessions(self):
        good = b"PATH=/bin\0CLAUDE_CODE_REMOTE=true\0CLAUDE_CODE_REMOTE_SESSION_ID=cse_x\0"
        self.assertEqual(ag.session_digest(good), __import__("hashlib").sha256(b"cse_x").hexdigest())
        self.assertEqual(ag.session_digest(b"CLAUDE_CODE_REMOTE_SESSION_ID=cse_x\0"), "")
        self.assertEqual(ag.session_digest(b"CLAUDE_CODE_REMOTE=true\0"), "")

    def test_t3_identity_file_must_be_real_and_owned(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, tmp)
        with self.assertRaises(ag.Stop) as missing:
            ag.t3_environment(str(tmp))
        self.assertEqual(missing.exception.reason, "t3_identity_missing")
        (tmp / "real").write_text(T3_ENV)
        (tmp / "userdata").mkdir()
        (tmp / "userdata/environment-id").symlink_to(tmp / "real")
        with self.assertRaises(ag.Stop) as unsafe:
            ag.t3_environment(str(tmp))
        self.assertEqual(unsafe.exception.reason, "t3_identity_unsafe")

    def test_process_start_detects_exit(self):
        proc = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])
        start = ag.proc_start(proc.pid)
        self.assertTrue(ag.alive(proc.pid, start))
        proc.kill()
        proc.wait()
        self.assertFalse(ag.alive(proc.pid, start))


class Protocol(Base):
    def test_invalid_requests(self):
        good = json.loads(self.request("submit", "r", ["/bin/true"]))
        cases = [
            dict(good, extra=1),
            dict(good, version=2),
            dict(good, action="run"),
            dict(good, generation=0),
            dict(good, generation=True),
            dict(good, argv=[]),
            dict(good, argv="true"),
            dict(good, argv=["a\0b"]),
            dict(good, bootId="boot"),
            dict(good, externalId="h1-xyz"),
            dict(good, requestId="../x"),
            dict(good, action="status"),
            {k: v for k, v in good.items() if k != "bootId"},
        ]
        for case in cases:
            doc, code = fc.handle(json.dumps(case).encode(), self.policy,
                                  lambda name, entry: Refuse())
            self.assertEqual((doc["status"], doc["reason"], code),
                             ("failed", "invalid_request", 2), case)
        doc, code = fc.handle(b"not json", self.policy, lambda n, e: Refuse())
        self.assertEqual((doc["requestId"], doc["generation"], code), ("", 0, 2))

    def test_policy_must_be_private_and_valid(self):
        self.write_policy(mode=0o644)
        self.assertEqual(self.submit("a", ["x"], runner=Refuse())[0]["reason"], "config_insecure")
        self.write_policy(slots=0)
        self.assertEqual(self.submit("a", ["x"], runner=Refuse())[0]["reason"], "config_invalid")
        self.write_policy(argv="anything")
        self.assertEqual(self.submit("a", ["x"], runner=Refuse())[0]["reason"], "config_invalid")
        self.write_policy(env={"TOKEN": "x"})
        self.assertEqual(self.submit("a", ["x"], runner=Refuse())[0]["reason"], "config_invalid")
        self.write_policy(provider="ssh", target="op@worker-03.example.net")
        self.assertEqual(self.submit("a", ["x"], runner=Refuse())[0]["reason"], "config_invalid")
        doc, code = fc.handle(self.request("status", "a"), self.tmp / "none.json",
                              lambda n, e: Refuse())
        self.assertEqual((doc["status"], doc["reason"], code), ("blocked", "not_configured", 3))

    def test_ssh_command_uses_only_the_pinned_key(self):
        entry = fc.parse_entry(self.entry(provider="ssh", target="op@worker-03.example.net",
                                          hostKey=KEY, identityFile="/keys/fleet"))
        argv = fc.SshRunner("worker-03", entry).argv("/tmp/kh")
        joined = " ".join(argv)
        for option in ("-F /dev/null", "StrictHostKeyChecking=yes", "UserKnownHostsFile=/tmp/kh",
                       "GlobalKnownHostsFile=/dev/null", "ForwardAgent=no",
                       "ClearAllForwardings=yes", "ControlMaster=no", "UpdateHostKeys=no",
                       "HostKeyAlias=fleet-compute-worker-03", "IdentitiesOnly=yes"):
            self.assertIn(option, joined)
        self.assertEqual(argv[-2:], ["op@worker-03.example.net",
                                     "python3 -I -c " + fc.shlex.quote(fc.BOOTSTRAP)])

    def test_transport_outcomes(self):
        out = fc.MARK + json.dumps({"status": "running", "reason": "running"})
        cases = [
            ("submit", Canned(255, err="Host key verification failed."), "blocked", "host_key_mismatch"),
            ("submit", Canned(255, err="Permission denied (publickey)."), "blocked", "ssh_auth_failed"),
            ("submit", Canned(255, err="ssh: connect: Connection refused"), "failed", "unreachable"),
            ("status", Canned(255, err="ssh: connect: Connection refused"), "uncertain", "unreachable"),
            ("submit", Canned(255, err="Broken pipe"), "uncertain", "transport_lost"),
            ("submit", Canned(127, err="python3: not found"), "blocked", "python_missing"),
            ("submit", Canned(0, out="garbage"), "uncertain", "agent_unconfirmed"),
            ("submit", Canned(0, out=out + "\n" + out), "uncertain", "agent_unconfirmed"),
            ("submit", Canned(0, raises=subprocess.TimeoutExpired("ssh", 1)), "uncertain", "timeout"),
            ("status", Canned(0, raises=subprocess.TimeoutExpired("ssh", 1)), "uncertain", "timeout"),
        ]
        for action, runner, status, reason in cases:
            argv = self.counting() if action == "submit" else None
            doc, _ = self.call(action, "t", argv, runner=runner)
            self.assertEqual((doc["status"], doc["reason"]), (status, reason), (action, reason))

    def test_executable_writes_one_json_line(self):
        exe = HERE / "fleet-compute"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.home),
               "FLEET_COMPUTE_CONFIG": str(self.tmp / "absent.json")}
        for raw, code, reason in ((self.request("status", "a"), 3, "not_configured"),
                                  (b"{}", 2, "invalid_request")):
            done = subprocess.run([PY, "-I", str(exe)], input=raw + b"\n", capture_output=True,
                                  env=env, check=False)
            self.assertEqual(done.returncode, code)
            self.assertEqual(done.stderr, b"")
            lines = done.stdout.decode().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["reason"], reason)


if __name__ == "__main__":
    unittest.main()
