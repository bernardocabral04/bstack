"""Testes offline do serviço. HOME temporário, `fleet` sintético e nenhum supervisor real.

python3 -B -m unittest discover -s scripts/service -v
"""

import contextlib
import fcntl
import hashlib
import io
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet_service as fs  # noqa: E402

# Responde como a CLI. `behaviour` no HOME escolhe como termina o daemon.
FLEET = """#!%s
import json, os, signal, sys, time
home, args = os.environ["HOME"], sys.argv[1:]
def out(code, reason="", data=None):
    print(json.dumps({"version": 1, "data": data, "reasons": [{"code": reason}] if reason else []}), flush=True)
    sys.exit(code)
report = os.environ.get("FLEET_DAEMON_RESUME", "")
if args[:2] == ["daemon", "status"]:
    out(0, data={"active": not os.path.exists(home + "/idle"), "epoch": 7, "role": "primary", "lastTick": "2026-12-23T00:00:00Z"})
if args[:2] == ["replica", "health"]:
    if not os.path.exists(home + "/replica.json"):
        out(2, "invalid_arguments")
    out(0, data=json.load(open(home + "/replica.json")))
if args[0] == "status":
    if os.path.exists(home + "/uncertain"):
        out(0, data={"operations": {"z": "uncertain", "op": "running", "a": "uncertain"}})
    out(0, data={"operations": {"op": "running"} if os.path.exists(home + "/working") else {}})
if args[0] == "operation":
    out(0, data={"epoch": 7})
if args[0] == "monitor":
    if not os.path.exists(home + "/cli-alerts.json"):
        print("Argumentos inválidos.")
        sys.exit(2)
    path = args[args.index("--state") + 1]  # a CLI guarda a comparação e deixa um bloqueio ao lado
    for f in (path, path + ".lock"):
        open(f, "a").close()
    out(3, data=json.load(open(home + "/cli-alerts.json")))
if "--once" in args:
    out(3, "invalid_policy") if RESUMES and report == "invalid" else out(0)
with open(home + "/starts.jsonl", "a") as f:
    f.write(json.dumps({"args": args, "env": dict(os.environ)}) + "\\n")
kind = open(home + "/behaviour").read() if os.path.exists(home + "/behaviour") else "hold"
if kind != "hold":
    out(3, kind)
signal.signal(signal.SIGTERM, lambda *_: out(0))
if "watch" in args:
    if "--notify-ready" in args:
        while os.path.exists(home + "/unread"):
            time.sleep(0.05)
        print("fleet-watch-ready", file=sys.stderr, flush=True)
    while True:
        time.sleep(0.05)
with open(report + ".x", "w") as f:
    os.chmod(report + ".x", 0o600)
    json.dump({"pid": os.getpid(), "state": "holding", "epoch": 7}, f)
os.replace(report + ".x", report)
while True:
    time.sleep(0.05)
""" % sys.executable


class Fake:
    """Supervisor em memória. Ativa o executor numa thread deste processo."""

    def __init__(self, lay, fail=False):
        self.lay, self.fail, self.file, self.old, self.hint = lay, fail, lay.home / "units/manager.unit", lay.home / "units/old.unit", "ver"
        self.runner = self.thread = None
        self.timer, self.watching = lay.home / "units/monitor.unit", False

    def unit(self, lay, argv, idle=False):
        return " ".join([*argv, *["idle"] * idle]).encode()

    def monitor_units(self, lay, argv):
        return {self.timer: " ".join(argv).encode()}

    def monitoring(self):
        return self.watching

    def problem(self, lay):
        return None

    def warnings(self):
        return []

    def loaded(self):
        return self.thread is not None

    def activate(self):
        if self.fail:
            raise fs.Failed("bootstrap")
        self.runner = fs.Runner(self.lay)
        self.thread = threading.Thread(target=self.runner.loop)
        self.thread.start()
        self.watching = self.timer.exists()

    def stop(self):
        self.watching = False
        if self.thread:
            self.runner.stop = True
            self.thread.join()
            self.thread = None

    deactivate = stop

    def forget(self):
        pass


def tree(root):
    """Sem a cache que o Python da Apple cria ao correr o `fleet` sintético."""
    names = {str(p.relative_to(root)): p for p in sorted(root.rglob("*")) if p.name != ".lock"}
    return {n: p.read_bytes() if p.is_file() else "dir" for n, p in names.items() if n.split("/")[0] != "Library"}


