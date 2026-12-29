"""Testes offline da ativação conjunta. HOME temporário, CLI sintética, sem serviço nem clientes reais.

python3 -B -m unittest discover -s scripts/install -p test_rollout.py -v
"""

import contextlib
import fcntl
import importlib.util
import io
import json
import os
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


class PureTests(unittest.TestCase):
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
        env = {"PATH": f"{self.home}/.local/bin:/usr/bin:/bin", "SHELL": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def package(self, tag, **options):
        """Pacote sintético com skill. `use` escolhe o comando que ela manda correr."""
        src, fleet = self.source(tag)
        text = fleet.read_text() + f"if a[:1] == ['--help']:\n    print({HELP!r})\n"
        fleet.write_text(text)
        out = self.out / tag
        out.mkdir()
        path, digest = fi.build_bundle(src, fleet, tag, self.os, self.arch, out)
        side = dict(zip(("manifest", "blobs"), fi.read_bundle(path, digest)), path=path, sha=digest)
        return prove.derive(side, tag, skill(tag, **options), self.tmp)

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

    def test_launch_in_progress_blocks_the_stop(self):
        with self.service(), mock.patch.object(rollout, "JOURNAL_WAIT", 0), open(self.state / ".lock") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertIn("a ser lançado", self.activate(self.new, "--apply", code=5)["reason"])
        self.assertEqual((self.service_calls, self.version()), ([], "1.0.0"))


if __name__ == "__main__":
    unittest.main()
