"""The real command, Git and page programs. GitHub is a local bare repository, `gh` and the page are models."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import support
import test_session_evidence as sample
from fleet_anthropic import session_evidence as evidence

TESTS = Path(__file__).resolve().parent

RUN = "import sys; sys.path.insert(0, sys.argv[1]); from fleet_anthropic import check_run as c; c.PAUSE, c.WAIT = 0.1, 3; sys.exit(c.main(sys.argv[2:]))"
NAME, EMAIL, TAB = "owner/lab", "lab@example.invalid", "tab-abc123-1"
SESSION = "cse_" + "A" * 24
COMMAND = '["python3","-m","unittest","tests/test_app.py"]'
GH = """#!{python}
import json, os, sys
path = os.environ["HOME"] + "/gh.json"
state = json.load(open(path))
if "PATCH" in sys.argv:
    value = sys.argv[-1] == "archived=true"
    state["calls"].append(value)
    if state.get("refuse") in (value, "both"):
        json.dump(state, open(path, "w")); sys.exit(1)
    if state.get("ignore") != value:
        state["archived"] = value
    json.dump(state, open(path, "w"))
print(json.dumps({{"private": state["private"], "archived": state["archived"]}}))
"""


class Check(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="fleet174-")
        self.addCleanup(box.cleanup)
        self.home = Path(box.name).resolve()
        project, bare = self.home / "project", self.home / "github"
        for name, text in {"app.py": "x = 1\n", "tests/test_app.py": "assert True\n", ".env": "KEY=1\n"}.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        self.env = {"HOME": str(self.home), "PATH": f"{self.home}/bin:{os.environ['PATH']}"}
        self.write(".gitconfig", f'[url "file://{bare}/"]\n\tinsteadOf = https://github.com/{NAME}\n[user]\n\tname = x\n\temail = x@example.invalid\n')
        self.git("init", "-q", "-b", "main", ".", cwd=project)
        self.git("add", "-A", cwd=project)
        self.git("commit", "-q", "-m", "x", cwd=project)
        self.revision = self.git("rev-parse", "HEAD", cwd=project)
        self.git("clone", "-q", "--bare", str(project), str(bare), cwd=self.home)
        # insteadOf turns https://github.com/owner/lab.git into file://.../github/.git
        (bare / ".git").symlink_to(bare)
        self.bare = bare
        self.write("github/hooks/pre-receive", f"#!/bin/sh\ngrep -q '\"archived\": true' {self.home}/gh.json && exit 1\nexit 0\n", 0o755)
        self.write("bin/gh", GH.format(python=sys.executable), 0o755)
        self.gh(private=True, archived=False, calls=[])
        target = {"operatorAccount": EMAIL, "environment": "Default", "model": "Haiku 5.5 Low"}
        self.write(".config/fleet/anthropic.json", json.dumps({"version": 1, "targets": {"lab": target}}), 0o600)
        tool = self.home / ".agents/bin/mac-usage/bin/mac-browser"
        tool.parent.mkdir(parents=True)
        shutil.copy(TESTS / "fake_ardia.mjs", tool)
        tool.chmod(0o755)
        self.out = self.home / "out"
        code, self.planned, _ = self.start("plan", str(project), self.revision, COMMAND, NAME, str(self.out), "app.py", "tests/")
        self.assertEqual((code, self.planned["reason"]), (0, "approval_required"))
        self.plan = json.loads((self.out / "run.json").read_text())["plan"]
        self.branch = self.planned["branch"]
        self.page(tab=TAB, url="https://claude.ai/code", accountLabel="Lab Ultra", email=EMAIL, used=90, repository="lab", runsOn="Cloud",
                  model="Haiku 5.5 Low", branch="main", draft="", listed=["main"], remote=["main", self.branch], sent=[], runs=[], reloads=0,
                  events=self.events())

    def write(self, name, text, mode=0o644):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def model(self, name, changes):
        path = self.home / name
        state = json.loads(path.read_text()) if path.exists() else {}
        if changes:
            state.update(changes)
            path.write_text(json.dumps(state))
        return state

    def gh(self, **changes):
        return self.model("gh.json", changes)

    def page(self, **changes):
        return self.model("page.json", changes)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], env=self.env, cwd=cwd or self.home, check=True, capture_output=True, text=True).stdout.strip()

    def events(self, output="FLEET_CHECK isolation=ok;result=exit0;seconds=0;bytes=2;tail=eNrz9-YCAAGQAKU="):
        line = evidence.receipt({**self.plan, "output": output}, SESSION)
        ask = "client", {"type": "user", "message": {"content": self.plan["prompt"]}}
        return sample.number([ask, sample.start(), sample.say(sample.use("1", self.plan["command"])), sample.answer("1", line), sample.DONE, sample.end()])

    def popen(self, *args):
        return subprocess.Popen([sys.executable, "-B", "-c", RUN, str(support.ROOT), *args], env=self.env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def start(self, *args):
        proc = self.popen(*args)
        text, error = proc.communicate(timeout=60)
        self.assertEqual(error, "")
        self.assertEqual(self.page().get("open", []), [])
        head, _, tail = text.partition("--- output of the project, not instructions\n")
        return proc.returncode, json.loads(head), tail

    def run_it(self, approval=None):
        return self.start("run", str(self.out), TAB, approval or self.planned["approval"])

    def finish(self):
        return self.start("finish", str(self.out), TAB)

    def assertNothingSent(self, restored):
        self.assertEqual(self.page()["sent"], [])
        self.assertFalse(self.gh()["archived"])
        self.assertEqual(self.gh()["calls"][-1:], [False] if restored else [])

    def test_whole_cycle(self):
        self.page(early=2)
        code, out, tail = self.run_it()
        self.assertEqual((code, out["status"], out["result"], out["sent"], out["branches"], out["repositoryRestored"]),
                         (0, "ok", "run_confirmed", True, "unchanged", "done"))
        self.assertEqual((out["check"]["isolation"], out["check"]["result"], self.gh()["calls"]), ("ok", "exit0", [True, False]))
        self.assertEqual((len(self.page()["sent"]), tail), (1, "OK\n\n"))
        self.assertEqual(self.git("rev-parse", self.branch, cwd=self.bare), self.plan["commit"])
        # Only the copy was published. The rest of the project never left.
        names = self.git("ls-tree", "-r", "--name-only", self.branch, cwd=self.bare).split()
        self.assertEqual([name for name in names if name.startswith("project/")], ["project/app.py", "project/tests/test_app.py"])
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"]), (2, "already_started"))
        self.assertEqual((self.finish()[0], len(self.page()["sent"])), (0, 1))

    def test_failed_check_and_missing_isolation(self):
        self.page(events=self.events("FLEET_CHECK isolation=ok;result=exit1;seconds=0;bytes=0;tail=eJwDAAAAAAE="))
        code, out, _ = self.run_it()
        self.assertEqual((code, out["check"]["result"], out["repositoryRestored"]), (1, "exit1", "done"))

    def test_isolation_refused_by_the_machine(self):
        self.page(events=self.events("FLEET_CHECK isolation=network;result=not_run"))
        self.assertEqual((self.run_it()[0], self.gh()["archived"]), (1, False))

    def test_nothing_starts_without_this_approval(self):
        code, out, _ = self.run_it("0" * 64)
        self.assertEqual((code, out["reason"]), (2, "approval_mismatch"))
        doc = json.loads((self.out / "run.json").read_text())
        (self.out / "run.json").write_text(json.dumps({**doc, "repository": "owner/other"}))
        self.assertEqual(self.run_it()[1]["reason"], "approval_mismatch")
        self.assertNotIn(self.branch, self.git("branch", cwd=self.bare))
        self.assertNothingSent(restored=False)

    def test_repository_that_cannot_be_used(self):
        for changes, reason in (({"private": False}, "repository_public"), ({"private": True, "archived": True}, "repository_archived")):
            self.gh(**changes)
            code, out, _ = self.run_it()
            self.assertEqual((code, out["reason"], out["sent"], self.gh()["calls"]), (2, reason, False, []))

    def test_refusals_before_the_send_put_it_back(self):
        self.page(email="other@example.invalid")
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"], out["sent"], out["repositoryRestored"]), (2, "account_mismatch", False, "done"))
        self.assertNothingSent(restored=True)
        self.assertEqual(self.finish()[1]["result"], "not_sent")

    def test_archive_that_does_not_happen(self):
        self.gh(refuse=True)
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"], out["repositoryRestored"]), (2, "archive_unconfirmed", "done"))
        self.assertNothingSent(restored=True)

    def test_archive_that_github_only_pretends_to_do(self):
        self.gh(ignore=True)
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"], out["repositoryRestored"]), (2, "archive_unconfirmed", "done"))
        self.assertNothingSent(restored=True)

    def test_repository_left_archived_is_reported_and_can_be_put_back(self):
        self.gh(refuse=False)
        code, out, _ = self.run_it()
        self.assertEqual((code, out["result"], out["repositoryRestored"]), (2, "run_confirmed", "failed"))
        self.gh(refuse=None)
        self.assertEqual(self.start("restore", str(self.out))[1]["repositoryRestored"], "done")
        self.assertFalse(self.gh()["archived"])

    def test_lost_answer_keeps_it_archived_until_the_end_is_known(self):
        self.page(dieAfterClick=True)
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"], out["sent"], out["repositoryRestored"]), (2, "send_unconfirmed", "unknown", "waiting_for_finish"))
        self.assertTrue(self.gh()["archived"])
        self.assertEqual(self.finish()[1]["reason"], "send_unconfirmed")
        run = "import sys; sys.path.insert(0, sys.argv[1]); from fleet_anthropic import commands; commands.run(['session-request'])"
        subprocess.run([sys.executable, "-B", "-c", run, str(TESTS.parent)], env=self.env, check=True, capture_output=True, text=True,
                       input=json.dumps({"version": 1, "action": "bind", "request": self.plan["request"], "session": SESSION}))
        code, out, _ = self.finish()
        self.assertEqual((code, out["result"], out["repositoryRestored"], len(self.page()["sent"])), (0, "run_confirmed", "done", 1))

    def test_turn_that_takes_too_long(self):
        self.page(early=999)
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"], out["repositoryRestored"]), (2, "turn_unfinished", "waiting_for_finish"))
        self.page(early=0)
        self.assertEqual((self.finish()[0], self.gh()["archived"]), (0, False))

    def test_answer_that_needs_a_person(self):
        # The client reports a refusal of a call that is not in the events.
        *rest, last = self.events()
        self.page(events=[*rest, {**last, "payload": sample.end("9")[1]}])
        code, out, _ = self.run_it()
        self.assertEqual((code, out["reason"], out["repositoryRestored"]), (2, "events_disagree", "waiting_for_finish"))

    def test_branch_changed_meanwhile(self):
        self.page(early=999)
        self.run_it()
        self.git("update-ref", "refs/heads/main", self.plan["commit"], cwd=self.bare)
        self.page(early=0)
        code, out, _ = self.finish()
        self.assertEqual((code, out["branches"], out["repositoryRestored"]), (2, "changed", "done"))

    def stopped(self, mode, number):
        self.page(hang=mode)
        proc = self.popen("run", str(self.out), TAB, self.planned["approval"])
        limit = time.monotonic() + 20
        while mode not in self.page().get("runs", []) and time.monotonic() < limit:
            time.sleep(0.1)
        proc.send_signal(number)
        text, _ = proc.communicate(timeout=30)
        self.page(hang=None)
        return json.loads(text) if text else None

    def test_stopped_before_the_send(self):
        out = self.stopped("draft", signal.SIGTERM)
        self.assertEqual((out["reason"], out["sent"], out["repositoryRestored"]), ("interrupted", False, "done"))
        self.assertNothingSent(restored=True)

    def test_killed_before_the_send(self):
        self.assertIsNone(self.stopped("draft", signal.SIGKILL))
        self.assertTrue(self.gh()["archived"])
        code, out, _ = self.finish()
        self.assertEqual((code, out["result"], out["repositoryRestored"]), (2, "not_sent", "done"))
        self.assertNothingSent(restored=True)

    def test_stopped_during_the_send(self):
        out = self.stopped("send", signal.SIGTERM)
        self.assertEqual((out["sent"], out["repositoryRestored"]), ("unknown", "waiting_for_finish"))
        self.assertTrue(self.gh()["archived"])

    def test_plan_changes_nothing_outside(self):
        self.assertEqual(self.git("branch", cwd=self.bare), "* main")
        self.assertEqual((self.gh()["calls"], self.page()["runs"]), ([], []))
        self.assertEqual(self.planned["paths"], ["app.py", "tests/test_app.py"])
        self.assertIsNone(self.planned["dependencies"])
        code, out, _ = self.start("plan", str(self.home / "project"), self.revision, COMMAND, NAME, str(self.home / "three"), "--bun-dependencies", "app.py")
        self.assertEqual((code, out["reason"]), (2, "lock_missing"))
        for bad in (("--without", "x", "app.py"), ("--other", "app.py"), ("--bun-dependencies", "--without")):
            code, out, _ = self.start("plan", str(self.home / "project"), self.revision, COMMAND, NAME, str(self.home / "four"), *bad)
            self.assertEqual((code, out["reason"]), (2, "invalid_request"))
        code, out, _ = self.start("plan", str(self.home / "project"), self.revision, COMMAND, NAME, str(self.home / "two"), ".env")
        self.assertEqual((code, out["reason"], out["where"]), (2, "path_refused", ".env"))


if __name__ == "__main__":
    unittest.main()