class Base(unittest.TestCase):
    def setUp(self):
        os.umask(0o077)
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="fleet-service-")))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = self.tmp / "home"
        self.home.mkdir()
        for p in (mock.patch.dict(os.environ, {"HOME": str(self.home), "CPA_POOL_KEY": "synthetic"}), mock.patch.object(fs, "BACKOFF", 0.1),
                  mock.patch.object(fs, "BACKOFF_MAX", 0.4), mock.patch.object(fs, "QUIET_WAIT", 1), mock.patch.dict(fs._resumes, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.version("1")
        self.policy()
        self.lay = fs.Layout()
        self.sup = Fake(self.lay)
        self.addCleanup(self.sup.stop)

    def version(self, name, resumes=True):
        prefix = self.home / ".local/opt/fleet"
        root = prefix / "versions" / name
        (root / "bin").mkdir(parents=True)
        text = FLEET.replace("RESUMES", str(resumes)) + f"# {name}\n"
        (root / "bin/fleet").write_text(text)
        (root / "bin/fleet").chmod(0o500)
        (root / "manifest.json").write_text(json.dumps({"version": name, "files": {"bin/fleet": {"sha256": hashlib.sha256(text.encode()).hexdigest()}}}))
        (prefix / "current").unlink(missing_ok=True)
        os.symlink(root, prefix / "current")
        return root

    def policy(self, **extra):
        path = self.home / ".config/fleet/policy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1, "manager": {"id": "lab", "failoverSeconds": 3}} | extra))

    def install(self, start=True, renew="", transport="", sup=None, **more):
        return fs.install(self.lay, sup or self.sup, fs.make_config("auto", renew, transport, **more), sys.executable, start)

    def plan(self, renew="", mode="auto", transport=""):
        return fs.plan_install(self.lay, self.sup, fs.make_config(mode, renew, transport), sys.executable, True)[0]

    def program(self, body):
        path = self.home / "deliver"
        path.unlink(missing_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o700)
        return path

    def starts(self):
        f = self.home / "starts.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def until(self, ready, seconds=15):
        end = time.monotonic() + seconds
        while not ready():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.05)


class Plan(Base):
    def test_plan_writes_nothing(self):
        before = tree(self.home)
        plan = self.plan()
        self.assertEqual((plan["blockers"], plan["action"], plan["mode"], len(plan["files"])), ([], "install", "start", 3))
        self.assertEqual(tree(self.home), before)

    def test_blockers(self):
        pin = {"integrations": {"sha256": "0" * 64}}
        reserve = {"replica": {"id": "p", "site": "reserve"}}
        for extra, renew, mode, text in (
            ({"manager": None}, "", "auto", "não define `manager`"),
            ({}, "alpha", "auto", "integrations"),
            (pin | {"manager": {"id": "lab", "path": "/x", "sha256": "0"}}, "alpha", "auto", "gestor local"),
            (pin | reserve | {"protection": {}} | {"protection": {"target": "x"}}, "alpha", "auto", "protection"),
            (reserve, "", "start", "watch"),
            ({"manager": {"id": "lab", "path": "/x", "sha256": "0"}}, "", "watch", "start"),
        ):
            with self.subTest(text):
                self.policy(**extra)
                self.assertIn(text, "; ".join(self.plan(renew, mode)["blockers"]))
        self.policy(**reserve)
        self.assertEqual(self.plan()["mode"], "watch")
        self.policy()
        self.assertIn("transporte", self.plan(transport="/nonexistent")["blockers"][0])
        self.sup.old.parent.mkdir()
        self.sup.old.write_text("x")
        self.assertIn("já define um gestor", self.plan()["blockers"][0])
        self.sup.old.unlink()
        (self.home / ".config/fleet/policy.json").chmod(0o644)
        self.assertIn("privado", self.plan()["blockers"][0])

    def test_config_values(self):
        for renew in ("A", "a,a", "a,", " a", "a b", ",".join(f"m{i}" for i in range(33))):
            with self.assertRaises(fs.Refused):
                fs.make_config("auto", renew, "")
        for path in ("relative", "/a/../b", "/a b", "/a/"):
            with self.assertRaises(fs.Refused):
                fs.make_config("auto", "", path)

    def test_version_without_resume_or_altered(self):
        self.version("old", resumes=False)
        self.assertIn("não suporta a retoma", self.plan()["blockers"][0])
        fleet = self.version("bad") / "bin/fleet"
        fleet.chmod(0o700)
        fleet.write_text(f"#!/bin/sh\ntouch {self.home}/executed\n")
        self.assertIn("não coincide", self.plan()["blockers"][0])
        self.assertFalse((self.home / "executed").exists())

    def test_other_home_never_reaches_the_real_supervisor(self):
        for kind in (fs.Launchd, fs.Systemd):
            with self.subTest(kind), mock.patch.dict(os.environ), mock.patch.object(fs, "call", side_effect=AssertionError("supervisor real")):
                os.environ.pop("XDG_RUNTIME_DIR", None)
                sup = kind(self.lay)
                self.assertTrue(sup.foreign)
                self.assertEqual(sup.problem(self.lay), fs.FOREIGN)
                self.assertFalse(sup.loaded())
                sup.deactivate()
                sup.forget()

    def test_units(self):
        argv = [sys.executable, "-I", "-B", str(self.lay.runner), "run", "--prefix", str(self.lay.prefix)]
        text = fs.Systemd(self.lay).unit(self.lay, argv).decode()
        for line in ("Restart=always", "KillMode=mixed", "StartLimitIntervalSec=0", "UMask=0077", "WantedBy=default.target", "ExecStart=" + " ".join(argv)):
            self.assertIn(line, text.splitlines())
        plist = fs.Launchd(self.lay).unit(self.lay, argv)
        job = plistlib.loads(plist)
        self.assertEqual((job["ProgramArguments"], job["KeepAlive"], job["RunAtLoad"], job["Umask"]), (argv, True, True, 0o077))
        self.assertNotIn("KEY", plist.decode().upper().replace("<KEY>", "").replace("</KEY>", ""))
        if os.path.exists("/usr/bin/plutil"):
            subprocess.run(["/usr/bin/plutil", "-lint", "-s", "-"], input=plist, check=True)


class Install(Base):
    def test_install_and_uninstall_leave_no_trace(self):
        before = tree(self.home)
        plan = self.install()
        self.assertEqual(plan["health"]["state"], "holding")
        self.assertEqual(self.install()["action"], "none")
        for p, mode in ((self.lay.runner, 0o500), (self.lay.config, 0o600), (self.sup.file, 0o600), (self.lay.dir, 0o700)):
            self.assertEqual(p.stat().st_mode & 0o777, mode)
        fs.withdraw(self.lay, self.sup, True, False, False)
        self.assertTrue(self.sup.loaded(), "o plano parou o serviço")
        fs.withdraw(self.lay, self.sup, True, True, False)
        (self.home / "starts.jsonl").unlink()
        self.assertEqual(tree(self.home), before)

    def test_update_and_rollback(self):
        self.policy(integrations={"sha256": "0" * 64})
        self.install()
        first = self.lay.config.read_bytes()
        self.assertEqual(self.install(renew="alpha")["action"], "update")
        self.until(lambda: len(self.starts()) == 2)
        self.assertEqual(self.starts()[-1]["env"][fs.RENEW], "alpha")
        fs.withdraw(self.lay, self.sup, False, True, False)
        self.assertEqual(self.lay.config.read_bytes(), first)
        self.assertEqual(fs.health(self.lay, self.sup)["state"], "holding")
        self.assertNotIn(fs.RENEW, self.starts()[-1]["env"])

    def test_failed_activation_reverts(self):
        before = tree(self.home)
        with self.assertRaisesRegex(fs.Failed, "Repus o estado anterior"):
            self.install(sup=Fake(self.lay, fail=True))
        self.assertEqual(tree(self.home), before)
        (self.home / "behaviour").write_text("invalid_policy")
        at = time.monotonic()
        with self.assertRaisesRegex(fs.Failed, "invalid_policy.*Repus o estado anterior"):
            self.install()
        self.assertLess(time.monotonic() - at, 20)
        self.assertFalse(self.lay.dir.exists())

    def test_interrupted_install(self):
        self.install(start=False)
        self.policy(integrations={"sha256": "0" * 64})
        real = fs.write

        def dies(path, data, mode=0o600):
            if Path(path) == self.sup.file or Path(path) == self.lay.config:
                raise SystemExit  # a reversão também não corre, como num corte
            real(path, data, mode)

        with mock.patch.object(fs, "write", dies), mock.patch.object(fs, "restore", side_effect=OSError), self.assertRaises(fs.Failed):
            self.install(start=False, renew="alpha")
        self.assertIn("por concluir", self.plan(renew="alpha")["blockers"][0])
        fs.withdraw(self.lay, self.sup, False, True, False)
        self.assertEqual(fs.load_config(self.lay)["cpaRenew"], [])
        fs.withdraw(self.lay, self.sup, True, True, False)
        self.assertFalse(self.lay.dir.exists())

    def test_foreign_and_edited_files(self):
        self.sup.file.parent.mkdir()
        self.sup.file.write_text("do utilizador")
        self.assertIn("não foi criado", self.plan()["blockers"][0])
        self.sup.file.unlink()
        self.install(start=False)
        self.sup.file.write_text("editado")
        self.assertIn("alterado", fs.health(self.lay, self.sup)["problems"][0])
        with self.assertRaises(fs.Conflict):
            fs.withdraw(self.lay, self.sup, True, True, False)
        self.assertEqual(self.sup.file.read_text(), "editado")
        fs.withdraw(self.lay, self.sup, True, True, True)
        self.assertFalse(self.sup.file.exists())

    def test_codex_supervisor_survives_planned_changes(self):
        self.install()
        root = self.home / ".local/state/fleet/openai"
        (root / "cli").mkdir(parents=True)
        (root / ".lock").touch()
        for suffix in (".run", ".jsonl"):
            with (root / "cli" / ("trial" + suffix)).open("w") as log:
                fcntl.flock(log, fcntl.LOCK_EX)
                for action in ("stop", "restart"):
                    with self.assertRaisesRegex(fs.Refused, "turno Codex"):
                        fs.control(self.lay, self.sup, action, True)
                with self.assertRaisesRegex(fs.Refused, "turno Codex"):
                    fs.withdraw(self.lay, self.sup, True, True, True)
                self.assertTrue(self.sup.loaded())
        with fs.guard_turns(self.lay), (root / ".lock").open("r+") as writer:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fs.control(self.lay, self.sup, "stop", False)

    def test_work_in_progress_blocks_stop(self):
        self.install()
        (self.home / "working").touch()
        for action in ("stop", "restart"):
            with self.assertRaisesRegex(fs.Refused, "operação em curso: op"):
                fs.control(self.lay, self.sup, action, False)
        with self.assertRaises(fs.Refused):
            fs.withdraw(self.lay, self.sup, True, True, False)
        self.assertTrue(self.sup.loaded())
        fs.control(self.lay, self.sup, "stop", True)
        self.assertEqual(fs.health(self.lay, self.sup)["state"], "down")
        (self.home / "working").unlink()
        fs.control(self.lay, self.sup, "start", False)
        self.until(lambda: fs.health(self.lay, self.sup)["state"] == "holding")

    def test_shares_the_installer_lock(self):
        with fs.locked(self.lay), self.assertRaisesRegex(fs.Refused, "outra instalação"):
            self.install()


class Run(Base):
    def test_health_warns_without_resuming_uncertain_operations(self):
        self.install()
        marker = self.home / "uncertain"
        marker.touch()
        with mock.patch.object(fs, "fleet_json", wraps=fs.fleet_json) as calls:
            h = fs.health(self.lay, self.sup)
        self.assertEqual([c.args[2:] for c in calls.call_args_list], [("daemon", "status"), ("status",)])
        self.assertEqual(h["state"], "holding")
        self.assertEqual(h["uncertainOperations"], ["a", "z"])
        self.assertIn("fleet operation get a", h["warnings"][0])
        marker.unlink()
        self.assertNotIn("uncertainOperations", fs.health(self.lay, self.sup))

    def test_operation_health_rejects_unconfirmed_or_malformed_status(self):
        for data, why in ((None, "timeout"), ({"operations": {}}, "busy"), ({}, ""),
                          ({"operations": {"bad\nid": "uncertain"}}, "")):
            result = {"warnings": []}
            with mock.patch.object(fs, "fleet_json", return_value=(data, why)):
                fs.operation_health(self.lay, {}, result)
            self.assertNotIn("uncertainOperations", result)
            self.assertIn("fleet status", result["warnings"][0])

    def test_remote_scheduler_never_reports_local_operations(self):
        self.policy(manager={"id": "lab", "path": "/remote"})
        result = {"warnings": []}
        with mock.patch.object(fs, "fleet_json") as calls:
            fs.operation_health(self.lay, {}, result)
        calls.assert_not_called()
        self.assertIn("na autoridade", result["warnings"][0])

    def test_revocation_health(self):
        self.lay.revocations.parent.mkdir(parents=True, exist_ok=True)
        rec = {"name": "alpha", "generation": 2, "due": True, "environmentId": "private"}
        for doc, unhealthy in (({}, True), ({"alpha.2": rec}, True),
                               ({"alpha.2": dict(rec, done=True)}, False)):
            fs.write_json(self.lay.revocations, {"version": 1, "machines": doc or None})
            out = {"problems": [], "revocations": {}}
            fs.revocation_health(self.lay, out)
            self.assertEqual(bool(out["problems"]), unhealthy)
            self.assertNotIn("private", str(out))

    def test_clean_environment_and_health(self):
        self.policy(integrations={"sha256": "0" * 64})
        self.install(renew="alpha,beta")
        env = self.starts()[0]["env"]
        self.assertEqual(set(env) - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}, {"HOME", "PATH", "LANG", fs.RESUME, fs.RENEW})
        soon, late = fs.now_iso(time.time() + 600), fs.now_iso(time.time() + 36000)
        for rec, state, text in (
            ({"status": "ok", "reason": "cpa_grant_current", "expiresAt": late}, "holding", None),
            ({"status": "ok", "reason": "cpa_grant_current", "expiresAt": soon}, "degraded", "termina em"),
            ({"status": "blocked", "reason": "cpa_grant_revoked", "expiresAt": late, "stopped": True}, "degraded", "parada: cpa_grant_revoked"),
        ):
            self.lay.renewals.parent.mkdir(parents=True, exist_ok=True)
            fs.write_json(self.lay.renewals, {"version": 1, "machines": {"alpha": rec}})
            h = fs.health(self.lay, self.sup)
            self.assertEqual(h["state"], state)
            self.assertIn("beta: sem registo", h["warnings"][0])
            if text:
                self.assertIn(text, h["problems"][0])
        self.version("2")
        self.assertIn("usa restart", fs.health(self.lay, self.sup)["warnings"][0])

    def test_deliberate_stop_waits_for_the_operator(self):
        self.install()
        (self.home / "behaviour").write_text("transport_recovery_blocked")
        fs.control(self.lay, self.sup, "restart", False)
        self.until(self.lay.suspended.exists)
        n = len(self.starts())
        time.sleep(1)
        self.assertEqual(len(self.starts()), n)
        self.until(lambda: "suspenso pelo Fleet" in fs.health(self.lay, self.sup)["problems"][0])
        (self.home / "behaviour").unlink()
        fs.control(self.lay, self.sup, "resume", False)
        self.until(lambda: fs.health(self.lay, self.sup)["state"] == "holding")

    def test_failures_back_off_and_recover(self):
        self.install()
        (self.home / "behaviour").write_text("coordinator_failure")
        fs.control(self.lay, self.sup, "restart", False)
        self.until(lambda: (fs.soft_json(self.lay.run).get("restarts") or 0) >= 4)
        self.assertIn("coordinator_failure", fs.soft_json(self.lay.run)["lastExit"]["reason"])
        self.assertIn("Nova tentativa em 0.4 s", self.lay.log.read_text())
        (self.home / "behaviour").unlink()
        self.until(lambda: fs.health(self.lay, self.sup)["state"] == "holding")

    def test_hold_and_altered_binary_are_never_executed(self):
        self.install()
        hold = self.lay.prefix / "service.hold"
        hold.touch()
        fs.control(self.lay, self.sup, "restart", False)
        self.until(lambda: fs.soft_json(self.lay.run)["state"] == "hold")
        n = len(self.starts())
        fleet = self.lay.prefix / "versions/1/bin/fleet"
        fleet.chmod(0o700)
        fleet.write_text(fleet.read_text() + "# alterado\n")
        hold.unlink()
        self.until(lambda: fs.soft_json(self.lay.run)["state"] == "blocked")
        self.assertEqual(len(self.starts()), n)

    def test_unsupervised_manager_is_ended_first(self):
        self.install(start=False)
        lost = subprocess.Popen(["/bin/sleep", "60"])
        self.addCleanup(lost.wait)
        self.addCleanup(lost.kill)
        fs.write_json(self.lay.run, {"child": {"pid": lost.pid, "birth": fs.birth(lost.pid)}})
        self.sup.activate()
        self.until(lambda: lost.poll() is not None)
        self.assertEqual(lost.returncode, -signal.SIGTERM)
        # Um PID reutilizado por outro processo nunca é terminado.
        self.sup.stop()
        other = subprocess.Popen(["/bin/sleep", "60"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        fs.write_json(self.lay.run, {"child": {"pid": other.pid, "birth": "outra"}})
        self.sup.activate()
        self.until(lambda: fs.soft_json(self.lay.run).get("state") == "running")
        self.assertIsNone(other.poll())

    def test_process_stops_in_order(self):
        self.install(start=False)
        p = subprocess.Popen([sys.executable, "-I", "-B", self.lay.runner, "run", "--prefix", self.lay.prefix], stderr=subprocess.PIPE)
        self.addCleanup(p.stderr.close)
        self.until(lambda: fs.soft_json(self.lay.report).get("state") == "holding")
        child = fs.soft_json(self.lay.run)["child"]
        second = subprocess.run([sys.executable, "-I", "-B", self.lay.runner, "run"], capture_output=True, text=True, check=False)
        self.assertEqual(second.returncode, 2)
        p.terminate()
        self.assertEqual(p.wait(20), 0)
        self.assertFalse(fs.alive(child))
        self.assertIsNone(fs.soft_json(self.lay.run)["child"])


class Protection(Base):
    """O que o supervisor faz com cada estado de `fleet replica health`."""

    def replica(self, protection, site="reserve", **extra):
        self.policy(replica={"id": "p", "site": site})
        data = {"id": "p", "site": site, "protection": protection, "planned": True, "revision": 1, "epoch": 7, "digest": "d"} | extra
        fs.write_json(self.home / "replica.json", data)

    def health(self):
        return fs.health(self.lay, self.sup)

    def test_reserve_is_only_ready_after_the_fleet_says_so(self):
        self.replica("passive")
        (self.home / "unread").touch()
        self.install(start=False)
        self.sup.activate()
        self.until(lambda: self.health()["state"] == "degraded" and self.health().get("watching") is False)
        self.assertIn("ainda não confirmou", self.health()["problems"][0])
        (self.home / "unread").unlink()
        self.until(lambda: self.health()["state"] == "waiting")
        h = self.health()
        self.assertEqual((h["watching"], h["problems"], h["warnings"]), (True, [], []))
        self.assertEqual((h["replica"]["protection"], h["replica"]["digest"]), ("passive", "d"))
        self.replica("passive", planned=False)
        self.assertIn("sem plano protection", self.health()["warnings"][0])

    def test_install_waits_for_the_observer(self):
        self.replica("passive")
        (self.home / "unread").touch()
        threading.Timer(2, (self.home / "unread").unlink).start()
        at = time.monotonic()
        self.assertTrue(self.install()["health"]["watching"])
        self.assertGreater(time.monotonic() - at, 2)

    def test_ready_survives_a_log_rotation(self):
        self.replica("passive")
        self.install(start=False)
        self.lay.log.write_text("fleet-watch-ready\n" + "x" * 50)
        (self.home / "unread").touch()
        with mock.patch.object(fs, "MAX_LOG", 10):
            self.sup.activate()
            self.until(lambda: fs.soft_json(self.lay.run).get("state") == "running")
            time.sleep(0.5)
            self.assertIs(fs.soft_json(self.lay.run)["watching"], False, "aceitou um sinal antigo")
            (self.home / "unread").unlink()
            self.until(lambda: fs.soft_json(self.lay.run)["watching"])

    def test_replacement_is_degraded_and_refuses_a_stop(self):
        self.replica("replacing", replacementStage="create", awaitingEvidence=True)
        (self.home / "idle").touch()
        self.install()
        self.assertNotIn("--notify-ready", self.starts()[0]["args"])
        h = self.health()
        self.assertEqual(h["state"], "degraded")
        self.assertIn("etapa create", h["problems"][0])
        self.assertIn("sem o repetir", h["problems"][0])
        with self.assertRaisesRegex(fs.Refused, "reposição da reserva em curso"):
            fs.control(self.lay, self.sup, "stop", False)
        self.assertTrue(self.sup.loaded())

    def test_replacement_stays_visible_between_attempts(self):
        self.replica("replacing", replacementStage="activate", awaitingEvidence=True)
        self.install(start=False)
        (self.home / "behaviour").write_text("uncertain")
        with mock.patch.object(fs, "BACKOFF", 30), mock.patch.object(fs, "BACKOFF_MAX", 30):
            self.sup.activate()
            self.until(lambda: fs.soft_json(self.lay.run).get("state") == "backoff")
            h = self.health()
            self.assertEqual(h["state"], "down")
            self.assertIn("uncertain", h["problems"][0])
            self.assertIn("etapa activate", h["problems"][1])

    def test_replacement_is_consulted_more_often(self):
        self.replica("replacing", replacementStage="create", awaitingEvidence=True)
        self.install(start=False)
        (self.home / "behaviour").write_text("uncertain")
        with mock.patch.object(fs, "BACKOFF_MAX", 60), mock.patch.object(fs, "REPLACING_MAX", 0.2):
            self.sup.activate()
            self.until(lambda: (fs.soft_json(self.lay.run).get("restarts") or 0) >= 5)
        self.assertIn("Nova tentativa em 0.2 s", self.lay.log.read_text())

    def test_titular_without_a_confirmed_copy_is_degraded(self):
        self.replica("confirmed", "source")
        self.install()
        self.assertEqual((self.health()["state"], self.health()["problems"]), ("holding", []))
        for state in ("single", "unreachable", "diverged"):
            self.replica(state, "source")
            h = self.health()
            self.assertEqual((h["state"], len(h["problems"])), ("degraded", 1), state)
        self.replica("pending", "source")
        self.assertEqual(self.health()["state"], "holding")
        (self.home / "replica.json").unlink()
        h = self.health()
        self.assertEqual(h["state"], "holding")
        self.assertIn("não foi possível confirmar a proteção", h["warnings"][0])

    def test_superseded_origin_never_starts_a_manager(self):
        self.replica("superseded", "source")
        self.install(start=False)
        self.sup.activate()
        self.until(lambda: fs.soft_json(self.lay.run).get("state") == "suspended")
        self.assertEqual(self.starts(), [])
        h = self.health()
        self.assertEqual(h["state"], "down")
        self.assertIn("suspenso em definitivo", h["problems"][0])
        self.assertIn("nunca volta a ser titular", h["problems"][1])
        fs.control(self.lay, self.sup, "resume", False)
        self.until(self.lay.suspended.exists)
        self.assertEqual(self.starts(), [])


class Checkpoints(Base):
    """O recetor de checkpoints é real e fica todo em pastas deste ensaio."""

    def test_health_reports_the_next_loss(self):
        source = Path(__file__).resolve().parents[1] / "continuity"
        root = Path(fs.active_version(self.lay)["path"]).parents[1]
        manifest = json.loads((root / "manifest.json").read_bytes())
        (root / "scripts/continuity").mkdir(parents=True)
        for name in fs.QUORUM:
            data = (source / Path(name).name).read_bytes()
            (root / name).write_bytes(data)
            manifest["files"][name] = {"sha256": hashlib.sha256(data).hexdigest()}

        def seen(policy):
            out = {"state": "holding", "problems": [], "warnings": []}
            fs.vault_health(self.lay, str(policy), out)
            return out
        tool, python = str(root / fs.QUORUM[0]), os.path.realpath(sys.executable)
        pin = hashlib.sha256(Path(python).read_bytes()).hexdigest()
        policies, members = {n: self.tmp / f"{n}.json" for n in "abc"}, []

        def run(name, action, *args):
            r = subprocess.run([python, "-ISB", tool, action, str(policies[name]), *args], capture_output=True, check=True)
            return json.loads(r.stdout)
        for name, path in policies.items():
            (self.tmp / f"disk-{name}").mkdir()
            path.write_text(json.dumps({
                "version": 1, "job": "j", "threadId": "t", "member": name, "directory": str(self.tmp / f"disk-{name}"),
                "peers": {n: {"argv": [python, "-ISB", tool, "peer", str(p)], "sha256": pin} for n, p in policies.items() if n != name}}))
            members.append(f"{name}={run(name, 'init')['disk']}")
        run("a", "found", *members)
        self.assertIn("módulo ausente", seen(policies["a"])["problems"][0])  # o manifest ainda não os conhece
        (root / "manifest.json").write_text(json.dumps(manifest))
        good = seen(policies["a"])
        self.assertEqual((good["state"], good["problems"], good["checkpoints"]["copies"]), ("holding", [], 3))
        self.assertIn("mesmo disco", good["warnings"][0])
        shutil.rmtree(self.tmp / "disk-c")
        worse = seen(policies["a"])
        self.assertEqual((worse["state"], worse["checkpoints"]["protection"], worse["checkpoints"]["absent"]), ("degraded", "reduced", ["c"]))
        shutil.rmtree(self.tmp / "disk-b")
        self.assertIn("quorum_unavailable", seen(policies["a"])["problems"][0])


class Idle(Base):
    """Um serviço instalado sem trabalho nunca segue uma política que o autorize."""

    def test_every_grant_is_named(self):
        self.policy(budgetCents=0, profiles={}, providers={}, hosts={}, trusted={})
        self.assertEqual(fs.authorises(self.lay), [])
        for key, value in (("providers", {"local": {}}), ("budgetCents", 1), ("mesh", {"path": "/x"}), ("trusted", {"a": "1:e"}),
                           ("cloudPool", {"provider": "openai"}), ("workloads", {"a": 1}), ("chaveNova", True)):
            with self.subTest(key):
                self.policy(**{key: value})
                self.assertEqual(fs.authorises(self.lay), [key])
                with self.assertRaisesRegex(fs.Refused, f"autoriza {key}"):
                    self.install(idle=True)
                self.assertFalse(self.lay.dir.exists())
        self.policy(manager={"id": "lab", "path": "/x"})
        self.assertEqual(fs.authorises(self.lay), ["manager.path"])

    def test_a_wider_policy_stops_the_manager_and_a_narrow_one_brings_it_back(self):
        self.install(idle=True)
        child = fs.soft_json(self.lay.run)["child"]
        self.policy(providers={"local": {"mode": "automatic"}})
        self.until(lambda: not fs.alive(child))
        self.until(lambda: fs.soft_json(self.lay.run).get("state") == "blocked")
        n = len(self.starts())
        time.sleep(1)
        self.assertEqual(len(self.starts()), n, "arrancou com uma política que autoriza trabalho")
        h = fs.health(self.lay, self.sup)
        self.assertEqual(h["state"], "down")
        self.assertIn("autoriza providers", h["problems"][0])
        with mock.patch.object(fs, "BACKOFF", 30), mock.patch.object(fs, "BACKOFF_MAX", 30):
            self.until(lambda: "Nova tentativa em 30 s" in self.lay.log.read_text())
            self.policy()
            self.until(lambda: fs.health(self.lay, self.sup)["state"] == "holding", 10)
        self.assertEqual(self.sup.runner.failures, 0, "a recusa atrasaria a retoma de uma queda posterior")

    def test_work_already_started_ends_first(self):
        self.install(idle=True)
        child = fs.soft_json(self.lay.run)["child"]
        (self.home / "working").touch()
        self.policy(providers={"local": {}})
        time.sleep(2.5)
        self.assertTrue(fs.alive(child), "cortou um efeito em curso")
        self.assertIn("autoriza providers", fs.health(self.lay, self.sup)["problems"][0])
        (self.home / "working").unlink()
        self.until(lambda: not fs.alive(child))

    def test_a_normal_service_follows_the_policy(self):
        self.install()
        child = fs.soft_json(self.lay.run)["child"]
        self.policy(providers={"local": {}})
        time.sleep(1.5)
        self.assertTrue(fs.alive(child))

    def test_limits_only_in_this_mode(self):
        argv = ["/usr/bin/python3", "run"]
        plain, idle = (fs.Systemd(self.lay).unit(self.lay, argv, x).decode() for x in (False, True))
        self.assertNotIn("MemoryMax", plain)
        for line in ("MemoryMax=256M", "MemorySwapMax=0", "TasksMax=128", "CPUQuota=50%", "RestrictAddressFamilies=AF_UNIX", "OOMPolicy=continue"):
            self.assertIn(line, idle.splitlines())
        plain, idle = (plistlib.loads(fs.Launchd(self.lay).unit(self.lay, argv, x)) for x in (False, True))
        self.assertNotIn("HardResourceLimits", plain)
        self.assertEqual((idle["HardResourceLimits"], idle["Nice"]), ({"NumberOfFiles": 1024, "Core": 0}, 5))

    def test_usage_is_reported_and_bounded(self):
        self.install(idle=True)
        self.assertGreater(fs.health(self.lay, self.sup)["usage"]["processes"], 0)
        with mock.patch.object(fs, "usage", return_value={"memoryMiB": 9999, "processes": 2}):
            self.assertIn("256 MiB", fs.health(self.lay, self.sup)["problems"][0])

    def test_an_update_never_drops_the_protection_silently(self):
        sent = self.program("cat > /dev/null")
        def choose(*extra):
            p = ["--mode", "auto", *extra]
            with mock.patch.object(fs, "supervisor", lambda _: self.sup), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(fs.main(["install", *p, "--python", sys.executable, "--no-start", "--apply"]), 0)
            return fs.load_config(self.lay)
        c = choose("--idle", "--monitor", "--notify", str(sent))
        self.assertEqual((c["idle"], c["monitor"], c["notify"]["path"]), (True, True, str(sent)))
        self.assertEqual(choose(), c)
        self.assertNotIn("notify", choose("--notify", ""))
        self.assertTrue(self.sup.timer.exists())
        c = choose("--no-idle", "--no-monitor")
        self.assertEqual(set(c), {"version", "mode", "cpaRenew", "transportHome"})
        self.assertFalse(self.sup.timer.exists(), "ficou a unidade da vigilância")
        fs.withdraw(self.lay, self.sup, False, True, False)
        self.assertTrue(self.sup.timer.exists() and fs.load_config(self.lay)["monitor"])
        fs.withdraw(self.lay, self.sup, True, True, False)
        self.assertFalse(self.lay.dir.exists() or self.sup.timer.exists())

class Monitor(Base):
    """Uma passagem de cada vez, chamada aqui à mão."""

    def setUp(self):
        super().setUp()
        self.sent = self.home / "sent.jsonl"
        self.notify = self.program(f'if [ -e "{self.home}/refuse" ]; then exit 7; fi; cat >> "{self.sent}"; echo >> "{self.sent}"')

    def ready(self, **more):
        self.install(monitor=True, notify=fs.pin(str(self.notify)), **more)

    def look(self):
        return fs.monitor(self.lay, self.sup)

    def events(self):
        return [(e["change"], e["code"]) for x in self.sent.read_text().splitlines() for e in json.loads(x)["events"]] if self.sent.exists() else []

    def test_a_problem_opens_once_and_closes_once(self):
        self.ready()
        self.assertEqual((self.look()["open"], self.events()), ({}, []))
        (self.home / "idle").touch()
        self.assertEqual(self.look()["events"], [], "uma só leitura não abre")
        for _ in range(3):
            self.look()
        (self.home / "idle").unlink()
        for _ in range(2):
            self.look()
        self.assertEqual(self.events(), [("opened", "service_degraded"), ("resolved", "service_degraded")])
        logged = [json.loads(x) for x in self.lay.alerts.read_text().splitlines()]
        self.assertEqual([x["change"] for x in logged], ["opened", "resolved"])

    def test_a_stopped_service_is_critical(self):
        self.ready()
        with mock.patch.object(self.sup, "loaded", return_value=False):
            self.look()
            e = self.look()["events"][0]
        self.assertEqual((e["code"], e["severity"]), ("service_down", "critical"))

    def test_an_undelivered_alert_is_kept_and_repeated(self):
        self.ready()
        (self.home / "refuse").touch()
        (self.home / "idle").touch()
        self.look()
        out = self.look()
        self.assertEqual((len(out["pending"]), out["delivery"]), (1, "exit_7"))
        self.assertIn("1 alertas por entregar", " ".join(fs.health(self.lay, self.sup)["warnings"]))
        (self.home / "refuse").unlink()
        self.assertEqual(self.look()["pending"], [])
        self.assertEqual(self.events(), [("opened", "service_degraded")])
        self.look()
        self.assertEqual(len(self.events()), 1)

    def test_an_altered_program_never_runs(self):
        self.ready()
        self.program(f'touch "{self.home}/ran"')
        out = fs.monitor(self.lay, self.sup, test=True)
        self.assertIn("mudou", out["delivery"])
        self.assertFalse((self.home / "ran").exists())

    def test_a_quick_replacement_is_told_as_a_fact(self):
        self.ready()
        self.look()
        fs.write_json(self.lay.watch, fs.soft_json(self.lay.watch) | {"epoch": 5})
        e = self.look()["events"]
        self.assertEqual([(x["change"], x["code"]) for x in e], [("event", "manager_replaced")])
        self.assertIn("época 5 para 7", e[0]["message"])
        self.assertEqual(self.look()["events"], [])

    def test_cli_alerts_and_an_incomplete_reading(self):
        self.ready()
        alert = {"id": "x1", "code": "operation_blocked", "severity": "warning", "message": "parou", "subject": {"id": "r1"}}
        noise = alert | {"id": "x2", "code": "quota_unknown", "severity": "info"}
        fs.write_json(self.home / "cli-alerts.json", {"complete": True, "alerts": [alert, noise]})
        out = self.look()
        self.assertEqual((out["coverage"], [(e["code"], e["message"]) for e in out["events"]]), ("service+cli", [("operation_blocked", "parou r1")]))
        fs.write_json(self.home / "cli-alerts.json", {"complete": False, "alerts": []})
        self.assertEqual((self.look()["events"], list(self.look()["open"])), ([], ["cli:x1"]))
        fs.write_json(self.home / "cli-alerts.json", {"complete": True, "alerts": []})
        self.assertEqual([e["change"] for e in self.look()["events"]], ["resolved"])
        (self.home / "cli-alerts.json").unlink()
        self.assertEqual(self.look()["coverage"], "service")
        fs.withdraw(self.lay, self.sup, True, True, False)
        self.assertFalse(self.lay.dir.exists(), "a CLI deixou ficheiros")

    def test_planned_changes_are_not_watched(self):
        self.ready()
        with fs.locked(self.lay):
            self.assertIn("skipped", self.look())
        self.assertNotIn("skipped", self.look())
        with fs.locked(self.lay):  # a passagem não ficou com o bloqueio
            pass

    def test_health_says_when_nobody_is_watching(self):
        self.ready()
        self.assertIn("primeira passagem", " ".join(fs.health(self.lay, self.sup)["warnings"]))
        self.look()
        self.assertEqual(fs.health(self.lay, self.sup)["state"], "holding")
        fs.write_json(self.lay.watch, fs.soft_json(self.lay.watch) | {"checkedAt": fs.now_iso(time.time() - 3600)})
        self.assertIn("sem vigilância desde", fs.health(self.lay, self.sup)["problems"][0])
        self.look()
        self.sup.watching = False
        self.assertIn("não está ativa", fs.health(self.lay, self.sup)["problems"][0])

    def test_units(self):
        argv = [sys.executable, "-I", "-B", str(self.lay.runner), "monitor"]
        units = {p.name: d.decode() for p, d in fs.Systemd(self.lay).monitor_units(self.lay, argv).items()}
        self.assertIn("SuccessExitStatus=3", units[fs.WATCH_SERVICE])
        self.assertNotIn("RestrictAddressFamilies", units[fs.WATCH_SERVICE])  # a entrega precisa de rede
        self.assertIn("OnCalendar=minutely", units[fs.WATCH_TIMER])
        (path, data), = fs.Launchd(self.lay).monitor_units(self.lay, argv).items()
        job = plistlib.loads(data)
        self.assertEqual((job["Label"], path.name, job["StartInterval"]), ("local.fleet.manager.monitor", "local.fleet.manager.monitor.plist", 60))

    def test_notify_must_be_private_and_plain(self):
        link = self.home / "link"
        link.symlink_to(self.notify)
        for path in (str(link), "relativo", str(self.home / "ausente"), str(self.home)):
            with self.assertRaises(fs.Refused):
                fs.pin(path)
        self.notify.chmod(0o722)
        with self.assertRaises(fs.Refused):
            fs.pin(str(self.notify))
        with self.assertRaisesRegex(fs.Refused, "--monitor"):
            fs.make_config("auto", "", "", notify={"path": "/x", "sha256": "0"})


class Cli(Base):
    def test_codes(self):
        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(fs, "supervisor", lambda _: self.sup):
                return fs.main(list(args)), out.getvalue() + err.getvalue()

        self.assertEqual(run("health")[0], 4)
        self.assertEqual(run("uninstall")[0], 2)
        self.assertEqual(run("install", "--cpa-renew", "A")[0], 2)
        self.assertEqual(run("install", "--cpa-renew", "alpha")[0], 3)
        code, text = run("install", "--apply", "--json")
        self.assertEqual((code, json.loads(text)["health"]["state"]), (0, "holding"))
        self.assertEqual(run("health")[0], 0)
        (self.home / "working").touch()
        self.assertEqual((run("uninstall")[0], run("uninstall", "--apply")[0]), (3, 2))
        # Uma sonda que termina durante a espera não deixa um falso bloqueio.
        with mock.patch.object(fs, "busy", side_effect=[["sonda"], ["sonda"], []]):
            self.assertEqual(run("rollback", "--apply")[0], 0)
        (self.home / "working").unlink()
        self.assertEqual(run("install", "--apply")[0], 0)
        self.assertEqual(run("uninstall", "--apply")[0], 0)


if __name__ == "__main__":
    unittest.main()
