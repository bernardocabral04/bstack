"""Exercise the actual Python packages with the candidate CLI and an empty HOME."""
import json
import os
from pathlib import Path
import subprocess
import unittest

from test_fleet_install import Base, ROOT, fi, tree


@unittest.skipUnless(os.environ.get("FLEET_TEST_BIN"), "requer a CLI da candidata")
class ProviderDistribution(Base):
    def test_provider_preflight_in_empty_installation(self):
        # No client, account, daemon or network. A missing profile must be
        # detected by the installed adapter even with the real package layout.
        cli = Path(os.environ["FLEET_TEST_BIN"]).resolve(strict=True)
        bundle, digest = fi.build_bundle(ROOT, cli, "0.0.0-provider", self.os, self.arch, self.out)
        layout = self.layout()
        fi.apply_install(layout, bundle, digest, {"launcher": True})
        (self.home / ".config/fleet").mkdir(mode=0o700, parents=True, exist_ok=True)
        env = dict(HOME=str(self.home), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                   FLEET_PROVIDER_PROFILE="not-inherited", FLEET_OPENAI_CONFIG="/unapproved",
                   FLEET_ANTHROPIC_CONFIG="/unapproved", XDG_CONFIG_HOME="/unapproved")
        before = tree(self.home)
        for provider in ("openai", "anthropic"):
            with self.subTest(provider=provider):
                p = subprocess.run([layout.launcher, "doctor", "provider", provider, "--live", "--json"],
                                   cwd=self.home, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
                self.assertEqual(p.stderr, b"")
                self.assertNotIn(str(self.home).encode(), p.stdout)
                self.assertEqual(p.returncode, 3, p.stdout[:300])
                response = json.loads(p.stdout)
                self.assertEqual(response["status"], "blocked")
                self.assertEqual(response["reasons"], [{"machine": "", "code": "provider_ineligible"}])
                data = response["data"]
                self.assertEqual(data["provider"], provider)
                self.assertEqual(data["checks"]["config"], "config_missing")
                self.assertEqual(data["checks"]["client"], "not_checked")
                self.assertEqual(data["modelTurns"], 0)
                self.assertIs(data["browserOpened"], False)
                self.assertIs(data["canSend"], False)
                self.assertEqual(tree(self.home), before)
