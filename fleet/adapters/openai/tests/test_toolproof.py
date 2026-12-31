"""One real supervised Codex fixture, two independent simulated UI readings before archive."""
import json
import os
from unittest.mock import patch

from test_adapter import FakeChrome, UUID, OTHER
from test_cloudcli import CliCase, ENV_ID
from fleet_openai import codex, config
from fleet_openai.protocol import Outcome


class Activity(FakeChrome):
    def __init__(self, case):
        super().__init__()
        self.case = case
        self.progress = self.expanded = self.menu = self.archived = self.lost = False
        self.archive_count = 0
        self.change = lambda page: page

    def render(self):
        top = f"- Page URL: {self.url}\n- generic [ref=e0]: {self.account}\n- main [ref=e1]:\n"
        if self.url == codex.START:
            return top
        if self.archived:
            return top + '- text: This chat is archived\n- button "Unarchive and open" [ref=e2]'
        message = self.case.calls()[0]["prompt"]
        title, _, body = message.partition("```bash\n")
        command = json.dumps(" ".join(body.removesuffix("```").split()))
        output = json.loads((self.case.bin / "cloud.json").read_text())
        page = top + f'''  - button "{title[:24]}…" [ref=e2]
  - heading "You said:" [ref=e3]
    - paragraph [ref=e4]: {title}
    - code [ref=e5]: {command}
  - button "Worked for 1m 3s" [ref=e6]
'''
        if self.progress:
            page += '  - button "Ran command" [ref=e7]\n'
        if self.expanded:
            page += f'''    - code [ref=e8]: {command}
    - button "Copy command" [ref=e9]
    - code [ref=e10]: {json.dumps(output)}
    - button "Copy output" [ref=e11]
    - generic [ref=e12]: Success
'''
        page += f'''  - heading "ChatGPT said:" [ref=e13]
    - code [ref=e14]: {json.dumps(output)}
  - heading "Latest response" [ref=e15]
  - button "Environment" [expanded] [ref=e16]
    - button "Fleet Example" [ref=e17]
'''
        if self.menu:
            page += '  - menuitem "Archive" [ref=e18]\n'
        return self.change(page)

    async def call(self, tool, args):
        if tool == "browser_click":
            key = args["target"]
            self.calls.append((tool, args))
            if key == "e6":
                self.progress = True
            elif key == "e7":
                self.expanded = True
            elif key == "e2":
                self.menu = True
            elif key == "e18":
                self.archived = True
                self.archive_count += 1
                if self.lost:
                    raise codex.BrowserError()
            else:
                raise AssertionError("unexpected click")
            return ""
        if tool == "mac_chrome_profile_tab":
            self.menu = self.expanded = self.progress = False
        return await super().call(tool, args)


