"""RC74. Run the guest with temporary generation state and an unprivileged loopback T3 stand-in."""

import hashlib
import http.server
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

import support  # noqa: F401 (path setup)
from fleet_anthropic import guest


SERVER = """
import http.server, sys
from pathlib import Path
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
with http.server.HTTPServer(("127.0.0.1", int(sys.argv[6])), Handler) as server:
    with Path("starts").open("a") as log:
        log.write("start\\n")
    server.serve_forever()
"""


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.state = home / ".local/share/fleet/lab-1-g1"
        (self.state / "t3/userdata").mkdir(parents=True)
        (self.state / "t3/userdata/environment-id").write_text("env-00000001")
        (self.state / "seal").write_text("a" * 32)
        (self.state / "serve").write_text(SERVER)
        (home / "t3").write_text('#!/bin/sh\nexec python3 "$@"\n')
        (home / "t3").chmod(0o700)
        self.env = {"HOME": str(home), "PATH": f"{home}:/usr/bin:/bin",
                    "CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_REMOTE_SESSION_ID": "cse_test"}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.params = dict(kind="RECOVER", marker="1" * 16, dir="lab-1-g1", port=port, t3="", checks=[],
                           eid="env-00000001", seal="a" * 32, sid=hashlib.sha256(b"cse_test").hexdigest())

    def argv(self, mode, **kwargs):
        params = dict(self.params, mode=mode, **kwargs)
        return [sys.executable, "-I", "-c", guest.GUEST, json.dumps(params)]

    def call(self, mode, **kwargs):
        return subprocess.run(self.argv(mode, **kwargs), env=self.env, timeout=10,
                              capture_output=True, text=True)

    def test_no_start_for_wrong_generation_session_or_environment(self):
        for bad in (dict(seal="b" * 32), dict(seal=""), dict(sid="b" * 64), dict(eid="foreign-env")):
            with self.subTest(bad=bad):
                self.assertEqual(self.call("serve", **bad).returncode, 3)
                self.assertFalse((self.state / "t3.pid").exists())

    @unittest.skipUnless(sys.platform == "linux", "needs Linux process start ticks and TCP ownership")
    def test_recover_once_verify_and_reject_stale_proof(self):
        (self.state / "t3.pid").write_text("23")
        stamp = self.state / "t3.start"
        stamp.write_text("previous-boot 23 456")
        proc = subprocess.Popen(self.argv("serve"), env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def stop():
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=5)
        self.addCleanup(stop)
        result = self.call("recover")
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
        self.assertTrue(result.stdout.endswith(" env-00000001 ok\n"))
        self.assertEqual(self.call("serve").returncode, 0)
        self.assertEqual((self.state / "starts").read_text(), "start\n")
        self.assertEqual(self.call("verify", kind="VERIFY").returncode, 0)
        current = stamp.read_text()
        boot, pid, ticks = current.split()
        self.assertEqual(int(pid), proc.pid)
        for bad in (f"old {pid} {ticks}", f"{boot} {pid} 0"):
            stamp.write_text(bad)
            self.assertTrue(self.call("verify", kind="VERIFY").stdout.endswith(" service_unconfirmed\n"))
        stamp.write_text(current)
        # A foreign HTTP endpoint is insufficient even when the stale files remain.
        stop()
        class Decoy(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
        with http.server.HTTPServer(("127.0.0.1", self.params["port"]), Decoy) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                self.assertTrue(self.call("recover").stdout.endswith(" service_unconfirmed\n"))
                self.assertEqual(self.call("serve").returncode, 0)
                self.assertEqual(stamp.read_text(), current)
            finally:
                server.shutdown()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
