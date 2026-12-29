"""The fixed guest actually runs Git. No browser, accounts or network."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401
from fleet_anthropic import guest, receipt


class Receipt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        boot = home / "boot"
        boot.write_text("boot")
        sid = hashlib.sha256(b"session").hexdigest()
        self.job = {
            "version": 1,
            "name": "trial",
            "generation": 1,
            "requestId": "job",
            "environmentId": "env",
            "bootId": "boot",
            "externalId": "ant-" + sid[:32],
        }
        self.q = dict(self.job, receiptId="a" * 64)
        self.s = receipt.Service(
            {
                "job": self.job,
                "session": sid,
                "seal": "seal",
                "admin": "admin",
                "read": "read",
            },
            home,
            boot,
            "session",
        )
        gen = self.s.gen
        (gen / "t3/userdata").mkdir(parents=True)
        (gen / "seal").write_text("seal")
        (gen / "t3/userdata/environment-id").write_text("env")
        self.file = gen / ("work-" + self.q["receiptId"])
        self.req = dict(self.q, action="status")
        self.assertEqual(self.s.query("/bind", "Bearer admin", self.q)[0], 200)

    def test_scoped(self):
        for path, token, body in [
            ("/close", "read", {}),
            ("/ready", "read", {}),
            ("/bind", "read", self.q),
            ("/bind", "admin", self.q),
            ("/receipt", "admin", self.req),
            ("/receipt", "wrong", self.req),
            ("/submit", "read", self.req),
        ]:
            self.assertEqual(self.s.query(path, "Bearer " + token, body), (403, {}))
        for key in (*self.req, "argv"):
            self.assertEqual(
                self.s.query("/receipt", "Bearer read", dict(self.req, **{key: "x"})),
                (403, {}),
            )

    def test_missing_bad_or_stale(self):
        for record in (None, b"", b"{}", b"broken", json.dumps(self.q).encode()):
            if record is not None:
                self.file.write_bytes(record)
                self.file.chmod(0o600)
            with self.assertRaises((ValueError, OSError)):
                self.s.query("/receipt", "Bearer read", self.req)
        self.file.unlink()
        self.file.symlink_to(self.s.boot)
        with self.assertRaises(OSError):
            self.s.query("/receipt", "Bearer read", self.req)

    def test_real_git(self):
        setup = """
import os, json, hashlib, subprocess, tempfile, sys
from pathlib import Path
home = Path(sys.argv[1])
P = json.loads(sys.argv[2])
MODE, sid, boot = "work", P["sid"], "boot"
def eid(): return "env"
def sealed(): return "seal"
def image(): return "ok"
def http_ok(): return True
def out(code, *ignored): sys.exit(0 if code.startswith('git_') else 3)
"""
        params = {
            "sid": self.s.cfg["session"],
            "boot": "boot",
            "eid": "env",
            "receipt": self.q["receiptId"],
            "seal": "seal",
            "request": "job",
            "name": "trial",
            "generation": 1,
        }
        for expected in [0, 3]:
            p = subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    "-c",
                    setup + guest.WORK_RECEIPT,
                    str(self.s.gen),
                    json.dumps(params),
                ],
                check=False,
            )
            self.assertEqual(p.returncode, expected)
        code, result = self.s.query("/receipt", "Bearer read", self.req)
        self.assertEqual(code, 200)
        self.assertEqual(receipt.validate(self.q, result)["exitCode"], 0)
        for change in (
            {"exitCode": False},
            {"proof": "wrong"},
            {"bootId": "old"},
            {"logs": "private"},
        ):
            with self.assertRaises(ValueError):
                receipt.validate(self.q, dict(result, **change))
        for path in [
            self.s.boot,
            self.s.gen / "seal",
            self.s.gen / "t3/userdata/environment-id",
        ]:
            original = path.read_bytes()
            path.write_bytes(b"other")
            with self.assertRaises(ValueError):
                self.s.query("/receipt", "Bearer read", self.req)
            path.write_bytes(original)
        self.assertEqual(self.s.query("/close", "Bearer admin", {})[0], 200)
        self.assertEqual(self.s.query("/receipt", "Bearer read", self.req)[0], 403)
