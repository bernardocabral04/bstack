"""Runs the real VM script locally, offline, in a temporary HOME. No network beyond a closed port."""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401  (path setup)

from fleet_anthropic import guest

MARKER = "0123456789abcdef"
PROFILE = "sha256:" + "55" * 32


class GuestScript(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="fleet-guest-")).resolve()
        self.bin = self.home / "bin"
        self.bin.mkdir()
        self.state = self.home / ".local/share/fleet/lab-1-g1"

    def tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)
        return path

    def fleet(self, digest=PROFILE):
        path = self.tool("fleet", "echo '{\"version\":1,\"status\":\"ok\",\"data\":{\"digest\":\"%s\"}}'" % digest)
        return [str(path), hashlib.sha256(path.read_bytes()).hexdigest(), PROFILE]

    def run_guest(self, mode, **params):
        base = {"kind": "VERIFY", "marker": MARKER, "mode": mode, "dir": "lab-1-g1", "port": 1, "t3": "",
                "checks": [], "eid": "", "seal": "", "image": []}
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "CLAUDE_CODE_REMOTE": "true",
               "CLAUDE_CODE_REMOTE_SESSION_ID": "cse_test"}
        done = subprocess.run(["/bin/bash", "-c", guest.command({**base, **params})], capture_output=True,
                              env=env, timeout=60)
        return done.stdout.decode().split()[-1]

    def test_image_check_order(self):
        good = self.fleet()
        self.assertEqual(self.run_guest("verify", image=good), "t3_missing")  # image passed
        self.assertEqual(self.run_guest("verify", image=["/nonexistent/fleet", good[1], PROFILE]), "fleet_missing")
        self.assertEqual(self.run_guest("verify", image=[good[0], "0" * 64, PROFILE]), "fleet_mismatch")
        bad = self.fleet(digest="sha256:" + "00" * 32)
        self.assertEqual(self.run_guest("verify", image=bad), "fleet_profile_mismatch")
        os.symlink(good[0], self.bin / "link")
        self.assertEqual(self.run_guest("verify", image=[str(self.bin / "link"), good[1], PROFILE]),
                         "fleet_missing")

    def test_serve_never_starts_t3_on_a_wrong_image(self):
        self.tool("t3", "touch \"$HOME/started\"")
        good = self.fleet()
        self.assertEqual(subprocess.run(
            ["/bin/bash", "-c", guest.command({"kind": "BOOT", "marker": MARKER, "mode": "serve",
                                               "dir": "lab-1-g1", "port": 1, "t3": "", "checks": [],
                                               "eid": "", "seal": "", "image": [good[0], "0" * 64, PROFILE]})],
            env={"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "CLAUDE_CODE_REMOTE": "true"},
            capture_output=True, timeout=60).returncode, 3)
        self.assertFalse(self.state.exists())

    def test_pinned_launcher_checks_both_files_and_final_binary(self):
        # Map only the fixed /opt prefix into this private test directory.
        with mock.patch.object(guest, "GUEST", guest.GUEST.replace("/opt/fleet-", str(self.home / "fleet-"))):
            root = self.home / "fleet-test"
            root.mkdir()
            binary = self.fleet()
            ready = root / "ready"
            Path(binary[0]).rename(ready)
            script = root / "install"
            script.write_text('mv "$base/ready" "$0"\n')
            launcher = self.tool("fleet", f'base={root}\n. "$base/install"')
            image = [*binary, hashlib.sha256(launcher.read_bytes()).hexdigest(),
                     hashlib.sha256(script.read_bytes()).hexdigest()]
            self.assertEqual(self.run_guest("verify", image=image), "fleet_mismatch")
            self.assertEqual(self.run_guest("boot", image=[*image[:-1], "0" * 64]), "fleet_mismatch")
            self.assertTrue(ready.exists())
            self.assertEqual(self.run_guest("boot", image=image), "t3_missing")
            self.assertFalse(ready.exists())
            self.assertEqual(self.run_guest("boot", image=image), "t3_missing")
            self.assertEqual(self.run_guest("boot", image=[image[0], "1" * 64, *image[2:]]), "fleet_mismatch")

    def test_seal_proves_the_same_state(self):
        self.tool("t3", "exit 0")
        self.assertEqual(self.run_guest("verify", seal="a" * 32), "state_lost")
        self.state.mkdir(parents=True)
        (self.state / "seal").write_text("b" * 32)
        self.assertEqual(self.run_guest("verify", seal="a" * 32), "state_conflict")
        self.assertEqual(self.run_guest("boot", kind="BOOT", seal="a" * 32), "state_conflict")
        (self.state / "t3/userdata").mkdir(parents=True)
        (self.state / "t3/userdata/environment-id").write_text("env-test-0001")
        self.assertEqual(self.run_guest("recover", kind="RECOVER", seal="a" * 32), "state_conflict")

    def test_stop_removes_the_generation_folder_only(self):
        self.state.mkdir(parents=True)
        (self.state / "t3.pid").write_text("not a pid")
        sibling = self.home / ".local/share/fleet/lab-1-g2"
        sibling.mkdir()
        self.assertEqual(self.run_guest("stop", kind="STOP"), "ok")
        self.assertFalse(self.state.exists())
        self.assertTrue(sibling.exists())
        self.assertEqual(self.run_guest("stop", kind="STOP"), "ok")  # idempotent

    def test_symlinked_state_is_refused(self):
        target = self.home / "elsewhere"
        target.mkdir()
        self.state.parent.mkdir(parents=True)
        self.state.symlink_to(target)
        self.assertEqual(self.run_guest("stop", kind="STOP"), "unsafe_state")
        self.assertTrue(target.exists())

    def test_identity_mode_carries_no_state_code(self):
        text = guest.command({"kind": "ID", "marker": MARKER, "mode": "id"})
        self.assertNotIn("rmtree", text)
        self.assertNotIn("execve", text)
        # scripts/live_cloud_pair.py appends its own probe before def t3(): keep these names there.
        head = guest.GUEST.split("def t3():")[0]
        for name in ("def out(", "def http_ok(", "def eid(", "home =", "base =", "import hashlib"):
            self.assertIn(name, head)


if __name__ == "__main__":
    unittest.main()
