"""Corpus sintético, sem ler credenciais ou diretórios de trabalho reais."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from fixture import NativeFixture


class WorkspaceAdapter(unittest.TestCase):
    def setUp(self):
        self.box = NativeFixture()
        self.addCleanup(self.box.doCleanups)
        self.box.setUp()
        self.home = self.box.home
        self.root = self.box.root
        self.work = self.box.project
        self.private = self.work / "private"
        self.env = dict(HOME=str(self.home), PATH=str(self.home) + os.pathsep + os.environ["PATH"])
        self.box.cli("install", "--apply")
        self.settings = self.home / ".claude/settings.json"
        self.state = self.home / ".local/share/agent-home/claude-catalog"

    def adapter(self, *args, roots=(), ok=True):
        proc = subprocess.run([sys.executable, "-IB", self.root / "bin/workspace_adapter.py", *args],
                              env=self.env, cwd=self.home, text=True, capture_output=True,
                              input=json.dumps(list(map(str, roots))), timeout=8)
        self.assertEqual(proc.returncode == 0, ok, proc.stderr)
        return json.loads(proc.stdout) if ok else proc.stderr

    def claude(self, cwd, *args):
        data = subprocess.check_output([self.root / "bin/agent-home-claude", *args],
                                       cwd=cwd, env=self.env, text=True, timeout=8)
        return json.loads(data)[0]

    def test_project_catalog_is_separate_and_reversible(self):
        original = self.home / ".claude/plugins/installed_plugins.json"
        registry = original.read_bytes()
        user = json.loads(self.settings.read_bytes())
        user["env"] = {"unrelated": "private-value"}
        self.settings.write_text(json.dumps(user))
        sub = self.work / "nested"
        sub.mkdir()
        roots = [sub, self.private, self.home]
        self.assertTrue(self.adapter("catalog", roots=roots))
        self.assertFalse(self.state.exists())
        self.assertTrue(self.adapter("catalog", "--apply", roots=roots))
        self.assertFalse(self.adapter("catalog", roots=roots))
        key = "design@inline"
        entries = json.loads((self.state / "installed_plugins.json").read_bytes())["plugins"][key]
        self.assertEqual([x["projectPath"] for x in entries], [str(self.work), str(sub)])
        self.assertTrue(all(x["scope"] == "project" for x in entries))
        self.assertEqual(original.read_bytes(), registry)
        updated = json.loads(self.settings.read_bytes())
        self.assertTrue(updated["enabledPlugins"].pop(key))
        self.assertEqual(updated, user)
        self.assertFalse(updated["enabledPlugins"]["design@agent-home-local"])
        (self.root / "contexts/work/config.json").unlink()
        self.assertTrue(self.adapter("catalog", "--apply", roots=roots))
        self.assertEqual(json.loads(self.settings.read_bytes()), user)

    def test_own_inline_override_preserved(self):
        settings = json.loads(self.settings.read_bytes())
        settings["enabledPlugins"]["design@inline"] = False
        self.settings.write_text(json.dumps(settings))
        self.adapter("catalog", "--apply", ok=False)
        self.assertEqual(json.loads(self.settings.read_bytes()), settings)

    def test_install_checks_claude_catalog_offline_with_extra_project_roots(self):
        extra = self.work / "nested"
        extra.mkdir()
        self.assertIn("claude", self.box.cli("install", "claude", "--check", ok=False))
        self.assertFalse(self.state.exists())
        self.adapter("catalog", "--apply", roots=[extra])
        self.box.cli("install", "claude", "--check")
        path = self.state / "installed_plugins.json"
        data = json.loads(path.read_bytes())
        del data["plugins"]["agent-home@agent-home-local"]
        path.write_text(json.dumps(data))
        before = path.read_bytes()
        self.assertIn("claude", self.box.cli("install", "claude", "--check", ok=False))
        self.assertEqual(path.read_bytes(), before)
        self.box.cli("install", "codex", "--check")

    def test_claude_and_opencode_inherit_and_exclude(self):
        args = ["--input-format", "stream-json", "--settings", '{"env":{"A":"b"}}']
        self.assertEqual(self.claude(self.work, "--version"), ["--version"])
        for cwd in [self.home, self.private]:
            self.assertEqual(self.claude(cwd, *args), args)
            self.assertEqual(self.adapter("opencode", cwd), [])
        self.assertEqual(self.claude(self.work, *args),
            ["--plugin-dir", str(self.root / "capabilities/plugins/design"), *args])
        skill, = self.adapter("opencode", self.work)
        self.assertEqual(skill["id"], "design:design")
        self.assertTrue(Path(skill["path"]).is_file())
        self.assertTrue(skill["content"])
        self.assertTrue(skill["description"])
        self.assertEqual(list(self.work.iterdir()), [self.private])
        (self.root / "contexts/index.json").write_text("invalid")
        self.assertEqual(self.claude(self.work, *args), args)

    def test_partial_plugin_on_worktree(self):
        self.box.add_tools()
        self.box.config["capabilities"]["plugins"].append("tools")
        self.box.save()
        (self.root / "contexts/work/private/config.json").write_text(json.dumps({
            "capabilities": {"exclude": {"plugins": ["design"], "skills": ["tools:browser"]}}}))
        self.box.cli("install", "--apply")
        tree = self.home / "tree"
        (tree / "private").mkdir(parents=True)
        admin = self.work / ".git/worktrees/tree"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(str(tree / ".git"))
        (tree / ".git").write_text("gitdir: " + str(admin))
        cwd = tree / "private"
        self.assertEqual(self.adapter("opencode", cwd), [])
        cmd = self.claude(cwd, "--input-format=stream-json")
        self.assertEqual(cmd[0], "--plugin-dir")
        self.assertEqual([x.name for x in (Path(cmd[1]) / "skills").iterdir()], ["desktop"])
        self.assertEqual(self.claude(cwd, "--input-format=stream-json"), cmd)
