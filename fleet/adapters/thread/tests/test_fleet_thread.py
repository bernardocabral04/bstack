"""Offline tests for fleet-thread. A synthetic T3 CLI stands in for T3.

No test opens SSH, uses the network beyond loopback or reads the real machine identity:
the adapter runs through harness.py with fictitious facts, and the SSH destination is
fake_remote.py running the real bootstrap locally.
"""

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADAPTER = HERE.parent / "fleet-thread"
sys.path.insert(0, str(HERE))
import fake_t3  # noqa: E402

HARNESS = HERE / "harness.py"
FAKE_REMOTE = HERE / "fake_remote.py"
MACHINE = "0123456789abcdef0123456789abcdef"
BOOT_RAW = "11111111-aaaa-4bbb-8ccc-000000000001\n"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyForTestsOnly0000000000000000000"


def id_digest(prefix, *parts):
    return prefix + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


EXTERNAL = id_digest("h1-", "fleet-host-v1", MACHINE)
BOOT = id_digest("b1-", "fleet-boot-v1", MACHINE, BOOT_RAW.strip())
IDENT = {"name": "worker-a", "generation": 3, "externalId": EXTERNAL, "environmentId": "env-a"}


class Case(unittest.TestCase):
    def setUp(self):
        os.umask(0o077)
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.home = root / "home"
        self.home.mkdir()
        self.cfg = self.home / "fleet-thread"
        self.cfg.mkdir(mode=0o700)
        self.base = root / "t3"
        self.project = root / "work"
        self.project.mkdir()
        fake_t3.init(self.base, self.project)
        self.mode("complete")
        self.facts = root / "facts.json"
        self.set_facts()
        self.env_entry = {"identity": dict(IDENT), "machine": "host",
                          "t3": {"argv": [sys.executable, "-I", "-B", str(HERE / "fake_t3.py")],
                                 "baseDir": str(self.base)}}
        self.grant = {"id": "g-1", "issuedAt": "2026-01-01T00:00:00Z", "expiresAt": "2099-01-01T00:00:00Z",
                      "environment": dict(IDENT), "project": str(self.project),
                      "provider": "claudeAgent", "model": "claude-opus-5-5"}
        self.write_config()

    def tearDown(self):
        (self.base / "release").touch()
        time.sleep(0.3)
        self.tmp.cleanup()

    def set_facts(self, machine=MACHINE, boot=BOOT_RAW, path=None):
        (path or self.facts).write_text(json.dumps({"machine": machine, "boot": boot}))

    def mode(self, value):
        (self.base / "fake-mode").write_text(value)

    def write_config(self, grants=None, envs=None):
        for name, data in (("policy.json", {"version": 1, "grants": grants if grants is not None else [self.grant]}),
                           ("environments.json", {"version": 1, "environments": envs if envs is not None else [self.env_entry]})):
            path = self.cfg / name
            path.write_text(json.dumps(data))
            path.chmod(0o600)

    def call(self, action="status", rid="r-1", prompt=None, raw=None, ident=None, **over):
        req = {"version": 1, "action": action, "requestId": rid, **(ident or IDENT), "bootId": BOOT}
        if action == "submit":
            req["argv"] = [prompt if prompt is not None else "Write a haiku"]
        req.update(over)
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "FLEET_THREAD_HOME": str(self.cfg),
               "CPA_POOL_KEY": "should-not-leak"}
        prefix = str(self.ssh_prefix) if getattr(self, "ssh_prefix", None) else "-"
        p = subprocess.run([sys.executable, "-I", "-B", str(HARNESS), str(self.facts), str(ADAPTER), prefix],
                           input=raw if raw is not None else json.dumps(req),
                           capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(p.stderr, "")
        lines = p.stdout.splitlines()
        self.assertEqual(len(lines), 1, p.stdout)
        out = json.loads(lines[0])
        self.assertEqual(out["version"], 1)
        allowed = {"version", "requestId", "name", "generation", "environmentId", "externalId", "bootId",
                   "status", "exitCode", "reason", "logs", "threadId"}
        self.assertLessEqual(set(out), allowed)
        self.assertIn(out["status"], ("running", "succeeded", "failed", "uncertain", "blocked"))
        if "reason" in out:
            self.assertRegex(out["reason"], r"^[a-z][a-z0-9_]*$")
        if action != "logs":
            self.assertNotIn("logs", out)
        if action != "submit":
            self.assertNotEqual(out["status"], "blocked")
        expected = {"running": {0}, "succeeded": {0}, "failed": {0, 2, 4}, "blocked": {3}, "uncertain": {5}}
        self.assertIn(p.returncode, expected[out["status"]], out)
        if out["status"] == "failed" and out.get("reason") == "invalid_request":
            self.assertEqual(p.returncode, 2)
        return out

    def settle(self, rid="r-1", limit=15):
        deadline = time.time() + limit
        while time.time() < deadline:
            out = self.call("status", rid)
            if out["status"] != "running":
                return out
            time.sleep(0.1)
        self.fail("still running")

    def calls(self):
        path = self.base / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class RequestTests(Case):
    def test_rejects_malformed_requests(self):
        self.assertEqual(self.call(raw="not json")["reason"], "invalid_request")
        self.assertEqual(self.call(extra=1)["reason"], "invalid_request")
        self.assertEqual(self.call(generation=True)["reason"], "invalid_request")
        self.assertEqual(self.call(version=2)["reason"], "unsupported_version")
        self.assertEqual(self.call(argv=["x"])["reason"], "invalid_request")
        self.assertEqual(self.call("submit", argv=["a", "b"])["reason"], "invalid_request")
        self.assertEqual(self.call("submit", argv=[])["reason"], "invalid_request")
        self.assertEqual(self.call("submit", prompt="  ")["reason"], "invalid_prompt")
        self.assertEqual(self.call("submit", rid="../x")["reason"], "invalid_request")
        self.assertEqual(self.call(action="cancel")["reason"], "invalid_request")
        self.assertEqual(self.calls(), [])

    def test_echoes_identity(self):
        out = self.call("status", rid="r-unknown")
        self.assertEqual((out["status"], out["reason"]), ("failed", "unknown_request"))
        self.assertEqual({k: out[k] for k in IDENT}, IDENT)
        self.assertEqual((out["requestId"], out["bootId"]), ("r-unknown", BOOT))


class AuthorisationTests(Case):
    def test_insecure_or_missing_home(self):
        self.cfg.chmod(0o755)
        self.assertEqual(self.call("submit")["reason"], "policy_insecure")
        self.cfg.chmod(0o700)
        (self.cfg / "policy.json").chmod(0o644)
        self.assertEqual(self.call("submit")["reason"], "policy_insecure")
        (self.cfg / "policy.json").unlink()
        self.assertEqual(self.call("submit")["reason"], "policy_missing")
        self.assertEqual(self.calls(), [])

    def test_home_inside_git_checkout_is_refused(self):
        (self.home / ".git").mkdir()
        self.assertEqual(self.call("submit")["reason"], "policy_insecure")

    def test_identity_must_match_every_field(self):
        for key, value in (("generation", 4), ("externalId", "vm-b"), ("name", "worker-b")):
            out = self.call("submit", rid="r-" + key, **{key: value})
            self.assertEqual((out["status"], out["reason"]), ("blocked", "identity_mismatch"), key)
        self.assertEqual(self.call("submit", environmentId="env-z")["reason"], "unknown_environment")
        self.assertEqual(self.calls(), [])

    def test_grant_binds_identity_and_time(self):
        other = dict(self.grant, environment=dict(IDENT, generation=2))
        self.write_config(grants=[other])
        self.assertEqual(self.call("submit", rid="a")["reason"], "no_grant")
        self.write_config(grants=[dict(self.grant, expiresAt="2026-02-01T00:00:00Z")])
        self.assertEqual(self.call("submit", rid="b")["reason"], "grant_expired")
        self.write_config(grants=[dict(self.grant, issuedAt="2098-01-01T00:00:00Z")])
        self.assertEqual(self.call("submit", rid="c")["reason"], "grant_not_yet_valid")
        self.write_config(grants=[self.grant, dict(self.grant, id="g-2", model="other")])
        self.assertEqual(self.call("submit", rid="d")["reason"], "grant_ambiguous")
        self.write_config(grants=[dict(self.grant, provider="bad provider")])
        self.assertEqual(self.call("submit", rid="e")["reason"], "policy_invalid")
        self.assertEqual(self.calls(), [])

    def test_environment_identity_is_read_from_t3(self):
        (self.base / "userdata" / "environment-id").write_text("env-other")
        out = self.call("submit")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "environment_mismatch"))

    def test_machine_and_boot_are_proven(self):
        out = self.call("submit", rid="a", bootId=id_digest("b1-", "fleet-boot-v1", MACHINE, "older-boot"))
        self.assertEqual((out["status"], out["reason"]), ("blocked", "boot_mismatch"))
        self.set_facts(machine="f" * 32)
        other = dict(IDENT, externalId=id_digest("h1-", "fleet-host-v1", "f" * 32))
        self.write_config(grants=[dict(self.grant, environment=other)],
                          envs=[dict(self.env_entry, identity=other)])
        out = self.call("submit", rid="b")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "identity_mismatch"))
        self.write_config()
        self.set_facts(machine="")
        self.assertEqual(self.call("submit", rid="c")["reason"], "identity_unavailable")
        self.assertEqual(self.calls(), [])

    def test_machine_kind_is_required(self):
        entry = {k: v for k, v in self.env_entry.items() if k != "machine"}
        self.write_config(envs=[entry])
        self.assertEqual(self.call("submit")["reason"], "environments_invalid")
        self.write_config(envs=[dict(self.env_entry, machine="other")])
        self.assertEqual(self.call("submit")["reason"], "environments_invalid")

    def test_status_never_reports_blocked(self):
        self.call("submit")
        self.settle()
        self.cfg.chmod(0o755)
        out = self.call("status", rid="r-2")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "policy_insecure"))
        self.cfg.chmod(0o700)

    def test_project_must_be_registered(self):
        other = self.project.parent / "other"
        other.mkdir()
        self.write_config(grants=[dict(self.grant, project=str(other))])
        self.assertEqual(self.call("submit")["reason"], "project_not_registered")
        self.write_config(grants=[dict(self.grant, project=str(other / "missing"))])
        self.assertEqual(self.call("submit", rid="r-2")["reason"], "project_missing")

    def test_disabled_provider(self):
        (self.base / "userdata" / "settings.json").write_text(json.dumps(
            {"providerInstances": {"claudeAgent": {"driver": "claudeAgent", "enabled": False, "config": {}}}}))
        self.assertEqual(self.call("submit")["reason"], "provider_disabled")

    def test_server_port_closed(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.write_config(envs=[dict(self.env_entry, port=port)])
        self.assertEqual(self.call("submit")["reason"], "t3_not_running")

    def test_blocked_submit_can_be_retried(self):
        self.write_config(grants=[])
        self.assertEqual(self.call("submit")["reason"], "no_grant")
        self.write_config()
        self.assertEqual(self.call("submit")["status"], "running")
        self.assertEqual(self.settle()["status"], "succeeded")


class RunTests(Case):
    def test_complete_thread(self):
        out = self.call("submit", prompt="Write a haiku about tides")
        self.assertEqual(out["status"], "running")
        done = self.settle()
        self.assertEqual((done["status"], done["reason"], done["exitCode"]), ("succeeded", "completed", 0))
        self.assertTrue(done["threadId"].startswith("thread-"))
        [call] = self.calls()
        argv = call["argv"]
        self.assertEqual(argv[:4], ["thread", "start", str(self.project), "-"])
        self.assertEqual(argv[argv.index("--provider") + 1], "claudeAgent")
        self.assertEqual(argv[argv.index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(argv[argv.index("--base-dir") + 1], str(self.base))
        self.assertEqual(call["message"], "Write a haiku about tides")
        self.assertEqual((call["cwd"], call["t3home"], call["pool"]), (os.path.realpath(self.project), str(self.base), False))
        self.assertNotIn("haiku", json.dumps(done))
        logs = self.call("logs")
        self.assertEqual(logs["threadId"], done["threadId"])
        self.assertIn("[user] Write a haiku about tides", logs["logs"])
        self.assertIn("[assistant] reply:", logs["logs"])

    def test_prompt_starting_with_dash_goes_through_stdin(self):
        self.call("submit", prompt="--help me")
        self.assertEqual(self.settle()["status"], "succeeded")
        self.assertEqual(self.calls()[0]["message"], "--help me")

    def test_same_request_never_resends(self):
        self.mode("hold")
        self.assertEqual(self.call("submit")["status"], "running")
        again = self.call("submit")
        self.assertEqual(again["status"], "running")
        self.assertEqual(self.call("submit", prompt="different")["reason"], "request_conflict")
        self.assertEqual(self.call("status", generation=4)["reason"], "request_conflict")
        (self.base / "release").touch()
        self.assertEqual(self.settle()["status"], "succeeded")
        self.assertEqual(self.call("submit")["status"], "succeeded")
        self.assertEqual(len(self.calls()), 1)

    def test_running_while_agent_active(self):
        self.mode("hold")
        self.call("submit")
        time.sleep(0.5)
        for _ in range(3):
            out = self.call("status")
            self.assertEqual(out["status"], "running")
            time.sleep(0.1)
        self.assertEqual(out["reason"], "agent_active")
        self.assertIn("threadId", out)
        (self.base / "release").touch()
        self.assertEqual(self.settle()["threadId"], out["threadId"])

    def test_failed_run(self):
        self.mode("fail")
        self.call("submit")
        out = self.settle()
        self.assertEqual((out["status"], out["reason"], out["exitCode"]), ("failed", "run_failed", 1))

    def test_awaiting_answer_is_not_terminal(self):
        self.mode("await")
        self.call("submit")
        out = self.settle()
        self.assertEqual((out["status"], out["reason"], out["exitCode"]), ("uncertain", "awaiting_answer", 2))

    def test_cli_lost_before_any_thread(self):
        self.mode("crash_before")
        self.call("submit")
        out = self.settle()
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "submission_unconfirmed"))
        self.mode("complete")
        self.assertEqual(self.call("submit")["reason"], "submission_unconfirmed")
        self.assertEqual(len(self.calls()), 1)

    def test_cli_lost_after_thread_reconciles_from_t3(self):
        self.mode("crash_after")
        self.call("submit", prompt="Summarise the log")
        time.sleep(0.5)
        out = self.call("status")
        self.assertEqual((out["status"], out["reason"]), ("running", "cli_detached"))
        tid = out["threadId"]
        fake_t3.finish(self.base, tid)
        done = self.call("status")
        self.assertEqual((done["status"], done["threadId"], done["exitCode"]), ("succeeded", tid, 0))
        self.assertEqual(len(self.calls()), 1)

    def test_boot_change_with_active_run_is_uncertain(self):
        self.mode("crash_after")
        self.call("submit")
        time.sleep(0.5)
        self.assertEqual(self.call("status")["reason"], "cli_detached")
        self.set_facts(boot="22222222-aaaa-4bbb-8ccc-000000000002\n")
        out = self.call("status")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "boot_changed"))
        self.set_facts(machine="")
        self.assertEqual(self.call("status")["reason"], "boot_unconfirmable")
        self.assertEqual(len(self.calls()), 1)

    def test_ambiguous_thread_is_uncertain(self):
        self.mode("crash_after")
        self.call("submit", prompt="Same words")
        time.sleep(0.5)
        fake_t3.add_thread(self.base, "proj-1", "claudeAgent", "Same words", status="completed")
        out = self.call("status")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "thread_ambiguous"))

    def test_old_threads_are_ignored(self):
        old = fake_t3.add_thread(self.base, "proj-1", "claudeAgent", "Write a haiku", status="completed")
        self.call("submit")
        done = self.settle()
        self.assertNotEqual(done["threadId"], old)
        self.assertEqual(done["status"], "succeeded")

    def test_cli_thread_must_match_t3(self):
        self.mode("lie")
        self.call("submit")
        out = self.settle()
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "thread_unobserved"))

    def test_missing_t3_binary_is_not_sent(self):
        self.write_config(envs=[dict(self.env_entry, t3={"argv": ["/nonexistent/t3"], "baseDir": str(self.base)})])
        out = self.call("submit")
        self.assertEqual((out["status"], out["reason"]), ("failed", "t3_unavailable"))

    def test_final_result_is_sticky(self):
        self.call("submit")
        first = self.settle()
        (self.base / "userdata" / "statev2.sqlite").unlink()
        self.assertEqual(self.call("status"), first)

    def test_state_files_are_private(self):
        self.call("submit")
        self.settle()
        for path in (self.cfg / "jobs").rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)
            if path.is_file():
                self.assertNotIn(b"Write a haiku", path.read_bytes(), path)


