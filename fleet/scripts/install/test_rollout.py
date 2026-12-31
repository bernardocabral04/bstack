"""Testes offline da ativação conjunta. HOME temporário, CLI sintética, sem serviço nem clientes reais.

python3 -B -m unittest discover -s scripts/install -p test_rollout.py -v
"""

import ast
import contextlib
import fcntl
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

import test_fleet_install as base

ROOT = base.ROOT


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


rollout = module("rollout", base.HERE / "rollout.py")
prove = module("prove", ROOT / "tests/cloud/rc56/distribution/prove.py")
fi = rollout.fi


def skill(version, **options):
    """A skill de laboratório com o nome da que o pacote traz, para a substituir em vez de se juntar a ela."""
    return {n.replace("consultar", "manage"): t.replace("consultar", "manage") for n, t in prove.skill(version, **options).items()}


HELP = "fleet providers | profile show PERFIL\nfleet health|wake NOME\nfleet status | doctor\n"


def legacy_installer():
    """O instalador deste checkout sem a proteção da RC150: não lê operações Ardia nem reserva a base sem --state-copy."""
    class Before(ast.NodeTransformer):
        def visit_FunctionDef(self, node):
            if node.name == "base_fence":
                return None
            if node.name == "ardia_blockers":
                node.body = ast.parse("return []").body
                return node
            return self.generic_visit(node)

        def visit_Call(self, node):
            self.generic_visit(node)
            return ast.parse("ExitStack()", mode="eval").body if getattr(node.func, "id", "") == "base_fence" else node

    return ast.unparse(Before().visit(ast.parse(base.SCRIPT.read_text())))


class PureTests(unittest.TestCase):
    def test_installer_that_reserves_the_base_by_itself(self):
        current, legacy = base.SCRIPT.read_text(), legacy_installer()
        self.assertTrue(rollout.reserves_base(current))
        self.assertTrue(rollout.reserves_base(current + "\n# outra versão recente\n"))
        self.assertFalse(rollout.reserves_base(legacy))
        for name, text in {"só na instalação": current.replace("def apply_rollback(", "def undo_all("), "outro nome": current.replace("base_fence", "database_fence"),
                           "reserva própria": legacy + "\ndef switch(db):\n    db.execute('begin exclusive')\n",
                           "fora de funções": legacy + "\nSWITCH = 'BEGIN IMMEDIATE'\n",
                           "importada": legacy + "\nfrom guard import base_fence\n", "ilegível": "def x(:\n"}.items():
            with self.subTest(case=name), self.assertRaisesRegex(rollout.Refused, "não reconheço"):
                rollout.reserves_base(text)

    def test_commands_in_a_skill_against_the_help(self):
        text = "Corre `fleet status --json` ou `~/.local/bin/fleet wake x`.\n```sh\nx=1; fleet nada\n```\nO fleet corre sozinho.\n"
        self.assertEqual(rollout.skill_commands(text), ["nada", "status", "wake"])
        self.assertEqual(rollout.cli_commands(HELP + "Tarefas: normal | tests\n"),
                         {"providers", "profile", "profile show", "health", "wake", "status", "doctor"})

    def test_skill_checks_missing_subcommands_without_running_examples(self):
        examples = "\n".join(f"`fleet {cmd} --json`" for cmd in (
            "doctor", "doctor cloud", "job status ID", "job collect ID", "job discard ID",
            "job cancel-turn ID", "warm status", "continuity migrate", "monitor",
            "inspect caixa", "route tests", "pool status grupo", "operation confirm-release ID",
        ))
        old = HELP + ("fleet inspect NOME\nfleet route TAREFA\nfleet pool list | pool status NOME\n"
                      "fleet job status|logs ID\nfleet operation confirm-release ID\nfleet collect\n")
        missing = {"doctor cloud", "job collect", "job discard", "job cancel-turn", "warm status",
                   "continuity migrate", "monitor"}
        required = set(rollout.skill_commands(examples))
        self.assertEqual(required - rollout.cli_commands(old), missing)
        new = old + ("fleet job status|logs|cancel-turn|collect|discard ID\nfleet doctor cloud [--json]\n"
                     "fleet warm status|reconcile\nfleet continuity save|migrate --policy CAMINHO\nfleet monitor\n")
        self.assertFalse(required - rollout.cli_commands(new))

    def test_declaration_keeps_the_file_formatting(self):
        raw = '{\n  "plugins": ["outro"],\n  "capabilities": {\n    "plugins": ["agent-home",  "drop"],\n    "skills": []\n  }\n}\n'
        self.assertEqual(rollout.declared(raw), raw.replace('"drop"]', '"drop", "fleet"]'))
        self.assertEqual(rollout.declared(rollout.declared(raw)), rollout.declared(raw))
        self.assertIn('["fleet"]', rollout.declared('{"capabilities": {"plugins": []}}'))
        with self.assertRaises(rollout.Refused):
            rollout.declared('{"capabilities": {}}')

    def test_only_one_skill_folder_and_our_marketplace(self):
        files = skill("1")
        found = rollout.skill_layout(files, files.__getitem__)
        self.assertEqual(found, {"root": "plugin/skills", "skills": ["manage"], "harnesses": ["claude", "codex"]})
        self.assertIsNone(rollout.skill_layout({"bin/fleet": ""}, None))
        with self.assertRaises(rollout.Refused):
            rollout.skill_layout(dict(files, **{"skills/x/SKILL.md": ""}), files.__getitem__)
        files[".claude-plugin/marketplace.json"] = '{"name": "outro", "plugins": [{"name": "fleet"}]}'
        with self.assertRaises(rollout.Refused):
            rollout.skill_layout(files, files.__getitem__)

    def test_codex_table(self):
        text = '[marketplaces.fleet]\nsource = "/a"\n\n[plugins."fleet@fleet"]\nenabled = true\n[outra]\nenabled = false\n'
        self.assertEqual(rollout.toml_table(text, 'plugins."fleet@fleet"'), "enabled = true\n")
        self.assertIsNone(rollout.toml_table(text, "marketplaces.outro"))


