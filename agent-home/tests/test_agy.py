"""Contrato do adaptador Agy com um perfil ACP sintético e sem autenticação."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from fixture import NativeFixture


class Antigravity(unittest.TestCase):
    def setUp(self):
        self.box = NativeFixture()
        self.addCleanup(self.box.doCleanups)
        self.box.setUp()
        self.home = self.box.home
        self.root = self.box.root
        self.project = self.box.project
        self.env = dict(HOME=str(self.home), PATH=os.environ["PATH"])
        self.index = self.home / ".gemini/config/skills.json"
        self.base = self.home / "t3"
        (self.base / "antigravity-acp").mkdir(parents=True)
        (self.base / "config").mkdir()
        (self.base / "config/local").write_text("preserved")
        binary = self.home / ".local/bin/agy"
        binary.parent.mkdir(parents=True)
        binary.write_text("""#!/usr/bin/env python3
import json, sys, os
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("1.5.30")
    sys.exit()
base = Path(sys.argv[sys.argv.index("--gemini-dir") + 1])
assert os.environ["GEMINI_HOME"] == str(base)
assert (base / "config/local").read_text() == "preserved"
assert (base / "antigravity-acp").samefile(Path.home() / "t3/antigravity-acp")
data = json.loads((base / "config/skills.json").read_bytes())
skills = [p for item in data["entries"] for p in Path(item["path"]).glob("*/SKILL.md")]
assert all("name: " + p.parent.name in p.read_text() for p in skills)
print(json.dumps([str(base), [p.parent.name for p in skills]]))
""")
        binary.chmod(0o700)

    def publish(self, apply=False, ok=True):
        result = subprocess.run([sys.executable, "-IB", self.root / "bin/agy_adapter.py", "catalog",
                                 *(["--apply"] if apply else [])], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        if ok:
            return json.loads(result.stdout)

    def session(self, cwd):
        output = subprocess.check_output([self.root / "bin/t3/agy", "acp", "--gemini-dir",
            self.base, "--app-data-dir", "antigravity-acp"], cwd=cwd,
            env=dict(self.env, GEMINI_HOME=str(self.base)), text=True)
        path, skills = json.loads(output)
        self.assertFalse(Path(path).exists())
        self.assertEqual(len(skills), len(set(skills)))
        return set(skills)

    def test_global_catalog_and_scoped_session(self):
        self.assertEqual(self.box.cli("run", "agy", "--version").strip(), "1.5.30")
        self.assertTrue(self.publish())
        self.assertFalse(self.index.exists())
        self.assertTrue(self.publish(True))
        self.assertFalse(self.publish())
        (self.base / "config/skills.json").symlink_to(self.index)
        data = json.loads(self.index.read_bytes())
        common = {p.parent.name for entry in data["entries"] for p in Path(entry["path"]).glob("*/SKILL.md")}
        self.assertEqual(common, {"agent-home:project-context"})
        self.assertEqual(self.session(self.project), common | {"design:design"})
        self.assertEqual(self.session(self.home), common)
        self.assertEqual(self.session(self.project / "private"), common)
        self.assertEqual(list(self.project.iterdir()), [self.project / "private"])
        self.assertFalse(self.publish())

    def test_linked_skill_is_opt_in_for_non_native_adapters(self):
        manifest = self.root / "capabilities/plugins/external-kit"
        manifest.mkdir()
        (manifest / "agent-home.json").write_text(json.dumps({
            "skills": {"source": "linked", "path": "external/skills", "include": ["manage"]}}))
        self.box.config["capabilities"]["plugins"].append("external-kit")
        self.box.save()
        self.assertNotIn("external-kit:manage", self.box.cli("plugins", "load"))
        for name in ("manage", "extra"):
            folder = self.home / "external/skills" / name
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test\n---\nContent\n")
        self.box.cli("install", "--apply")
        self.assertIn("external-kit:manage", self.box.cli("plugins", "load"))
        self.assertNotIn("external-kit:extra", self.box.cli("plugins", "load"))
        self.assertTrue(self.publish(True))
        self.assertFalse(self.publish())
        self.box.cli("install", "agy", "--check")
        self.assertEqual(self.session(self.home), {"external-kit:manage", "agent-home:project-context"})
        rows = subprocess.check_output([sys.executable, "-IB", self.root / "bin/workspace_adapter.py",
            "opencode", self.home], env=self.env)
        self.assertEqual([r["id"] for r in json.loads(rows)], ["external-kit:manage"])
        for harness in ("claude", "codex"):
            self.assertNotIn("external-kit", json.loads((self.root / f".local/native-{harness}.json").read_bytes()))
        (self.home / "external").rename(self.home / "removed")
        self.box.cli("install", "--apply")
        self.assertNotIn("external-kit:manage", self.box.cli("plugins", "load"))

    def test_unmanaged_manifest_preserved(self):
        self.index.parent.mkdir(parents=True)
        self.index.write_text('{"entries":[]}')
        self.publish(True, ok=False)
        self.assertEqual(self.index.read_text(), '{"entries":[]}')
        self.assertFalse((self.home / ".local/share/agent-home/agy").exists())

    def test_install_checks_stale_agy_view_without_republishing(self):
        self.box.cli("install", "--apply")
        self.assertIn("agy", self.box.cli("install", "agy", "--check", ok=False))
        self.assertFalse(self.index.exists())
        self.publish(True)
        self.box.cli("install", "agy", "--check")
        old = self.index.readlink()
        path = self.root / "capabilities/plugins/agent-home/skills/project-context/SKILL.md"
        path.write_text(path.read_text() + "\nAtualização.\n")
        self.box.cli("install", "--apply")
        error = self.box.cli("install", "--check", ok=False)
        self.assertIn("agy", error)
        self.assertIn("claude", error)
        self.assertEqual(self.index.readlink(), old)
        self.publish(True)
        self.box.cli("install", "agy", "--check")

    def test_worktree_and_partial_selection(self):
        tree = self.home / "worktree"
        tree.mkdir()
        admin = self.project / ".git/worktrees/mock"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(str(tree / ".git"))
        (tree / ".git").write_text("gitdir: " + str(admin))
        self.assertIn("design:design", self.session(tree))
        self.box.config["capabilities"]["plugins"].append("design")
        self.box.save()
        self.assertTrue(self.publish(True))
        self.assertNotIn("design", self.index.read_text())
        self.assertIn("design:design", self.session(self.home))
        self.assertNotIn("design:design", self.session(self.project / "private"))
