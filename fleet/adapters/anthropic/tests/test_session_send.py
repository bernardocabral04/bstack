"""The real command and page program, against a modelled page and a fake git. Nothing leaves this machine."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import support
import test_session_evidence as sample
from fleet_anthropic import journal, session_send as send

HERE = Path(__file__).resolve().parent
REQUEST, OTHER = "b" * 64, "f" * 64
TAB, EMAIL = "tab-abc123-1", "lab@example.invalid"
SESSION = "cse_" + "A" * 24
# `launcher` is what the operator can start. `allowed` is the only way to reach the click.
RUN = """import sys; sys.path.insert(0, sys.argv[1])
from fleet_anthropic import commands, session_send
if sys.argv[2] == "launcher": sys.exit(commands.run([sys.argv[3]]))
import json; print(json.dumps(session_send.command([], emitter=session_send.click)))"""


def plan(request, **changes):
    return {**sample.PLAN, "request": request, "command": send.COMMAND, "output": send.OUTPUT,
            "prompt": send.PROMPT.format(request), **changes}


class Send(unittest.TestCase):
    def setUp(self):
        target = {"operatorAccount": EMAIL, "environment": "Default", "model": "Haiku 5.5 Low"}
        self.home = support.make_home({"targets": {"default": target}})
        self.addCleanup(shutil.rmtree, self.home)
        tool = self.home / ".agents/bin/mac-usage/bin/mac-browser"
        tool.parent.mkdir(parents=True)
        shutil.copy(HERE / "fake_ardia.mjs", tool)
        tool.chmod(0o755)
        (self.home / "bin").mkdir()
        self.git(sample.PLAN["commit"])
        self.page(new=True)
        self.record(REQUEST)

    def git(self, commit, code=0):
        path = self.home / "bin/git"
        path.write_text('#!/bin/sh\nfor ref; do :; done\nprintf "%s\\t%s\\n" ' + commit + ' "$ref"\nexit ' + str(code) + "\n")
        path.chmod(0o755)

    def page(self, new=False, **changes):
        path = self.home / "page.json"
        state = json.loads(path.read_text()) if not new else {
            "tab": TAB, "url": "https://claude.ai/code", "accountLabel": "Lab Ultra", "email": EMAIL, "used": 90,
            "repository": "lab", "runsOn": "Cloud", "model": "Haiku 5.5 Low", "branch": "main", "draft": "",
            "listed": ["main"], "remote": ["main", send.branch(REQUEST), send.branch(OTHER)], "sent": [], "runs": [], "reloads": 0}
        state.update(changes)
        path.write_text(json.dumps(state))
        return state

    def ask(self, action, how="launcher", command="session-send", env=None, **changes):
        q = {"version": 1, "action": action, **changes}
        if command == "session-send":
            q = {"request": REQUEST, "target": "default", "repository": "owner/lab", "tab": TAB, **q}
            if action == "send":
                q.setdefault("approval", journal.digest(plan(q["request"])))
        done = subprocess.run([sys.executable, "-B", "-c", RUN, str(support.ROOT), how, command], input=json.dumps(q), text=True,
                              capture_output=True, env={"HOME": str(self.home), "PATH": f"{self.home}/bin:{os.environ['PATH']}", **(env or {})})
        self.last = json.loads(done.stdout)
        # Also after a refusal, an error or a lost answer.
        self.assertEqual(self.page().get("open", []), [])
        for private in (EMAIL, SESSION, TAB, send.COMMAND):
            self.assertNotIn(private, done.stdout)
        return self.last["status"], self.last["reason"]

    def register(self, action, request=REQUEST, **fields):
        return self.ask(action, command="session-request", request=request, **fields)

    def record(self, request, **changes):
        self.assertEqual(self.ask("record", command="session-request", plan=plan(request, **changes)), ("ok", "plan_recorded"))

    def assertUnsent(self, stage="plan_recorded"):
        self.assertEqual(self.page()["sent"], [])
        self.assertEqual(self.register("lookup")[1], stage)

    def test_check_then_one_send(self):
        self.assertEqual(self.ask("check"), ("ok", "draft_ready"))
        self.assertEqual(self.last["approval"], journal.digest(plan(REQUEST)))
        state = self.page()
        self.assertEqual((state["branch"], state["draft"], state["reloads"]), (send.branch(REQUEST), plan(REQUEST)["prompt"], 1))
        self.assertUnsent()
        self.assertEqual(self.ask("send", how="allowed"), ("ok", "sent"))
        self.assertEqual(self.page()["sent"], [{"text": plan(REQUEST)["prompt"], "branch": send.branch(REQUEST)}])
        self.assertEqual(self.register("lookup"), ("ok", "session_bound"))
        self.page(url="https://claude.ai/code", draft="")
        self.assertEqual(self.ask("send", how="allowed"), ("uncertain", "send_attempted"))
        self.assertEqual(len(self.page()["sent"]), 1)

    def test_short_tab_name(self):
        # Ardia lists only this one while its native control is not answering.
        self.page(tab=None)
        self.assertEqual(self.ask("check"), ("blocked", "tab_mismatch"))
        self.assertEqual(self.ask("check", tab="t9"), ("blocked", "tab_mismatch"))
        self.assertEqual(self.ask("check", tab="t1"), ("ok", "draft_ready"))

    def test_launcher_cannot_send(self):
        self.assertEqual(self.ask("send"), ("blocked", "provider_turn_unconfirmed"))
        self.assertEqual(self.page()["runs"], [])
        self.assertUnsent()

    def test_the_client_only_launcher_refuses_a_browser_target(self):
        for launcher, reason in (("fleet-anthropic-cli", "cli_target_required"), ("fleet-anthropic", "draft_ready")):
            text = (support.ROOT / launcher).read_text()
            only = {"FLEET_CLI_ONLY": "1"} if "FLEET_CLI_ONLY" in text else {}
            self.assertEqual(self.ask("check", env=only)[1], reason)

    def test_each_send_needs_its_own_approval(self):
        for approval in ("0" * 64, journal.digest(plan(OTHER))):
            self.assertEqual(self.ask("send", how="allowed", approval=approval), ("blocked", "approval_mismatch"))
        self.assertUnsent()

    def test_only_the_laboratory_program(self):
        for number, changes in enumerate(({"command": "echo x"}, {"output": "x"}, {"model": "claude-opus-5-6"}, {"effort": "high"},
                                          {"prompt": send.PROMPT.format("{0}").replace("once", "twice")})):
            request = str(number) * 64
            if "prompt" in changes:
                changes = {"prompt": send.PROMPT.format(request).replace("once", "twice")}
            self.record(request, **changes)
            self.assertEqual(self.ask("send", how="allowed", request=request), ("blocked", "program_not_approved"))
        self.assertUnsent()

    def test_branch_on_github(self):
        self.git("e" * 40)
        self.assertEqual(self.ask("send", how="allowed"), ("blocked", "branch_changed"))
        self.git(sample.PLAN["commit"], code=2)
        self.assertEqual(self.ask("send", how="allowed"), ("uncertain", "branch_unconfirmed"))
        self.assertEqual(self.page()["runs"], [])
        self.assertUnsent()

    def test_page_that_is_not_the_expected_one(self):
        cases = [({"email": "other@example.invalid"}, "account_mismatch"), ({"accountLabel": "Lab"}, "account_mismatch"),
                 ({"repository": "other"}, "form_mismatch"), ({"runsOn": "Local"}, "form_mismatch"),
                 ({"model": "Opus 5.6 Medium"}, "form_mismatch"), ({"used": 100}, "quota_exhausted"),
                 ({"used": "?"}, "quota_unconfirmed"), ({"draft": "unfinished text"}, "draft_mismatch"),
                 ({"url": "https://claude.ai/code/session_x"}, "tab_mismatch"), ({"tab": "tab-gone"}, "tab_mismatch"),
                 ({"conversation": True}, "conversation_open"), ({"boxes": 2}, "draft_mismatch"), ({"remote": ["main"]}, "branch_not_listed")]
        for changes, reason in cases:
            with self.subTest(changes):
                self.page(new=True, **changes)
                self.assertEqual(self.ask("send", how="allowed"), ("blocked", reason))
                self.assertUnsent()

    def test_change_between_the_check_and_the_click(self):
        # The page refuses the click, and the claim stays spent: a second try is never automatic.
        for number, changes in enumerate(({"branch": "main"}, {"draft": "x"}, {"email": "other@example.invalid"},
                                          {"model": "Opus 5.6 Medium"}, {"url": "https://claude.ai/code/session_x"})):
            with self.subTest(changes):
                shutil.rmtree(self.home / ".local")
                self.record(REQUEST)
                self.page(new=True, before={"send": changes})
                self.assertEqual(self.ask("send", how="allowed"), ("uncertain", "send_unconfirmed"))
                self.assertUnsent("send_unconfirmed")

    def test_lost_answer_after_the_click(self):
        for changes in ({"dieAfterClick": True}, {"stuck": True}):
            with self.subTest(changes):
                shutil.rmtree(self.home / ".local")
                self.record(REQUEST)
                self.page(new=True, **changes)
                self.assertEqual(self.ask("send", how="allowed"), ("uncertain", "send_unconfirmed"))
                self.page(url="https://claude.ai/code", dieAfterClick=False, stuck=False)
                self.assertEqual(self.ask("send", how="allowed"), ("uncertain", "send_attempted"))
                self.assertEqual(len(self.page()["sent"]), 1)
                # The operator finds the session and ties it. That does not send.
                self.assertEqual(self.register("bind", session=SESSION), ("ok", "session_bound"))

    def test_one_open_request_at_a_time(self):
        self.record(OTHER)
        self.register("claim", request=OTHER)
        self.assertEqual(self.ask("send", how="allowed"), ("blocked", "request_open"))
        self.register("bind", request=OTHER, session=SESSION)
        self.assertEqual(self.ask("send", how="allowed"), ("blocked", "request_open"))
        self.assertEqual(self.page()["runs"], [])
        # An older checkout refused the prompt: no turn ran, so the request can close.
        stale = sample.blocked(sample.gate("prompt_mismatch", policy="e" * 64))
        prompt = next(event for event in stale if event["source"] == "client")
        prompt["payload"] = {**prompt["payload"], "message": {"content": plan(OTHER)["prompt"]}}
        self.assertEqual(self.register("settle", request=OTHER, events=stale), ("ok", "settled"))
        self.assertEqual((self.last["problem"], self.last["modelAnswered"]), ("policy_stale", False))
        self.page(new=True)
        self.assertEqual(self.ask("check"), ("ok", "draft_ready"))

    def test_invalid_requests(self):
        for changes in ({"request": "x"}, {"repository": "lab"}, {"repository": "a/b/../c"}, {"tab": "t0"}, {"tab": "tab"}, {"target": ""}, {"more": 1}):
            self.assertEqual(self.ask("send", how="allowed", **changes), ("failed", "invalid_request"))
        self.assertEqual(self.ask("click"), ("failed", "invalid_request"))
        self.assertEqual(self.ask("check", request=OTHER), ("failed", "not_found"))


if __name__ == "__main__":
    unittest.main()
