import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

CLI = Path(__file__).resolve().parents[1] / "bin/agent-home"


class CleanInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "private"
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"], AGENT_HOME_DIR=str(self.root))
        self.cli("init")

    def cli(self, *args, failure=False):
        data = subprocess.run([CLI, *args], env=self.env, cwd=self.home, text=True, capture_output=True)
        self.assertEqual(data.returncode == 0, not failure, data.stderr)
        return data.stdout

    def test_isolated_repeat(self):
        self.cli("init", failure=True)
        self.cli("install")
        self.assertFalse((self.home / ".codex").exists())
        self.cli("install", "--apply")
        self.assertTrue((self.home / ".codex/AGENTS.md").samefile(self.root / "AGENTS.md"))
        self.cli("install", "--check")
        self.assertIn("up to date", self.cli("install", "--apply"))

    def test_preserve(self):
        path = self.home / ".codex/AGENTS.md"
        path.parent.mkdir()
        path.write_text("custom")
        self.cli("install", "--apply", failure=True)
        self.assertEqual(path.read_text(), "custom")

    def test_hierarchy_and_selection(self):
        d = self.root / "contexts"
        (d / "index.json").write_text('{"org/project":["projects/demo"]}')
        (d / "org/project").mkdir(parents=True)
        (d / "org/context.md").write_text("Shared")
        (d / "org/project/context.md").write_text("Specific")
        self.assertRegex(self.cli("context", "project"), "(?s)Shared.*Specific")
        p = self.root / "capabilities/plugins/example"
        (p / "skills/demo").mkdir(parents=True)
        (p / "skills/demo/SKILL.md").write_text("---\nname: demo\ndescription: Example\n---\nDemo")
        (p / "agent-home.json").write_text('{"skills":{"source":"local","include":["demo"]}}')
        self.cli("plugins", "enable", "example", "--context", "org")
        self.assertIn("example:demo", self.cli("plugins", "load", "--context", "project"))
        self.assertNotIn("example:demo", self.cli("plugins", "load", "--context", "global"))
