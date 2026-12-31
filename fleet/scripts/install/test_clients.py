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
        env.update(CLAUDE_CONFIG_DIR=str(self.home/".claude"), CODEX_HOME=str(self.home/".codex"))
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

    def answer(self, row, loaded=True):
        exe = self.agents / "bin/agent-home"
        path = self.agents / "capabilities/plugins/fleet/skills/manage/SKILL.md"
        line = f"fleet:manage · {path}" if loaded else ""
        exe.write_text(f"""#!/bin/sh
if [ "$2" = load ]; then
    echo '{line}'
    exit 0
fi
cat <<'FIM'
{json.dumps({'fleet': row})}
FIM
""")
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

    def test_status_ignores_only_unrelated_edits_and_never_relaxes_install(self):
        self.declare()
        self.commit()
        self.git(self.agents, "push", "-q")
        (self.agents / "bin/doctor.py").write_text("raise SystemExit(1)")
        warnings = []
        self.assertEqual(clients.catalog(self.m, LAYOUT, diagnostic=warnings), [])
        self.assertIn("instalação", warnings[0])
        self.assertIn("alterações locais", self.blockers())
        (self.agents / "bin/plugins.py").write_text("changed")
        self.git(self.agents, "add", "bin/plugins.py")
        self.assertIn("alterações locais", clients.catalog(self.m, LAYOUT, diagnostic=[])[0])

    def test_unpublished_catalog_still_blocks_diagnostic(self):
        self.declare()
        self.commit()
        (self.agents / "bin/bootstrap.py").touch()
        self.assertIn("por publicar", " ".join(clients.catalog(self.m, LAYOUT, diagnostic=[])))

    def test_existing_menu_requires_the_published_modules_and_exact_link(self):
        self.m.own = True  # Exerce a verificação de publicação no repositório descartável.
        self.declare()
        plugin = self.agents / "capabilities/plugins/fleet"
        spec = dict(source="linked", include=["manage"], path=".local/opt/fleet/current/plugin/skills")
        (plugin / "agent-home.json").write_text(json.dumps(dict(skills=spec)))
        for name in ("installation", "native_plugins", "plugins", "plugin_runtime", "skill_sources",
                     "capabilities", "context_paths", "workspace_adapter", "plugin_admin"):
            (self.agents / f"bin/{name}.py").touch()
        for name in ("config.json", "skills-lock.json"):
            (self.agents / name).write_text("{}")
        self.commit()
        with self.assertRaisesRegex(clients.Failed, "publicada"):
            clients.rollout.menu_adapter(self.m)
        self.git(self.agents, "push", "-q")
        (self.agents / "bin/bootstrap.mjs").write_text("unrelated")
        clients.rollout.menu_adapter(self.m)
        self.assertIn("alterações locais", self.blockers())
        module = self.agents / "bin/plugin_runtime.py"
        module.write_text("changed")
        with self.assertRaisesRegex(clients.Failed, "publicada"):
            clients.rollout.menu_adapter(self.m)
        self.git(self.agents, "update-index", "--skip-worktree", "bin/plugin_runtime.py")
        with self.assertRaisesRegex(clients.Failed, "publicada"):
            clients.rollout.menu_adapter(self.m)
        module.write_text("")
        self.git(self.agents, "update-index", "--no-skip-worktree", "bin/plugin_runtime.py")
        (plugin / "skills").unlink()
        (plugin / "skills").symlink_to(self.home / "other")
        with self.assertRaisesRegex(clients.Failed, "ligação"):
            clients.rollout.menu_adapter(self.m)

    def test_catalog_must_show_the_active_skills_globally(self):
        for change in ({"available": False}, {"scope": None}, {"source": "local"}, {"skills": {}}):
            self.declare(dict(ROW, **change))
            self.assertIn("seleção global", self.blockers(), change)

    def test_visible_plugin_missing_at_startup(self):
        self.declare()
        self.answer(ROW, loaded=False)
        self.assertIn("plugins load", self.blockers())

    def test_t3_menu_must_point_to_current_claude_installation(self):
        index = self.home / ".local/share/agent-home/claude-catalog/installed_plugins.json"
        index.parent.mkdir(parents=True)
        path = self.home / ".claude/plugins/cache/fleet/fleet/new"
        row = dict(scope="user", installPath=str(path))
        with mock.patch.object(self.m, "harness", return_value={"copy": path / "skills"}):
            self.assertIsNone(clients.claude_menu_matches(self.m))
            for entries in ([], [row, row], [dict(row, scope="project")], [dict(row, installPath=str(path.parent / "old"))], [row]):
                data = {"fleet@fleet": entries, "other@other": []}
                index.write_text(json.dumps(dict(version=2, plugins=data)))
                self.assertEqual(clients.claude_menu_matches(self.m), entries == [row])
            index.rename(index.with_suffix(".other"))
            index.symlink_to(index.with_suffix(".other"))
            self.assertFalse(clients.claude_menu_matches(self.m))

    def test_status_distinguishes_stale_menu_from_stale_native_plugin(self):
        status = mock.Mock(cmd="status", harness=["claude"])
        report = dict(clients={"claude": "current"}, blockers=[], warnings=[])
        with mock.patch.object(clients, "inspect", return_value=(LAYOUT, report)), \
                mock.patch.object(clients, "menu", return_value=[]), \
                mock.patch.object(clients, "claude_menu_matches", return_value=False):
            out, code = clients.here(status)
        self.assertEqual(code, 5)
        self.assertIn("catálogo do T3", out["blockers"][0])
        self.assertEqual(out["clients"]["claude"], "current")

    def plugin_lab(self):
        def patch(target, name, replacement):
            item = mock.patch.object(target, name, replacement)
            item.start()
            self.addCleanup(item.stop)

        active = self.m.lay.versions/"1.0-linux-amd64"
        active.mkdir(parents=True)
        self.m.lay.current.symlink_to(active)
        (active/"manifest.json").write_text(json.dumps(dict(version="1.0", os="linux", arch="amd64")))
        source = active/LAYOUT["root"]
        (source/"manage").mkdir(parents=True)
        (source/"manage/SKILL.md").write_text("installed skill")
        self.plugins, self.sources, self.calls = {}, {}, []

        def add(name):
            self.calls.append((name, "add"))
            cache = self.home/f".{name}/plugins/cache/fleet/fleet/1.0/skills"
            clients.shutil.copytree(source, cache)
            self.sources[name] = str(active)
            self.plugins[name] = dict(enabled=True, source=str(active), copy=cache)

        def command(name, *args):
            if args == (clients.rollout.HARNESSES[name]["remove"], "fleet@fleet"):
                self.calls.append((name, "remove"))
                clients.shutil.rmtree(self.plugins.pop(name)["copy"])
            else:
                self.assertEqual(args, ("marketplace", "remove", "fleet"))
                self.calls.append((name, "marketplace"))
                self.sources.pop(name)

        def inspect(m):
            states = {n: clients.client(m, n, LAYOUT) for n in clients.rollout.HARNESSES}
            return LAYOUT, dict(version=active.name, clients=states, blockers=[], warnings=[])

        patch(clients, "inspect", inspect)
        patch(clients, "catalog", lambda *args: [])
        patch(clients, "menu", lambda m: [])
        patch(clients, "marketplace", lambda m, n: self.sources.get(n))
        patch(clients.shutil, "which", lambda n: n)
        patch(self.m, "harness", self.plugins.get)
        patch(self.m, "harness_add", add)
        patch(self.m, "harness_do", command)

    def test_remove_only_touches_what_install_recorded(self):
        self.plugin_lab()
        self.m.harness_add("codex")
        clients.install(self.m, ["claude", "codex"], True)
        self.calls.clear()
        plan = clients.remove(self.m, ["claude", "codex"], False)
        self.assertEqual((plan["steps"], self.calls), (["claude: retirar"], []))
        self.assertIn("codex", plan["warnings"][0])
        clients.remove(self.m, ["claude", "codex"], True)
        self.assertEqual(self.calls, [("claude", "remove"), ("claude", "marketplace")])
        self.assertEqual(list(self.plugins), ["codex"])
        self.assertFalse(clients.journal(self.m).exists())

    def test_failure_removes_new_plugins_and_reports_the_state(self):
        self.plugin_lab()
        original = self.m.harness_add

        def add(name):
            original(name)
            if name == "codex":
                raise clients.Failed("o cliente falhou")

        with mock.patch.object(self.m, "harness_add", add):
            with self.assertRaisesRegex(clients.Failed, "claude missing, codex missing"):
                clients.install(self.m, ["claude", "codex"], True)
        self.assertEqual(clients.owned(self.m), [])
        self.assertEqual(self.plugins, {})
        self.assertEqual(self.sources, {})

    def test_changed_plugin_blocks_both_removals(self):
        self.plugin_lab()
        names = ["claude", "codex"]
        clients.install(self.m, names, True)
        original = clients.journal(self.m).read_bytes()
        self.calls.clear()
        for change in ({"enabled": False}, {"source": "/other"}, {"copy": self.home/"different"}, {}):
            with self.subTest(change=change), mock.patch.dict(self.plugins["codex"], change):
                if not change:
                    (self.plugins["codex"]["copy"]/"manage/SKILL.md").write_text("changed")
                for apply in (False, True):
                    self.assertTrue(clients.remove(self.m, names, apply)["blockers"])
                    self.assertEqual(self.calls, [])
                    self.assertEqual(clients.journal(self.m).read_bytes(), original)
        self.assertTrue(clients.install(self.m, ["codex"], True)["blockers"])
        self.assertEqual(self.calls, [])

    def test_legacy_or_unsafe_owner_does_not_authorise_removal(self):
        self.plugin_lab()
        self.m.harness_add("codex")
        self.calls.clear()
        path = clients.journal(self.m)
        path.write_text('{"format": 1, "installed": ["codex"]}')
        path.chmod(0o600)
        self.assertIn("antigo", clients.remove(self.m, ["codex"], True)["blockers"][0])
        for bad in ('{"format": 2, "copies": {"codex": {}}}', '{"format":1,"installed":[],"installed":["codex"]}'):
            path.write_text(bad)
            with self.assertRaises(clients.Refused):
                clients.remove(self.m, ["codex"], True)
        path.rename(path.with_suffix(".other"))
        path.symlink_to(path.with_suffix(".other"))
        with self.assertRaises(clients.Refused):
            clients.remove(self.m, ["codex"], True)
        self.assertEqual(self.calls, [])

    def test_resume_from_install_and_partial_removal(self):
        self.plugin_lab()
        with mock.patch.object(clients.rollout, "checkpoint", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                clients.install(self.m, ["codex"], True)
            self.assertEqual(clients.owners(self.m)["codex"]["phase"], "adding")
            self.assertTrue(clients.install(self.m, ["codex"], True)["blockers"])
            with self.assertRaises(KeyboardInterrupt):
                clients.remove(self.m, ["codex"], True)
        self.assertEqual(clients.owners(self.m)["codex"]["phase"], "removing")
        with mock.patch.dict(self.sources, {"codex": "/other"}):
            self.assertTrue(clients.remove(self.m, ["codex"], True)["blockers"])
        self.assertFalse(clients.remove(self.m, ["codex"], True)["blockers"])
        self.assertEqual(self.calls, [("codex", "add"), ("codex", "remove"), ("codex", "marketplace")])
        self.assertFalse(clients.journal(self.m).exists())

    def test_marketplace_only_is_not_a_missing_plugin(self):
        self.plugin_lab()
        self.sources["codex"] = str(self.m.active())
        self.assertTrue(clients.install(self.m, ["codex"], True)["blockers"])
        self.assertFalse(clients.remove(self.m, ["codex"], True)["steps"])
        self.assertEqual(self.calls, [])
        self.assertFalse(clients.journal(self.m).exists())

    def test_automatic_cleanup_preserves_changed_plugin(self):
        self.plugin_lab()
        add = self.m.harness_add

        def stop(name):
            add(name)
            self.plugins[name]["enabled"] = False
            raise clients.Failed("corte depois da edição")

        with mock.patch.object(self.m, "harness_add", stop), self.assertRaises(clients.Failed):
            clients.install(self.m, ["codex"], True)
        self.assertEqual(self.calls, [("codex", "add")])
        self.assertEqual(clients.owned(self.m), ["codex"])
        self.assertTrue(clients.remove(self.m, ["codex"], True)["blockers"])
        self.assertEqual(self.calls, [("codex", "add")])


    def test_refuse_redirected_client_profile_and_configuration(self):
        self.plugin_lab()
        names = ["claude", "codex"]
        clients.install(self.m, names, True)
        self.calls.clear()
        for var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            with mock.patch.dict(os.environ, {var: str(self.home/"other")}):
                for command in (clients.install, clients.remove):
                    with self.assertRaisesRegex(clients.Refused, var):
                        command(self.m, names, True)
        for rel in (".claude/settings.json", ".codex/config.toml"):
            path = self.home/rel
            path.symlink_to(self.home/"other")
            with self.assertRaisesRegex(clients.Refused, "redirecionada"):
                clients.remove(self.m, names, True)
            path.unlink()
        self.assertEqual(self.calls, [])

    def test_ambiguous_config_or_plugin_in_another_scope_blocks_removal(self):
        self.plugin_lab()
        names = ["claude", "codex"]
        clients.install(self.m, names, True)
        self.calls.clear()
        plugin = self.home/".claude/plugins/installed_plugins.json"
        row = dict(scope="user", version="1.0", installPath=str(self.plugins["claude"]["copy"].parent))
        for rows in ([row, row], [dict(row, scope="project")], [dict(row, projectPath="/other")]):
            plugin.write_text(json.dumps(dict(version=2, plugins={"fleet@fleet": rows})))
            with self.assertRaisesRegex(clients.Refused, "ambíguo"):
                clients.remove(self.m, names, True)
        plugin.write_text(json.dumps(dict(version=2, plugins={"fleet@fleet": [row]})))
        (self.home/".codex/config.toml").write_text('[marketplaces.fleet]\n[marketplaces.fleet]\n')
        with self.assertRaisesRegex(clients.Refused, "ambíguo"):
            clients.remove(self.m, names, True)
        self.assertEqual(self.calls, [])

    def test_reappearing_plugin_does_not_repeat_interrupted_removal(self):
        self.plugin_lab()
        clients.install(self.m, ["codex"], True)
        with mock.patch.object(clients.rollout, "checkpoint", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                clients.remove(self.m, ["codex"], True)
        self.m.harness_add("codex")
        self.calls.clear()
        self.assertTrue(clients.remove(self.m, ["codex"], True)["blockers"])
        self.assertEqual(self.calls, [])
        self.assertEqual(clients.owners(self.m)["codex"]["phase"], "removing")

    def test_symlink_with_the_same_contents_cannot_replace_the_skill(self):
        self.plugin_lab()
        clients.install(self.m, ["codex"], True)
        skill = self.plugins["codex"]["copy"]/"manage/SKILL.md"
        skill.rename(self.home/"other")
        skill.symlink_to(self.home/"other")
        self.calls.clear()
        self.assertTrue(clients.remove(self.m, ["codex"], True)["blockers"])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
