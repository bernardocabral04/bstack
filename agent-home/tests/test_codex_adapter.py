"""Contrato de stdio com um Codex fictício. Sem T3, credenciais ou rede."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from fixture import NativeFixture


FAKE = r'''#!/usr/bin/env python3
import json, sys, os
from pathlib import Path
for line in sys.stdin:
    obj = json.loads(line)
    if 'id' not in obj:
        continue
    method = obj.get('method')
    params = obj.get('params', {})
    if method == 'thread/read':
        result = {'thread': {'cwd': str(Path.home() / 'work')}}
    elif method == 'skills/list':
        skills = [{'name':'other:tool','enabled':True,'pluginId':'other@external','interface':{'displayName':'Tool'}}]
        if params.get('labels'):
            skills.append({'name':'example:tdd','pluginId':'example@agent-home-local',
                           'interface':{'displayName':'TDD','shortDescription':'Test'}})
        for opt in sys.argv:
            if opt.startswith('plugins.') and opt.endswith('.enabled=true'):
                key = opt[8:-13]
                name = key.split('@')[0]
                skills.append({'name':name + ':' + name, 'pluginId':key, 'enabled':True})
        result = {'data':[dict(cwd=c, skills=skills) for c in params['cwds']]}
    else:
        result = params
    print(json.dumps({'id':obj['id'],'result':result}), flush=True)
'''


class Adapter(unittest.TestCase):
    def setUp(self):
        self.box = NativeFixture()
        self.addCleanup(self.box.doCleanups)
        self.box.setUp()
        self.box.cli("install", "--apply")
        home = self.box.home
        (home / "codex").write_text(FAKE)
        self.work = str(self.box.project)
        self.private = str(self.box.project / "private")
        self.proc = subprocess.Popen([self.box.root / "bin/agent-home-codex", "app-server"],
            text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=home, env=dict(HOME=str(home), PATH=str(home) + os.pathsep + os.environ["PATH"]))
        self.addCleanup(self.close)

    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=8)
        self.proc.stdout.close()
        logs = self.proc.stderr.read()
        self.proc.stderr.close()
        self.assertNotIn("sensitive-example", logs)
        self.assertEqual(self.proc.returncode, 0, logs)

    def rpc(self, method, **params):
        self.proc.stdin.write(json.dumps(dict(id=0, method=method, params=params)) + "\n")
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        self.assertEqual(reply["id"], 0)
        return reply["result"]

    def test_scoped_discovery_and_resumption(self):
        rows = self.rpc("skills/list", cwds=[self.work, self.private, str(self.box.home)])["data"]
        self.assertEqual([[s["name"] for s in r["skills"]] for r in rows],
            [["other:tool", "design:design"], ["other:tool"], ["other:tool"]])
        original = {"mcp_servers.example": {"header": "sensitive-example"},
                    "skills": {"config": [{"name": "other:tool", "enabled": False}]}}
        key = "plugins.design@agent-home-local.enabled"
        for method in ("thread/start", "thread/resume", "thread/fork"):
            args = {"cwd": self.work} if method == "thread/start" else {"threadId": "test"}
            result = self.rpc(method, **args, config=original)
            self.assertEqual(result["config"], {**original, key: True})
            self.assertEqual(self.rpc(method, cwd=self.private, config=original)["config"], original)
        result = self.rpc("thread/start", cwd=self.work, config={key: False})
        self.assertFalse(result["config"][key])
        self.assertEqual(self.rpc("turn/start", input="sensitive-example"), {"input": "sensitive-example"})

    def test_labels_keep_the_plugin_in_global_and_project(self):
        for row in self.rpc("skills/list", cwds=[self.work, str(self.box.home)], labels=True)["data"]:
            other, example = row["skills"][:2]
            self.assertEqual(other["interface"]["displayName"], "Tool")
            self.assertEqual(example["interface"], {"displayName": "example:tdd", "shortDescription": "Test"})

    def test_worktree_and_fallback(self):
        tree = self.box.home / "tree"
        tree.mkdir()
        admin = self.box.project / ".git/worktrees/tree"
        admin.mkdir(parents=True)
        (admin / "gitdir").write_text(str(tree / ".git"))
        (tree / ".git").write_text("gitdir: " + str(admin))
        self.assertIn("config", self.rpc("thread/start", cwd=str(tree)))
        cache = self.box.home / ".codex/plugins/cache/agent-home-local/design/1.0.0"
        (cache / "unexpected").write_text("sensitive-example")
        self.assertNotIn("config", self.rpc("thread/start", cwd=self.work))
        (self.box.root / "contexts/index.json").write_text("sensitive-example")
        self.assertNotIn("config", self.rpc("thread/start", cwd=self.work))
        self.assertNotIn("config", self.rpc("thread/start"))

    def test_partial_plugin_keeps_namespace_and_excludes_skill(self):
        self.box.add_tools()
        self.box.config["capabilities"]["plugins"].append("tools")
        self.box.save()
        (self.box.root / "contexts/work/private/config.json").write_text(json.dumps({
            "capabilities": {"exclude": {"skills": ["tools:browser"]}}}))
        self.box.cli("install", "--apply")
        config = self.rpc("thread/start", cwd=self.private)["config"]
        market = next(k.split("@")[1].split(".")[0] for k in config if k.startswith("plugins.tools@"))
        self.assertNotEqual(market, "agent-home-local")
        folder = self.box.home / ".codex/plugins/cache" / market / "tools" / self.box.version / "skills"
        self.assertEqual([p.name for p in folder.iterdir()], ["desktop"])
