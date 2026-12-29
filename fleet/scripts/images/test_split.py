"""The image recipe must verify both pieces before extracting a single file."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import build
import first_use


class SplitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.dumps({"source.txt": os.urandom(60000).hex()}).encode()
        originals = dict(build.build(cls.raw, "0.2.0-rc27", "a" * 64, "sha256:" + "b" * 64, 200000))
        cls.script, cls.parts = build.split_script(originals["anthropic"])
        cls.other, cls.more = build.split_script(originals["openai"])

    def decode(self, script, parts, ok):
        with tempfile.TemporaryDirectory() as d:
            proc = subprocess.run([sys.executable, "-IB", "-"], cwd=d, capture_output=True, check=False,
                                  env={"PATH": os.environ["PATH"], **parts}, input=build.decoder(script))
            if ok:
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(Path(d, "source.txt").read_text(), json.loads(self.raw)["source.txt"])
            else:
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(os.listdir(d), [])

    def test_roundtrip(self):
        self.assertTrue(self.parts)
        self.assertEqual(self.parts, self.more)
        for script in (self.script, self.other):
            self.assertLessEqual(len(script), 64000)
            self.decode(script, self.parts, True)

    def test_reject_missing_or_wrong_chunk(self):
        self.decode(self.script, {}, False)
        self.decode(self.script, dict(self.parts, FLEET_SRC_00="wrong"), False)

    def test_first_use(self):
        pin = hashlib.sha256(self.script).hexdigest()
        recipe = first_use.render(self.script, pin, "0.2.0-rc27")
        self.assertLessEqual(len(recipe), 64000)
        body = recipe.split(b"cat >install <<'FLEET_EOF'\n", 1)[1].split(b"\nFLEET_EOF\n", 1)[0]
        pins = first_use.first_use_pins(recipe)
        self.assertEqual(pins["installerSha256"], hashlib.sha256(body + b"\n").hexdigest())
        self.assertNotEqual(pins["launcherSha256"], pins["installerSha256"])
        with self.assertRaises(ValueError):
            first_use.first_use_pins(recipe.split(b"cat >launch")[0])
        self.assertIn(b"GOPROXY=off", body)
        self.assertNotIn(b"https://", body)
        self.assertIn(b"\nmkdir /opt/fleet-0.2.0-rc27\n", recipe)
        self.assertIn(b"dest=/opt/fleet-0.2.0-rc27/fleet\n", body)
        self.assertNotIn(b"@@", recipe.replace(body, b""))
        self.decode(body, self.parts, True)
        for script, version in ((self.script + b"\n", "0.2.0-rc27"), (self.script, "0.2.0-rc33"), (self.script, "../x")):
            with self.assertRaises(ValueError):
                first_use.render(script, pin, version)
