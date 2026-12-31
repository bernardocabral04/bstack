"""The real command in separate processes, on a temporary home. No browser, accounts or network."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import support
import test_session_evidence as sample

RUN = "import sys; sys.path.insert(0, sys.argv[1]); from fleet_anthropic import commands; sys.exit(commands.run(['session-request']))"
PLAN, REQUEST, SESSION = sample.PLAN, sample.REQUEST, sample.SESSION
OTHER = "f" * 64
SECOND = {**PLAN, "request": OTHER, "prompt": PLAN["prompt"].replace(REQUEST, OTHER)}


class Requests(unittest.TestCase):
    def setUp(self):
        self.home = support.make_home()
        self.addCleanup(shutil.rmtree, self.home)
        self.root = self.home / ".local/state/fleet/anthropic/session-requests"

    def start(self, action, **fields):
        proc = subprocess.Popen([sys.executable, "-B", "-c", RUN, str(support.ROOT)], stdin=subprocess.PIPE, text=True,
                                stdout=subprocess.PIPE, env={"HOME": str(self.home), "PATH": os.environ["PATH"]})
        proc.stdin.write(json.dumps({"version": 1, "action": action, **fields}))
        proc.stdin.close()
        return proc

    def ask(self, action, **fields):
        if action != "record":
            fields.setdefault("request", REQUEST)
        proc = self.start(action, **fields)
        with proc.stdout:
            raw = proc.stdout.read()
        proc.wait()
        out = json.loads(raw)
        self.assertIs(out["canSend"], False)
        for private in (SESSION, PLAN["prompt"], str(self.home)):
            self.assertNotIn(private, raw)
        self.last = out
        return out["status"], out["reason"]

    def test_one_request_from_plan_to_evidence(self):
        self.assertEqual(self.ask("claim"), ("failed", "not_found"))
        for _ in range(2):
            self.assertEqual(self.ask("record", plan=PLAN), ("ok", "plan_recorded"))
        self.assertEqual(self.ask("record", plan={**PLAN, "commit": "e" * 40}), ("failed", "request_mismatch"))
        self.assertEqual(self.ask("bind", session=SESSION), ("blocked", "claim_required"))
        self.assertEqual(self.ask("claim"), ("ok", "send_claimed"))
        # The caller may have died before or after the click. Nobody gets a second one.
        self.assertEqual(self.ask("claim"), ("uncertain", "send_attempted"))
        self.assertEqual(self.ask("lookup"), ("ok", "send_unconfirmed"))
        self.assertEqual(self.ask("settle", events=[]), ("blocked", "session_required"))
        for _ in range(2):
            self.assertEqual(self.ask("bind", session=SESSION), ("ok", "session_bound"))
        self.assertEqual(self.ask("bind", session="cse_" + "B" * 24), ("uncertain", "send_repeated"))
        self.assertEqual(self.ask("settle", events=sample.run()[:-2]), ("uncertain", "turn_unfinished"))
        self.assertEqual(self.ask("settle", events=sample.run()), ("ok", "settled"))
        self.assertEqual(self.last["result"], "run_confirmed")
        # The stored answer does not change with later events.
        self.assertEqual(self.ask("settle", events=[]), ("ok", "settled"))
        self.assertEqual((self.ask("lookup"), self.last["result"]), (("ok", "settled"), "run_confirmed"))
        self.assertEqual(self.ask("claim"), ("uncertain", "send_attempted"))

    def test_only_one_of_several_processes_can_claim(self):
        self.ask("record", plan=PLAN)
        found = []
        for proc in [self.start("claim", request=REQUEST) for _ in range(4)]:
            with proc.stdout:
                found.append(json.loads(proc.stdout.read())["reason"])
            proc.wait()
        self.assertEqual(found.count("send_claimed"), 1, found)
        self.assertLessEqual(set(found), {"send_claimed", "send_attempted", "browser_busy"})

    def test_a_session_belongs_to_one_request(self):
        for plan in (PLAN, SECOND):
            self.ask("record", plan=plan)
            self.assertEqual(self.ask("claim", request=plan["request"]), ("ok", "send_claimed"))
        self.ask("bind", session=SESSION)
        self.assertEqual(self.ask("bind", request=OTHER, session=SESSION), ("uncertain", "session_crossed"))

    def test_changed_or_missing_stage_never_allows_a_claim(self):
        self.ask("record", plan=PLAN)
        folder = self.root / REQUEST
        plan = folder / "plan"
        good = plan.read_text()
        plan.write_text(good.replace("FLEET_RESULT 1", "FLEET_RESULT 2"))
        self.assertEqual(self.ask("claim"), ("uncertain", "journal_corrupt"))
        plan.write_text("{")
        self.assertEqual(self.ask("claim"), ("uncertain", "journal_corrupt"))
        plan.write_text(good)
        (folder / "session").write_text(good)
        self.assertEqual(self.ask("claim"), ("uncertain", "journal_corrupt"))
        (folder / "session").unlink()
        folder.chmod(0o755)
        self.assertEqual(self.ask("claim"), ("blocked", "config_insecure"))
        folder.chmod(0o700)
        self.assertEqual(self.ask("claim"), ("ok", "send_claimed"))
        self.assertEqual({path.stat().st_mode & 0o777 for path in folder.iterdir()}, {0o600})

    def test_invalid_requests(self):
        for fields in ({"request": "../x"}, {"request": "A" * 64}, {"request": REQUEST, "extra": 1}):
            self.assertEqual(self.ask("claim", **fields), ("failed", "invalid_request"))
        self.assertEqual(self.ask("send"), ("failed", "invalid_request"))
        self.assertEqual(self.ask("record", plan={**PLAN, "request": OTHER}), ("failed", "request_unbound"))
        self.assertFalse(any(Path(self.root).glob("*/plan")))


if __name__ == "__main__":
    unittest.main()