class Hybrid(CliCase):
    def setUp(self):
        super().setUp()
        home = self.tmp / "dedicated"
        home.mkdir(mode=0o700)
        self.cfg["operator"] = "Bernardo"
        self.cfg["codex"]["home"] = str(home)
        self.target = self.cfg["targets"]["cloud"]
        self.target.update(user="user-lab0000000001", archiveTask=True, toolEnvironment="Fleet Example")
        self.scenario(noCommand=True)
        self.ui = Activity(self)
        self.adapter.browser = self.ui.browser
        self.task = dict(externalId=UUID, environmentId=ENV_ID)

    def send(self):
        self.created()
        self.started()
        self.ended()

    def prepare(self):
        self.send()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))

    def verified(self):
        self.prepare()
        self.assertTrue(self.ask("verify", **self.task)["verified"])

    def test_exact_command_to_single_archive(self):
        levels = self.ask("capabilities")["capabilities"]
        self.assertEqual((levels["commandOutput"], levels["archive"]), ("conditional", "conditional"))
        self.verified()
        rec = self.journal.get("op-1")
        self.assertEqual(rec["turn"]["receipt"], "message")
        self.assertEqual(rec["toolVerified"], rec["turn"]["toolProof"])
        self.assertEqual(self.reason("destroy", **self.task), ("ok", "archived"))
        self.assertEqual(self.reason("destroy", **self.task), ("ok", "archived"))
        self.assertEqual(self.reason("check_archive", **self.task), ("ok", "archived"))
        self.assertEqual((self.ui.archive_count, len(self.calls()), self.worked()), (1, 1, 1))
        self.assertFalse(any(action == "browser_type" for action, _ in self.ui.calls))

    def test_no_cli_fallback_or_recovery_prompt(self):
        with patch.dict(os.environ, FLEET_CLI_ONLY="1"):
            self.assertEqual(self.reason("create"), ("blocked", "browser_target_required"))
        for changes in (dict(recoverTurn=True), dict(user=""), dict(firstTask=None), dict(archiveTask=False),
                        dict(toolEnvironment="Default environment"), dict(toolEnvironment=True)):
            with self.subTest(changes=changes), patch.dict(self.target, changes), self.assertRaises(Outcome):
                config.validate(self.cfg)
        del self.cfg["operator"]
        self.assertRaises(Outcome, config.validate, self.cfg)
        self.assertFalse(self.calls())

    def test_browser_mismatch_stops_before_turn(self):
        self.ui.account = "Someone else"
        self.assertEqual(self.reason("create"), ("blocked", "account_mismatch"))
        self.assertFalse(self.calls())

    def test_ambiguous_evidence_preserved_until_a_read_matches(self):
        self.send()
        for src, replacement in ((UUID, OTHER), (UUID, UUID+"?query"), ("Bernardo", "Other"),
                                 ("Fleet Example", "Default environment"), ("gitrun", "changed"),
                                 ("e10]: ", 'e10]: "output"\n    - generic: '), ("Success", "Running"),
                                 ("e13]", 'e13]\n  - heading "ChatGPT said:" [ref=e133]'),
                                 ("Challenge", "Unknown"), ("e9]", 'e9]\n    - button "Ran command" [ref=e99]')):
            self.ui.change = lambda s: s.replace(src, replacement)
            with self.subTest(src=src):
                expected = "page_unexpected" if replacement == OTHER else "result_not_visible"
                self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", expected))
                self.assertNotIn("prep", self.journal.get("op-1"))
                self.assertEqual(self.reason("destroy", externalId=UUID), ("blocked", "archive_not_ready"))
        self.ui.change = lambda s: s
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(self.reason("destroy", **self.task), ("blocked", "archive_not_ready"))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.ui.archive_count, 0)

    def test_configuration_cannot_downgrade(self):
        self.prepare()
        del self.target["toolEnvironment"]
        del self.target["archiveTask"]
        for action in ("bootstrap", "verify", "destroy"):
            self.assertEqual(self.reason(action, **self.task), ("failed", "target_changed"))

    def test_changed_during_second_observation(self):
        self.send()
        count = 0
        def change(s):
            nonlocal count
            if 'button "Copy output"' in s:
                count += 1
            return s if count < 2 else s.replace("Success", "Failed")
        self.ui.change = change
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "result_not_visible"))
        self.assertNotIn("prep", self.journal.get("op-1"))

    def test_changed_archive_menu(self):
        self.verified()
        self.ui.change = lambda s: s.replace("Success", "Failed") if self.ui.menu else s
        self.assertEqual(self.reason("destroy", **self.task), ("blocked", "archive_not_ready"))
        self.assertEqual(self.ui.archive_count, 0)
        self.assertNotIn("archive", self.journal.get("op-1"))

    def test_ambiguous_archive_never_reclicks(self):
        self.verified()
        self.ui.lost = True
        self.assertEqual(self.reason("destroy", **self.task), ("uncertain", "archive_unconfirmed"))
        self.assertEqual(self.reason("destroy", **self.task), ("uncertain", "archive_unconfirmed"))
        self.assertEqual(self.reason("check_archive", **self.task), ("ok", "archived"))
        self.assertEqual(self.ui.archive_count, 1)

    def test_loss_of_client_does_not_send_followup(self):
        self.scenario(orphan=True)
        self.send()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("uncertain", "client_lost"))
        self.assertEqual(self.reason("destroy", externalId=UUID), ("blocked", "archive_not_ready"))
        self.assertEqual(len(self.calls()), 1)

    def test_client_log_change_prevents_archive(self):
        self.verified()
        log = self.adapter.runs.events(self.journal.get("op-1")["nonce"])
        log.write_bytes(log.read_bytes().replace(b"input_tokens", b"other_tokens"))
        self.assertEqual(self.reason("destroy", **self.task), ("blocked", "archive_not_ready"))
        self.assertEqual(self.ui.archive_count, 0)

    def test_requires_exact_receipt_without_suffix(self):
        self.send()
        log = self.adapter.runs.events(self.journal.get("op-1")["nonce"])
        cloud = self.bin / "cloud.json"
        line = json.loads(cloud.read_text())
        altered = line + " trailing"
        cloud.write_text(json.dumps(altered))
        log.write_text(log.read_text().replace(line, altered))
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "result_not_visible"))
        self.assertNotIn("prep", self.journal.get("op-1"))

    def test_contradictory_supervisor_blocks_reading(self):
        self.send()
        log = self.adapter.runs.notes(self.journal.get("op-1")["nonce"])
        with log.open("a") as out:
            out.write('{"event":"exit","code":1}\n')
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "result_not_visible"))
        self.assertNotIn("prep", self.journal.get("op-1"))

    def test_progress_must_match_journal(self):
        self.send()
        log = self.adapter.runs.events(self.journal.get("op-1")["nonce"])
        rows = log.read_text().splitlines()
        rows.insert(2, json.dumps(dict(type="item.completed", item=dict(type="agent_message", text="Starting"))))
        log.write_text("\n".join(rows)+"\n")
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "result_not_visible"))
        self.ui.change = lambda s: s.replace('  - button "Ran command"',
                                            '  - heading "ChatGPT said:" [ref=x1]\n'
                                            '    - paragraph [ref=x2]: Starting\n  - button "Ran command"')
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(len(self.calls()), 1)

    def test_lost_archive_rechecks_the_exact_client_log(self):
        self.verified()
        self.ui.lost = True
        pending = dict(self.task, requestId="destroy-1")
        self.assertEqual(self.reason("destroy", **pending), ("uncertain", "archive_unconfirmed"))
        original = self.journal.get("op-1")
        log = self.adapter.runs.events(original["nonce"])
        raw = log.read_bytes()
        log.write_bytes(raw.replace(b"input_tokens", b"other_tokens"))
        self.adapter = self.new_adapter()
        self.adapter.browser = self.ui.browser
        self.assertEqual(self.reason("check_archive", **pending), ("uncertain", "archive_unconfirmed"))
        self.assertEqual(self.journal.get("op-1"), original)
        log.write_bytes(raw)
        self.assertEqual(self.reason("check_archive", **pending), ("ok", "archived"))
        self.assertEqual(self.journal.get("op-1"), dict(original, archive="done"))
        self.assertEqual((self.ui.archive_count, len(self.calls()), self.worked()), (1, 1, 1))
