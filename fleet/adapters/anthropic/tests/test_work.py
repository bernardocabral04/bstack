import asyncio
from dataclasses import replace
import json
import subprocess
import tempfile
import sys
from pathlib import Path
import unittest

from support import load, make_home, TARGET
from fake_claude import FLEET
from test_actions import Harness, Clock, LIMITS
from fleet_anthropic import guest, work
from fleet_anthropic.actions import Adapter


class Work(Harness):
    def setUp(self):
        super().setUp()
        self.cfg = load(make_home({"targets": {"default": dict(TARGET, image=FLEET,
                                                               firstTask="git-roundtrip-v1")}}))
        result = self.created()
        boot = self.run_action("bootstrap", port=18234, **self.ids(result))
        self.q = dict(version=1, name="lab-1", generation=1, requestId="job", receiptId="a"*64,
                      externalId=result["externalId"], environmentId=boot["environmentId"], bootId=boot["bootId"])

    def call(self, action="submit", **kwargs):
        clock = Clock()
        adapter = Adapter(self.cfg, browser=self.web.factory, ready=self.ready,
                          sleep=clock.sleep, clock=clock, limits=LIMITS)
        q = dict(self.q, action=action)
        if action == "submit":
            q["argv"] = ["git-roundtrip-v1"]
        return asyncio.run(work.compute(adapter, {**q, **kwargs}))

    def test_submit_once(self):
        self.assertEqual(self.call("status")["status"], "uncertain")
        self.assertEqual(self.call()["status"], "succeeded")
        self.assertEqual(self.call()["status"], "succeeded")
        self.assertEqual(self.call("logs")["logs"], "git-roundtrip-v1 " + work.expected(self.q))
        self.assertEqual(self.call(receiptId="b"*64)["reason"], "receipt_mismatch")
        self.assertEqual(self.web.sends, 3)

    def test_block_before_effect(self):
        self.assertEqual(self.call(argv=["git", "help"])["status"], "blocked")
        self.assertEqual(self.call(bootId="0"*8+self.q["bootId"][8:])["status"], "blocked")
        target = replace(self.cfg.target("default"), firstTask="")
        self.cfg = replace(self.cfg, targets={"default": target})
        self.assertEqual(self.call()["reason"], "command_unapproved")
        self.assertEqual(self.web.sends, 2)

    def test_lost_reply(self):
        self.web.respond = False
        self.assertEqual(self.call()["status"], "uncertain")
        self.assertEqual(self.call("status")["status"], "uncertain")
        self.web.complete(next(iter(self.web.sessions.values())))
        self.assertEqual(self.call("status")["status"], "succeeded")
        self.assertEqual(self.web.sends, 3)

    def test_wrong_session_cannot_be_a_success(self):
        self.web.wrong_sid = True
        self.assertEqual(self.call()["status"], "uncertain")
        self.assertEqual(self.call("status")["status"], "uncertain")
        self.assertEqual(self.web.sends, 3)


class GitTask(unittest.TestCase):
    def test_real_git_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            q = dict(receiptId="c"*64, environmentId="env-123456", bootId="b")
            params = dict(sid="session", boot="b", eid=q["environmentId"], receipt=q["receiptId"], seal="a")
            setup = """
import os, json, hashlib, subprocess, tempfile, sys
from pathlib import Path
home = Path(sys.argv[1])
P = json.loads(sys.argv[2])
MODE, sid, boot = "work", "session", "b"
def eid(): return "env-123456"
def sealed(): return "a"
def image(): return "ok"
def http_ok(): return True
"""
            setup += "P.update(kind='WORK',marker='0123456789abcdef')\n"
            output = "def out(" + guest.GUEST.split("def out(", 1)[1].split('if os.environ.get("CLAUDE_CODE_REMOTE")', 1)[0]
            def execute(status):
                result = subprocess.run([sys.executable, "-I", "-c", setup + output + guest.WORK,
                                         tmp, json.dumps(params)], capture_output=True, text=True)
                self.assertEqual(result.returncode, status, result.stderr)
                return result.stdout.split()[-1]
            self.assertEqual(execute(0), work.expected(q))
            self.assertEqual(execute(3), "duplicate")
            self.assertEqual(len(list(Path(tmp).iterdir())), 1)
