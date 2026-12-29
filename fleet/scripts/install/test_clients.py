"""Testes offline do clients.py. O percurso com os clientes reais está em tests/cloud/rc61/agent/rehearse.py."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import clients

LAYOUT = {"root": "plugin/skills", "skills": ["manage"], "harnesses": ["claude", "codex"]}
ROW = {"source": "linked", "available": True, "scope": "global", "skills": {"fleet:manage": None}}


class ClientsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = {"HOME": str(self.home), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        for who in ("AUTHOR", "COMMITTER"):
            env.update({f"GIT_{who}_NAME": "Ensaio", f"GIT_{who}_EMAIL": "ensaio@example.invalid"})
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.m = clients.rollout.Machine()
        self.agents = self.m.agents
        self.git(self.home, "init", "-q", "--bare", "-b", "main", "origem.git")
        self.git(self.home, "clone", "-q", "origem.git", ".agents")
        (self.agents / "bin").mkdir()
        self.answer(None)
        (self.agents / ".gitignore").write_text("skills\n")
        self.commit()
        self.git(self.agents, "push", "-q", "-u", "origin", "HEAD:main")
        self.m.lay.prefix.mkdir(parents=True)

    def git(self, folder, *args):
        subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)

    def commit(self):
        self.git(self.agents, "add", "-A")
        self.git(self.agents, "commit", "-q", "-m", "ensaio")

    def answer(self, row):
        exe = self.agents / "bin/agent-home"
        exe.write_text(f"#!/bin/sh\ncat <<'FIM'\n{json.dumps({'fleet': row})}\nFIM\n")
        exe.chmod(0o700)

    def declare(self, row=ROW):
        plugin = self.agents / "capabilities/plugins/fleet"
        plugin.mkdir(parents=True, exist_ok=True)
        (plugin / "agent-home.json").write_text("{}")
        self.answer(row)
        if not os.path.lexists(plugin / "skills"):
            (plugin / "skills").symlink_to(self.m.lay.current / "plugin/skills")

    def blockers(self):
        return " | ".join(clients.catalog(self.m, LAYOUT))

    def test_catalog_must_be_published_and_applied(self):
        self.assertIn("não declara", self.blockers())
        self.declare()
        self.assertIn("alterações locais", self.blockers())
        self.commit()
        self.assertIn("por publicar", self.blockers())
        self.git(self.agents, "push", "-q")
        self.assertEqual(self.blockers(), "")
        (self.agents / "capabilities/plugins/fleet/skills").unlink()
        self.assertIn("prepare-sync", self.blockers())

    def test_catalog_must_show_the_active_skills_globally(self):
        for change in ({"available": False}, {"scope": None}, {"source": "local"}, {"skills": {}}):
            self.declare(dict(ROW, **change))
            self.assertIn("seleção global", self.blockers(), change)

    def test_remove_only_touches_what_install_recorded(self):
        clients.record(self.m, {"claude"})
        installed, gone = {"claude", "codex"}, []
        with mock.patch.object(self.m, "harness", lambda n: n in installed or None), mock.patch.object(self.m, "active", lambda: None), \
                mock.patch.object(self.m, "harness_remove", lambda n: (gone.append(n), installed.discard(n))), mock.patch.object(clients, "menu", lambda m: []):
            plan = clients.remove(self.m, ["claude", "codex"], False)
            self.assertEqual((plan["steps"], gone), (["claude: retirar"], []))
            self.assertIn("codex", plan["warnings"][0])
            clients.remove(self.m, ["claude", "codex"], True)
        self.assertEqual((gone, clients.owned(self.m)), (["claude"], []))
        self.assertFalse(clients.journal(self.m).exists())

    def test_failure_removes_new_plugins_and_reports_the_state(self):
        state = {"claude": "missing", "codex": "missing"}
        found = {"version": "x", "clients": dict(state), "blockers": [], "warnings": []}

        def add(name):
            state[name] = "current"
            if name == "codex":
                raise clients.Failed("o cliente falhou")
        with mock.patch.object(clients, "inspect", lambda m: (LAYOUT, found)), mock.patch.object(clients, "client", lambda m, n, _: state[n]), \
                mock.patch.object(self.m, "harness_add", add), mock.patch.object(self.m, "harness_remove", lambda n: state.update({n: "missing"})):
            with self.assertRaisesRegex(clients.Failed, "claude missing, codex missing"):
                clients.install(self.m, ["claude", "codex"], True)
        self.assertEqual(clients.owned(self.m), [])


if __name__ == "__main__":
    unittest.main()