REMOTE = {"name": "worker-r", "generation": 1, "externalId": EXTERNAL, "environmentId": "env-r"}


class RemoteTests(Case):
    """Controller in self.cfg, destination in its own HOME with its own policy and T3."""

    def setUp(self):
        super().setUp()
        root = Path(self.tmp.name).resolve()
        self.rhome = root / "vm"
        self.rhome.mkdir()
        self.rcfg = self.rhome / ".config" / "fleet" / "thread"
        self.rcfg.mkdir(parents=True, mode=0o700)
        self.rbase = root / "vm-t3"
        self.rproject = root / "vm-work"
        self.rproject.mkdir()
        fake_t3.init(self.rbase, self.rproject, environment_id="env-r")
        (self.rbase / "fake-mode").write_text("complete")
        self.rfacts = root / "vm-facts.json"
        self.set_facts(path=self.rfacts)
        self.installed = self.rhome / "fleet-thread"
        self.installed.write_bytes(ADAPTER.read_bytes())
        self.write_remote_config()
        prefix = ["/usr/bin/env", "-i", "HOME=" + str(self.rhome), "PATH=/usr/bin:/bin",
                  sys.executable, "-I", "-B", str(FAKE_REMOTE), str(self.rfacts), str(ADAPTER)]
        self.ssh_prefix = root / "ssh-prefix.json"
        self.ssh_prefix.write_text(json.dumps(prefix))
        self.pin()

    def tearDown(self):
        (self.rbase / "release").touch()
        super().tearDown()

    def write_remote_config(self, grants=None, envs=None):
        grant = dict(self.grant, environment=dict(REMOTE), project=str(self.rproject))
        entry = {"identity": dict(REMOTE), "machine": "host",
                 "t3": {"argv": [sys.executable, "-I", "-B", str(HERE / "fake_t3.py")], "baseDir": str(self.rbase)}}
        for name, data in (("policy.json", {"version": 1, "grants": grants if grants is not None else [grant]}),
                           ("environments.json", {"version": 1, "environments": envs if envs is not None else [entry]})):
            path = self.rcfg / name
            path.write_text(json.dumps(data))
            path.chmod(0o600)

    def remote_digests(self):
        p = subprocess.run([sys.executable, "-I", "-B", str(HARNESS), str(self.rfacts), str(self.installed), "-",
                            "--digests"], capture_output=True, text=True, timeout=30,
                           env={"HOME": str(self.rhome), "PATH": "/usr/bin:/bin"})
        self.assertEqual(p.returncode, 0, p.stdout)
        return json.loads(p.stdout)

    def pin(self, **over):
        digests = self.remote_digests()
        ssh = {"target": "fleet@vm.example", "hostKey": KEY, "adapterPath": str(self.installed),
               "adapterDigest": digests["adapterDigest"], "policyDigest": digests["policyDigest"], **over}
        self.write_config(grants=[], envs=[self.env_entry, {"identity": dict(REMOTE), "ssh": ssh}])

    def rmode(self, value):
        (self.rhome / "remote-mode").write_text(value)

    def rcall(self, action="status", rid="r-1", **kw):
        return self.call(action, rid, ident=REMOTE, **kw)

    def rsettle(self, rid="r-1", limit=20):
        deadline = time.time() + limit
        while time.time() < deadline:
            out = self.rcall("status", rid)
            if out["status"] != "running":
                return out
            time.sleep(0.2)
        self.fail("still running")

    def rt3_calls(self):
        path = self.rbase / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def remote_runs(self):
        path = self.rhome / "remote-calls"
        return path.read_text().split() if path.exists() else []

    def test_remote_thread_completes_with_destination_policy(self):
        out = self.rcall("submit", prompt="Remote haiku")
        self.assertEqual(out["status"], "running", out)
        done = self.rsettle()
        self.assertEqual((done["status"], done["reason"], done["exitCode"]), ("succeeded", "completed", 0))
        [call] = self.rt3_calls()
        self.assertEqual(call["argv"][2], str(self.rproject))
        self.assertEqual(call["message"], "Remote haiku")
        self.assertFalse(call["pool"])
        logs = self.rcall("logs")
        self.assertIn("[user] Remote haiku", logs["logs"])
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.cfg / "jobs").exists())
        for path in (self.cfg / "remote").iterdir():
            self.assertNotIn(b"Remote haiku", path.read_bytes())

    def test_submit_is_not_resent(self):
        self.rmode("ok")
        (self.rbase / "fake-mode").write_text("hold")
        self.rcall("submit")
        again = self.rcall("submit")
        self.assertEqual(again["status"], "running")
        self.assertEqual(self.rcall("submit", prompt="other")["reason"], "request_conflict")
        (self.rbase / "release").touch()
        self.assertEqual(self.rsettle()["status"], "succeeded")
        self.assertEqual(len(self.rt3_calls()), 1)

    def test_adapter_digest_must_match(self):
        self.installed.write_bytes(ADAPTER.read_bytes() + b"\n# changed\n")
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "adapter_digest_mismatch"))
        self.assertEqual(self.rt3_calls(), [])
        self.pin()
        self.assertEqual(self.rcall("submit")["status"], "running")
        self.assertEqual(self.rsettle()["status"], "succeeded")

    def test_destination_policy_digest_must_match(self):
        grant = dict(self.grant, environment=dict(REMOTE), project=str(self.rproject), model="other-model")
        self.write_remote_config(grants=[grant])
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "policy_mismatch"))
        self.assertEqual(self.rt3_calls(), [])

    def test_destination_applies_its_own_policy(self):
        self.write_remote_config(grants=[])
        self.pin()
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "no_grant"))
        self.assertEqual(self.rt3_calls(), [])

    def test_destination_proves_boot_and_identity(self):
        self.set_facts(path=self.rfacts, boot="33333333-aaaa-4bbb-8ccc-000000000003\n")
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "boot_mismatch"))
        self.set_facts(path=self.rfacts, machine="e" * 32)
        out = self.rcall("submit", rid="r-2")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "identity_mismatch"))
        self.assertEqual(self.rt3_calls(), [])

    def test_ssh_refusals_send_nothing(self):
        for mode, status, reason in (("hostkey", "blocked", "host_key_mismatch"),
                                     ("auth", "blocked", "ssh_auth_failed"),
                                     ("nopython", "blocked", "python_missing"),
                                     ("refuse", "failed", "unreachable")):
            self.rmode(mode)
            out = self.rcall("submit")
            self.assertEqual((out["status"], out["reason"]), (status, reason), mode)
        self.rmode("ok")
        self.assertEqual(self.rcall("submit")["status"], "running")
        self.assertEqual(self.rsettle()["status"], "succeeded")
        self.assertEqual(len(self.rt3_calls()), 1)

    def test_connection_lost_after_send_never_resends(self):
        self.rmode("lost_after")
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "transport_lost"))
        self.rmode("ok")
        again = self.rcall("submit")
        self.assertIn(again["status"], ("running", "succeeded"))
        self.assertEqual(self.rsettle()["status"], "succeeded")
        self.assertEqual(len(self.rt3_calls()), 1)
        self.assertEqual(self.remote_runs().count("ok"), len(self.remote_runs()) - 1)

    def test_connection_lost_before_arrival_stays_uncertain(self):
        self.rmode("lost_before")
        self.assertEqual(self.rcall("submit")["reason"], "transport_lost")
        self.rmode("ok")
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "submission_unconfirmed"))
        out = self.rcall("status")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "submission_unconfirmed"))
        self.assertEqual(self.rt3_calls(), [])

    def test_query_while_unreachable_keeps_slot(self):
        self.rcall("submit")
        self.rmode("refuse")
        out = self.rcall("status")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "unreachable"))
        self.rmode("hostkey")
        self.assertEqual(self.rcall("status")["status"], "uncertain")
        self.rmode("ok")
        self.assertEqual(self.rsettle()["status"], "succeeded")

    def test_forged_answers_are_refused(self):
        (self.rbase / "fake-mode").write_text("hold")
        self.rcall("submit")
        self.rmode("forge_boot")
        out = self.rcall("status")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "boot_unconfirmed"))
        self.rmode("forge_echo")
        self.assertEqual(self.rcall("status")["reason"], "remote_unconfirmed")

    def test_terminal_result_survives_destination_reboot(self):
        self.rcall("submit")
        self.assertEqual(self.rsettle()["status"], "succeeded")
        self.set_facts(path=self.rfacts, boot="44444444-aaaa-4bbb-8ccc-000000000004\n")
        self.assertEqual(self.rcall("status")["status"], "succeeded")

    def test_destination_refuses_to_chain(self):
        chained = {"identity": dict(REMOTE), "ssh": {"target": "x@y", "hostKey": KEY, "adapterPath": "/x",
                                                    "adapterDigest": "0" * 64, "policyDigest": "0" * 64}}
        self.write_remote_config(envs=[chained])
        self.pin()
        out = self.rcall("submit")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "remote_chain_refused"))

    def test_unknown_remote_request(self):
        out = self.rcall("status", rid="never")
        self.assertEqual((out["status"], out["reason"]), ("failed", "unknown_request"))

    def test_ssh_command_is_hardened(self):
        import types
        module = types.ModuleType("fleet_thread_probe")
        module.__file__ = str(ADAPTER)
        sys.modules["fleet_thread_probe"] = module
        self.addCleanup(sys.modules.pop, "fleet_thread_probe", None)
        exec(compile(ADAPTER.read_bytes(), str(ADAPTER), "exec"), module.__dict__)
        ssh = module.parse_ssh({"target": "fleet@vm.example", "hostKey": KEY, "adapterPath": "/opt/fleet/fleet-thread",
                                "adapterDigest": "a" * 64, "policyDigest": "b" * 64})
        argv = module.ssh_argv(ssh, "/tmp/known")
        joined = " ".join(argv)
        for option in ("StrictHostKeyChecking=yes", "BatchMode=yes", "ForwardAgent=no", "ControlPath=none",
                       "UserKnownHostsFile=/tmp/known", "GlobalKnownHostsFile=/dev/null"):
            self.assertIn(option, joined)
        self.assertEqual(argv[:3], ["ssh", "-F", "/dev/null"])
        self.assertIn("fleet@vm.example", argv)
        self.assertNotIn("haiku", joined)
        self.assertIsNone(module.parse_ssh({"target": "fleet@vm", "hostKey": "bad", "adapterPath": "/x",
                                            "adapterDigest": "a" * 64, "policyDigest": "b" * 64}))


if __name__ == "__main__":
    unittest.main()
