"""Offline stand-in for the official Claude Code client: a real executable and the VM behind it.

The refusal texts are copied from Anthropic's documentation or from client 2.1.346 run without network.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

from fake_claude import VM
from support import TARGET

VERSION = "2.1.346"
ACCOUNT = "fleet@example.invalid"
ORGANIZATION = "22222222-2222-4222-8222-222222222222"
POOL = "ccpool_test0001"
ORIGIN = "https://github.com/example/fleet-guest.git"

CLIENT = r'''#!%s -I
import hashlib, json, os, re, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent
state = json.loads((here / "state.json").read_text())
args = sys.argv[1:]
text = "" if args in (["--version"], ["auth", "status", "--json"]) else sys.stdin.read()
with open(here / "calls.jsonl", "a") as f:
    f.write(json.dumps({"args": args, "text": text, "env": dict(os.environ), "cwd": os.getcwd()}) + "\n")
def end(code, doc=None, err=""):
    if doc is not None:
        print(json.dumps(doc))
    if err:
        print(err, file=sys.stderr)
    sys.stdout.flush()
    os._exit(code)
if args == ["--version"]:
    end(0, None) if state.get("mute") else (print(state["version"] + " (Claude Code)"), end(0))
if args == ["auth", "status", "--json"]:
    folder = os.environ.get("CLAUDE_CONFIG_DIR", os.environ["HOME"] + "/.claude")
    end(0 if state["auth"].get("loggedIn") else 1, {"configDirectory": folder, **state["auth"]})
if args[0] == "--cloud":  # only a person's terminal runs this form
    end(0)
if args[:2] == ["-p", "/usage"]:  # answered by the client itself, whatever happens to the messages
    if "usage" in state:
        print(json.dumps({"type": "assistant", "usage_report": {"rate_limits": state["usage"]}}))
    end(0)
mode = state.get("mode", "ok")
target = args[2]
if not state["next"]:  # one session per message, for creates that run together
    state["next"] = "session_" + hashlib.sha256(re.search("[0-9a-f]{16}", text)[0].encode()).hexdigest()[:24]
if mode == "slow":
    time.sleep(5)
if mode == "crash":
    os._exit(1)
if mode == "garbage":
    print("not json"); end(0)
if mode.startswith("stderr:"):
    end(1, None, "Error: " + mode[7:])
if args[1] == "--environment":
    if mode.startswith("error:"):
        end(1, {"ok": False, "error": mode[6:]}, "Error: " + mode[6:])
    end(0, {"ok": True, "session_id": state["next"], "title": "t", "url": "https://claude.ai/code/" + state["next"],
            "pool_id": state.get("pool", target)})
if mode.startswith("error:"):
    end(1, {"ok": False, "session_id": target, "error": mode[6:]},
        "Error: failed to send message to cloud session " + target + ": " + mode[6:])
end(0, {"ok": True, "session_id": state.get("other", target), "url": "https://claude.ai/code/" + target})
'''


class FakeClient:
    """Installs the executable under a test HOME. deliver() plays the VM and the operator's receiver."""

    def __init__(self, home):
        self.home = home
        self.bin = home / "client"
        self.replies = home / "replies"
        self.config = home / "claude-work"
        self.checkout = home / "guest-repo"
        for folder in (self.bin, self.replies, self.config, self.checkout):
            folder.mkdir(mode=0o700)
        self.path = self.bin / "claude"
        self.path.write_text(CLIENT % sys.executable)
        self.path.chmod(0o700)
        for args in (["init", "-q", "--template="], ["config", "remote.origin.url", ORIGIN]):
            subprocess.run(["git", *args], cwd=self.checkout, check=True, capture_output=True,
                           env={"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"})
        self.state = {"version": VERSION, "next": "session_" + "A" * 24,
                      "auth": {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                               "email": ACCOUNT, "orgId": ORGANIZATION, "loginExpiresAt": None}}
        self.save()
        self.vms = {}
        self.seen = 0
        self.answer = True

    def save(self, **changes):
        self.state.update(changes)
        (self.bin / "state.json").write_text(json.dumps(self.state))

    def auth(self, **changes):
        self.save(auth={**self.state["auth"], **changes})

    def settings(self, *, create=True):
        cli = {"path": str(self.path), "version": VERSION, "configDir": "~/claude-work", "account": ACCOUNT,
               "organization": ORGANIZATION, "replies": "~/replies"}
        if create:
            cli["create"] = {"environmentId": POOL, "checkout": "~/guest-repo", "origin": ORIGIN, "ref": "main"}
        return cli

    def target(self, **kwargs):
        """Without `create` the target keeps the Chrome labels of the sessions it continues."""
        create = kwargs.get("create", True)
        return {**({} if create else TARGET), "cli": self.settings(**kwargs)}

    def calls(self):
        path = self.bin / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def posts(self):
        return [c for c in self.calls() if c["args"][0] == "-p" and c["args"][1] != "/usage"]

    def reply(self, session, text):
        path = self.replies / f"{session}.txt"
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "w") as f:
            f.write(text)

    def deliver(self):
        """Run in the simulated VM every message not handled yet, if turns are being answered."""
        if not self.answer:
            return
        posts = self.posts()
        for call in posts[self.seen:]:
            session = self.state["next"] if call["args"][1] == "--environment" else call["args"][2]
            vm = self.vms.setdefault(session, VM(session))
            params = json.loads(shlex.split(re.findall(r"python3 -I - ('[^']*')", call["text"])[-1])[0])
            self.reply(session, "```\n" + vm.run(params) + "\n```\n")
        self.seen = len(posts)


def session_hash(session):
    return hashlib.sha256(("cse_" + session.removeprefix("session_")).encode()).hexdigest()
