"""Offline tests. A scripted fake replaces the mac-chrome relay. No network, no real sessions."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from fleet_openai import codex, config, profile as profiles, protocol  # noqa: E402
from fleet_openai.adapter import Adapter as InstalledAdapter, main  # noqa: E402
from fleet_openai.state import Journal  # noqa: E402

UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
ENV_ID = "env_3f1a9c0b2d"
BOOT = "ab" * 32
PROFILE = {"tools": {"git": "required"}, "agents": {"claude": "required", "codex": "optional"},
           "revision": "abc123", "agentHomeSync": False, "server": "optional", "desktop": "optional",
           "scope": "full-access", "peers": "approved-executors", "cpa": "work",
           "transport": "tailscale", "os": "linux"}
CONFIG = {"version": 1, "operator": "Bernardo", "defaultTarget": "dev", "chromeMcp": "/usr/bin/true",
          "targets": {"dev": {"environment": "fleet-dev", "t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16"}}}


def request(action, **kw):
    base = {"version": 1, "action": action, "requestId": "op-1", "name": "worker-1", "generation": 1,
            "provider": "openai", "target": "", "externalId": "", "environmentId": "",
            "profile": PROFILE, "port": 18900}
    base.update(kw)
    return json.dumps(base)


class FakeChrome:
    def __init__(self):
        self.calls = []
        self.url = None
        self.typed = ""
        self.sent = 0
        self.account = "Bernardo"
        self.location = "fleet-dev"
        self.navigate = True
        self.uuid = UUID
        self.running = False
        self.result = None
        self.fail = None
        self.collapsed = False

    async def call(self, tool, args):
        self.calls.append((tool, args))
        assert args["mac"] == "mac"
        if tool == self.fail:
            raise codex.BrowserError(tool)
        if tool == "mac_chrome_profile_tab":
            assert args["temporary"] is True
            assert args["profile"] == "Main"
            self.url = args["url"]
            return "Your tab in Main"
        if tool == "browser_snapshot":
            return self.render()
        if tool == "browser_type":
            self.typed = args["text"]
            return ""
        if tool == "browser_click":
            if self.url == codex.START and args["target"] == "e4":
                self.sent += 1
                if self.navigate:
                    self.url = codex.task_url(self.uuid)
            elif args["target"] == "e8":
                self.collapsed = False
            return ""
        return ""

    def render(self):
        rows = [f"Page URL: {self.url}", f"- generic [ref=e1]: {self.account}"]
        if self.url == codex.START:
            rows += ['- button "Location" [ref=e2]', f"  - generic: {self.location}",
                     '- textbox "Do anything" [ref=e3]']
            rows.append('- button "Send" [ref=e4]' if self.typed else '- button "Send" [disabled]')
            return "\n".join(rows)
        rows += [f'- button "{self.location} · work" [ref=e5]', "- paragraph: " + self.typed]
        if self.running:
            rows.append('- button "Stop" [ref=e7]')
        if self.collapsed:
            rows.append('- button "Worked for 40s" [ref=e8]')
        elif self.result:
            rows.append("- code: " + self.result)
        if not self.running:
            rows.append('- button "Copy" [ref=e9]')
        return "\n".join(rows)

    def browser(self, cfg):
        @contextlib.asynccontextmanager
        async def session():
            clock = iter(range(0, 10**6, 7))

            async def nap(_):
                return None

            page = codex.Page(self.call, cfg, sleep=nap, clock=lambda: next(clock))
            try:
                yield page
            finally:
                await page.close()  # errors propagate, unlike codex.chrome
        return session()

    def tools(self):
        return [c[0] for c in self.calls]


class FakeEmitter:
    """Only these fixtures can reach the old send paths. Never invoke a real provider."""

    @staticmethod
    def client(codex):
        executable = Path(codex["path"])
        if (executable != Path.home().resolve() / "bin/codex" or executable.resolve() != executable
                or not executable.is_file() or executable.stat().st_nlink != 1):
            raise AssertionError("not a disposable client")
        first, _, source = executable.read_bytes().partition(b"\n")
        if (not first.startswith(b"#!") or not Path(first[2:].decode().removesuffix(" -I")).samefile(sys.executable)
                or source != (HERE / "fake_codex.py").read_bytes()):
            raise AssertionError("unapproved fixture")

    def check(self, cfg, target, browser):
        if target.get("client") and Path(cfg["codex"]["path"]).exists():
            self.client(cfg["codex"])
        if not target.get("client") or target.get("toolEnvironment"):
            self.chrome = getattr(browser, "__self__", None)
            if not isinstance(self.chrome, FakeChrome):
                raise AssertionError("a fake page is required")

    async def click(self, page, target, mark):
        if page._call != self.chrome.call:
            raise AssertionError("page changed")
        mark()
        await page.call("browser_click", target=target)

    def launch(self, mark, base, limit, grace, command, **options):
        self.client({"path": command[0]})
        mark()
        subprocess.Popen([sys.executable, "-IB", str(HERE / "supervise.py"), str(base),
                          str(limit), str(grace), "--", *command], **options)


class Adapter(InstalledAdapter):
    """Tests opt in at construction time. Neither production launcher imports this file."""

    def __init__(self, **options):
        super().__init__(**options, emitter=FakeEmitter())


class AdapterCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Journal(Path(self.tmp.name) / "state")
        self.chrome = FakeChrome()
        self.adapter = Adapter(load_config=lambda: config.validate(CONFIG), journal=self.journal,
                               browser=self.chrome.browser, log=lambda *a: None)

    def tearDown(self):
        self.tmp.cleanup()

    def run_req(self, action, **kw):
        out = main(request(action, **kw), self.adapter)
        self.assertNotIn("http", out)
        self.assertNotIn("chatgpt", out)
        return json.loads(out)

    def line(self, env=ENV_ID, t3=1, tools="claude:1,codex:0,git:1"):
        nonce = self.journal.get("op-1")["nonce"]
        return f"FLEET_PREP {nonce} {BOOT} 1000 t3={t3} env={env} tools={tools} startup=120,260"

    def created(self):
        out = self.run_req("create")
        self.assertEqual(out, {"version": 1, "status": "ok", "externalId": UUID})
        self.chrome.calls.clear()
        return out


class CreateTests(AdapterCase):
    def test_checked_model_required_before_send(self):
        cfg = config.validate(dict(CONFIG, modelLabel="GPT-6.3 Astra Medium"))
        self.adapter.load_config = lambda: cfg
        original = self.chrome.render
        self.chrome.render = lambda: (original() + '\n- button "Switch mode, current mode: Codex"'
                                     '\n- button "GPT-6.3 Astra Medium" [ref=model]'
                                     '\n- menuitemradio [checked] [ref=current]'
                                     '\n  - generic [ref=l]: GPT-6.3 Astra')
        self.created()
        self.assertEqual(self.chrome.sent, 1)

    def test_model_focus_after_menu_dismissal(self):
        label = "GPT-6.3 Astra Medium"
        page = ('button "Switch mode, current mode: Codex"\n'
                f'button "{label}" [active] [ref=abc]')
        self.assertTrue(codex.model_selected(page, label))
        self.assertFalse(codex.model_selected(page.replace("[active]", "[expanded]"), label))
        self.assertFalse(codex.model_selected(page + "\n" + page, label))

    def test_wrong_model_prevents_input(self):
        cfg = config.validate(dict(CONFIG, modelLabel="GPT-6.3 Astra Medium"))
        self.adapter.load_config = lambda: cfg
        out = self.run_req("create")
        self.assertEqual(out["reason"], "model_not_selected")
        self.assertEqual(self.chrome.sent, 0)
        self.assertNotIn("browser_type", self.chrome.tools())

    def test_rejected_cloud_turn_requires_exact_error_and_challenge(self):
        self.created()
        nonce = self.journal.get("op-1")["nonce"]
        original = self.chrome.render
        self.chrome.render = lambda: (original() + '\n- region "Conversation"\n' + nonce
                 + '\n- button "Worked for 0s" [expanded]\n- generic: This model isn’t available'
                   '\n- button "Choose another model"')
        self.assertFalse(codex.unavailable(self.chrome.render(), "other"))
        self.assertFalse(codex.unavailable(self.chrome.render() + '\n- button "Stop"', nonce))
        self.assertFalse(codex.unavailable(self.chrome.render().replace("0s", "5s"), nonce))
        out = self.run_req("bootstrap", externalId=UUID)
        self.assertEqual(out["reason"], "model_unavailable")
        self.assertEqual(self.chrome.sent, 1)

    def test_create_sends_once_and_records_task(self):
        self.created()
        rec = self.journal.get("op-1")
        self.assertEqual((rec["phase"], rec["externalId"]), ("created", UUID))
        self.assertEqual(self.chrome.sent, 1)
        self.assertIn(rec["nonce"], self.chrome.typed)
        again = self.run_req("create")
        self.assertEqual(again["externalId"], UUID)
        self.assertEqual(self.chrome.calls, [])

    def test_prompt_contains_only_fixed_commands(self):
        self.created()
        self.assertIn("command -v", self.chrome.typed)
        self.assertIn('"--host", "127.0.0.1",', self.chrome.typed)
        self.assertIn('"--port", str(port)', self.chrome.typed)
        self.assertIn('python3 -IB - "$t3" 18900 0', self.chrome.typed)
        self.assertNotIn("approved-executors", self.chrome.typed)
        self.assertNotIn("full-access", self.chrome.typed)

    def test_closes_own_tab_and_browser(self):
        self.run_req("create")
        self.assertEqual(self.chrome.tools()[-2:], ["browser_tabs", "browser_close"])

    def test_conflicting_arguments_are_refused(self):
        self.created()
        out = self.run_req("create", port=18901)
        self.assertEqual((out["status"], out["reason"]), ("failed", "request_conflict"))
        self.assertEqual(self.chrome.calls, [])

    def test_same_generation_other_request_is_refused(self):
        self.created()
        out = self.run_req("create", requestId="op-2")
        self.assertEqual((out["status"], out["reason"]), ("failed", "generation_exists"))

    def test_account_mismatch_blocks_before_sending_and_allows_retry(self):
        self.chrome.account = "Someone"
        out = self.run_req("create")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "account_mismatch"))
        self.assertEqual((self.chrome.sent, self.journal.get("op-1")["phase"]), (0, "intent"))
        self.chrome.account = "Bernardo"
        self.assertEqual(self.run_req("create")["status"], "ok")

    def test_unselected_environment_blocks(self):
        self.chrome.location = "codex-cloud-lifetime-lab"
        out = self.run_req("create")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "environment_not_selected"))
        self.assertEqual(self.chrome.sent, 0)

    def test_lost_task_id_is_uncertain_and_never_resent(self):
        self.chrome.navigate = False
        out = self.run_req("create")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "create_unconfirmed"))
        self.chrome.navigate = True
        self.chrome.calls.clear()
        out = self.run_req("create")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "create_unconfirmed"))
        self.assertEqual((self.chrome.sent, self.chrome.calls), (1, []))

    def test_relay_failure_after_send_is_uncertain(self):
        original = self.chrome.call

        async def flaky(tool, args):
            if self.chrome.sent:
                raise codex.BrowserError(tool)
            return await original(tool, args)
        self.chrome.call = flaky
        out = self.run_req("create")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "create_unconfirmed"))

    def test_relay_failure_on_close_keeps_created_task(self):
        self.chrome.fail = "browser_close"
        out = self.run_req("create")
        self.assertEqual(out, {"version": 1, "status": "ok", "externalId": UUID})

    def test_relay_failure_before_send_is_blocked(self):
        self.chrome.fail = "browser_type"
        out = self.run_req("create")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "browser_unavailable"))
        self.assertEqual(self.journal.get("op-1")["phase"], "intent")

    def test_reconcile_adopts_task_only_with_nonce(self):
        self.chrome.navigate = False
        self.run_req("create")
        out = self.run_req("create", externalId=UUID)
        self.assertEqual(out, {"version": 1, "status": "ok", "externalId": UUID})
        self.assertEqual(self.chrome.sent, 1)

    def test_reconcile_rejects_foreign_task(self):
        self.chrome.navigate = False
        self.run_req("create")
        self.chrome.typed = "someone else's task"
        out = self.run_req("create", externalId=OTHER)
        self.assertEqual((out["status"], out["reason"]), ("failed", "reconcile_mismatch"))
        self.assertEqual(self.journal.get("op-1")["phase"], "sending")

    def test_incompatible_profile_never_opens_browser(self):
        for change, reason in [({"server": "required"}, "server_turn_scoped"),
                               ({"agentHomeSync": True}, "agent_home_sync_unsupported"),
                               ({"desktop": "required"}, "desktop_unsupported"),
                               ({"os": "darwin"}, "os_unsupported"),
                               ({"tools": {"xcode": "required"}}, "tool_unsupported")]:
            out = self.run_req("create", profile={**PROFILE, **change})
            self.assertEqual((out["status"], out["reason"]), ("blocked", reason))
        self.assertEqual(self.chrome.calls, [])
        self.assertIsNone(self.journal.get("op-1"))


class LifecycleTests(AdapterCase):
    def test_lookup_is_local_and_read_only(self):
        self.created()
        before = sorted((p.name, p.stat().st_mtime_ns) for p in self.journal.requests.iterdir())
        self.assertEqual(self.run_req("lookup", requestId="op-9", externalId=UUID)["status"], "ok")
        self.assertEqual(self.run_req("lookup", requestId="op-1")["externalId"], UUID)
        self.assertEqual(self.run_req("lookup", requestId="op-9")["externalId"], UUID)
        out = self.run_req("lookup", requestId="op-9", generation=2)
        self.assertEqual((out["status"], out["reason"]), ("failed", "not_found"))
        after = sorted((p.name, p.stat().st_mtime_ns) for p in self.journal.requests.iterdir())
        self.assertEqual((before, self.chrome.calls), (after, []))

    def test_lookup_reports_unconfirmed_send(self):
        self.chrome.navigate = False
        self.run_req("create")
        out = self.run_req("lookup", requestId="op-1")
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "create_unconfirmed"))

    def test_observe_states(self):
        self.created()
        self.chrome.running = True
        out = self.run_req("observe", externalId=UUID)
        self.assertEqual((out["status"], out["reason"]), ("ok", "turn_running"))
        self.chrome.running = False
        self.chrome.result = self.line()
        self.assertEqual(self.run_req("observe", externalId=UUID)["reason"], "prepared")

    def test_bootstrap_then_verify_ready(self):
        self.created()
        self.chrome.result = self.line()
        self.chrome.collapsed = True
        out = self.run_req("bootstrap", externalId=UUID)
        self.assertEqual(out, {"version": 1, "status": "ok", "reason": "prepared", "externalId": UUID,
                               "environmentId": ENV_ID, "bootId": BOOT})
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(out, {"version": 1, "status": "ok", "externalId": UUID,
                               "environmentId": ENV_ID, "bootId": BOOT, "verified": True})

    def test_bootstrap_waits_for_running_turn(self):
        self.created()
        self.chrome.running = True
        out = self.run_req("bootstrap", externalId=UUID)
        self.assertEqual((out["status"], out["reason"], out["externalId"]), ("blocked", "turn_running", UUID))

    def test_bootstrap_without_result_fails_without_resending(self):
        self.created()
        out = self.run_req("bootstrap", externalId=UUID)
        self.assertEqual((out["status"], out["reason"]), ("failed", "preparation_missing"))
        self.assertNotIn("browser_type", self.chrome.tools())

    def test_verify_requires_preparation(self):
        self.created()
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "not_prepared"))
        self.assertNotIn("verified", out)

    def prepared(self, **kw):
        self.created()
        self.chrome.result = self.line(**kw)
        self.run_req("bootstrap", externalId=UUID)

    def test_verify_missing_required_tool(self):
        self.prepared(tools="claude:1,codex:1,git:0")
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "tool_missing"))

    def test_verify_optional_tool_missing_is_ready(self):
        self.prepared(tools="claude:1,codex:0,git:1")
        self.assertTrue(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["verified"])

    def test_verify_without_t3(self):
        self.prepared(t3=0, env="-")
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "t3_unavailable"))

    def test_verify_wrong_environment(self):
        self.prepared()
        out = self.run_req("verify", externalId=UUID, environmentId="env_other_00")
        self.assertEqual((out["status"], out["reason"]), ("failed", "environment_mismatch"))

    def test_verify_detects_changed_result(self):
        self.prepared()
        self.chrome.result = self.line(env="env_changed_1")
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("failed", "result_changed"))

    def test_verify_profile_change(self):
        self.prepared()
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID,
                           profile={**PROFILE, "tools": {"git": "required", "docker": "required"}})
        self.assertEqual((out["status"], out["reason"]), ("failed", "profile_changed"))

    def test_generation_mismatch(self):
        self.created()
        out = self.run_req("observe", externalId=UUID, generation=2)
        self.assertEqual((out["status"], out["reason"]), ("failed", "generation_mismatch"))

    def test_archive_exact_task_and_replay(self):
        self.prepared()
        cfg = config.validate(CONFIG)
        cfg["targets"]["dev"]["archiveTask"] = True
        self.adapter.load_config = lambda: cfg
        original = self.chrome.render
        self.chrome.calls.clear()

        def render():
            clicks = [args["target"] for tool, args in self.chrome.calls if tool == "browser_click"]
            if clicks == ["exact", "archive"]:
                return (f"Page URL: {self.chrome.url}\n- generic: Bernardo\n"
                        '- generic: This chat is archived\n- button "Unarchive and open"')
            menu = '- menuitem "Archive" [ref=archive]' if clicks == ["exact"] else ""
            return (original() + f'\n- /url: /local/{UUID}\n- button "Chat actions" [ref=exact]\n'
                    f'- /url: /local/{OTHER}\n- button "Chat actions" [ref=other]\n' + menu)

        self.chrome.render = render
        for _ in range(2):
            out = self.run_req("destroy", externalId=UUID, environmentId=ENV_ID)
            self.assertEqual(out["reason"], "archived")
        self.assertEqual(self.chrome.tools().count("browser_click"), 2)
        self.assertEqual(self.chrome.sent, 1)

    def test_rejected_unprepared_task_can_only_archive_with_proof(self):
        self.created()
        cfg = config.validate(CONFIG)
        cfg["targets"]["dev"]["archiveTask"] = True
        self.adapter.load_config = lambda: cfg
        nonce = self.journal.get("op-1")["nonce"]
        original = self.chrome.render
        calls = self.chrome.calls
        proof = "different"

        def render():
            clicks = [args["target"] for tool, args in calls if tool == "browser_click"]
            if clicks == ["exact", "archive"]:
                return (f"Page URL: {self.chrome.url}\n- generic: Bernardo\n"
                        '- generic: This chat is archived\n- button "Unarchive and open"')
            menu = '- menuitem "Archive" [ref=archive]' if clicks == ["exact"] else ""
            return (original() + f'\n- /url: /local/{UUID}\n- button "Chat actions" [ref=exact]\n'
                    + '- region "Conversation"\n' + proof + '\n- button "Worked for 0s" [expanded]\n'
                    + '- generic: This model isn’t available\n- button "Choose another model"\n' + menu)

        self.chrome.render = render
        self.assertEqual(self.run_req("destroy", externalId=UUID)["reason"], "archive_not_ready")
        self.assertNotIn("browser_click", self.chrome.tools())
        proof = nonce
        self.assertEqual(self.run_req("destroy", externalId=UUID)["reason"], "archived")
        self.assertEqual(self.chrome.sent, 1)
        self.assertEqual(self.chrome.tools().count("browser_click"), 2)

    def test_failed_checksum_only_in_original_answer(self):
        rec = {"nonce": "abc123", "guest": "pinned"}
        s = ('- region "Conversation"\n- heading "You said:"\nabc123\n- heading "ChatGPT said:"\n'
             '- paragraph [ref=e20]: "Failed step: guest.py checksum verification."')
        self.assertTrue(codex.failed_guest_check(s, rec))
        for bad in (s.replace("abc123", "other"), s + '\n- button "Stop"', s + '\n- heading "You said:"',
                    s.replace("checksum", "other"), s.replace("ChatGPT said:", "You said:")):
            self.assertFalse(codex.failed_guest_check(bad, rec))
        self.assertFalse(codex.failed_guest_check(s, dict(rec, prep={"verified": True})))

    def test_archive_reconciliation_only_reads_original(self):
        self.prepared()
        cfg = config.validate(CONFIG)
        cfg["targets"]["dev"]["archiveTask"] = True
        self.adapter.load_config = lambda: cfg
        rec = self.journal.get("op-1")
        req = protocol.parse(request("destroy", externalId=UUID, environmentId=ENV_ID))
        rec["archiveProof"] = self.adapter.archive_proof(req, rec, cfg, cfg["targets"]["dev"])
        rec["archive"] = "sending"
        self.journal.put(rec)
        self.chrome.calls.clear()
        self.chrome.render = lambda: (f"Page URL: {self.chrome.url}\n- generic: Bernardo\n"
                                      '- generic: This chat is archived\n- button "Unarchive and open"')
        fields = dict(externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(self.run_req("destroy", **fields)["status"], "uncertain")
        self.assertEqual(self.run_req("check_archive", **fields)["reason"], "archived")
        self.assertEqual(self.chrome.url, codex.task_url(UUID))
        self.assertEqual(self.journal.get("op-1")["archive"], "done")
        self.assertNotIn("browser_click", self.chrome.tools())
        self.assertNotIn("browser_type", self.chrome.tools())

    def test_archive_target_cannot_cross_rows(self):
        row = f'- /url: /local/{UUID}\n- button "Chat actions" [ref=act]'
        self.assertEqual(codex.chat_actions(row, UUID), "act")
        for bad in [row + "\n" + row, row.replace(UUID, OTHER), row.replace("Chat actions", "Share")]:
            with self.assertRaises(protocol.Outcome):
                codex.chat_actions(bad, UUID)

    def test_default_cloud_requires_matching_challenge(self):
        s = ('region "Conversation"\nquery ABC\nbutton "Environment" [expanded]\n'
             'generic\nbutton "Cloud"')
        self.assertTrue(codex.task_environment(s, "Default environment", "ABC"))
        self.assertFalse(codex.task_environment(s, "Default environment", "DEF"))
        self.assertFalse(codex.task_environment(s, "dev", "ABC"))
        self.assertFalse(codex.finished('button "Copy message"'))

    def test_unsupported_lifecycle(self):
        self.created()
        for action, reason in [("wake", "wake_unsupported"), ("recover", "recover_unsupported"),
                               ("destroy", "archive_manual")]:
            out = self.run_req(action, externalId=UUID)
            self.assertEqual((out["status"], out["reason"], out["externalId"]), ("blocked", reason, UUID))
        self.assertEqual(self.chrome.calls, [])


class ProtocolTests(unittest.TestCase):
    def check(self, raw, reason):
        out = json.loads(main(raw, adapter=object()))
        self.assertEqual((out["status"], out["reason"]), ("failed", reason))

    def test_rejects_bad_requests(self):
        self.check(b"\xff", "invalid_json")
        self.check("[]", "invalid_request")
        self.check(request("create", extra=1), "unknown_field")
        self.check(request("create", provider="anthropic"), "wrong_provider")
        self.check(request("create", version=2), "unsupported_version")
        self.check(request("shell"), "unknown_action")
        self.check(request("create", externalId="https://chatgpt.com/local/" + UUID), "invalid_external_id")
        self.check(request("create", port=0), "missing_port")
        self.check(request("verify", externalId=UUID), "missing_environment_id")
        self.check(request("observe"), "missing_external_id")
        self.check(request("create", generation=True), "invalid_generation")
        self.check(request("create", name="../x"), "invalid_name")

    def test_response_omits_empty_and_guards_verified(self):
        self.assertEqual(protocol.response("blocked", "x_y", externalId="", bootId=""),
                         '{"version":1,"status":"blocked","reason":"x_y"}')
        with self.assertRaises(AssertionError):
            protocol.response("blocked", "x", externalId=UUID, environmentId=ENV_ID, verified=True)
        with self.assertRaises(AssertionError):
            protocol.response("ok", externalId="https://example.com/x")


class ProfileTests(unittest.TestCase):
    def test_rejects_unknown_keys_and_values(self):
        for bad in [{"commands": ["id"]}, {"tools": {"git; id": "required"}}, {"tools": {"git": "always"}},
                    {"revision": "$(id)"}, {"agentHomeSync": "yes"}, {"peers": ["a b"]}]:
            with self.assertRaises(protocol.Outcome):
                profiles.normalize(bad)

    def test_unknown_optional_tool_is_not_probed(self):
        prof = profiles.normalize({"tools": {"mystery": "optional", "git": "required"}})
        profiles.compatibility(prof)
        self.assertEqual(profiles.probes(prof), ["git"])

    def body(self, prof=None):
        return profiles.script(nonce="0" * 32, name="worker-1", generation=3, port=18900,
                               t3_path="/usr/local/bin/t3", t3_version="0.1.16",
                               profile=profiles.normalize(prof or PROFILE))

    def test_http_sampling_is_explicit_and_receipted(self):
        target = dict(CONFIG["targets"]["dev"], sampleHTTP=True)
        self.assertTrue(config.validate(dict(CONFIG, targets={"dev": target}))["targets"]["dev"]["sampleHTTP"])
        with self.assertRaises(protocol.Outcome):
            config.validate(dict(CONFIG, targets={"dev": dict(target, sampleHTTP=1)}))
        self.assertNotIn(" window=", self.body())
        prof = profiles.normalize({"tools": {"git": "required"}})
        body = profiles.script(nonce="0"*32, name="demo", generation=1, port=19000,
                               t3_path="/usr/local/bin/t3", profile=prof, t3_version="0.1.16", sample=True)
        self.assertIn("for _ in range(10)", body)
        self.assertIn("window=$first-$last", body)
        self.assertIsNone(profiles.result(body, "0"*32, prof))
        receipt = (f"FLEET_PREP {'0'*32} {BOOT} 1000 t3=1 env={ENV_ID} tools=git:1"
                   " window=1797700000000-1797700010382")
        self.assertEqual(profiles.result(receipt, "0"*32, prof)["window"], [1797700000000,1797700010382])
        with self.assertRaises(protocol.Outcome):
            profiles.result(receipt + "\n" + receipt.replace("10382", "10383"), "0"*32, prof)

    def test_pinned_temporary_install(self):
        args = dict(nonce="0"*32, name="demo", generation=1, port=19000,
                    t3_path="/usr/local/bin/t3", profile=profiles.normalize(PROFILE), fetch=True)
        with self.assertRaises(protocol.Outcome):
            profiles.script(t3_version="0.0.0", **args)
        body = profiles.script(t3_version="0.1.16", **args)
        self.assertNotIn("curl -q", self.body())
        self.assertLess(body.index("sha256sum --check"), body.index("tar --no-same-owner"))
        self.assertLess(body.index("|| fail cleanup"), body.index("FLEET_PREP"))
        subprocess.run(["bash", "-n"], input=body.split("<<'FLEET_PROBE'\n")[1].split("FLEET_PROBE")[0],
                       text=True, check=True)

    def test_unsupported_fetch_version(self):
        target = dict(CONFIG["targets"]["dev"], fetchT3=True, t3Version="0.1.17")
        with self.assertRaises(protocol.Outcome):
            config.validate(dict(CONFIG, targets={"dev": target}))

    def test_script_is_valid_bash(self):
        for prof in (PROFILE, {}):
            r = subprocess.run(["bash", "-n"], input=self.body(prof), text=True, capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_prompt_literal_does_not_parse_as_result(self):
        prof = profiles.normalize(PROFILE)
        self.assertIsNone(profiles.result(profiles.prompt(self.body()), "0" * 32, prof))

    def test_result_parsing(self):
        prof = profiles.normalize(PROFILE)
        line = f"FLEET_PREP {'0' * 32} {BOOT} 1000 t3=1 env={ENV_ID} tools=claude:1,codex:0,git:1"
        got = profiles.result("x\n" + line + "\n" + line, "0" * 32, prof)
        self.assertEqual(got["environmentId"], ENV_ID)
        with self.assertRaises(protocol.Outcome) as e:
            profiles.result(line + "\n" + line.replace("t3=1", "t3=0"), "0" * 32, prof)
        self.assertEqual(e.exception.reason, "ambiguous_result")
        with self.assertRaises(protocol.Outcome) as e:
            profiles.result(line.replace(",git:1", ""), "0" * 32, prof)
        self.assertEqual(e.exception.reason, "result_mismatch")
        self.assertIsNone(profiles.result(line, "1" * 32, prof))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME", "FLEET_OPENAI_CONFIG")}
        os.environ["HOME"] = str(self.home)
        os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ.pop("FLEET_OPENAI_CONFIG", None)

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def write(self, cfg, mode=0o600):
        path = config.config_path()
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(cfg))
        path.chmod(mode)
        return path

    def outcome(self, fn):
        with self.assertRaises(protocol.Outcome) as e:
            fn()
        return e.exception.status, e.exception.reason

    def test_missing_and_valid(self):
        self.assertEqual(self.outcome(config.load), ("blocked", "config_missing"))
        self.write(CONFIG)
        self.assertEqual(config.load()["targets"]["dev"]["environment"], "fleet-dev")

    def test_insecure_mode(self):
        self.write(CONFIG, 0o666)
        self.assertEqual(self.outcome(config.load), ("blocked", "config_insecure"))

    def test_inside_checkout_is_refused(self):
        repo = self.home / "repo"
        (repo / ".git").mkdir(parents=True)
        os.environ["FLEET_OPENAI_CONFIG"] = str(repo / "openai.json")
        self.assertEqual(self.outcome(config.load), ("blocked", "config_location"))
        os.environ["FLEET_OPENAI_CONFIG"] = str(config.REPO / "openai.json")
        self.assertEqual(self.outcome(config.load), ("blocked", "config_location"))

    def test_lab_environment_is_refused(self):
        for target in [{"environment": "codex-cloud-lifetime-lab", "t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16"},
                       {"environment": "fleet-dev", "t3Path": "/workspace/.lab-tools/t3", "t3Version": "0.1.16"}]:
            cfg = {**CONFIG, "targets": {"dev": target}}
            self.assertEqual(self.outcome(lambda: config.validate(cfg)), ("blocked", "lab_environment"))

    def test_unknown_target(self):
        cfg = config.validate(CONFIG)
        self.assertEqual(self.outcome(lambda: config.target(cfg, "prod")), ("blocked", "target_unknown"))
        self.assertEqual(config.target(cfg, "")[0], "dev")


class ExecutableTests(unittest.TestCase):
    def test_stdout_is_one_json_document(self):
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "PATH": "/usr/bin:/bin", "XDG_STATE_HOME": home + "/state"}
            r = subprocess.run([sys.executable, str(HERE.parent / "fleet-openai")], input=request("create").encode(),
                               capture_output=True, env=env, timeout=30)
            self.assertEqual(r.returncode, 0)
            self.assertEqual(json.loads(r.stdout), {"version": 1, "status": "blocked", "reason": "config_missing"})
            self.assertFalse(Path(home, "state").exists())


if __name__ == "__main__":
    unittest.main()
