"""A provider doctor owns its process group. Only the child is stopped on a local timeout."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
FAKE = r"""
import fcntl, json, os, sys, time
from pathlib import Path
root = Path(__file__).parent
if sys.argv[1:] == ["--version"]:
    print("codex-cli 0.177.4")
    raise SystemExit(0)
assert sys.argv[1:] == ["app-server"]
init = json.loads(sys.stdin.readline())
assert init["method"] == "initialize"
print(json.dumps(dict(id=init["id"], result={})), flush=True)
assert json.loads(sys.stdin.readline())["method"] == "initialized"
assert json.loads(sys.stdin.readline())["method"] == "account/read"
with (root / "held").open("w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    ready = root / "pending"
    ready.write_text(json.dumps([os.getpid(), os.getpgrp()]))
    ready.rename(root / "ready")
    # This read is deliberately stuck even after the caller closes stdin.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (root / "release").exists():
        time.sleep(0.01)
"""
LAUNCH = """
import hashlib, platform, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from fleet_openai import enroll, identity, eligibility_native
# Only this disposable interpreter trusts the bytes of the synthetic client.
body = (Path.home() / "vendor/test-native/bin/codex").read_bytes()
eligibility_native.REVIEWED = {("0.177.4", platform.system(), platform.machine()):
                               ("test-native", len(body), hashlib.sha256(body).hexdigest())}
if sys.argv[2] == "timed":
    identity.TIMEOUT = 1.5
code, text = enroll.main(["eligibility"])
print(text)
sys.exit(code)
"""


class Closing(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.home = Path(area.name).resolve()
        client = self.home / "vendor/test-native/bin/codex"
        client.parent.mkdir(mode=0o700, parents=True)
        client.write_text("#!" + sys.executable + " -IB\n" + FAKE)
        client.chmod(0o700)
        self.config = self.home / ".config/fleet/openai.json"
        self.config.parent.mkdir(parents=True)
        dedicated = self.home / "dedicated"
        dedicated.mkdir(mode=0o700)
        target = dict(client="codex-cli", workspace="synthetic-owner", user="synthetic-user",
                      envId="synthetic-owner~asenvcfg_private001", t3Path="/usr/bin/t3", t3Version="0.1.16")
        self.config.write_text(json.dumps(dict(version=1, defaultTarget="lab", targets=dict(lab=target),
            codex=dict(path=str(client), version="0.177.4", home=str(dedicated)))))
        self.config.chmod(0o600)

    def wait_ready(self, process):
        ready = self.home / "vendor/test-native/bin/ready"
        end = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < end and process.poll() is None:
            time.sleep(0.01)
        self.assertTrue(ready.exists(), "Codex double did not enter account/read")
        return json.loads(ready.read_text())

    def wait_closed(self):
        with (self.home / "vendor/test-native/bin/held").open() as lock:
            end = time.monotonic() + 2
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    if time.monotonic() >= end:
                        self.fail("Codex double still holds the account/read lock")
                    time.sleep(0.01)

    def scenario(self, *, timed, own_group):
        args = ["-c", LAUNCH, str(ROOT), "timed" if timed else "cancel"]
        env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", LANG="C.UTF-8", FLEET_CLI_ONLY="1")
        with subprocess.Popen([sys.executable, "-IBS", *args], env=env, cwd=self.home, start_new_session=own_group,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                pid, pgid = self.wait_ready(process)
                self.assertNotEqual(pgid, os.getpgrp())
                if own_group:
                    self.assertEqual(os.getpgid(process.pid), process.pid)
                    self.assertEqual(pgid, process.pid)
                else:
                    self.assertEqual(pgid, pid)
                if not timed:
                    # Mimic the private group in Fleet's Go launcher. Never signal the test runner's group.
                    self.assertTrue(own_group and process.poll() is None and process.pid == pgid)
                    os.killpg(process.pid, signal.SIGKILL)
                out, err = process.communicate(timeout=6)
                self.assertFalse(err)
                if timed:
                    self.assertEqual(process.returncode, 1)
                    report = json.loads(out)
                    self.assertFalse(report["canSend"])
                    self.assertIn("codex_account_unreadable", report["blockers"])
                else:
                    self.assertEqual(process.returncode, -signal.SIGKILL)
                    self.assertFalse(out)
                self.wait_closed()
            finally:
                (self.home / "vendor/test-native/bin/release").touch()
                if process.poll() is None:
                    process.communicate(timeout=5)

    def test_cancellation_reaches_a_client_ignoring_eof(self):
        self.scenario(timed=False, own_group=True)

    def test_timeout_keeps_the_group_leader_alive_to_return_the_report(self):
        self.scenario(timed=True, own_group=True)

    def test_direct_launch_isolates_the_client_from_the_callers_group(self):
        self.scenario(timed=True, own_group=False)
