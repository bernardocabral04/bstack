"""The account is known by its IDs before the first prompt, from a home that is not the daily one.
The same fake `codex` answers `account/read` and counts every submission."""
import json
import os
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from test_adapter import HERE, UUID
from test_cloudcli import GIT, WORKSPACE, CliCase
from fleet_openai import config, identity
from fleet_openai.protocol import Outcome

USER = "user-lab0000000001"
ENTRY = HERE.parent / "fleet-openai-cli"


class IdentityCase(CliCase):
    extra = {**GIT, "user": USER}

    def setUp(self):
        super().setUp()
        p = patch.dict(os.environ, {"HOME": str(self.tmp)})
        p.start()
        self.addCleanup(p.stop)
        self.home = self.tmp / "lab-codex"
        self.home.mkdir(mode=0o700)
        self.cfg["codex"]["home"] = str(self.home)

    def servers(self):
        path = self.bin / "server.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class HomeTests(IdentityCase):
    def refused(self, home):
        with self.assertRaises(Outcome) as ctx:
            config.codex_home(str(home))
        return ctx.exception.reason

    def test_only_a_private_home_of_its_own_is_accepted(self):
        daily = self.tmp / ".codex"
        (daily / "inside").mkdir(parents=True, mode=0o700)
        alias = self.tmp / "alias"
        alias.symlink_to(daily)
        for home in (daily, daily / "inside", alias, self.tmp):
            with self.subTest(home=home):
                self.assertEqual(self.refused(home), "codex_home_shared")
        self.assertEqual(self.refused(self.tmp / "none"), "codex_home_missing")
        self.assertEqual(self.refused("relative"), "config_invalid")
        self.assertEqual(self.refused("/usr/share"), "codex_home_location")
        (self.tmp / "repo/.git").mkdir(parents=True)
        (self.tmp / "repo/home").mkdir(mode=0o700)
        self.assertEqual(self.refused(self.tmp / "repo/home"), "codex_home_location")
        self.home.chmod(0o750)
        self.assertEqual(self.refused(self.home), "codex_home_insecure")
        self.home.chmod(0o700)
        self.assertEqual(config.codex_home("~/lab-codex"), str(self.home))

    def test_a_pinned_user_needs_that_home(self):
        del self.cfg["codex"]["home"]
        for action in ("preflight", "create", "capabilities"):
            self.assertEqual(self.reason(action), ("blocked", "codex_home_required"))
        self.assertEqual((self.calls(), self.servers()), ([], []))

    def test_the_daily_login_is_never_used(self):
        del self.cfg["codex"]["home"], self.cfg["targets"]["cloud"]["user"]
        with patch.dict(os.environ, {"CODEX_HOME": str(self.home)}):
            self.assertEqual(self.reason("create"), ("blocked", "codex_home_required"))
        (self.tmp / ".codex").mkdir(mode=0o700)
        for action in ("preflight", "create", "capabilities"):
            self.assertEqual(self.reason(action), ("blocked", "codex_home_required"))
        self.assertEqual((self.calls(), self.servers()), ([], []))

    def test_a_dedicated_home_must_say_whose_it_is(self):
        del self.cfg["targets"]["cloud"]["user"]
        for action in ("preflight", "create"):
            self.assertEqual(self.reason(action), ("blocked", "user_unpinned"))
        self.assertEqual((self.calls(), self.servers()), ([], []))

    def test_the_default_environment_is_never_the_private_one(self):
        for bad in (dict(envId="asenvcfg_base"), dict(user=""), dict(user="a b@example.com"), dict(user=None)):
            with self.subTest(bad=bad), patch.dict(self.cfg["targets"]["cloud"], bad):
                self.assertEqual(self.reason("create"), ("blocked", "config_invalid"))


