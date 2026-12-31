"""The automatic command on the same local models as test_check_run.py: no GitHub, account, page or network."""
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys
import unittest

import support
import test_check_run as base
from fleet_anthropic import check_kit, session_copy, session_evidence as evidence

RUN = """import sys, hashlib; sys.path.insert(0, sys.argv[1]); from fleet_anthropic import check_auto as a
a.check.PAUSE, a.check.WAIT = 0.1, 3
a.check.os.urandom = lambda n: bytes.fromhex(open(a.Path.home() / "seed").read())
sys.exit(a.main(sys.argv[2:]))"""
FLEET = """#!{python}
import json, os, sys
path = os.environ["HOME"] + "/fleet.txt"
text = open(path).read()
sys.exit(1) if text == "error" else print(text)
"""


class Auto(base.Check):
    # The tests of the base stay in their own file.
    for name in [name for name in dir(base.Check) if name.startswith("test_")]:
        locals()[name] = None
    del name

    def setUp(self):
        super().setUp()
        self.write("bin/fleet", FLEET.format(python=sys.executable), 0o755)
        self.machines(False, False)
        self.page(repository="other", repos=["lab", "other"], usagePage={"weekly": 40, "session": 5, "balance": "$0"})
        self.policy()
        self.next("c" * 64)

    def policy(self, mode=0o600, project=None, **changes):
        item = {"repo": str(self.home / "project"), "ref": "main", "command": json.loads(base.COMMAND), "options": [], "paths": ["app.py", "tests/"], **(project or {})}
        until = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
        doc = {"version": 1, "enabled": True, "until": until, "repository": base.NAME, "maxPerDay": 2, "maxWeeklyPercent": 80, "maxSessionPercent": 80,
               "when": "busy", "projects": {"demo": item}, **changes}
        self.write(".config/fleet/cloud-checks.json", json.dumps(doc), mode)

    def machines(self, *free, **more):
        rows = [{"name": f"box-{number}", "canRun": value, "blockers": [], **more} for number, value in enumerate(free, 1)]
        self.write("fleet.txt", json.dumps({"data": {"members": rows}}))

    def next(self, request, output=None):
        """The request of the next run is known, so that the model session can answer it."""
        self.write("seed", request)
        out = self.home / ("sample-" + request[:4])
        if not out.exists():
            copy = {"repo": str(self.home / "project"), "revision": self.git("rev-parse", "main", cwd=self.home / "project"), "paths": ["app.py", "tests/"], "out": str(out)}
            self.assertEqual(session_copy.prepare(copy)["reason"], "copy_ready")
            self.plan = check_kit.arm(request, out, json.loads(base.COMMAND), self.home / ("armed-" + request[:4]))["plan"]
        self.branch = "fleet-" + request[:20]
        events = self.events(output) if output else self.events()
        self.assertTrue(evidence.SESSION.fullmatch(base.SESSION))
        self.page(remote=["main", self.branch], events=events, url="https://claude.ai/code", draft="", conversation=False)

    def auto(self, *args):
        done = subprocess.run([sys.executable, "-B", "-c", RUN, str(support.ROOT), *(args or ("run", "demo"))], env=self.env, text=True, capture_output=True, timeout=90)
        self.assertEqual(done.stderr, "")
        self.assertEqual((self.page().get("tabs", []), self.page().get("open", [])), ([], []))
        return done.returncode, json.loads(done.stdout.partition("--- output of the project")[0])

    def refused(self, reason, opened=False, code=2):
        got, out = self.auto()
        self.assertEqual((got, out["reason"]), (code, reason))
        self.assertEqual((self.page()["sent"], self.gh()["archived"]), ([], False))
        self.assertEqual(bool(self.page().get("applied")), opened)
        self.assertNotIn(self.branch, self.git("branch", cwd=self.bare))

    def test_runs_alone_once_per_revision(self):
        code, out = self.auto()
        self.assertEqual((code, out["result"], out["check"]["result"], out["repositoryRestored"], out["usageBefore"]),
                         (0, "run_confirmed", "exit0", "done", {"weekly": 40, "session": 5}))
        self.assertEqual((self.page()["repository"], len(self.page()["sent"]), self.gh()["calls"]), ("lab", 1, [True, False]))
        self.assertEqual({op["container"] for op in self.page()["applied"] if op["op"] == "open"}, {"default-work"})
        # The same commit gives the kept answer, without a page or a send.
        before = len(self.page()["applied"])
        code, out = self.auto()
        self.assertEqual((code, out["repeated"], len(self.page()["sent"]), len(self.page()["applied"])), (0, True, 1, before))
        self.assertEqual(self.auto("status")[1]["sendsLeft"], 1)

    def test_failed_project_is_an_answer(self):
        self.next("d" * 64, "FLEET_CHECK isolation=ok;result=exit1;seconds=0;bytes=0")
        self.assertEqual(self.auto()[0], 1)
        self.assertTrue(self.auto()[1]["repeated"])

    def test_policy_that_does_not_allow(self):
        cases = [({"enabled": False}, "policy_disabled"), ({"until": "2026-01-01"}, "policy_expired"), ({"version": 2}, "policy_invalid"), ({"extra": 1}, "policy_invalid"),
                 ({"maxPerDay": 0}, "policy_invalid"), ({"maxWeeklyPercent": 100}, "policy_invalid"), ({"when": "never"}, "policy_invalid"), ({"until": "soon"}, "policy_invalid"),
                 ({"enabled": 1}, "policy_invalid"), ({"projects": {}}, "policy_invalid"), ({"mode": 0o644}, "policy_insecure"), ({"project": {"repo": "relative"}}, "policy_invalid"),
                 ({"project": {"ref": "--all"}}, "policy_invalid"), ({"project": {"paths": []}}, "policy_invalid")]
        for changes, reason in cases:
            with self.subTest(changes):
                self.policy(**changes)
                self.refused(reason)
        self.policy()
        self.assertEqual(self.auto("run", "another")[1]["reason"], "project_not_authorised")
        (self.home / ".config/fleet/cloud-checks.json").unlink()
        self.refused("policy_missing")

    def test_own_machines_come_first(self):
        self.machines(False, True)
        self.refused("own_machine_available", code=3)
        self.machines(False, False, blockers=["unconfirmed"])
        self.refused("own_machines_unconfirmed")
        for text in ("error", "{}", json.dumps({"data": {"members": []}})):
            self.write("fleet.txt", text)
            self.refused("own_machines_unconfirmed")

    def test_always_does_not_ask_the_machines(self):
        self.machines(True)
        self.policy(when="always")
        self.assertEqual(self.auto()[0], 0)

    def test_money_and_quota(self):
        good = {"weekly": 40, "session": 5, "balance": "$0"}
        on = '- switch "Usage credits" [checked=true, ref=e2]'
        for changes, reason in (({"switch": on}, "credits_available"), ({"balance": "$12.50"}, "credits_available"), ({"weekly": 80}, "weekly_limit"), ({"session": 95}, "session_limit"),
                                ({"weekly": "?"}, "usage_unconfirmed"), ({"balance": "free"}, "usage_unconfirmed"), ({"switch": "- heading"}, "usage_unconfirmed"),
                                ({"switch": on + "\n" + on}, "usage_unconfirmed"), ({"text": "new page"}, "usage_unconfirmed")):
            with self.subTest(changes):
                self.page(usagePage={**good, **changes})
                self.refused(reason, opened=True)

    def test_repository_that_is_not_listed(self):
        self.page(repos=["other"])
        self.refused("repository_not_selected", opened=True)

    def test_tab_that_does_not_open(self):
        self.page(openFails=base.TAB)
        self.refused("reader_unavailable", opened=True)

    def test_daily_limit(self):
        self.policy(maxPerDay=1)
        self.page(email="other@example.invalid")
        self.assertEqual(self.auto()[1]["reason"], "account_mismatch")
        self.page(email=base.EMAIL)
        # A place that was taken is not given back, even if nothing was sent.
        self.assertEqual(self.auto()[1]["reason"], "daily_limit")
        self.assertEqual(self.page()["sent"], [])

    def test_a_refusal_before_the_send_can_be_tried_again(self):
        self.page(email="other@example.invalid")
        self.assertEqual(self.auto()[1]["repositoryRestored"], "done")
        self.page(email=base.EMAIL)
        self.next("e" * 64)
        self.assertEqual(self.auto()[0], 0)

    def test_doubt_stops_everything_until_finish(self):
        self.page(early=999)
        code, out = self.auto()
        self.assertEqual((code, out["reason"], out["repositoryRestored"]), (2, "turn_unfinished", "waiting_for_finish"))
        self.assertEqual(self.auto()[1]["reason"], "request_open")
        self.policy(enabled=False)
        self.page(early=0)
        code, out = self.auto("finish", "demo")
        self.assertEqual((code, out["result"], out["repositoryRestored"], self.gh()["archived"], len(self.page()["sent"])), (0, "run_confirmed", "done", False, 1))
        self.assertEqual(self.auto("finish", "demo")[1]["reason"], "nothing_to_finish")

    def test_repository_left_archived_stops_the_next(self):
        self.gh(refuse=False)
        self.assertEqual(self.auto()[1]["repositoryRestored"], "failed")
        project = self.home / "project"
        self.git("commit", "-q", "--allow-empty", "-m", "next", cwd=project)
        self.assertEqual(self.auto()[1]["reason"], "finish_required")


if __name__ == "__main__":
    unittest.main()
