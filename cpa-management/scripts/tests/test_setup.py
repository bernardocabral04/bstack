"""O install.py da raiz: a instalação, a atualização e a remoção em pastas temporárias. O claude, o
codex, o systemctl, o git e o ssh são falsos, e qualquer outro comando faz falhar o teste."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugins/cpa-management/test/cli"))
import fictitious

spec = importlib.util.spec_from_file_location("cpa_management_setup", ROOT / "install.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)

REAL_HOME = Path.home()
VERSION = json.loads((ROOT / "plugins/cpa-management/.claude-plugin/plugin.json").read_text())["version"]
COMMANDS = ("cpa-inventory", "cpa-reauth", "cpa-status")
COMMIT = "a" * 40


class World:
    """Uma máquina fictícia: a pasta pessoal e o que cada programa falso tem e responde."""

    def __init__(self, home):
        self.home, self.ran, self.failing = home, [], ()
        self.programs = {"claude", "codex", "systemctl"}
        # Por ferramenta: onde está o marketplace cpa-management e que plugins estão instalados.
        self.marketplaces, self.plugins = {}, {"claude": [], "codex": []}
        self.timer, self.environment, self.ready, self.checked = False, "", True, None
        self.report = {"machine": fictitious.SERVER, "pools": {"alpha": {}}, "incomplete": []}
        self.changes, self.app_status = "", 0

    @property
    def base(self):
        return self.home / ".local/opt/cpa-management"

    @property
    def units(self):
        return self.home / ".config/systemd/user"

    @property
    def config(self):
        return self.home / ".config/cpa-management/config.json"

    def changed(self):
        """Os comandos corridos que mudam alguma coisa."""
        reading = ("list", "is-enabled", "show", "rev-parse", "status", "--check-notify")
        return [" ".join(command) for command in self.ran if not any(word in command for word in reading)]

    def files(self):
        return {str(path.relative_to(self.home)): os.readlink(path) if path.is_symlink() else
                path.read_bytes() if path.is_file() else None for path in sorted(self.home.rglob("*"))}

    def run(self, command, **options):
        self.ran.append(command)
        line = " ".join(command)
        if any(text in line for text in self.failing):
            return types.SimpleNamespace(returncode=1, stdout="", stderr="it broke\n")
        out = self.answer(command, options)
        code, out = out if isinstance(out, tuple) else (0, out)
        return types.SimpleNamespace(returncode=code, stdout=out or "", stderr="not ready\n" if code else "")

    def answer(self, command, options):
        name, words = command[0], command[1:]
        if name in ("claude", "codex"):
            return self.tool(name, words[1:])
        if name == "systemctl":
            return self.systemctl(words[1:])
        if name == "/usr/bin/python3" and words[-1] == "--check-notify":
            self.checked = options["env"]
            return 0 if self.ready else 1, ""
        if name == "ssh":
            return json.dumps(self.report)
        if name == "git":
            return COMMIT + "\n" if "rev-parse" in words else self.changes
        if name == str(setup.APP_SCRIPT):
            return self.app_status, ""
        raise AssertionError("an unexpected command ran: " + repr(command))

    def tool(self, name, words):
        where, plugins = self.marketplaces.get(name), self.plugins[name]
        if words == ["marketplace", "list", "--json"]:
            entry = {"name": "cpa-management", "path" if name == "claude" else "root": where}
            entries = [{"name": "another"}] + ([entry] if where else [])
            return json.dumps(entries if name == "claude" else {"marketplaces": entries})
        if words == ["list", "--json"]:
            entries = [{"id" if name == "claude" else "pluginId": plugin} for plugin in plugins]
            return json.dumps(entries if name == "claude" else {"installed": entries})
        if words[:2] == ["marketplace", "add"]:
            # O Codex guarda a pasta da versão; o Claude Code guarda o caminho que recebeu.
            self.marketplaces[name] = words[2] if name == "claude" else str(Path(words[2]).resolve())
        elif words[:2] == ["marketplace", "remove"]:
            del self.marketplaces[name]
        elif words[0] in ("install", "add"):
            plugins.append(words[1])
        elif words[0] in ("uninstall", "remove"):
            plugins.remove(words[1])
        elif words[0] != "update" and words[:2] != ["marketplace", "update"]:
            raise AssertionError("an unexpected command ran: " + repr([name, *words]))

    def systemctl(self, words):
        if words[0] == "is-enabled":
            return "enabled\n" if self.timer else "linked\n"
        if words[0] == "show":
            return self.environment + "\n"
        if words[0] in ("enable", "disable"):
            self.timer = words[0] == "enable"
            if not self.timer:
                (self.units / words[-1]).unlink()
        elif words != ["daemon-reload"]:
            raise AssertionError("an unexpected command ran: " + repr(words))


@contextmanager
def machine(platform="linux", pools=()):
    with fictitious.home() as home:
        world = World(home)
        for number, name in enumerate(pools):
            add_pool(world, name, 1234 + number)
        with patch.object(subprocess, "run", world.run), patch.object(setup, "PLATFORM", platform), \
                patch.object(shutil, "which", lambda name: name if name in world.programs else None):
            yield world


def add_pool(world, name, port):
    entry = fictitious.add_pool(world.home, name, port)
    world.units.mkdir(parents=True, exist_ok=True)
    (world.units / entry["unit"]).write_text("[Service]\nWorkingDirectory=" + str(Path(entry["config"]).parent) + "\n")
    (world.units / f"history-of-{name}.service").write_text("[Service]\nWorkingDirectory=" + entry["keeper"] + "\n")
    return entry


def install(*args, answers=()):
    """Corre o install.py como no terminal. Devolve o código de saída e o que escreveu."""
    output, replies = StringIO(), iter(answers)

    def reply(prompt=""):
        output.write(prompt + "\n")
        try:
            return next(replies)
        except StopIteration:
            raise EOFError

    if Path.home() == REAL_HOME:
        raise RuntimeError("the installer only runs on a fictitious machine")
    with patch("builtins.input", reply), patch.object(socket, "gethostname", return_value="cpa-host"), \
            redirect_stdout(output), redirect_stderr(output):
        try:
            code = setup.main(list(args))
        except SystemExit as stop:
            code = stop.code
    return code, output.getvalue()


@contextmanager
def release(version):
    """O checkout com outra versão nos manifestos, sem lhe tocar: só o que o stage lê muda."""
    with fictitious.tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        for folder in ("plugins/cpa-management", "systemd"):
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__", "test"))
        for kind in ("claude", "codex"):
            path = root / f"plugins/cpa-management/.{kind}-plugin/plugin.json"
            path.write_text(json.dumps(dict(json.loads(path.read_text()), version=version)))
        with patch.object(setup.stage, "ROOT", root):
            yield root


class FirstInstall(unittest.TestCase):
    def test_a_server_is_recognised_and_gets_the_commands_and_the_configuration(self):
        with machine(pools=["alpha"]) as world:
            code, output = install("--yes")
            self.assertEqual(code, 0, output)
            self.assertIn("This machine is the CPA server", output)
            self.assertEqual((world.base / "current").resolve(), world.base / "versions" / VERSION)
            for name in COMMANDS:
                self.assertEqual(os.readlink(world.home / ".local/bin" / name),
                                 str(world.base / "current/plugin/scripts" / name))
            data = json.loads(world.config.read_text())
            self.assertEqual((data["server"], [pool["name"] for pool in data["pools"]]), ("cpa-host", ["pool-of-alpha"]))
            self.assertEqual(world.config.stat().st_mode & 0o777, 0o600)
            # Sem ser pedido, nada de opcional entra.
            self.assertEqual(world.changed(), [])
            self.assertFalse((world.units / setup.UNITS[1]).is_symlink())

    def test_a_client_asks_the_server_and_needs_its_alias_said(self):
        with machine() as world:
            code, output = install("--yes")
            self.assertEqual(code, 1)
            self.assertIn("--client SSH_ALIAS", output)
            self.assertEqual(world.files(), {})
            code, output = install("--yes", "--client", fictitious.ALIAS)
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(world.config.read_text()),
                             {"server": fictitious.SERVER, "ssh": fictitious.ALIAS, "pools": ["alpha"]})
            # Da segunda vez a configuração já diz o que a máquina é.
            code, output = install("--yes")
            self.assertEqual(code, 0, output)
            self.assertIn("This machine is a client", output)
            self.assertIn("already up to date", output)

    def test_the_option_wins_over_what_is_found(self):
        with machine(pools=["alpha"]) as world:
            code, output = install("--yes", "--client", fictitious.ALIAS)
            self.assertEqual(code, 0, output)
            self.assertIn("ssh", json.loads(world.config.read_text()))
            code, output = install("--yes", "--server", "chosen")
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(world.config.read_text())["server"], "chosen")
            self.assertIn("The earlier file is kept beside it", output)
            self.assertIn("ssh", json.loads(world.config.with_name("config.json.bak").read_text()))

    def test_the_questions_lead_to_the_same_installation(self):
        with machine(pools=["alpha"]) as world:
            code, output = install(answers=["my-server", "main", "y", "maybe", "n", "y", "", "y"])
            self.assertEqual(code, 0, output)
            self.assertEqual([pool["name"] for pool in json.loads(world.config.read_text())["pools"]], ["main"])
            self.assertEqual(world.plugins, {"claude": [setup.PLUGIN], "codex": []})
            self.assertTrue(world.timer)
            self.assertIn("Answer y or n.", output)
        with machine() as world:
            code, output = install(answers=[fictitious.ALIAS, "", "", ""])
            self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(world.config.read_text())["ssh"], fictitious.ALIAS)

    def test_a_no_or_the_end_of_the_answers_changes_nothing(self):
        for answers in (["", "", "", "", "", "n"], ["", ""], []):
            with machine(pools=["alpha"]) as world:
                before = world.files()
                code, output = install(answers=answers)
                self.assertEqual(code, 1, output)
                self.assertEqual(world.files(), before)
                self.assertEqual(world.changed(), [])

    def test_a_server_that_does_not_answer_leaves_the_client_as_it_was(self):
        with machine() as world:
            world.failing = ("ssh",)
            code, output = install("--yes", "--client", fictitious.ALIAS)
            self.assertEqual(code, 1)
            self.assertIn("did not answer", output)
            self.assertEqual(world.files(), {})


class Preview(unittest.TestCase):
    def test_a_preview_says_everything_and_changes_nothing(self):
        with machine(pools=["alpha"]) as world:
            before = world.files()
            code, output = install("--dry-run", "--claude", "--codex", "--alerts", "--alert-channel", "webhook")
            self.assertEqual(code, 0, output)
            for text in (f"Install version {VERSION}", "pools pool-of-alpha", "Claude Code plugin", "Codex plugin",
                         "through webhook", "Nothing was changed"):
                self.assertIn(text, output)
            self.assertEqual(world.files(), before)
            self.assertEqual(world.changed(), [])

    def test_the_preview_of_a_client_does_not_ask_the_server(self):
        with machine() as world:
            code, output = install("--dry-run", "--client", fictitious.ALIAS)
            self.assertEqual(code, 0, output)
            self.assertNotIn("ssh", [command[0] for command in world.ran])
            self.assertEqual(world.files(), {})
            self.assertEqual(install("--dry-run", "--client=-oProxyCommand=true")[0], 1)

    def test_update_and_uninstall_have_a_preview_too(self):
        with machine(pools=["alpha"]) as world:
            install("--yes", "--claude", "--alerts")
            before, ran = world.files(), world.changed()
            for command in ("update", "uninstall"):
                code, output = install(command, "--dry-run")
                self.assertEqual(code, 0, output)
                self.assertIn("Preview only", output)
            self.assertEqual((world.files(), world.changed()), (before, ran))


class WhatIsAlreadyThere(unittest.TestCase):
    def test_a_file_or_a_link_of_the_person_stops_before_any_change(self):
        for make in (lambda path: path.write_text("mine"), lambda path: path.symlink_to("/elsewhere/cpa-status")):
            with machine(pools=["alpha"]) as world:
                path = world.home / ".local/bin/cpa-status"
                path.parent.mkdir(parents=True)
                make(path)
                before = world.files()
                code, output = install("--yes", "--claude")
                self.assertEqual(code, 1)
                self.assertIn(f"Preserving {path}", output)
                self.assertEqual(world.files(), before)
                self.assertEqual(world.changed(), [])

    def test_a_linked_configuration_that_needs_a_change_stops_before_any_change(self):
        with machine(pools=["alpha"]) as world:
            mine = world.home / "dotfiles.json"
            mine.write_text("{}")
            world.config.parent.mkdir(parents=True)
            world.config.symlink_to(mine)
            before = world.files()
            code, output = install("--yes")
            self.assertEqual(code, 1)
            self.assertIn("link to a file of yours", output)
            self.assertEqual(world.files(), before)

    def test_the_private_files_and_the_state_are_never_touched(self):
        with machine(pools=["alpha"]) as world:
            private = [world.config.with_name("pushover.conf"), world.config.with_name("webhook.json"),
                       world.home / ".local/state/cpa-management/alerts/thresholds.json"]
            for path in private:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fictitious-secret")
                path.chmod(0o600)
            stamps = [path.stat() for path in private]
            said = "".join(install(*args)[1] for args in (("--yes", "--alerts"), ("update", "--yes"), ("uninstall", "--yes")))
            self.assertNotIn("fictitious-secret", said)
            self.assertEqual([(path.read_text(), path.stat().st_mtime_ns) for path in private],
                             [("fictitious-secret", stamp.st_mtime_ns) for stamp in stamps])
            self.assertTrue(world.config.is_file())

    def test_a_home_of_another_user_is_refused(self):
        with machine(pools=["alpha"]) as world, patch.object(os, "geteuid", return_value=os.getuid() + 1):
            before = world.files()
            code, output = install("--yes")
            self.assertEqual(code, 1)
            self.assertIn("without sudo", output)
            self.assertEqual(world.files(), before)


class Plugins(unittest.TestCase):
    def test_each_tool_gets_the_plugin_once_and_a_second_run_refreshes_it(self):
        with machine(pools=["alpha"]) as world:
            code, output = install("--yes", "--claude", "--codex")
            self.assertEqual(code, 0, output)
            self.assertEqual(world.marketplaces, {"claude": str(world.base / "current"),
                                                  "codex": str(world.base / "versions" / VERSION)})
            self.assertEqual(world.plugins, {"claude": [setup.PLUGIN], "codex": [setup.PLUGIN]})
            world.ran.clear()
            code, output = install("--yes", "--no-codex")
            self.assertEqual(code, 0, output)
            self.assertEqual(world.changed(), ["claude plugin marketplace update cpa-management",
                                               f"claude plugin update {setup.PLUGIN}"])

    def test_someone_elses_marketplace_or_plugin_is_left_alone(self):
        for tool in ("claude", "codex"):
            with machine(pools=["alpha"]) as world:
                world.marketplaces[tool] = "/elsewhere/cpa-management"
                before = world.files()
                code, output = install("--yes", "--" + tool)
                self.assertEqual(code, 1)
                self.assertIn("/elsewhere/cpa-management", output)
                self.assertEqual(world.files(), before)
                # Sem ser pedido, o resto instala-se e a ferramenta fica como está.
                self.assertEqual(install("--yes")[0], 0)
                self.assertEqual(world.changed(), [])
            with machine(pools=["alpha"]) as world:
                world.plugins[tool] = ["cpa-management@another"]
                before = world.files()
                code, output = install("--yes", "--" + tool)
                self.assertEqual(code, 1)
                self.assertIn("already has this plugin as cpa-management@another", output)
                self.assertEqual(world.changed(), [])
                self.assertEqual(world.files(), before)

    def test_a_tool_that_is_not_here_stops_only_when_it_is_asked_for(self):
        with machine(pools=["alpha"]) as world:
            world.programs = {"systemctl"}
            code, output = install("--yes", "--codex")
            self.assertEqual(code, 1)
            self.assertIn("codex is not in your PATH", output)
            self.assertFalse(world.base.exists())
            self.assertEqual(install("--yes", "--no-codex")[0], 0)

    def test_a_plugin_that_fails_leaves_the_commands_and_says_so(self):
        with machine(pools=["alpha"]) as world:
            world.failing = ("claude plugin install",)
            code, output = install("--yes", "--claude", "--codex")
            self.assertEqual(code, 1)
            self.assertIn("Claude Code: not done. ", output)
            self.assertIn("it broke", output)
            self.assertEqual(world.plugins["codex"], [setup.PLUGIN])
            self.assertTrue(world.config.is_file())


class Alerts(unittest.TestCase):
    def test_the_timer_is_enabled_after_the_channel_is_checked_and_nothing_is_sent(self):
        with machine(pools=["alpha"]) as world, patch.dict(os.environ, CPA_ALERT_CHANNEL="from-the-terminal"):
            world.environment = 'CPA_ALERT_CHANNEL=webhook "CPA_WEBHOOK_CONFIG=/srv/a b.json" OTHER=1'
            code, output = install("--yes", "--alerts", "--alert-channel", "webhook")
            self.assertEqual(code, 0, output)
            self.assertTrue(world.timer)
            for unit in setup.UNITS:
                self.assertEqual(os.readlink(world.units / unit), str(world.base / "current/systemd" / unit))
            self.assertEqual(setup.channel_file(world.home).read_text(), setup.WEBHOOK)
            # A verificação corre com as definições do serviço, e não com as deste terminal.
            self.assertEqual({key: value for key, value in world.checked.items() if key.startswith("CPA_")},
                             {"CPA_ALERT_CHANNEL": "webhook", "CPA_WEBHOOK_CONFIG": "/srv/a b.json"})
            words = [word for command in world.ran for word in command]
            self.assertNotIn("--notify", words)
            self.assertNotIn("start", words)
            checked = [index for index, command in enumerate(world.ran) if "--check-notify" in command]
            enabled = [index for index, command in enumerate(world.ran) if "enable" in command]
            self.assertLess(checked[0], enabled[0])

    def test_a_channel_that_is_not_ready_leaves_the_timer_off(self):
        with machine(pools=["alpha"]) as world:
            world.ready = False
            code, output = install("--yes", "--alerts")
            self.assertEqual(code, 1)
            self.assertIn("the timer was not enabled", output)
            self.assertFalse(world.timer)
            # Uma segunda execução sem o pedir não o liga; pedido, e com o canal pronto, liga.
            world.ready = True
            self.assertEqual(install("--yes")[0], 0)
            self.assertFalse(world.timer)
            self.assertEqual(install("--yes", "--alerts")[0], 0)
            self.assertTrue(world.timer)

    def test_units_and_settings_of_the_person_stop_the_alerts_before_any_change(self):
        def foreign_unit(world):
            (world.units / setup.UNITS[1]).write_text("mine")

        def another_sender(world):
            (world.units / "my-alerts.service").write_text("[Service]\nExecStart=%h/.local/bin/cpa-status --notify\n")

        def another_channel(world):
            path = setup.channel_file(world.home)
            path.parent.mkdir()
            path.write_text("[Service]\nEnvironment=CPA_ALERT_CHANNEL=webhook\nEnvironment=CPA_TIMEZONE=Europe/Lisbon\n")

        for spoil in (foreign_unit, another_sender, another_channel):
            with machine(pools=["alpha"]) as world:
                spoil(world)
                before = world.files()
                code, output = install("--yes", "--alerts", "--alert-channel", "pushover")
                self.assertEqual(code, 1, spoil)
                self.assertEqual(world.files(), before)
                self.assertEqual(world.changed(), [])

    def test_alerts_are_for_a_linux_server(self):
        with machine() as world:
            code, output = install("--yes", "--client", fictitious.ALIAS, "--alerts")
            self.assertEqual(code, 1)
            self.assertIn("on the CPA server only", output)
            self.assertEqual(world.files(), {})
        with machine("darwin", ["alpha"]) as world:
            self.assertEqual(install("--yes", "--alerts")[0], 1)
            self.assertFalse(world.base.exists())


class App(unittest.TestCase):
    @contextmanager
    def checkout(self, record="commit " + COMMIT + "\ntree clean\ncdhash " + "b" * 40 + "\n"):
        with machine("darwin") as world, fictitious.tempfile.TemporaryDirectory() as temp:
            world.programs = set()
            if record:
                (Path(temp) / ".build/bundle").mkdir(parents=True)
                (Path(temp) / ".build/bundle/assembled-from").write_text(record)
            with patch.object(setup, "ROOT", Path(temp)):
                yield world

    def ran(self, world):
        return [command[1:] for command in world.ran if command[0] == str(setup.APP_SCRIPT)]

    def test_an_assembled_and_clean_checkout_hands_over_to_the_app_installer(self):
        with self.checkout() as world:
            code, output = install("--client", fictitious.ALIAS, "--app", answers=["y"])
            self.assertEqual(code, 0, output)
            self.assertEqual(self.ran(world), [["install"]])
            world.app_status = 1
            code, output = install("update", "--app", answers=["y"])
            self.assertEqual(code, 1)
            self.assertIn("scripts/install.sh install did not finish", output)

    def test_without_one_the_app_is_not_offered_and_asking_for_it_stops(self):
        cases = [(None, ""), ("commit " + "c" * 40 + "\ntree clean\n", ""), ("commit " + COMMIT + "\ntree dirty\n", ""),
                 ("commit " + COMMIT + "\ntree clean\n", " M README.md\n")]
        for record, changes in cases:
            with self.checkout(record) as world:
                world.changes = changes
                code, output = install("--client", fictitious.ALIAS, "--app", answers=["y"])
                self.assertEqual(code, 1, record)
                self.assertEqual(world.files(), {})
                code, output = install("--client", fictitious.ALIAS, answers=["y"])
                self.assertEqual(code, 0, output)
                self.assertIn("Not offered: menu bar app", output)
                self.assertEqual(self.ran(world), [])

    def test_it_never_comes_with_yes_and_only_leaves_when_asked(self):
        with self.checkout() as world:
            self.assertEqual(install("--yes", "--app", "--client", fictitious.ALIAS)[0], 2)
            self.assertEqual(install("--yes", "--client", fictitious.ALIAS)[0], 0)
            code, output = install("uninstall", "--yes")
            self.assertEqual(code, 0, output)
            self.assertIn("Keep the menu bar app", output)
            self.assertEqual(self.ran(world), [])
            world.app_status = 1
            self.assertEqual(install("--yes", "--client", fictitious.ALIAS)[0], 0)
            # A app tem uma ação a meio: nada mais sai.
            self.assertEqual(install("uninstall", "--yes", "--app")[0], 1)
            self.assertTrue((world.home / ".local/bin/cpa-status").exists())
            world.app_status = 0
            self.assertEqual(install("uninstall", "--yes", "--app")[0], 0)
            self.assertFalse(world.base.exists())


class Update(unittest.TestCase):
    def test_update_checks_for_a_conflicting_plugin_before_changing_the_release(self):
        with machine(pools=["alpha"]) as world:
            with release("2.9.0"):
                self.assertEqual(install("--yes", "--codex")[0], 0)
            world.plugins["codex"].append("cpa-management@another")
            before = world.files()
            code, output = install("update", "--yes")
            self.assertEqual(code, 1)
            self.assertIn("already has this plugin", output)
            self.assertEqual(world.files(), before)

    def test_an_update_moves_the_version_and_the_plugins_and_nothing_else(self):
        with machine(pools=["alpha"]) as world:
            with release("2.9.0"):
                self.assertEqual(install("--yes", "--claude", "--codex", "--alerts")[0], 0)
            config, links = world.config.read_text(), {name: (world.home / ".local/bin" / name).lstat().st_ino
                                                       for name in COMMANDS}
            world.timer = False
            world.ran.clear()
            code, output = install("update", "--yes")
            self.assertEqual(code, 0, output)
            self.assertIn("over 2.9.0", output)
            self.assertEqual((world.base / "current").resolve().name, VERSION)
            self.assertTrue((world.base / "versions/2.9.0").is_dir())
            self.assertEqual(world.config.read_text(), config)
            self.assertEqual({name: (world.home / ".local/bin" / name).lstat().st_ino for name in COMMANDS}, links)
            self.assertEqual(world.marketplaces["codex"], str(world.base / "versions" / VERSION))
            # Um temporizador que a pessoa desligou continua desligado.
            self.assertFalse(world.timer)
            self.assertIn("systemctl --user daemon-reload", world.changed())

    def test_an_update_needs_an_installation_and_does_not_go_back(self):
        with machine(pools=["alpha"]) as world:
            code, output = install("update", "--yes")
            self.assertEqual(code, 1)
            self.assertIn("no versioned installation", output)
            self.assertFalse(world.base.exists())
            with release("99.0.0"):
                self.assertEqual(install("--yes")[0], 0)
            for command in ("update", "setup"):
                code, output = install(command, "--yes")
                self.assertEqual(code, 1)
                self.assertIn("older than 99.0.0", output)
            self.assertEqual((world.base / "current").resolve().name, "99.0.0")

    def test_a_configuration_the_new_version_refuses_stops_the_update(self):
        with machine(pools=["alpha"]) as world:
            with release("2.9.0"):
                self.assertEqual(install("--yes")[0], 0)
            world.config.write_text("{}")
            code, output = install("update", "--yes")
            self.assertEqual(code, 1)
            self.assertIn("would refuse", output)
            self.assertEqual((world.base / "current").resolve().name, "2.9.0")
            self.assertEqual(world.config.read_text(), "{}")

    def test_the_options_of_setup_are_not_for_the_other_commands(self):
        with machine(pools=["alpha"]):
            for args in (("update", "--client", "a"), ("uninstall", "--no-claude"), ("--alert-channel", "webhook"),
                         ("--client", "a", "--server", "b")):
                self.assertEqual(install(*args)[0], 2, args)


class Uninstall(unittest.TestCase):
    def test_everything_the_setup_made_goes_and_the_configuration_stays(self):
        with machine(pools=["alpha"]) as world:
            before = world.files()
            install("--yes", "--claude", "--codex", "--alerts", "--alert-channel", "webhook")
            code, output = install("uninstall", "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual((world.marketplaces, world.plugins, world.timer), ({}, {"claude": [], "codex": []}, False))
            left = {path for path, content in world.files().items() if content is not None} - set(before)
            self.assertEqual(left, {".config/cpa-management/config.json"})
            self.assertIn(f"Keep {world.config.parent}", output)
            code, output = install("uninstall", "--yes")
            self.assertEqual(code, 0)
            self.assertIn("Nothing of this installation is here", output)

    def test_it_asks_and_a_no_keeps_everything(self):
        with machine(pools=["alpha"]) as world:
            install("--yes")
            before = world.files()
            for answers in ([""], ["n"], []):
                self.assertEqual(install("uninstall", answers=answers)[0], 1)
                self.assertEqual(world.files(), before)
            self.assertEqual(install("uninstall", answers=["y"])[0], 0)
            self.assertFalse(world.base.exists())

    def test_what_changed_or_belongs_to_the_person_stays(self):
        with machine(pools=["alpha"]) as world:
            install("--yes", "--alerts", "--alert-channel", "webhook")
            channel = setup.channel_file(world.home)
            channel.write_text(setup.WEBHOOK + "Environment=CPA_TIMEZONE=Europe/Lisbon\n")
            edited = world.base / "versions" / VERSION / "plugin/README.md"
            edited.write_text("mine")
            world.marketplaces["claude"] = "/elsewhere"
            code, output = install("uninstall", "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(edited.read_text(), "mine")
            self.assertIn(f"Keep {world.base / 'versions' / VERSION}", output)
            self.assertIn("CPA_TIMEZONE", channel.read_text())
            self.assertEqual(world.marketplaces, {"claude": "/elsewhere"})
            self.assertFalse((world.home / ".local/bin/cpa-status").is_symlink())

    def test_a_failure_stops_before_the_commands_go(self):
        for failing in ("systemctl --user disable", "codex plugin remove"):
            with machine(pools=["alpha"]) as world:
                install("--yes", "--codex", "--alerts")
                world.failing = (failing,)
                code, output = install("uninstall", "--yes")
                self.assertEqual(code, 1, output)
                self.assertTrue((world.home / ".local/bin/cpa-status").exists())
                world.failing = ()
                self.assertEqual(install("uninstall", "--yes")[0], 0)
                self.assertFalse(world.base.exists())


if __name__ == "__main__":
    unittest.main()