class BeforeSendingTests(IdentityCase):
    def test_every_client_uses_the_dedicated_home(self):
        with patch.dict(os.environ, {"CODEX_HOME": str(self.tmp / "daily")}):
            self.assertEqual(self.reason("preflight", requestId="p", name="worker-2"), ("ok", "preflight_ready"))
            self.assertEqual(self.calls(), [])
            self.created()
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual({x["home"] for x in self.calls() + self.servers()}, {str(self.home)})
        self.assertEqual((len(self.calls()), len(self.servers())), (1, 2))
        self.assertEqual(self.journal.get("op-1")["client"], {"name": "codex-cli", "workspace": WORKSPACE, "user": USER})

    def test_an_account_that_is_not_the_pinned_one_receives_nothing(self):
        api_key = {"account": {"type": "apiKey"}, "requiresOpenaiAuth": True}
        signed_out = {"account": None, "requiresOpenaiAuth": True}
        nameless = {"account": {"type": "chatgpt"}, "userId": None, "workspaceRouting": {"chatgptAccountId": WORKSPACE}}
        unrouted = {"account": {"type": "chatgpt"}, "userId": USER, "workspaceRouting": None}
        for scenario, want in [
                (dict(user="user-daily00000001"), "codex_account_mismatch"),
                (dict(workspace="2" * 36), "codex_account_mismatch"),
                (dict(account=api_key), "codex_account_unsupported"),
                (dict(account=signed_out), "codex_login_required"),
                (dict(account=nameless), "codex_account_unreadable"),
                (dict(account=unrouted), "codex_account_unreadable"),
                (dict(serverRaw="not json"), "codex_account_unreadable"),
                (dict(serverRaw=""), "codex_account_unreadable"),
                (dict(serverRaw='{"id":1,"error":{"message":"private detail"}}'), "codex_account_unreadable")]:
            with self.subTest(scenario=scenario):
                self.scenario(**scenario)
                self.assertEqual(self.reason("preflight", requestId="p", name="worker-2"), ("blocked", want))
                self.assertEqual(self.reason("create"), ("blocked", want))
                self.assertEqual(self.reason("lookup"), ("failed", "not_created"))
        self.assertEqual(self.calls(), [])
        # Nothing was sent, so the same request goes on once the account is right.
        self.scenario()
        self.created()
        self.assertEqual(len(self.calls()), 1)

    def test_a_server_that_never_answers_is_stopped(self):
        self.scenario(serverHangs=True)
        with patch.object(identity, "TIMEOUT", 0.5):
            started = time.monotonic()
            self.assertEqual(self.reason("create"), ("blocked", "codex_account_unreadable"))
        self.assertLess(time.monotonic() - started, 8)
        self.assertRaises(ProcessLookupError, os.kill, self.servers()[0]["pid"], 0)
        self.assertEqual(self.calls(), [])

    def test_the_follow_up_after_a_lost_client_checks_the_account_again(self):
        self.cfg["targets"]["cloud"]["recoverTurn"] = True
        self.scenario(orphan=True)
        self.created()
        self.ended()
        (self.bin / "active").unlink()
        self.scenario(user="user-daily00000001")
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "codex_account_mismatch"))
        self.assertEqual(len(self.calls()), 1)
        self.scenario()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual((len(self.calls()), self.worked()), (2, 1))

    def test_another_pinned_user_disowns_the_task_and_has_another_reference(self):
        self.created()
        before = self.ask("capabilities")
        self.assertEqual(before["capabilities"]["accountUser"], "automatic")
        with patch.dict(self.cfg["targets"]["cloud"], user="user-other00000001"):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("failed", "target_changed"))
            after = self.ask("capabilities")
        self.assertNotEqual(after["accountRef"], before["accountRef"])
        self.assertEqual(after["projectRef"], before["projectRef"])
        self.assertEqual(self.journal.get("op-1")["accountRef"], before["accountRef"])


class OperatorTests(IdentityCase):
    def run_entry(self, *args):
        path = self.tmp / ".config/fleet/openai.json"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(self.cfg))
        path.chmod(0o600)
        env = {"HOME": str(self.tmp), "PATH": os.environ["PATH"]}
        return subprocess.run([ENTRY, *args], capture_output=True, text=True, env=env, timeout=60)

    def test_check_reports_every_condition_without_private_ids(self):
        out = self.run_entry("check")
        got = json.loads(out.stdout)
        self.assertEqual((out.returncode, got["status"]), (0, "ok"))
        self.assertEqual(got["checks"], dict(config="ok", client="ok", login="ok", user="ok"))
        self.assertEqual(got["limits"], dict(environment="checked_on_create", archive="archive_manual"))
        self.assertEqual(got["accountRef"], self.ask("capabilities")["accountRef"])
        for private in (USER, WORKSPACE, "cloudenv0001", str(self.home)):
            self.assertNotIn(private, out.stdout + out.stderr)
        self.scenario(version="0.180.0")
        got = json.loads(self.run_entry("check", "cloud").stdout)
        self.assertEqual(got["checks"], dict(config="ok", client="codex_version_mismatch", login="not_checked", user="not_checked"))
        self.scenario()
        del self.cfg["targets"]["cloud"]["user"]
        out = self.run_entry("check")
        self.assertEqual((out.returncode, json.loads(out.stdout)["checks"]["user"]), (1, "user_unpinned"))
        self.assertEqual(json.loads(self.run_entry("check", "none").stdout)["checks"], {"config": "target_unknown"})
        self.assertEqual(self.calls(), [])

    def test_whoami_gives_the_ids_to_pin(self):
        out = self.run_entry("whoami", str(self.codex), str(self.home))
        self.assertEqual(json.loads(out.stdout), {"version": 1, "status": "ok", "user": USER, "workspace": WORKSPACE,
                                                  "name": "Lab", "plan": "business"})
        self.assertNotIn("private detail", out.stdout)
        (self.tmp / ".codex").mkdir(mode=0o700)
        out = self.run_entry("whoami", str(self.codex), str(self.tmp / ".codex"))
        self.assertEqual((out.returncode, json.loads(out.stdout)["reason"]), (1, "codex_home_shared"))
        self.assertEqual(len(self.servers()), 1)
        self.assertEqual(self.run_entry("whoami").returncode, 2)
