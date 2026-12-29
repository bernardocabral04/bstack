import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/agent-home"


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "my config"
        self.project = self.home / "Projects/demo-site"
        self.project.mkdir(parents=True)
        self.env = dict(HOME=str(self.home), PATH=str(self.home) + os.pathsep + os.environ["PATH"],
                        AGENT_HOME_DIR=str(self.root))
        stub = self.home / "t3"
        stub.write_text("""#!/usr/bin/env python3
from pathlib import Path
import json, sys
if sys.argv[1:] == ['--version']:
    print('t3 v0.1.18')
else:
    (Path.home() / 'called').write_text(json.dumps(sys.argv[1:]))
""")
        stub.chmod(0o700)
        self.cli("init", "--harness", "codex", "--harness", "claude",
                 "--harness", "agy", "--harness", "opencode")
        shutil.copytree(ROOT / "examples/demo", self.root, dirs_exist_ok=True)

    def cli(self, *args, ok=True, cwd=None):
        p = subprocess.run([CLI, *args], env=self.env, cwd=cwd or self.project,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p.stdout if ok else p.stderr

    def test_demo_preview_apply_check_and_repeat(self):
        preview = self.cli("t3", "--add-project")
        for key in ["agent-home-codex", "agent-home-claude", "t3/agy", "OPENCODE_CONFIG_CONTENT"]:
            self.assertIn(key, preview)
        for directory in [".codex", ".gemini", ".claude", ".config", "called"]:
            self.assertFalse((self.home / directory).exists())
        self.cli("t3", "--check", ok=False)
        self.cli("t3", "--apply")
        self.cli("t3", "--check")
        self.assertFalse((self.home / "called").exists())
        self.assertFalse((self.home / ".agents").exists())
        self.assertIn("product names", self.cli("context"))
        self.assertIn("landing pages", self.cli("context"))
        self.assertIn("editorial:proofread", json.loads(self.cli("capabilities"))["enabled"]["skills"])
        self.assertNotIn("editorial", self.cli("plugins", "load", cwd=self.home))
        self.assertIn("editorial:proofread", self.cli("plugins", "load"))
        self.assertEqual(list(self.project.iterdir()), [])
        def snapshot():
            return {p: p.lstat().st_mtime_ns for p in self.home.rglob("*") if not p.is_dir()}
        before = snapshot()
        self.cli("t3", "--apply")
        self.assertEqual(before, snapshot())
        self.cli("t3", "--add-project", "--apply")
        self.assertEqual(json.loads((self.home / "called").read_bytes()),
                         ["project", "add", str(self.root), "--title", "Agent Home"])

    def test_missing_t3_blocks_writes(self):
        (self.home / "t3").write_text("#!/bin/sh\nexit 1\n")
        self.cli("t3", "--apply", "--add-project", ok=False)
        self.assertFalse((self.home / ".codex").exists())

    def test_existing_rules_block_registration(self):
        path = self.home / ".codex/AGENTS.md"
        path.parent.mkdir()
        path.write_text("custom")
        self.cli("t3", "--apply", "--add-project", ok=False)
        self.assertFalse((self.home / "called").exists())
        self.assertEqual(path.read_text(), "custom")

    def test_unknown_scope_does_not_fall_back_to_global(self):
        self.cli("capabilities", "--context", "missing", ok=False)
        self.cli("plugins", "enable", "editorial", "--context", "missing", ok=False)
        self.assertNotIn("editorial", self.cli("plugins", "load", cwd=self.home))