class RolloutBase(base.Base):
    def setUp(self):
        super().setUp()
        env = {"PATH": f"{self.home}/.local/bin:/usr/bin:/bin", "SHELL": "",
               "CLAUDE_CONFIG_DIR": str(self.home / ".claude"), "CODEX_HOME": str(self.home / ".codex")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def package(self, tag, installer=None, **options):
        """Pacote sintético com skill. `use` escolhe o comando que ela manda correr e `installer` o instalador que leva."""
        src, fleet = self.source(tag)
        text = fleet.read_text() + f"if a[:1] == ['--help']:\n    print({HELP!r})\n"
        fleet.write_text(text)
        out = self.out / tag
        out.mkdir()
        path, digest = fi.build_bundle(src, fleet, tag, self.os, self.arch, out)
        side = dict(zip(("manifest", "blobs"), fi.read_bundle(path, digest)), path=path, sha=digest)
        extra = skill(tag, **options)
        if installer is not None:
            extra["libexec/fleet_install.py"] = installer
        return prove.derive(side, tag, extra, self.tmp)

    def agent_home(self):
        base.write(self.home / ".agents/config.json", '{"capabilities": {"plugins": ["agent-home"]}}\n', 0o640)
        (self.home / ".agents/capabilities/plugins").mkdir(parents=True)

    def run_cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = rollout.main([*map(str, args), "--json"])
        self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue())

    def activate(self, side, *args, code=0):
        return self.run_cli("activate", side["path"], "--sha256", side["sha"], *args, code=code)

    def tree(self):
        return rollout.full_tree(self.home, self.home / ".local/opt/fleet")


