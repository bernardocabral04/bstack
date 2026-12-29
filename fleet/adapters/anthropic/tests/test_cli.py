import json
import subprocess
import sys
import unittest

from support import ROOT, make_home, request

EXE = ROOT / "fleet-anthropic"


def run(data, home):
    done = subprocess.run([sys.executable, "-I", str(EXE)], input=data, capture_output=True, timeout=60,
                          env={"HOME": str(home), "PATH": "/usr/bin:/bin"})
    return done


class CliTests(unittest.TestCase):
    def test_stdout_is_one_json_object(self):
        home = make_home()
        for data, expected in ((b"not json", ("failed", "invalid_json")),
                               (request("create", provider="openai"), ("failed", "wrong_provider")),
                               (request("lookup"), ("failed", "not_found"))):
            done = run(data, home)
            self.assertEqual(done.returncode, 0)
            self.assertEqual(done.stderr, b"")
            lines = done.stdout.decode().splitlines()
            self.assertEqual(len(lines), 1)
            out = json.loads(lines[0])
            self.assertEqual((out["version"], out["status"], out["reason"]), (1, *expected))

    def test_missing_config_blocks(self):
        import tempfile
        out = json.loads(run(request("lookup"), tempfile.mkdtemp()).stdout)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "config_missing"))


if __name__ == "__main__":
    unittest.main()
