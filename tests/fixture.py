"""Private HOME with two local plugins and stand-in executables."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class NativeFixture(unittest.TestCase):
    version = "1.0.0"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / ".agents"
        self.project = self.home / "work"
        (self.project / "private").mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / "bin"
        self.env = dict(PATH=str(self.home) + os.pathsep + os.environ["PATH"], HOME=str(self.home))
        subprocess.run([source / "agent-home", "init"], cwd=self.home, env=self.env,
                       check=True, capture_output=True, text=True)
        shutil.copytree(source, self.root / "bin")
        self.config = json.loads((self.root / "config.json").read_bytes())
        self.config["active"] = ["claude", "codex", "opencode", "agy"]
        self.config["capabilities"]["plugins"] = ["agent-home"]
        self.plugin("agent-home", ["project-context"])
        self.plugin("design", ["design"])
        contexts = self.root / "contexts"
        (contexts / "work/private").mkdir(parents=True)
        (contexts / "index.json").write_text('{"work":["work"], "work/private":["work/private"]}')
        (contexts / "work/config.json").write_text('{"capabilities":{"plugins":["design"]}}')
        (contexts / "work/private/config.json").write_text('{"capabilities":{"exclude":{"plugins":["design"]}}}')
        self.save()
        for cli in ("claude", "codex", "opencode"):
            binary = self.home / cli
            binary.write_text("""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
folder = os.environ.get("OPENCODE_CONFIG_DIR")
print(json.dumps([sys.argv[1:], json.loads((Path(folder)/"opencode.json").read_text()) if folder else {}]))
""")
            binary.chmod(0o700)

    def plugin(self, name, skills):
        folder = self.root / "capabilities/plugins" / name
        folder.mkdir()
        (folder / "agent-home.json").write_text(json.dumps({"skills": {"source": "local", "include": skills}}))
        for harness in ("codex", "claude"):
            dest = folder / f".{harness}-plugin"
            dest.mkdir()
            (dest / "plugin.json").write_text(json.dumps({"name": name, "version": self.version}))
        for skill in skills:
            dest = folder / "skills" / skill
            dest.mkdir(parents=True)
            (dest / "SKILL.md").write_text(f"---\nname: {skill}\ndescription: Test skill\n---\nExample\n")

    def add_tools(self):
        self.plugin("tools", ["browser", "desktop"])

    def save(self):
        (self.root / "config.json").write_text(json.dumps(self.config))

    def cli(self, *args, cwd=None, ok=True):
        result = subprocess.run([self.root / "bin/agent-home", *args], env=self.env,
                                cwd=cwd or self.project, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout if ok else result.stderr
