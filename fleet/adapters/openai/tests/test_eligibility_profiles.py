"""Profile selection for the eligibility command only, with no executable or credential."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_openai import eligibility, enroll
from fleet_openai.protocol import Outcome


class Profiles(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.root = self.home / ".config/fleet"
        self.root.mkdir(parents=True, mode=0o700)
        self.default = self.root / "openai.json"
        self.named = self.root / "openai-lab.json"
        self.override = self.home / "other/fleet/openai.json"
        self.override.parent.mkdir(mode=0o700, parents=True)
        for path, owner in ((self.default, "default-owner"), (self.override, "override-owner"), (self.named, "named-owner")):
            dedicated = self.home / owner
            dedicated.mkdir(mode=0o700)
            target = dict(user="synthetic-user", workspace=owner, client="codex-cli", t3Version="0.1.16",
                          envId=owner + "~asenvcfg_synthetic98765", t3Path="/usr/bin/t3")
            codex = dict(path="/opt/unused/codex", version="0.177.4", home=str(dedicated))
            path.write_text(json.dumps(dict(version=1, defaultTarget="lab", targets=dict(lab=target), codex=codex)))
            path.chmod(0o600)
        env = patch.dict(os.environ, dict(HOME=str(self.home), FLEET_CLI_ONLY="1"), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def rejected(self, why):
        with patch("subprocess.Popen", side_effect=AssertionError) as start:
            code, raw = enroll.main(["eligibility"])
        self.assertEqual(code, 1)
        result = json.loads(raw)
        self.assertEqual(result["checks"]["config"], why)
        self.assertFalse(result["canSend"])
        self.assertEqual(result["checks"]["client"], "not_checked")
        start.assert_not_called()
        self.assertNotIn(str(self.home), raw)

    def test_existing_default_and_overrides_are_only_for_unnamed_selection(self):
        self.assertEqual(eligibility.settings("")[2]["workspace"], "default-owner")
        os.environ["XDG_CONFIG_HOME"] = str(self.home / "other")
        self.assertEqual(eligibility.settings("")[2]["workspace"], "override-owner")
        os.environ.update(FLEET_OPENAI_CONFIG=str(self.override), FLEET_PROVIDER_PROFILE="lab")
        self.assertEqual(eligibility.settings("")[2]["workspace"], "named-owner")
        for value in ("0", "a" * 32, "lab-2"):
            os.environ["FLEET_PROVIDER_PROFILE"] = value
            (self.root / ("openai-" + value + ".json")).write_bytes(self.named.read_bytes())
            (self.root / ("openai-" + value + ".json")).chmod(0o600)
            self.assertEqual(eligibility.settings("lab")[2]["workspace"], "named-owner")

    def test_named_missing_and_invalid_profile_never_fall_back(self):
        os.environ.update(FLEET_OPENAI_CONFIG=str(self.override), FLEET_PROVIDER_PROFILE="missing")
        self.rejected("config_missing")
        for value in ("", "a" * 33, "--live", "LAB", "a/b", "lab.json", "a_b", "..", "lab\n"):
            with self.subTest(value=value):
                os.environ["FLEET_PROVIDER_PROFILE"] = value
                self.rejected("config_invalid")

    def test_insecure_profile_links_and_directory_links_are_rejected(self):
        os.environ["FLEET_PROVIDER_PROFILE"] = "lab"
        self.named.chmod(0o640)
        self.rejected("config_insecure")
        self.named.unlink()
        self.named.symlink_to(self.default)
        self.rejected("config_location")
        self.named.unlink()
        os.link(self.default, self.named)
        self.rejected("config_insecure")
        self.named.unlink()
        moved = self.root.with_name("moved")
        self.root.rename(moved)
        self.root.symlink_to(moved)
        self.rejected("config_location")

    def test_same_bytes_are_bound_to_the_initial_file_and_profile(self):
        os.environ["FLEET_PROVIDER_PROFILE"] = "lab"
        original = eligibility.settings("")
        next_file = self.named.with_name("openai-next.json")
        next_file.write_bytes(self.named.read_bytes())
        next_file.chmod(0o600)
        os.environ["FLEET_PROVIDER_PROFILE"] = "next"
        self.assertNotEqual(eligibility.settings(""), original)
        os.environ["FLEET_PROVIDER_PROFILE"] = "lab"
        os.replace(next_file, self.named)
        self.assertNotEqual(eligibility.settings(""), original)
        self.named.unlink()
        with self.assertRaises(Outcome) as error:
            eligibility.settings("")
        self.assertEqual(error.exception.reason, "config_missing")
