"""Percurso oficial sem Chrome: processo real de um cliente simulado, respostas locais e o diário comum."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fake_claude import FLEET, FakeClaude
from fake_cli import ACCOUNT, POOL, VERSION, FakeClient, session_hash
from support import ROOT, TARGET, load, make_home, request
from test_actions import LIMITS, Clock
from fleet_anthropic import claude_code, journal, work
from anthropic_double import Adapter
from fleet_anthropic.protocol import Stop, parse_request

ENOTFOUND = "Cloud session create failed: getaddrinfo ENOTFOUND api.anthropic.com"


def forbidden(*_):
    raise AssertionError("the official route must never reach Chrome")


class CliHarness(unittest.TestCase):
    create = True

    def setUp(self):
        self.home = make_home()
        self.client = FakeClient(self.home)
        self.configure(self.client.target(create=self.create))

    def configure(self, target):
        path = self.home / ".config/fleet/anthropic.json"
        path.write_text(json.dumps({"version": 1, "targets": {"default": target}}))
        self.cfg = load(self.home)

    def adapter(self, **kwargs):
        clock = Clock()

        async def sleep(seconds):
            self.client.deliver()
            await clock.sleep(seconds)
        options = {"browser": forbidden, "ready": forbidden, **kwargs}
        return Adapter(self.cfg, sleep=sleep, clock=clock, limits=LIMITS, **options)

    def run_action(self, action, **fields):
        return asyncio.run(self.adapter().run(parse_request(request(action, **fields))))

    def outcome(self, action, **fields):
        r = self.run_action(action, **fields)
        return r["status"], r["reason"]

    def created(self):
        r = self.run_action("create")
        self.assertEqual((r["status"], r["reason"]), ("ok", "created"), r)
        return r

    def ready(self):
        r = self.created()
        b = self.run_action("bootstrap", externalId=r["externalId"], port=4100)
        self.assertEqual((b["status"], b["reason"]), ("ok", "bootstrapped"), b)
        return {"externalId": r["externalId"], "environmentId": b["environmentId"], "port": 4100}

    @property
    def sends(self):
        return len(self.client.posts())


class PreflightTests(CliHarness):
    def test_ready_sends_nothing(self):
        self.assertEqual(self.outcome("preflight"), ("ok", "preflight_ready"))
        self.assertEqual([c["args"] for c in self.client.calls()], [["--version"], ["auth", "status", "--json"]])

    def test_environment_is_built_and_never_inherited(self):
        noise = {"CPA_POOL_KEY": "x", "ANTHROPIC_API_KEY": "x", "CLAUDE_CODE_OAUTH_TOKEN": "x",
                 "ANTHROPIC_BASE_URL": "x", "CCR_FORCE_BUNDLE": "1", "CLAUDE_CONFIG_DIR": "/elsewhere"}
        with mock.patch.dict(os.environ, noise):
            self.created()
        for call in self.client.calls():
            self.assertFalse({k for k in noise if k != "CLAUDE_CONFIG_DIR"} & set(call["env"]))
            self.assertEqual(call["env"]["CLAUDE_CONFIG_DIR"], str(self.client.config))

    def test_the_daily_login_is_refused_by_any_name(self):
        (self.home / ".claude/inside").mkdir(mode=0o700, parents=True)
        (self.home / "alias").symlink_to(self.home / ".claude")
        for folder in ("~/.claude", "~/.claude/inside", "~/alias", "~/"):
            with self.subTest(folder=folder), self.assertRaises(Stop) as stop:
                self.configure({"cli": {**self.client.settings(), "configDir": folder}})
            self.assertEqual(stop.exception.reason, "cli_config_shared")
        self.assertEqual(self.client.calls(), [])

    def test_account_and_login(self):
        good = dict(self.client.state["auth"])
        for change, reason in (({"loggedIn": False, "authMethod": "none"}, "cli_login_required"),
                               ({"authMethod": "api_key"}, "cli_login_required"),
                               ({"authMethod": "oauth_token"}, "cli_login_required"),
                               ({"apiProvider": "bedrock"}, "cli_login_required"),
                               ({"email": "other@example.invalid"}, "cli_account_mismatch"),
                               ({"orgId": "3" * 8 + "-2222-4222-8222-222222222222"}, "cli_account_mismatch"),
                               ({"loginExpiresAt": "2020-01-01T00:00:00.000Z"}, "cli_login_expired"),
                               ({"configDirectory": "/elsewhere"}, "cli_config_mismatch")):
            with self.subTest(reason=reason, change=change):
                self.client.save(auth={**good, **change})
                self.assertEqual(self.outcome("preflight"), ("blocked", reason))
                self.assertEqual(self.outcome("create", requestId="c-" + reason), ("blocked", reason))
        self.assertEqual(self.sends, 0)
        self.client.save(auth={**good, "loginExpiresAt": "2999-01-01T00:00:00.000Z"})
        self.assertEqual(self.outcome("preflight"), ("ok", "preflight_ready"))

    def test_client_replies_and_checkout(self):
        def version():
            self.client.save(version="2.1.347")

        def origin():
            subprocess.run(["git", "config", "remote.origin.url", "https://github.com/example/other.git"],
                           cwd=self.client.checkout, check=True)
        for change, reason in ((version, "cli_version_mismatch"), (origin, "cli_checkout_mismatch"),
                               (lambda: self.client.path.chmod(0o722), "cli_insecure"),
                               (lambda: self.client.path.unlink(), "cli_missing"),
                               (lambda: self.client.replies.chmod(0o755), "replies_insecure"),
                               (lambda: self.client.replies.rmdir(), "replies_missing")):
            with self.subTest(reason=reason):
                self.setUp()
                change()
                self.assertEqual(self.outcome("preflight"), ("blocked", reason))
                self.assertEqual(self.outcome("create"), ("blocked", reason))
                self.assertEqual(self.sends, 0)


class CreateTests(CliHarness):
    def test_exact_command_and_identity(self):
        r = self.created()
        self.assertEqual(r["externalId"], "ant-" + session_hash(self.client.state["next"])[:32])
        call, = self.client.posts()
        self.assertEqual(call["args"], ["-p", "--environment", POOL, "--ref", "main", "--output-format", "json",
                                        "--setting-sources", "user", "--strict-mcp-config", "--no-chrome"])
        self.assertEqual(Path(call["cwd"]).resolve(), self.client.checkout)
        self.assertIn("FLEET_ID", call["text"])
        self.assertNotIn("session_", json.dumps(r))
        self.assertEqual(self.run_action("create"), r)
        self.assertEqual(self.outcome("create", requestId="other"), ("failed", "generation_exists"))
        self.assertEqual(self.sends, 1)

    def test_delivery_is_not_a_result(self):
        self.client.answer = False
        r = self.run_action("create")
        self.assertEqual((r["status"], r["reason"]), ("ok", "identity_pending"))
        self.assertNotIn("bootId", r)
        fields = {"externalId": r["externalId"], "port": 4100}
        self.assertEqual(self.outcome("bootstrap", **fields), ("uncertain", "result_pending"))
        self.assertEqual(self.outcome("bootstrap", **fields), ("uncertain", "result_pending"))
        self.assertEqual(self.outcome("wake", **fields), ("blocked", "previous_unconfirmed"))
        self.assertEqual(self.sends, 2)
        self.client.answer = True
        self.client.auth(loggedIn=False)  # reading a late reply needs no login
        self.assertEqual(self.outcome("bootstrap", **fields), ("ok", "bootstrapped"))
        self.assertEqual(self.sends, 2)

    def test_lost_acknowledgement_is_reconciled_without_resending(self):
        for mode in ("crash", "garbage", "error:" + ENOTFOUND, "error:Something new", "stderr:Something new"):
            with self.subTest(mode=mode):
                self.setUp()
                self.client.save(mode=mode)
                self.client.answer = False
                self.assertEqual(self.outcome("create"), ("uncertain", "create_unconfirmed"))
                self.client.save(mode="ok")
                self.assertEqual(self.outcome("create"), ("uncertain", "create_unconfirmed"))
                self.assertEqual(self.outcome("create", requestId="again"), ("uncertain", "create_unconfirmed"))
                self.assertEqual(self.outcome("lookup"), ("uncertain", "create_unconfirmed"))
                self.assertEqual(self.outcome("preflight"), ("blocked", "create_unconfirmed"))
                self.client.answer = True
                self.client.deliver()
                found = self.run_action("lookup")
                self.assertEqual((found["status"], found["reason"]), ("ok", "known"))
                self.assertIn("bootId", found)
                again = self.run_action("create")
                self.assertEqual((again["reason"], again["externalId"]), ("created", found["externalId"]))
                self.assertEqual(self.sends, 1)

    def test_timeout_is_uncertain(self):
        self.client.save(mode="slow")
        with mock.patch.object(claude_code, "SEND_TIMEOUT", 1):
            self.assertEqual(self.outcome("create"), ("uncertain", "create_unconfirmed"))
        self.assertEqual(self.outcome("create"), ("uncertain", "create_unconfirmed"))
        self.assertEqual(self.sends, 1)

    def test_documented_refusals_can_be_retried(self):
        cases = {
            "error:Cloud sessions require a claude.ai login. Run /login to authenticate.": "cli_login_required",
            "stderr:Cloud sessions are disabled by your organization's policy. Contact your organization admin "
            "to enable them.": "cli_policy_disabled",
            "stderr:Couldn't verify your organization's policy for cloud sessions. Check your network connection "
            "and try again.": "cli_policy_unverified",
            f'error:The selected environment "{POOL}" requires a git source, but no GitHub remote was detected':
                "cli_git_source_required"}
        for mode, reason in cases.items():
            self.client.save(mode=mode)
            self.assertEqual(self.outcome("create"), ("blocked", reason))
        self.client.save(mode="ok")
        self.client.seen = self.sends
        self.assertEqual(self.outcome("create"), ("ok", "created"))

    def test_wrong_environment_is_never_bound(self):
        self.client.save(pool="ccpool_another1")
        self.assertEqual(self.outcome("create"), ("uncertain", "environment_unconfirmed"))
        self.client.deliver()
        self.assertEqual(self.outcome("create"), ("uncertain", "create_unconfirmed"))
        self.assertEqual(self.outcome("lookup"), ("uncertain", "create_unconfirmed"))
        self.assertEqual(self.sends, 1)

    def test_two_machines_run_together_and_never_share_a_session(self):
        self.created()
        self.assertEqual(self.outcome("create", name="lab-2"), ("uncertain", "session_crossed"))
        self.client.save(next="session_" + "B" * 24)
        fd = journal.try_browser(self.cfg.stateDir)  # Chrome in use elsewhere does not matter here
        try:
            with journal.machine(self.cfg.stateDir, "lab-1"):
                self.assertEqual(self.outcome("create", name="lab-3"), ("ok", "created"))
        finally:
            os.close(fd)


class LifecycleTests(CliHarness):
    def test_restart_requires_current_verify_and_never_resends_on_lost_recovery_result(self):
        self.configure({**self.client.target(), "image": FLEET, "firstTask": "git-roundtrip-v1"})
        ids = self.ready()
        self.assertTrue(self.run_action("verify", **ids)["verified"])
        vm = self.client.vms[self.client.state["next"]]
        vm.boot, vm.serving = "11111111-2222-3333-4444-555555555555", False
        job = dict(version=1, action="submit", name="lab-1", generation=1, requestId="job",
                   receiptId="a" * 64, argv=["git-roundtrip-v1"], bootId=vm.boot,
                   externalId=ids["externalId"], environmentId=ids["environmentId"])

        def submit():
            return asyncio.run(work.compute(self.adapter(), job))

        self.assertEqual(self.outcome("wake", **ids), ("ok", "rebooted"))
        self.assertEqual(self.outcome("verify", **ids), ("failed", "probe_superseded"))
        self.assertEqual(submit()["reason"], "service_unverified")
        self.client.answer = False
        self.assertEqual(self.outcome("recover", **ids), ("uncertain", "result_pending"))
        self.assertEqual(self.outcome("recover", **ids), ("uncertain", "result_pending"))
        self.assertEqual(self.outcome("check_recover", requestId="req-recover", **ids),
                         ("uncertain", "result_pending"))
        self.assertEqual(submit()["reason"], "service_unverified")
        self.assertEqual(self.sends, 5)
        self.client.answer = True
        self.client.deliver()
        proof = self.run_action("check_recover", requestId="req-recover", **ids)
        self.assertEqual(proof["reason"], "recovered")
        self.assertEqual(proof["bootId"], vm.boot)
        self.assertNotIn("verified", proof)
        self.assertEqual(self.run_action("recover", **ids), proof)
        self.assertEqual(submit()["reason"], "service_unverified")
        self.assertEqual(vm.runs.count("recover"), 1)
        self.assertEqual(self.sends, 5)
        self.assertTrue(self.run_action("verify", requestId="new-verify", **ids)["verified"])
        self.assertEqual(submit()["status"], "succeeded")
        self.assertEqual(submit()["status"], "succeeded")
        self.assertEqual(self.sends, 7)
        self.assertIn("def owns_port(", self.client.posts()[-1]["text"])

    def test_mismatch_and_absent_boot_never_verify(self):
        ids = self.ready()
        vm = self.client.vms[self.client.state["next"]]
        wrong = dict(ids, environmentId="wrong-env")
        for action in ("wake", "recover"):
            self.assertEqual(self.outcome(action, **wrong), ("failed", "environment_mismatch"))
        self.assertEqual(self.sends, 2)
        vm.boot = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(self.outcome("verify", **ids), ("failed", "boot_changed"))
        self.assertEqual(self.outcome("wake", **ids), ("ok", "rebooted"))
        vm.eid = "foreign-env"
        self.assertEqual(self.outcome("recover", **ids), ("failed", "environment_mismatch"))
        vm.eid, vm.boot = ids["environmentId"], "-"
        for action in ("wake", "recover", "verify"):
            self.assertEqual(self.outcome(action, requestId="missing-" + action, **ids),
                             ("failed", "boot_unconfirmed"))

    def test_check_late_turns_never_posts(self):
        created = self.created()
        fields = {"externalId": created["externalId"], "port": 4100}
        for action in ("bootstrap", "verify", "wake", "recover"):
            query = "check_" + action
            fields["requestId"] = "late-" + action
            self.assertEqual(self.outcome(query, **fields), ("uncertain", "turn_unconfirmed"))
            self.client.answer = False
            self.assertEqual(self.outcome(action, **fields), ("uncertain", "result_pending"))
            count = len(self.client.calls())
            self.assertEqual(self.outcome(query, **fields), ("uncertain", "result_pending"))
            self.client.answer = True
            self.client.deliver()
            self.assertEqual(self.outcome(query, **dict(fields, port=4101)), ("uncertain", "turn_unconfirmed"))
            result = self.run_action(query, **fields)
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(self.run_action(query, **fields), result)
            self.assertEqual(len(self.client.calls()), count)
            fields["environmentId"] = result["environmentId"]
        self.assertEqual(self.sends, 5)

    def test_lifecycle_and_explicit_refusals(self):
        ids = self.ready()
        v = self.run_action("verify", **ids)
        self.assertEqual((v["reason"], v.get("verified")), ("verified", True))
        post = self.client.posts()[-1]
        self.assertEqual(post["args"][:3], ["-p", "--cloud", self.client.state["next"]])
        self.assertEqual(os.listdir(post["cwd"]), [])
        self.assertEqual(self.outcome("recover", **ids), ("ok", "recovered"))
        self.assertEqual(self.outcome("wake", **ids), ("ok", "awake"))
        sends = self.sends
        self.assertEqual(self.outcome("observe", **ids), ("blocked", "observe_unavailable"))
        self.assertEqual(self.sends, sends)
        d = self.run_action("destroy", **ids)
        self.assertEqual((d["status"], d["reason"], d["externalId"]), ("blocked", "archive_manual", ids["externalId"]))
        self.assertFalse(self.client.vms[self.client.state["next"]].serving)
        self.assertEqual(self.outcome("destroy", **ids), ("blocked", "archive_manual"))
        self.assertEqual(self.sends, sends + 1)
        self.assertEqual(self.outcome("lookup"), ("ok", "known"))

    def test_check_archive_only_reads_the_stop_proof(self):
        ids = self.ready()
        fields = dict(ids, requestId="retire")
        self.client.answer = False
        self.assertEqual(self.outcome("destroy", **fields), ("uncertain", "result_pending"))
        self.assertEqual(self.outcome("check_archive", **fields), ("uncertain", "archive_unconfirmed"))
        self.client.answer = True
        self.client.deliver()
        self.assertEqual(self.outcome("check_archive", **fields), ("blocked", "archive_manual"))
        self.assertEqual(self.sends, 3)

    def test_send_refusals_and_uncertainty(self):
        ids = self.ready()
        sid = self.client.state["next"]
        for text, reason in ((f"Session not found: {sid}", "session_not_found"),
                             (f"cloud session {sid} is archived and cannot accept new messages", "session_archived")):
            self.client.save(mode="error:" + text)
            self.assertEqual(self.outcome("verify", **ids), ("failed", reason))
        self.client.save(mode="crash")
        self.client.seen = self.sends
        self.client.answer = False
        self.assertEqual(self.outcome("verify", **ids), ("uncertain", "send_unconfirmed"))
        self.client.save(mode="ok")
        sends = self.sends
        self.assertEqual(self.outcome("verify", **ids), ("uncertain", "send_unconfirmed"))
        self.client.answer = True
        self.assertEqual(self.outcome("verify", **ids), ("ok", "verified"))
        self.assertEqual(self.sends, sends)

    def test_acknowledgement_for_another_session(self):
        ids = self.ready()
        self.client.answer = False
        self.client.save(other="session_" + "Z" * 24)
        self.assertEqual(self.outcome("verify", **ids), ("uncertain", "send_unconfirmed"))

    def test_replies_must_be_complete_private_and_from_the_session(self):
        ids = self.ready()
        self.client.answer = False
        self.assertEqual(self.outcome("verify", **ids), ("uncertain", "result_pending"))
        sid = self.client.state["next"]
        with journal.machine(self.cfg.stateDir, "lab-1") as m:
            marker = m.generation(1)["ops"]["req-verify"]["marker"]
        boot = self.client.vms[sid].boot
        line = f"FLEET_VERIFY {marker} {session_hash(sid)} {boot} {ids['environmentId']} "
        self.client.reply(sid, line + "o")  # still being written
        self.assertEqual(self.outcome("verify", **ids), ("uncertain", "result_pending"))
        path = self.client.replies / f"{sid}.txt"
        path.chmod(0o622)
        self.assertEqual(self.outcome("verify", **ids), ("uncertain", "reply_insecure"))
        path.chmod(0o600)
        self.client.reply(sid, "k\n")
        self.assertEqual(self.outcome("verify", **ids), ("ok", "verified"))

    def test_first_task_uses_the_same_route(self):
        self.configure({**self.client.target(), "image": FLEET, "firstTask": "git-roundtrip-v1"})
        ids = self.ready()
        q = dict(version=1, name="lab-1", generation=1, requestId="job", receiptId="a" * 64,
                 externalId=ids["externalId"], environmentId=ids["environmentId"],
                 bootId=self.client.vms[self.client.state["next"]].boot)

        def call(action, **extra):
            return asyncio.run(work.compute(self.adapter(), {**q, "action": action, **extra}))
        self.client.answer = False
        self.assertEqual(call("submit", argv=["git-roundtrip-v1"])["reason"], "result_pending")
        self.assertEqual(call("status")["status"], "uncertain")
        self.client.answer = True
        self.assertEqual(call("status")["status"], "succeeded")
        self.assertEqual(self.sends, 3)


class HybridTests(CliHarness):
    """Sessions created by the Chrome route, continued by the client, with the same journal."""
    create = False

    def chrome(self, action, **fields):
        clock = Clock()
        adapter = Adapter(self.chrome_cfg, browser=self.web.factory, ready=lambda cfg: None,
                          sleep=clock.sleep, clock=clock, limits=LIMITS)
        return asyncio.run(adapter.run(parse_request(request(action, **fields))))

    def test_hosted_creation_is_refused_before_any_effect(self):
        for action in ("preflight", "create"):
            self.assertEqual(self.outcome(action), ("blocked", "create_interactive_only"))
        self.assertEqual(self.client.calls(), [])
        self.assertEqual(self.outcome("lookup"), ("failed", "not_found"))

    def test_continue_a_chrome_session_and_archive_with_chrome(self):
        self.client.save(usage=dict(limits=[dict(kind="weekly", percent=20)], extra_usage=dict(is_enabled=False)))
        target = self.client.target(create=False)
        self.web = FakeClaude()
        self.configure(TARGET)
        self.chrome_cfg = self.cfg
        ext = self.chrome("create")["externalId"]
        b = self.chrome("bootstrap", externalId=ext, port=4100)
        ids = {"externalId": ext, "environmentId": b["environmentId"], "port": 4100}
        session, = self.web.sessions.values()
        self.client.vms[session.id] = session.vm
        self.configure(target)
        self.assertEqual(self.outcome("verify", **ids), ("ok", "verified"))
        self.assertEqual(self.outcome("destroy", **ids), ("blocked", "archive_manual"))
        sends = self.web.sends
        d = self.chrome("destroy", **ids)
        self.assertEqual((d["status"], d["reason"]), ("ok", "archived"), d)
        self.assertEqual((self.web.sends, self.sends), (sends, 2))


class ConfigTests(CliHarness):
    def test_closed_and_explicit(self):
        good = self.client.settings()
        bad = [{k: v for k, v in good.items() if k != "account"}, {**good, "account": "Bernardo"},
               {**good, "organization": "org"}, {**good, "version": "latest"}, {**good, "path": "claude"},
               {**good, "token": "x"}, None]
        for key, value in (("environmentId", "env_0123abcd"), ("ref", "../main"), ("ref", "-x"),
                           ("origin", "https://token@github.com/a/b"), ("extra", "x")):
            bad.append({**good, "create": {**good["create"], key: value}})
        for cli in bad:
            with self.subTest(cli=cli), self.assertRaises(Stop) as stop:
                self.configure({"cli": cli})
            self.assertEqual(stop.exception.reason, "config_invalid")
        with self.assertRaises(Stop):
            self.configure({"cli": good, "model": "Haiku 5.5"})
        with self.assertRaises(Stop):
            self.configure({"model": "Haiku 5.5"})  # the Chrome route still requires its labels
        with self.assertRaises(Stop) as stop:
            self.configure({"cli": {**good, "replies": "/tmp/replies"}})
        self.assertEqual(stop.exception.reason, "config_not_private")

    def execute(self, entry, action="preflight"):
        done = subprocess.run([sys.executable, "-IB", str(ROOT / entry)], input=request(action), timeout=60,
                              capture_output=True, env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        self.assertNotIn(ACCOUNT, done.stdout.decode())
        return json.loads(done.stdout)

    def test_both_executables_use_the_route_end_to_end(self):
        for entry in ("fleet-anthropic", "fleet-anthropic-cli"):
            self.assertEqual(self.execute(entry), {"version": 1, "status": "blocked", "reason": "provider_turn_unconfirmed"})
        self.assertEqual(self.execute("tests/anthropic_double.py"), {"version": 1, "status": "ok", "reason": "preflight_ready"})

    def test_strict_entry_refuses_any_chrome_target(self):
        path = self.home / ".config/fleet/anthropic.json"
        path.write_text(json.dumps({"version": 1, "targets": {"default": self.client.target(), "old": TARGET}}))
        self.assertEqual(self.execute("fleet-anthropic")["reason"], "provider_turn_unconfirmed")
        r = self.execute("fleet-anthropic-cli", "lookup")
        self.assertEqual((r["status"], r["reason"]), ("blocked", "cli_target_required"))

    def test_killed_adapter_is_reconciled_by_a_new_process(self):
        self.client.save(mode="slow")
        p = subprocess.Popen([sys.executable, "-IB", str(ROOT / "tests/anthropic_double.py")], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        self.addCleanup(p.stdout.close)
        p.stdin.write(request("create"))
        p.stdin.close()
        end = time.monotonic() + 20
        while not self.client.posts() and time.monotonic() < end:
            time.sleep(0.05)
        p.kill()
        p.wait()
        self.assertEqual(self.execute("fleet-anthropic-cli", "lookup")["reason"], "create_unconfirmed")
        self.client.deliver()
        self.assertEqual(self.execute("fleet-anthropic-cli", "create")["reason"], "created")
        self.assertEqual(self.sends, 1)


@unittest.skipUnless(os.environ.get("FLEET_REAL_CLAUDE") and sys.platform == "darwin",
                     "needs FLEET_REAL_CLAUDE and the macOS sandbox")
class RealClientTests(unittest.TestCase):
    """The installed client, signed out, in an empty HOME and with the network denied by the system."""

    def run_client(self, *args, text=""):
        folder = tempfile.TemporaryDirectory(prefix="fleet-real-claude-")
        self.addCleanup(folder.cleanup)
        home = folder.name
        return subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)",
                               os.environ["FLEET_REAL_CLAUDE"], *args], input=text, capture_output=True, text=True,
                              timeout=60, cwd=home, env={"HOME": home, "CLAUDE_CONFIG_DIR": home + "/config",
                                                         "PATH": "/usr/bin:/bin", "DISABLE_AUTOUPDATER": "1"})

    def test_contract_of_the_pinned_version(self):
        self.assertEqual(self.run_client("--version").stdout.strip(), f"{VERSION} (Claude Code)")
        text = self.run_client("--help").stdout
        for flag in ("--cloud", "--environment", "--output-format", "--setting-sources", "--strict-mcp-config",
                     "--no-chrome", "--print"):
            self.assertIn(flag, text)
        status = self.run_client("auth", "status", "--json")
        self.assertEqual((status.returncode, json.loads(status.stdout)["loggedIn"]), (1, False))
        self.assertIn("configDirectory", json.loads(status.stdout))

    def test_refusals_match_the_adapter(self):
        hosted = self.run_client("-p", "x", "--cloud", "a task", *claude_code.QUIET)
        self.assertIn("--cloud cannot be combined with --print", hosted.stderr)
        self.assertIn("expects a self-hosted environment id",
                      self.run_client("-p", "--environment", "env_0123abcd", *claude_code.QUIET, text="x").stderr)
        for args in (["--environment", POOL, "--ref", "main"], ["--cloud", "session_" + "A" * 24]):
            done = self.run_client("-p", *args, *claude_code.QUIET, text="x")
            with self.assertRaises(claude_code.Refused) as stop:
                claude_code._refusal(done.stderr, json.loads(done.stdout))
            self.assertEqual(stop.exception.reason, "cli_login_required")


if __name__ == "__main__":
    unittest.main()