class RolloutTests(RolloutBase):
    def test_refuse_redirected_client_before_command_lock_or_change(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")

        def blocked():
            snapshot = base.tree(self.home)
            with mock.patch.object(rollout, "call") as call, mock.patch.object(rollout.Machine, "lock") as lock:
                for args in ((), ("--apply",)):
                    for result in (self.activate(new, *args, code=2), self.run_cli("rollback", *args, code=2)):
                        self.assertRegex(result["reason"], "perfil|redirecionada")
                call.assert_not_called()
                lock.assert_not_called()
            self.assertEqual(base.tree(self.home), snapshot)

        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
            with mock.patch.dict(os.environ, {key: str(self.home / "other")}):
                blocked()
        for rel in (".codex/config.toml", ".claude/plugins/installed_plugins.json"):
            path = self.home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(self.home / "other")
            blocked()
            path.unlink()

        def cut(step):
            if step == "install":
                raise KeyboardInterrupt

        with mock.patch.object(rollout, "checkpoint", cut), self.assertRaises(KeyboardInterrupt):
            self.activate(new, "--apply")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home / "other")}):
            blocked()
        self.run_cli("rollback", "--apply")

    def test_profile_checked_again_before_each_client_call(self):
        m = rollout.Machine()
        with mock.patch.object(rollout, "call") as call:
            def redirect(*args, **kwargs):
                os.environ["CODEX_HOME"] = str(self.home / "changed")
                return mock.Mock(returncode=0, stderr="", stdout="")
            call.side_effect = redirect
            with self.assertRaisesRegex(rollout.Refused, "CODEX_HOME"):
                with mock.patch.object(rollout.shutil, "which", return_value="/synthetic/codex"):
                    m.harness_add("codex")
            self.assertEqual(call.call_count, 1)
            self.assertFalse((self.home / "changed").exists())

    def codex(self):
        """Four offline commands, with a durable record of each call."""
        base.write(self.home / ".local/bin/codex", """#!/bin/sh
set -eu
d="$HOME/.codex"
mkdir -p "$d"
c="$d/config.toml"
p="$HOME/.local/opt/fleet/current"
v=$(basename "$(readlink "$p")" | cut -d- -f1)
cache="$d/plugins/cache/fleet/fleet/$v"
printf '%s %s\\n' "$2" "$3" >> "$HOME/calls"
case "$2 $3" in
    "marketplace add")
        printf '[marketplaces.fleet]\\nsource = "%s"\\n' "$p" > "$c" ;;
    "add fleet@fleet")
        mkdir -p "$cache"
        cp -R "$p/plugin/skills" "$cache/skills"
        chmod -R u+rwX "$cache/skills"
        printf '%s\\n' "$v" > "$d/installed"
        printf '[plugins."fleet@fleet"]\\nenabled = true\\n' >> "$c" ;;
    "remove fleet@fleet")
        installed=$(cat "$d/installed")
        case "$installed" in 1.0.0|2.0.0) ;; *) exit 21 ;; esac
        old="$d/plugins/cache/fleet/fleet/$installed/skills"
        rm "$old/manage/SKILL.md" "$d/installed"
        rmdir "$old/manage" "$old"
        sed -n '1,2p' "$c" > "$c.new"
        mv "$c.new" "$c" ;;
    "marketplace remove") rm "$c" ;;
    *) exit 20 ;;
esac
""", 0o700)

    def test_unknown_plugin_effect_blocks_replay_before_any_command(self):
        self.codex()
        package = self.package("1.0.0")
        original = rollout.call

        def no_reply(argv, **kwargs):
            if str(argv[0]).endswith("/codex"):
                raise KeyboardInterrupt
            return original(argv, **kwargs)

        with mock.patch.object(rollout, "call", no_reply), self.assertRaises(KeyboardInterrupt):
            self.activate(package, "--harness", "codex", "--apply")
        pending = rollout.Machine().last()["pluginPending"]
        self.assertEqual((pending["name"], pending["action"]), ("codex", "market-add"))
        snapshot = base.tree(self.home)
        with mock.patch.object(rollout, "call") as call, mock.patch.object(rollout.Machine, "lock") as lock:
            for args in ((), ("--apply",)):
                self.assertIn("sem confirmação", self.run_cli("rollback", *args, code=2)["reason"])
                self.assertIn("sem confirmação", self.activate(package, *args, code=2)["reason"])
            call.assert_not_called()
            lock.assert_not_called()
        self.assertEqual(base.tree(self.home), snapshot)
        self.assertFalse((self.home / "calls").exists())

    def test_interrupted_reinstatement_does_not_repeat_the_marketplace(self):
        self.codex()
        first, second = self.package("1.0.0"), self.package("2.0.0")
        self.activate(first, "--harness", "codex", "--apply")
        self.activate(second, "--apply")
        history = self.home / "calls"
        history.unlink()

        def cut(step):
            if step == "client-market-add":
                raise KeyboardInterrupt

        with mock.patch.object(rollout, "checkpoint", cut), self.assertRaises(KeyboardInterrupt):
            self.run_cli("rollback", "--apply")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.home / "other")}):
            snapshot = base.tree(self.home)
            self.run_cli("rollback", "--apply", code=2)
            self.assertEqual(base.tree(self.home), snapshot)
        self.run_cli("rollback", "--apply")
        self.assertEqual(history.read_text().splitlines(),
                         ["remove fleet@fleet", "marketplace remove", "marketplace add", "add fleet@fleet"])
        self.assertNotIn("pluginPending", rollout.Machine().journals()[-1])

    def test_unknown_plugin_owner_stops_fresh_activation(self):
        self.codex()
        first, second = self.package("1.0.0"), self.package("2.0.0")
        self.activate(first, "--harness", "codex", "--apply")
        config = self.home / ".codex/config.toml"
        skill = self.home / ".codex/plugins/cache/fleet/fleet/1.0.0/skills/manage/SKILL.md"
        for path, replacement in ((config, config.read_text().replace(str(self.home), "/other")),
                                  (skill, "edited")):
            before = path.read_text()
            path.write_text(replacement)
            snapshot = base.tree(self.home)
            for args in ((), ("--apply",)):
                self.assertIn("plugin do codex", " ".join(self.activate(second, *args, code=3)["blockers"]))
            self.assertEqual(base.tree(self.home), snapshot)
            path.write_text(before)

    def test_unknown_plugin_after_interruption_stops_rollback(self):
        self.codex()
        package = self.package("1.0.0")

        def cut(step):
            if step == "harness":
                raise KeyboardInterrupt

        with mock.patch.object(rollout, "checkpoint", cut), self.assertRaises(KeyboardInterrupt):
            self.activate(package, "--harness", "codex", "--apply")
        config = self.home / ".codex/config.toml"
        before = config.read_text()
        config.write_text(before.replace(str(self.home), "/other"))
        snapshot = base.tree(self.home)
        with mock.patch.object(rollout, "call") as call, mock.patch.object(rollout.Machine, "lock") as lock:
            for args in ((), ("--apply",)):
                self.assertIn("plugin do codex", self.run_cli("rollback", *args, code=2)["reason"])
            call.assert_not_called()
            lock.assert_not_called()
        self.assertEqual(base.tree(self.home), snapshot)
        config.write_text(before)
        self.run_cli("rollback", "--apply")
        self.assertEqual((self.home / "calls").read_text().splitlines(),
                         ["marketplace add", "add fleet@fleet", "remove fleet@fleet", "marketplace remove"])

    def test_plugin_changed_after_activation_stays_in_place(self):
        package = self.package("1.0.0")
        self.activate(package, "--apply")
        root = self.layout().current.resolve()
        copy = self.home/".codex/plugins/cache/fleet/fleet/1.0.0/skills"
        rollout.shutil.copytree(root/"plugin/skills", copy)
        observed = {"enabled": True, "source": str(root), "copy": copy}

        def have(m, name):
            return observed if name == "codex" else None

        with mock.patch.object(rollout.Machine, "harness", have), \
                mock.patch.object(rollout.shutil, "which", return_value="codex"), \
                mock.patch.object(rollout.Machine, "harness_remove") as remove, \
                mock.patch.object(rollout.Machine, "harness_add"):
            self.activate(package, "--apply")
            remove.reset_mock()
            for change in ({"enabled": False}, {"source": "/other"}, {"copy": root/"plugin/skills"}, {}):
                with self.subTest(change=change), mock.patch.dict(observed, change):
                    if not change:
                        changed = copy/"manage/SKILL.md"
                        changed.chmod(0o600)
                        base.write(changed, "edição posterior", 0o400)
                    before = self.tree()
                    self.assertIn("plugin do codex", self.run_cli("rollback", code=3)["blockers"][0])
                    self.run_cli("rollback", "--apply", code=2)
                    remove.assert_not_called()
                    self.assertEqual(self.tree(), before)

    def test_plugin_only_activation_never_claims_an_unrelated_install(self):
        self.agent_home()
        package = self.package("1.0.0")
        self.activate(package, "--apply")
        before = self.tree()
        self.activate(package, "--agent-home", "--apply")
        m = rollout.Machine()
        journal = m.last()
        self.assertIsNone(journal["transaction"])
        fi.apply_install(m.lay, package["path"], package["sha"], {"agent_home": True})
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                if legacy:
                    journal.pop("transaction")
                    m.save(journal)
                state = self.tree()
                self.assertIn("instalações posteriores", self.run_cli("rollback", code=3)["blockers"][0])
                self.run_cli("rollback", "--apply", code=2)
                self.assertEqual(self.tree(), state)
                self.assertTrue(m.lay.bridge.is_file())
        fi.apply_rollback(m.lay)
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.tree(), before)

    def test_reinstalling_the_same_version_cannot_replace_the_transaction(self):
        package = self.package("1.0.0")
        self.activate(package, "--apply")
        m = rollout.Machine()
        journal = m.last()
        first = journal["transaction"]
        self.assertEqual(fi.load_tx(m.lay, first)["rollout"], journal["id"])
        fi.apply_rollback(m.lay)
        alien = fi.apply_install(m.lay, package["path"], package["sha"], {"launcher": True})
        self.assertNotEqual(alien["transaction"], first)
        before = self.tree()
        self.run_cli("rollback", code=3)
        self.run_cli("rollback", "--apply", code=2)
        self.assertEqual(self.tree(), before)

    def test_interruption_before_reply_and_after_undo(self):
        first, second = self.package("1.0.0"), self.package("2.0.0")
        self.activate(first, "--apply")
        before = self.tree()
        original = rollout.Machine.data

        def cut(m, tools, name, *args, **kwargs):
            result = original(m, tools, name, *args, **kwargs)
            if name == "fleet_install.py" and args[0] == "install" and "--apply" in args:
                raise KeyboardInterrupt
            return result

        with mock.patch.object(rollout.Machine, "data", cut), self.assertRaises(KeyboardInterrupt):
            self.activate(second, "--apply")
        self.assertNotIn("transaction", rollout.Machine().last())

        def stop(step):
            if step == "undo-install":
                raise KeyboardInterrupt

        with mock.patch.object(rollout, "checkpoint", stop), self.assertRaises(KeyboardInterrupt):
            self.run_cli("rollback", "--apply")
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.tree(), before)

    def test_old_journal_with_proven_version_change(self):
        self.activate(self.package("1.0.0"), "--apply")
        before = self.tree()
        self.activate(self.package("2.0.0"), "--apply")
        m = rollout.Machine()
        journal = m.last()
        tx = fi.load_tx(m.lay, journal.pop("transaction"))
        tx.pop("rollout")
        m.save(journal)
        fi.save_tx(m.lay, tx)
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.tree(), before)

    def test_rollout_blocks_direct_installer_between_steps(self):
        package = self.package("1.0.0")
        self.activate(package, "--apply")
        m = rollout.Machine()
        before = self.tree()
        with m.lock():
            with self.assertRaisesRegex(fi.Refused, "curso"):
                fi.apply_install(m.lay, package["path"], package["sha"], {"agent_home": True})
            with self.assertRaisesRegex(fi.Refused, "curso"):
                fi.apply_rollback(m.lay)
            with m.lay.lock.open("rb") as other, mock.patch.dict(os.environ, {"FLEET_ROLLOUT_FD": str(other.fileno())}):
                with self.assertRaisesRegex(fi.Refused, "inseguro"):
                    fi.apply_rollback(m.lay)
        self.assertEqual(self.tree(), before)

    def test_ardia_protected_against_legacy_installer(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")
        op = dict(ardiaPolicy="a" * 64, status="uncertain", fingerprint="b" * 64, action="create")
        base.SnapshotTests.engine(self, dict(version=18, operations={"test": op}, machines={}, generations={}))
        original = rollout.Machine.data

        def legacy(m, tools, name, *args, **kwargs):
            output = original(m, tools, name, *args, **kwargs)
            if name == "fleet_install.py" and args[0] == "install":
                output["blockers"] = []
            return output

        before = self.tree()
        with mock.patch.object(rollout.Machine, "data", legacy):
            for args in ((), ("--apply",)):
                self.assertIn("Ardia", " ".join(self.activate(new, *args, code=3)["blockers"]))
        self.assertEqual(self.tree(), before)

    def test_pool_receipts_protected_against_legacy_installer(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")
        self.activate(new, "--apply")
        marker = self.home / ".local/state/fleet/pool-receipts" / ("a"*64)
        marker.mkdir(parents=True)
        # Simulate the bundled tooling that would accept a legacy package.
        original = rollout.Machine.data

        def legacy(m, tools, name, *args, **kwargs):
            output = original(m, tools, name, *args, **kwargs)
            if name == "fleet_install.py" and args[0] in ("install", "rollback"):
                output["blockers"] = []
            return output

        before = self.tree()
        with mock.patch.object(rollout.Machine, "data", legacy):
            for args in ((), ("--apply",)):
                self.assertIn("recibo", " ".join(self.activate(old, *args, code=3)["blockers"]))
            self.assertIn("recibo", " ".join(self.run_cli("rollback", code=3)["blockers"]))
            self.assertIn("recibo", self.run_cli("rollback", "--apply", code=2)["reason"])
        self.assertEqual(self.tree(), before)

    def test_rollback_checks_journal_tools_before_subprocess_even_on_legacy_journal(self):
        self.activate(self.package("1.0.0"), "--apply")
        self.activate(self.package("2.0.0"), "--apply")
        m = rollout.Machine()
        journal = m.last()
        tools = m.dir / journal["id"] / "tools"
        for legacy in (False, True):
            if legacy:
                journal.pop("toolSha256")
                m.save(journal)
            for name in rollout.TOOLS:
                path = tools / name
                contents = path.read_bytes()
                path.chmod(0o700)
                base.write(path, "raise SystemExit(11)\n", 0o500)
                before = base.tree(self.home)
                with mock.patch.object(rollout, "call", side_effect=AssertionError):
                    for flags in ((), ("--apply",)):
                        self.assertIn("ferramentas", self.run_cli("rollback", *flags, code=2)["reason"])
                self.assertEqual(base.tree(self.home), before)
                if not legacy:
                    journal["toolSha256"][name] = fi.sha256_bytes(path.read_bytes())
                    m.save(journal)
                    with mock.patch.object(rollout, "call", side_effect=AssertionError):
                        self.assertIn("manifesto", self.run_cli("rollback", code=2)["reason"])
                    journal["toolSha256"][name] = fi.sha256_bytes(contents)
                    m.save(journal)
                path.chmod(0o700)
                path.write_bytes(contents)
                path.chmod(0o500)
        self.assertTrue(self.run_cli("rollback", "--apply")["applied"])

    def test_rollout_locked_by_active_pool_request(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")
        prefix = self.home / ".local/opt/fleet"
        with (prefix/".rollout.lock").open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            before = self.tree()
            self.assertIn("curso", self.activate(new, "--apply", code=2)["reason"])
            self.assertIn("curso", self.run_cli("rollback", "--apply", code=2)["reason"])
            self.assertEqual(self.tree(), before)

    def test_previous_manifest_migrates_and_reverts_exactly(self):
        self.agent_home()
        self.activate(self.package("1.0.0"), "--apply")
        plugin = self.home / ".agents/capabilities/plugins/fleet"
        plugin.mkdir()
        manifest = plugin / "agent-home.json"
        linked = dict(source="linked", path=".local/opt/fleet/current/plugin/skills")
        manifest.write_text(json.dumps(dict(skills=linked)))
        manifest.chmod(0o640)
        before = self.tree()
        new = self.package("2.0.0")
        self.activate(new, "--agent-home", "--apply")
        self.assertEqual(json.loads(manifest.read_text()), dict(skills=dict(linked, include=["manage"])))
        self.assertEqual(manifest.stat().st_mode & 0o777, 0o640)
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.tree(), before)
        manifest.write_text(json.dumps(dict(skills=dict(linked, include=[]))))
        self.assertTrue(self.activate(new, "--agent-home", code=3)["blockers"])
        manifest.unlink()
        manifest.symlink_to(plugin / "missing")
        self.assertTrue(self.activate(new, "--agent-home", code=3)["blockers"])

    def test_show_without_load_rejects_activation(self):
        self.agent_home()
        self.activate(self.package("1.0.0"), "--apply")
        base.write(self.home / ".agents/bin/agent-home",
                   "#!/bin/sh\nif [ \"$2\" = show ]; then echo '" +
                   json.dumps(dict(fleet=dict(scope="global", available=True, skills=["fleet:manage"]))) +
                   "'; fi\n", 0o700)
        before = self.tree()
        done = self.activate(self.package("2.0.0"), "--agent-home", "--apply", code=5)
        self.assertIn("plugins load", done["reason"])
        self.assertEqual(self.tree(), before)

    def test_missing_catalog_points_to_published_revision(self):
        self.agent_home()
        self.activate(self.package("1.0.0"), "--apply")
        found = self.run_cli("diagnose")["found"]
        action, = [f["action"] for f in found if f["part"] == "Agent Home"]
        self.assertIn("catálogo publicado", action)
        self.assertNotIn("--agent-home", action)
        self.assertFalse((self.home / ".agents/capabilities/plugins/fleet").exists())

    def test_plan_activate_and_rollback_restore_content_and_modes(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.agent_home()
        self.activate(old, "--apply")
        self.policy(self.layout(), {"version": 1, "mesh": {"path": "/opt/x", "sha256": "0" * 64}})
        before = self.tree()
        self.activate(new, "--agent-home")
        self.assertEqual(self.tree(), before)
        done = self.activate(new, "--agent-home", "--apply")
        self.assertEqual(done["agent"]["skills"], ["fleet:manage"])
        self.assertEqual([f for f in self.run_cli("diagnose")["found"] if f["level"] == "problem"], [])
        link = self.home / ".agents/capabilities/plugins/fleet/skills"
        self.assertEqual(os.readlink(link), str(self.home / ".local/opt/fleet/current/plugin/skills"))
        self.assertIn("2.0.0", (link / "manage/SKILL.md").read_text())
        self.assertEqual((self.home / ".agents/config.json").stat().st_mode & 0o777, 0o640)
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.tree(), before)
        self.run_cli("rollback", "--apply")
        self.run_cli("rollback", code=2)

    def test_account_home_requires_the_matching_rehearsal(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")
        report = {"kind": "fleet-rollout-rehearsal", "ok": True, "target": f"{self.os}-{self.arch}",
                  "from": {"bundleSha256": old["sha"]}, "to": {"bundleSha256": new["sha"]}}
        path = self.tmp / "ensaio.json"
        with mock.patch.object(rollout.pwd, "getpwuid", return_value=mock.Mock(pw_dir=str(self.home))):
            before = self.tree()
            self.assertIn("--rehearsal", self.activate(new, "--apply", code=3)["blockers"][0])
            for bad in ({"ok": False}, {"from": None}, {"to": {"bundleSha256": "0" * 64}}, {"target": "plan9-mips"}):
                path.write_text(json.dumps(dict(report, **bad)))
                self.assertTrue(self.activate(new, "--rehearsal", path, "--apply", code=3)["blockers"], bad)
            self.assertEqual(self.tree(), before)
            path.write_text(json.dumps(report))
            self.activate(new, "--rehearsal", path, "--apply")

    def test_skill_for_another_cli_is_reverted(self):
        old = self.package("1.0.0")
        self.agent_home()
        self.activate(old, "--apply")
        before = self.tree()
        for version, use in (("2.0.0", "inexistente"), ("2.0.1", "doctor cloud")):
            with self.subTest(use=use):
                new = self.package(version, use=use)
                self.assertIn(use, self.activate(new, "--agent-home", "--apply", code=5)["reason"])
                self.assertEqual(self.tree(), before)

    def test_interruption_blocks_until_rollback(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.agent_home()
        self.activate(old, "--apply")
        before = self.tree()
        for where in ("install", "bridge"):
            def stop(step, where=where):
                if step == where:
                    raise KeyboardInterrupt
            with mock.patch.object(rollout, "checkpoint", stop), self.assertRaises(KeyboardInterrupt):
                self.activate(new, "--agent-home", "--apply")
            self.assertIn("ativação", [f["part"] for f in self.run_cli("diagnose", code=5)["found"]])
            self.assertIn("por concluir", " ".join(self.activate(new, "--apply", code=3)["blockers"]))
            self.run_cli("rollback", "--apply")
            self.assertEqual(self.tree(), before)

    def test_later_changes_stop_the_rollback_before_it_starts(self):
        old, new, third = (self.package(v) for v in ("1.0.0", "2.0.0", "3.0.0"))
        self.agent_home()
        self.activate(old, "--apply")
        self.activate(new, "--agent-home", "--apply")
        config = self.home / ".agents/config.json"
        config.write_text(config.read_text().replace('"agent-home"', '"agent-home", "drop"'))
        before = self.tree()
        self.assertIn("config.json", self.run_cli("rollback", code=3)["blockers"][0])
        self.run_cli("rollback", "--apply", code=2)
        self.assertEqual(self.tree(), before)
        config.write_text(config.read_text().replace(', "drop"', ""))
        fi.apply_install(self.layout(), str(third["path"]), third["sha"], {})
        self.assertIn("instalações posteriores", self.run_cli("rollback", code=3)["blockers"][0])

    def test_service_installed_later_blocks_the_rollback(self):
        old, new = self.package("v1"), self.package("v2")
        self.activate(old, "--apply")
        self.activate(new, "--apply")
        journal = base.write(self.home / ".local/opt/fleet/service/journal.json", '{"files": {}}\n', 0o600)
        before = self.tree()
        self.assertTrue(any("depois desta ativação" in b for b in self.run_cli("rollback", code=3)["blockers"]))
        self.run_cli("rollback", "--apply", code=2)
        self.assertEqual(self.tree(), before)
        journal.unlink()
        self.run_cli("rollback", "--apply")

    def test_diagnosis_names_each_divergence(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.agent_home()
        self.activate(old, "--apply")
        pinned = self.layout().versions / f"1.0.0-{self.os}-{self.arch}/adapters/mesh/fleet-mesh"
        self.activate(new, "--agent-home", "--apply")
        self.policy(self.layout(), {"version": 1, "mesh": {"path": str(pinned), "sha256": "0" * 64}})
        copy = self.home / ".claude/plugins/cache/fleet/fleet/1.0.0/skills/manage/SKILL.md"
        base.write(copy, "antiga")
        base.write(self.home / ".claude/plugins/installed_plugins.json",
                   json.dumps({"plugins": {"fleet@fleet": [{"installPath": str(copy.parents[2])}]}}))
        base.write(self.home / ".claude/settings.json", '{"enabledPlugins": {"fleet@fleet": true}}')
        base.write(self.home / ".codex/config.toml", '[marketplaces.fleet]\nsource = "/versao/antiga"\n[plugins."fleet@fleet"]\nenabled = true\n')
        base.write(self.tmp / "antes/fleet", "#!/bin/sh\necho antigo\n", 0o755)
        before = self.tree()
        with mock.patch.dict(os.environ, {"PATH": f"{self.tmp}/antes:{os.environ['PATH']}", "AGENT_HOME_FLEET_CLI": "/outro/fleet"}):
            result = self.run_cli("diagnose", code=5)
        parts = {f["part"] for f in result["found"] if f["level"] == "problem"}
        self.assertEqual(parts, {"PATH", "política", "Agent Home", "claude", "codex", "agente"})
        self.assertNotIn(str(self.home), json.dumps(result))
        self.assertEqual(self.tree(), before)

    def test_work_in_progress_blocks(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")
        real = rollout.Machine.data

        def data(m, tools, name, *args, **options):
            out = real(m, tools, name, *args, **options)
            if args[0] == "snapshot":
                out["engine"]["live"] = {"operations": {"x": {"status": "running"}}, "jobs": {}}
            return out
        with mock.patch.object(rollout.Machine, "data", data):
            self.assertIn("em curso", self.activate(new, "--apply", code=3)["blockers"][0])

    def test_issuer_in_use_stops_the_joint_rollback(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(old, "--apply")
        self.activate(new, "--apply")
        issuer = os.path.realpath(self.home / ".local/opt/fleet/current/adapters/issuer/fleet-issuer")
        path = self.home / ".config/fleet/mesh/cpa.json"
        base.write(path, json.dumps({"version": 1, "pools": {"work": {"argv": [issuer], "sha256": "0" * 64, "directory": "/srv/x"}}}), 0o600)
        before = self.tree()
        blockers = self.run_cli("rollback", code=3)["blockers"]
        self.assertEqual(len(blockers), 1, blockers)
        self.assertIn("cpa.json", blockers[0])
        self.run_cli("rollback", "--apply", code=2)
        self.assertEqual(self.tree(), before)
        path.unlink()
        self.run_cli("rollback", "--apply")


class InstallerFenceTests(RolloutBase):
    """Uma operação Ardia aparece depois do plano e antes do --apply de um instalador anterior à RC150."""

    OPEN = "operações Ardia por terminar"

    def setUp(self):
        super().setUp()
        self.legacy = legacy_installer()
        self.applied = []

    def versions(self, installer):
        self.old, self.new = (self.package(v, installer) for v in ("1.0.0", "2.0.0"))
        self.activate(self.old, "--apply")
        self.state()

    def state(self, status=None, **fields):
        """Base privada com o esquema da CLI e, se houver `status`, uma operação Ardia."""
        op = dict(dict(ardiaPolicy="a" * 64, status=status, fingerprint="b" * 64, action="create"), **fields)
        raw = json.dumps(dict(version=18, simulated=False, heartbeat="0001-01-01T00:00:00Z", machines={}, generations={},
                              links={}, operations={"pedido-privado": op} if status else {})).encode()
        self.db = self.home / ".local/state/fleet/live/fleet.sqlite"
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.db)) as db, db:
            if not db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                db.executescript(f"PRAGMA application_id = {fi.ENGINE_APP}; PRAGMA user_version = 1; CREATE TABLE "
                                 "state(id INTEGER PRIMARY KEY CHECK (id = 1), doc BLOB NOT NULL, sha256 TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO state VALUES (1, ?, ?)", (raw, fi.sha256_bytes(raw)))

    def busy(self):
        """Outro processo tenta escrever: no próprio, o SQLite esconderia uma reserva perdida."""
        code = ("import sqlite3, sys\ndb = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)\n"
                "try:\n    db.execute('BEGIN IMMEDIATE')\nexcept sqlite3.OperationalError:\n    print('busy')\n")
        r = subprocess.run([sys.executable, "-IB", "-c", code, self.db], capture_output=True, text=True, check=True, timeout=10)
        return r.stdout.strip() == "busy"

    @contextlib.contextmanager
    def after(self, name, action):
        """Corre `action` logo depois da última decisão sem reserva, e regista cada --apply entregue ao instalador."""
        real, planned = getattr(rollout, name), []

        def plan(*args, **kwargs):
            out = real(*args, **kwargs)
            planned.append(1)
            if len(planned) == (2 if name == "prepare" else 1):
                action()
            return out

        with mock.patch.object(rollout, name, plan), self.watched():
            yield

    @contextlib.contextmanager
    def watched(self):
        data = rollout.Machine.data

        def seen(m, tools, name, *args, **options):
            if name == "fleet_install.py" and "--apply" in args:
                self.applied.append((args[0], self.busy()))
            return data(m, tools, name, *args, **options)

        with mock.patch.object(rollout.Machine, "data", seen):
            yield

    def version(self):
        return self.layout().current.resolve().name.split("-")[0]

    def installed(self):
        """Tudo exceto a base, que nestes testes muda por fora."""
        return {k: v for k, v in self.tree().items() if k != str(self.db.relative_to(self.home))}

    def silent(self, reason):
        for private in ("pedido-privado", "a" * 64, str(self.db)):
            self.assertNotIn(private, reason)

    def test_operation_after_the_activation_plan(self):
        self.versions(self.legacy)
        before = self.installed()
        for status in ("queued", "running", "blocked", "uncertain"):
            with self.subTest(status=status):
                self.state()
                with self.after("prepare", lambda: self.state(status)):
                    reason = self.activate(self.new, "--apply", code=2)["reason"]
                self.assertIn(f"{self.OPEN} ({status} 1)", reason)
                self.silent(reason)
                self.assertEqual((self.applied, self.installed()), ([], before))
                self.assertFalse(self.busy())
                self.assertEqual(rollout.Machine().journals()[-1]["status"], "reverted")
        self.state()
        self.activate(self.new, "--apply")  # A recusa não deixou uma ativação por concluir.
        self.assertEqual(self.version(), "2.0.0")

    def test_base_reserved_only_while_the_old_installer_runs(self):
        self.versions(self.legacy)
        raw, before = self.db.read_bytes(), self.tree()
        with self.watched():
            self.activate(self.new, "--apply")
            self.assertFalse(self.busy())
            self.run_cli("rollback", "--apply")
        self.assertEqual(self.applied, [("install", True), ("rollback", True)])
        self.assertEqual((self.busy(), self.db.read_bytes(), self.tree()), (False, raw, before))

    def test_failure_of_the_old_installer_releases_the_base(self):
        self.versions(self.legacy)
        before, call = self.tree(), rollout.call

        def fail(argv, *args, **options):
            if "--apply" in argv and "install" in argv:
                self.applied.append(self.busy())
                raise rollout.Failed("falha sintética")
            return call(argv, *args, **options)

        with mock.patch.object(rollout, "call", fail):
            self.assertIn("Repus a versão anterior", self.activate(self.new, "--apply", code=5)["reason"])
        self.assertEqual((self.applied, self.busy(), self.tree()), ([True], False, before))

    def test_busy_base_changes_nothing(self):
        self.versions(self.legacy)
        before = self.tree()
        with contextlib.closing(sqlite3.connect(self.db, isolation_level=None)) as db, mock.patch.object(fi, "BASE_WAIT", 0), \
                self.watched():
            db.execute("BEGIN IMMEDIATE")
            self.assertIn("reservar a base", self.activate(self.new, "--apply", code=2)["reason"])
        self.assertEqual((self.applied, self.tree()), ([], before))
        self.activate(self.new, "--apply")
        with contextlib.closing(sqlite3.connect(self.db, isolation_level=None)) as db, mock.patch.object(fi, "BASE_WAIT", 0), \
                self.watched():
            db.execute("BEGIN IMMEDIATE")
            self.assertIn("reservar a base", self.run_cli("rollback", "--apply", code=2)["reason"])
        self.assertEqual((self.applied, self.version()), ([], "2.0.0"))
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.tree(), before)

    def test_operation_after_the_rollback_plan(self):
        self.versions(self.legacy)
        before = self.installed()
        self.activate(self.new, "--apply")
        with self.after("plan_undo", lambda: self.state("uncertain")):
            reason = self.run_cli("rollback", "--apply", code=2)["reason"]
        self.assertIn(self.OPEN, reason)
        self.silent(reason)
        self.assertEqual((self.applied, self.version(), self.busy()), ([], "2.0.0", False))
        self.assertIn(self.OPEN, self.run_cli("rollback", "--apply", code=2)["reason"])
        self.state("completed")
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.installed(), before)

    def test_operation_during_the_automatic_rollback(self):
        self.versions(self.legacy)
        before = self.installed()

        def fail(step):
            if step == "install":
                raise rollout.Failed("falha de ensaio")

        with mock.patch.object(rollout, "checkpoint", fail), self.after("plan_undo", lambda: self.state("running")):
            reason = self.activate(self.new, "--apply", code=5)["reason"]
        self.assertRegex(reason, f"falha de ensaio. A reversão parou .*{self.OPEN}")
        self.assertEqual((self.applied, self.version()), ([("install", True)], "2.0.0"))
        self.state("completed")
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.installed(), before)

    def test_return_to_the_version_that_can_resume(self):
        """O recuo que repõe a política aprovada continua permitido, tal como no instalador."""
        self.versions(self.legacy)
        exe = self.layout().current.resolve() / "adapters/openai/fleet-openai"
        policy = dict(version=1, budgetCents=0, profiles={"openai-task": "sha256:" + "d" * 64},
                      providers=dict(openai=dict(path=str(exe), sha256=fi.adapter_digest(exe), mode="automatic", limit=1,
                                                 costCents=0, supports=["t3"])),
                      cloudPool=dict(profile="openai-task", file="/p/pilot.yaml", commands=[["git-roundtrip-v1"]], provision="openai"))
        raw = self.policy(self.layout(), policy)
        self.activate(self.new, "--apply")
        self.assertNotEqual(self.layout().policy.read_bytes(), raw)
        with self.after("plan_undo", lambda: self.state("uncertain", ardiaPolicy=fi.ardia_policy(policy))):
            self.run_cli("rollback", "--apply")
        self.assertEqual((self.applied, self.version(), self.layout().policy.read_bytes()), ([("rollback", True)], "1.0.0", raw))

    def test_installer_with_its_own_fence_never_waits_for_ours(self):
        self.versions(base.SCRIPT.read_text() + "\n# outra versão recente\n")
        before = self.tree()
        with mock.patch.object(fi, "base_fence", side_effect=AssertionError), self.watched():
            self.activate(self.new, "--apply")
            self.run_cli("rollback", "--apply")
        self.assertEqual((self.applied, self.tree()), ([("install", False), ("rollback", False)], before))
        self.applied.clear()
        with self.after("prepare", lambda: self.state("uncertain")):
            self.assertIn(self.OPEN, self.activate(self.new, "--apply", code=2)["reason"])
        self.assertEqual((self.applied, self.version()), ([], "1.0.0"))

    def test_unknown_fence_is_refused_before_any_change(self):
        unknown = base.SCRIPT.read_text().replace("base_fence", "database_fence")
        self.versions(self.legacy)
        third, before = self.package("3.0.0", unknown), self.tree()
        with self.watched():
            for args in ((), ("--apply",)):
                self.assertIn("não reconheço", " ".join(self.activate(third, *args, code=3)["blockers"]))
            self.assertEqual(self.tree(), before)
            with mock.patch.object(rollout, "reserves_base", return_value=True):
                self.activate(third, "--apply")
            self.applied.clear()
            before = self.tree()
            self.assertIn("não reconheço", " ".join(self.run_cli("rollback", code=3)["blockers"]))
            self.assertIn("não reconheço", self.run_cli("rollback", "--apply", code=2)["reason"])
        self.assertEqual((self.applied, self.tree()), ([], before))

    def test_protected_transfer_keeps_its_own_reservation(self):
        self.versions(self.legacy)
        copy = self.home / "copia.sqlite"

        def guard():
            copy.unlink(missing_ok=True)
            copy.write_bytes(self.db.read_bytes())
            return "--state-copy", copy, "--state-sha256", fi.sha256_file(copy), "--state-client"

        with self.watched():
            self.activate(self.new, *guard(), "--apply")
            self.run_cli("rollback", *guard(), "--apply")
        self.assertEqual(self.applied, [("install", False), ("rollback", False)])
        self.applied.clear()
        with self.after("prepare", lambda: self.state("blocked")):
            self.assertIn(self.OPEN, self.activate(self.new, *guard(), "--apply", code=2)["reason"])
        self.assertEqual((self.applied, self.version()), ([], "1.0.0"))
        self.state()
        self.activate(self.new, *guard(), "--apply")
        self.applied.clear()
        with self.after("plan_undo", lambda: self.state("blocked")):
            self.assertIn(self.OPEN, self.run_cli("rollback", *guard(), "--apply", code=2)["reason"])
        self.assertEqual((self.applied, self.version()), ([], "2.0.0"))


class CodexTurnTests(RolloutBase):
    """Um turno é um bloqueio exclusivo em cli/*.jsonl ou cli/*.run, como no adaptador OpenAI."""

    def setUp(self):
        super().setUp()
        self.state = self.home / ".local/state/fleet/openai"
        base.write(self.state / ".lock", "", 0o600)
        self.service_calls, self.turns = [], []
        self.addCleanup(self.finish)
        self.old, self.new = self.package("1.0.0"), self.package("2.0.0")
        self.activate(self.old, "--apply")

    def turn(self, name="segredo.run"):
        path = base.write(self.state / "cli" / name, "", 0o600)
        fd = os.open(path, os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.turns.append(fd)

    def finish(self):
        while self.turns:
            os.close(self.turns.pop())

    def version(self):
        return self.layout().current.resolve().name.split("-")[0]

    @contextlib.contextmanager
    def service(self, changed=True):
        """Serviço sintético em execução. Confirma que nenhum turno pode começar enquanto ele para."""
        journal = self.home / ".local/opt/fleet/service/journal.json"
        base.write(journal, '{"status": "installed", "files": {}, "previous": {}}', 0o600)
        data, tool, test = rollout.Machine.data, rollout.Machine.tool, self

        def stops(action):
            test.service_calls.append(action)
            if action in ("install", "stop", "restart"):
                with open(test.state / ".lock") as f, test.assertRaises(BlockingIOError):
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def fake_data(m, tools, name, *args, **options):
            if name != "fleet_service.py":
                return data(m, tools, name, *args, **options)
            stops(args[0])
            return {"action": "update" if changed else "none"}

        def fake_tool(m, tools, name, *args, **options):
            return tool(m, tools, name, *args, **options) if name != "fleet_service.py" else stops(args[0])

        with mock.patch.multiple(rollout.Machine, data=fake_data, tool=fake_tool, service_options=lambda m: [],
                                 service_health=lambda m, tools: {"loaded": True, "state": "holding"}, service_wait=lambda m, tools: None):
            yield
        self.finish()

    def at(self, where, action):
        return mock.patch.object(rollout, "checkpoint", lambda step: action() if step == where else None)

    def test_turn_blocks_activation_and_rollback_without_effects(self):
        for name in ("segredo.run", "segredo.jsonl"):
            self.turn(name)
            before = self.tree()
            for args in ((), ("--apply",)):
                blockers = self.activate(self.new, *args, code=3)["blockers"]
                self.assertIn("1 turno(s) Codex", blockers[0])
                self.assertNotIn("segredo", blockers[0])
            self.assertEqual(self.tree(), before)
            self.finish()
        self.activate(self.new, "--apply")  # os registos de um turno terminado ficam e não contam
        self.turn()
        before = self.tree()
        self.assertIn("1 turno(s) Codex", self.run_cli("rollback", code=3)["blockers"][0])
        self.run_cli("rollback", "--apply", code=2)
        self.assertEqual((self.tree(), self.version()), (before, "2.0.0"))
        self.finish()
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.version(), "1.0.0")

    def test_unreadable_proof_blocks(self):
        (self.state / "cli").mkdir()
        (self.state / "cli/x.run").symlink_to(self.tmp)
        self.assertIn("não consegui confirmar", self.activate(self.new, "--apply", code=3)["blockers"][0])

    def test_service_stops_only_with_new_turns_held_back(self):
        for changed, calls in ((True, ["install"]), (False, ["install", "restart"])):
            with self.service(changed):
                self.activate(self.new, "--apply")
                self.assertEqual(self.service_calls, calls)
                self.run_cli("rollback", "--apply")
                self.assertEqual(self.service_calls[len(calls):], ["stop", "start"])
            self.service_calls.clear()

    def test_turn_started_after_the_plan_keeps_the_service_running(self):
        with self.service(), self.at("install", self.turn):
            reason = self.activate(self.new, "--apply", code=5)["reason"]
        self.assertIn("1 turno(s) Codex", reason)
        self.assertIn("Repus a versão anterior", reason)
        self.assertEqual((self.service_calls, self.version()), ([], "1.0.0"))

    def test_turn_of_the_new_service_stops_the_automatic_rollback(self):
        def fail():
            self.turn()
            raise rollout.Failed("falha de ensaio")
        with self.service():
            with self.at("service", fail):
                self.assertIn("A reversão parou", self.activate(self.new, "--apply", code=5)["reason"])
            self.assertEqual((self.service_calls, self.version()), (["install"], "2.0.0"))
            self.run_cli("rollback", "--apply", code=2)
            self.finish()
            self.run_cli("rollback", "--apply")
            self.assertEqual((self.service_calls, self.version()), (["install", "stop", "start"], "1.0.0"))

    def test_late_operation_gives_the_service_back_to_the_active_version(self):
        """Só o gestor da versão que continua ativa pode concluir a operação que impediu a reversão."""
        late = "há operações Ardia por terminar"
        real = fi.plan_rollback

        def blocked(*args, **options):
            plan, tx, state = real(*args, **options)
            return dict(plan, blockers=[late] if self.service_calls[-1:] == ["stop"] else []), tx, state

        new = self.package("3.0.0", legacy_installer())
        with self.service():
            self.activate(new, "--apply")
            with mock.patch.object(fi, "plan_rollback", blocked):
                self.assertIn(late, self.run_cli("rollback", "--apply", code=2)["reason"])
            self.assertEqual((self.service_calls, self.version()), (["install", "stop", "start"], "3.0.0"))
            self.assertIs(rollout.Machine().last()["service"]["stopped"], False)
            self.turn()  # O serviço voltou a correr: um turno volta a impedir a paragem.
            self.assertIn("1 turno(s) Codex", self.run_cli("rollback", "--apply", code=2)["reason"])
            self.finish()
            self.run_cli("rollback", "--apply")
            self.assertEqual((self.service_calls[3:], self.version()), (["stop", "start"], "1.0.0"))

    def test_service_that_does_not_return_is_reported(self):
        with self.service():
            self.activate(self.new, "--apply")
            faked = rollout.Machine.tool

            def broken(m, tools, name, *args, **options):
                if args[0] == "start":
                    raise rollout.Failed("falha ao arrancar")
                return faked(m, tools, name, *args, **options)

            with mock.patch.object(rollout, "installer_fence", side_effect=rollout.NotStarted("recusa de ensaio")), \
                    mock.patch.object(rollout.Machine, "tool", broken):
                reason = self.run_cli("rollback", "--apply", code=2)["reason"]
            self.assertRegex(reason, "recusa de ensaio.*serviço ficou parado.*falha ao arrancar")
            self.run_cli("rollback", "--apply")
            self.assertEqual(self.version(), "1.0.0")

    def test_launch_in_progress_blocks_the_stop(self):
        with self.service(), mock.patch.object(rollout, "JOURNAL_WAIT", 0), open(self.state / ".lock") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertIn("a ser lançado", self.activate(self.new, "--apply", code=5)["reason"])
        self.assertEqual((self.service_calls, self.version()), ([], "1.0.0"))


if __name__ == "__main__":
    unittest.main()
