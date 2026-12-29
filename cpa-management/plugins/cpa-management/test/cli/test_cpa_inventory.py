"""Verifica o inventário com contas e pools fictícios."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fictitious

CPA = fictitious.load("cpa-inventory")


class CpaInventory(unittest.TestCase):
    def test_metadata_only_and_repeated_account(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp).resolve()
            data = dict(type="codex", account_id="hidden-id", email="alice@example.org",
                        access_token="secret", refresh_token="secret", plan_type="pro", disabled=True)
            (folder / "test.json").write_text(json.dumps(data))
            config = {"server": {"host": "local", "port": 1234}, "oauth": {"auth-dir": str(folder)},
                      "routing": {"strategy": "round-robin", "session-affinity": True},
                      "api-keys": {"openai-compatibility": [{"name": "openrouter",
                                                            "keys": [{"api-key": "secret"}]}]}}
            identities = {}
            def read(reveal=False):
                return CPA["summarize"](config, folder, "local", 1234, reveal, identities)["providers"]
            providers = read()
            self.assertEqual(providers["openrouter"], {"configuredKeys": 1})
            self.assertEqual(providers["codex"], [dict(email="a…@example.org", disabled=True, identity=1, plan="pro")])
            private = read(True)
            self.assertEqual(private["codex"][0]["email"], data["email"])
            self.assertEqual(private["codex"][0]["identity"], 1)
            for report in (providers, private):
                self.assertNotIn("secret", json.dumps(report))
                self.assertNotIn("hidden-id", json.dumps(report))
            config["server"]["port"] = 1235
            with self.assertRaises(ValueError):
                read()
            config["server"]["port"] = 1234
            config["oauth"]["auth-dir"] = str(folder.parent)
            with self.assertRaises(ValueError):
                read()

    def test_full_addresses_require_one_pool(self):
        with fictitious.home() as root, patch.object(sys, "argv", ["cpa-inventory", "--accounts"]), \
                redirect_stderr(io.StringIO()):
            fictitious.client(root)
            with self.assertRaises(SystemExit) as error:
                CPA["main"]()
            self.assertEqual(error.exception.code, 2)

    def test_partial_failure_keeps_other_pools_private(self):
        def fake(entry, *args):
            if entry["name"] == "work":
                raise ValueError("sensitive source line")
            return {"service": "active"}

        output = io.StringIO()
        with fictitious.home() as root, patch.object(sys, "argv", ["cpa-inventory"]), redirect_stdout(output), \
                patch.dict(CPA["main"].__globals__, pool=fake):
            fictitious.server(root, [fictitious.add_pool(root, "personal", 1234),
                                     fictitious.add_pool(root, "work", 1235)])
            self.assertEqual(CPA["main"](), 2)
        self.assertNotIn("sensitive", output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual(report["incomplete"], ["work"])
        self.assertIn("personal", report["pools"])
