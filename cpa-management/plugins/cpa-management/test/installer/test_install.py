"""O instalador do CLI: os atalhos e a configuração, em pastas temporárias, sem rede e sem SSH."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import shutil
import site
import socket
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cli"))
import fictitious

COMMANDS = ("cpa-inventory", "cpa-reauth", "cpa-status")
REAL_HOME = Path.home()
HOSTNAME = "cpa-host"


@contextmanager
def machine():
    """Uma máquina fictícia: a pasta pessoal temporária e, lá dentro, a pasta do plugin tal como
    chega num arquivo. Devolve a pasta pessoal e a pasta dos comandos."""
    with fictitious.home() as root:
        scripts = root / "unpacked/cpa-management/scripts"
        shutil.copytree(fictitious.SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__"))
        yield root, scripts


def install(scripts, *args, answers=()):
    """Corre o instalador como no terminal. Devolve o código de saída e o que escreveu."""
    output, replies = StringIO(), iter(answers)

    def reply(prompt=""):
        output.write(prompt)
        try:
            return next(replies)
        except StopIteration:
            raise EOFError

    # Nenhum teste escreve na pasta pessoal verdadeira: o instalador só corre numa máquina fictícia.
    if Path.home() == REAL_HOME or REAL_HOME in scripts.parents:
        raise RuntimeError("the installer only runs on a fictitious machine")
    installer = runpy.run_path(str(scripts / "install.py"))
    with patch.object(sys, "argv", [str(scripts / "install.py"), *args]), patch("builtins.input", reply), \
            patch.object(socket, "gethostname", return_value=HOSTNAME), \
            redirect_stdout(output), redirect_stderr(output):
        try:
            code = installer["main"]()
        except SystemExit as stop:
            code = stop.code
    return code, output.getvalue()


def add_unit(root, name, text):
    folder = root / ".config/systemd/user"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("[Service]\n" + text + "\n")


def add_served_pool(root, name, port):
    """Um pool fictício com a sua unidade do systemd e o seu Keeper, em pastas sem relação entre si."""
    entry = fictitious.add_pool(root, name, port)
    add_unit(root, entry["unit"], "ExecStart=" + str(Path(entry["config"]).parent / "cli-proxy-api"))
    add_unit(root, "history-of-" + name + ".service", "WorkingDirectory=" + entry["keeper"])
    return entry


def configuration(root):
    path = root / ".config/cpa-management/config.json"
    return json.loads(path.read_text()) if path.is_file() else None


def no_command(*args, **options):
    raise AssertionError("the installer ran a command: " + repr(args))


class Shortcuts(unittest.TestCase):
    def test_the_three_commands_get_a_shortcut_that_points_to_the_folder_the_installer_ran_from(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            code, output = install(scripts, "--yes")
            links = sorted((root / ".local/bin").iterdir())
            self.assertEqual(code, 0, output)
            self.assertEqual([link.name for link in links], list(COMMANDS))
            for link in links:
                self.assertTrue(link.is_symlink())
                self.assertEqual(Path(os.readlink(link)), scripts / link.name)
                self.assertTrue(os.access(link, os.X_OK))

    def test_commands_that_lost_the_executable_bit_in_the_archive_run_again(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            for name in COMMANDS:
                (scripts / name).chmod(0o644)
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            for name in COMMANDS:
                self.assertTrue(os.access(root / ".local/bin" / name, os.X_OK))

    def test_a_file_that_is_not_a_shortcut_is_left_as_it_is(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            (root / ".local/bin").mkdir(parents=True)
            (root / ".local/bin/cpa-status").write_text("mine")
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("cpa-status exists and is not a shortcut", output)
            self.assertEqual((root / ".local/bin/cpa-status").read_text(), "mine")
            self.assertEqual([path.name for path in (root / ".local/bin").iterdir()], ["cpa-status"])
            self.assertIsNone(configuration(root))

    def test_a_folder_the_installer_cannot_write_is_said_in_one_line(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            (root / ".local").mkdir()
            (root / ".local/bin").write_text("a file where the folder should be")
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertEqual(len(output.strip().splitlines()), 2, output)
            self.assertIn("install.py: ", output)
            self.assertIn(str(root / ".local/bin"), output)
            self.assertIsNone(configuration(root))

    def test_commands_that_are_already_executable_are_not_touched(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command), \
                patch.object(Path, "chmod", side_effect=PermissionError("not the owner")):
            add_served_pool(root, "alpha", 1234)
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)

    def test_without_the_commands_beside_it_the_installer_stops(self):
        with machine() as (root, scripts):
            for name in ("cpa-reauth", "cpa_monitor.py", "cpa_notify.py"):
                kept = (scripts / name).read_bytes()
                (scripts / name).unlink()
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 1)
                self.assertIn(name + " is missing", output)
                self.assertFalse((root / ".local/bin").exists())
                (scripts / name).write_bytes(kept)


class ServerConfiguration(unittest.TestCase):
    def test_the_pools_come_from_the_folders_the_units_name(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            alpha = fictitious.add_pool(root, "alpha", 1234)
            beta = fictitious.add_pool(root, "beta-2", 1235)
            # Uma unidade diz a pasta de onde corre; a outra, o ficheiro, com a pasta pessoal abreviada.
            add_unit(root, alpha["unit"], "WorkingDirectory=" + str(root / "srv/pool-of-alpha"))
            add_unit(root, beta["unit"],
                     "ExecStart=/usr/bin/env cli-proxy-api --config=%h/srv/pool-of-beta-2/config.yaml")
            # Um Keeper vem de uma unidade; o outro está ao lado da pasta do seu pool.
            add_unit(root, "history.service", "EnvironmentFile=-" + alpha["keeper"] + "/.env")
            shutil.move(beta["keeper"], root / "srv/history")
            add_unit(root, "unrelated.service", "ExecStart=/usr/bin/true --config /etc/unrelated.yaml")
            code, output = install(scripts, "--yes")
            path = root / ".config/cpa-management/config.json"
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root), {"server": HOSTNAME, "pools": [
                {"name": "pool-of-alpha", "config": alpha["config"], "keeper": alpha["keeper"],
                 "unit": "unit-of-alpha.service"},
                {"name": "pool-of-beta-2", "config": beta["config"], "keeper": str(root / "srv/history"),
                 "unit": "unit-of-beta-2.service"}]})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            # Os comandos aceitam o ficheiro tal como o instalador o escreveu.
            server, ssh, pools = fictitious.load("cpa-inventory")["settings"]()
            self.assertEqual((server, ssh, list(pools)), (HOSTNAME, None, ["pool-of-alpha", "pool-of-beta-2"]))

    def test_folders_reached_through_symbolic_links_are_written_where_they_lead(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            entry = fictitious.add_pool(root, "alpha", 1234)
            folder = Path(entry["config"]).parent
            # A unidade chega ao pool por uma ligação, o config.yaml é uma ligação, e o Keeper,
            # ao lado do pool, também.
            (root / "current").symlink_to(folder)
            (folder / "real.yaml").write_text((folder / "config.yaml").read_text())
            (folder / "config.yaml").unlink()
            (folder / "config.yaml").symlink_to(folder / "real.yaml")
            (root / "srv/history").symlink_to(entry["keeper"])
            add_unit(root, entry["unit"], "ExecStart=~/current/cli-proxy-api")
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root)["pools"], [
                {"name": "pool-of-alpha", "config": str(folder / "real.yaml"), "keeper": entry["keeper"],
                 "unit": entry["unit"]}])
            _, systemctl = fictitious.systemd()
            with patch.object(subprocess, "run", systemctl):
                report = fictitious.load("cpa-inventory")
                self.assertEqual(report["pool"](report["settings"]()[2]["pool-of-alpha"], False, {})["port"], 1234)

    def test_an_earlier_configuration_that_is_damaged_is_replaced(self):
        for damaged in ('{"server": 7, "pools": 3}', '{"server": "two words", "pools": []}', '{"pools": [1, {"name": 2}]}', "[]", "not json",
                        '{"server": "s", "pools": [{"name": "x", "config": ["a"], "keeper": "/k", "unit": "u"}]}',
                        '{"server": "s", "pools": [{"name": "X", "config": "/c", "keeper": "/k", "unit": "u"}]}',
                        '{"server": "s", "pools": [{"name": "x", "config": "/c", "keeper": "/k", "unit": "-u"}]}'):
            with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
                add_served_pool(root, "alpha", 1234)
                path = root / ".config/cpa-management/config.json"
                path.parent.mkdir(parents=True)
                path.write_text(damaged)
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual([pool["name"] for pool in configuration(root)["pools"]], ["pool-of-alpha"], damaged)
                # Um nome de servidor que serve fica; o que não serve dá lugar ao nome da máquina.
                self.assertEqual(configuration(root)["server"], "s" if '"server": "s"' in damaged else HOSTNAME,
                                 damaged)
                fictitious.load("cpa-inventory")["settings"]()

    def test_the_names_proposed_can_be_changed_and_a_bad_name_is_asked_again(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            add_served_pool(root, "beta-2", 1235)
            code, output = install(scripts, answers=["my-server", "Alpha One", "alpha", "alpha", "", "y"])
            data = configuration(root)
            self.assertEqual(code, 0, output)
            self.assertEqual(data["server"], "my-server")
            self.assertEqual([pool["name"] for pool in data["pools"]], ["alpha", "pool-of-beta-2"])
            self.assertIn("Use lower-case letters", output)
            self.assertIn("Another pool already has that name", output)

    def test_the_server_name_can_come_from_the_command_line(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            code, output = install(scripts, "--yes", "--server", "named-server")
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root)["server"], "named-server")

    def test_nothing_is_written_when_the_proposal_is_declined_or_the_answers_end(self):
        for answers in (["", "", "n"], [""]):
            with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
                add_served_pool(root, "alpha", 1234)
                code, output = install(scripts, answers=answers)
                self.assertEqual(code, 1)
                self.assertIsNone(configuration(root))
                self.assertEqual(list((root / ".config/cpa-management").glob("*")) if
                                 (root / ".config/cpa-management").exists() else [], [])

    def test_a_pool_without_its_keeper_is_left_out_and_said(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            lone = fictitious.add_pool(root, "beta-2", 1235)
            add_unit(root, lone["unit"], "WorkingDirectory=" + str(Path(lone["config"]).parent))
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual([pool["name"] for pool in configuration(root)["pools"]], ["pool-of-alpha"])
            self.assertIn("Left out: " + lone["config"], output)

    def test_a_keeper_the_commands_would_refuse_is_not_paired_with_the_pool(self):
        def another_host(keeper):
            (keeper / ".env").write_text("CPA_BASE_URL=http://cpa.test:1235\nCPA_MANAGEMENT_KEY=test\n")

        def no_key(keeper):
            (keeper / ".env").write_text("CPA_BASE_URL=http://localhost:1235\nCPA_MANAGEMENT_KEY=''\n")

        def linked_settings(keeper):
            (keeper / ".env").rename(keeper / "settings")
            (keeper / ".env").symlink_to(keeper / "settings")

        def linked_history(keeper):
            (keeper / "data").rename(keeper / "elsewhere")
            (keeper / "data").symlink_to(keeper / "elsewhere")

        def no_history(keeper):
            (keeper / "data/app.db").unlink()

        for spoil in (another_host, no_key, linked_settings, linked_history, no_history):
            with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
                add_served_pool(root, "alpha", 1234)
                beta = add_served_pool(root, "beta-2", 1235)
                spoil(Path(beta["keeper"]))
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual([pool["name"] for pool in configuration(root)["pools"]], ["pool-of-alpha"], spoil)
                self.assertIn("Left out: " + beta["config"], output)
                self.assertIn("CPA_BASE_URL=http://localhost:1235", output)

    def test_the_pair_the_installer_writes_is_the_one_the_commands_ask(self):
        asked = []

        def fetch(connection, path, key, method="GET", data=None):
            asked.append((connection.host, connection.port, key))
            return {"files": []}

        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            entry = add_served_pool(root, "alpha", 1234)
            # Outro Keeper, de outro pool, na mesma porta de outra máquina, e o certo com a barra no fim.
            stray = fictitious.add_pool(root, "stray", 1234)
            (Path(stray["keeper"]) / ".env").write_text("CPA_BASE_URL=http://cpa.test:1234\nCPA_MANAGEMENT_KEY=stray\n")
            add_unit(root, "a-stray-history.service", "WorkingDirectory=" + stray["keeper"])
            (Path(entry["keeper"]) / ".env").write_text("CPA_BASE_URL='http://localhost:1234/'\nCPA_MANAGEMENT_KEY=right\n")
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            status = fictitious.load("cpa-status")
            with patch.object(status["monitor"], "fetch", fetch):
                status["monitor"].management(Path(configuration(root)["pools"][0]["keeper"]), "localhost", 1234)
            self.assertEqual(asked, [("localhost", 1234, "right")])

    def test_a_pool_the_commands_would_refuse_is_left_out_and_said(self):
        def relative(folder):
            return "auth"

        def through_a_link(folder):
            (folder / "accounts").symlink_to(folder / "auth")
            return str(folder / "accounts")

        def not_a_folder(folder):
            (folder / "accounts").write_text("")
            return str(folder / "accounts")

        def nowhere(folder):
            return str(folder / "accounts")

        for spoil in (relative, through_a_link, not_a_folder, nowhere):
            with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
                add_served_pool(root, "alpha", 1234)
                beta = add_served_pool(root, "beta-2", 1235)
                path = Path(beta["config"])
                config = json.loads(path.read_text())
                config["oauth"]["auth-dir"] = spoil(path.parent)
                path.write_text(json.dumps(config))
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual([pool["name"] for pool in configuration(root)["pools"]], ["pool-of-alpha"], spoil)
                self.assertIn("Left out: " + beta["config"], output)
                self.assertIn("oauth.auth-dir", output)
                # Os comandos, eles próprios, recusam o pool que ficou de fora e leem o que ficou.
                _, systemctl = fictitious.systemd()
                inventory = fictitious.load("cpa-inventory")
                with patch.object(subprocess, "run", systemctl):
                    with self.assertRaises(Exception):
                        inventory["pool"](beta, False, {})
                    inventory["pool"](configuration(root)["pools"][0], False, {})

    def test_a_configuration_the_commands_beside_the_installer_refuse_is_not_written(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            (scripts / "cpa-inventory").write_text("def settings():\n    raise ValueError\n")
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("The commands would refuse this configuration", output)
            self.assertIsNone(configuration(root))
            self.assertEqual(os.environ["HOME"], str(root))

    def test_a_link_left_where_the_new_file_is_made_is_not_followed(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            outside = root / "outside.txt"
            outside.write_text("untouched")
            folder = root / ".config/cpa-management"
            folder.mkdir(parents=True)
            for leftover in (outside, root / "not-there-yet"):
                (folder / "config.json.new").symlink_to(leftover)
                (folder / "config.json").unlink(missing_ok=True)
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual(outside.read_text(), "untouched")
                self.assertFalse((root / "not-there-yet").exists())
                self.assertEqual([entry.name for entry in folder.iterdir()], ["config.json"])
                self.assertFalse((folder / "config.json").is_symlink())

    def test_a_unit_that_names_a_loop_of_links_is_passed_over(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            (root / "loop-a").symlink_to(root / "loop-b")
            (root / "loop-b").symlink_to(root / "loop-a")
            add_unit(root, "a-loop.service", "WorkingDirectory=" + str(root / "loop-a/inside"))
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual([pool["name"] for pool in configuration(root)["pools"]], ["pool-of-alpha"])

    def test_pyyaml_installed_for_the_user_only_is_said(self):
        def yaml(folder):
            return types.SimpleNamespace(safe_load=json.loads, __file__=folder + "/yaml/__init__.py")

        with machine() as (root, scripts), patch.object(subprocess, "run", no_command), \
                patch.object(site, "getusersitepackages", return_value="/home/cpa/user-site"):
            add_served_pool(root, "alpha", 1234)
            with patch.dict(sys.modules, {"yaml": yaml("/usr/lib/python3/dist-packages")}):
                self.assertNotIn("for your user only", install(scripts, "--yes")[1])
            with patch.dict(sys.modules, {"yaml": yaml("/home/cpa/user-site")}):
                code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertIn("PyYAML is installed for your user only", output)

    def test_without_a_pool_no_configuration_is_written(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            lone = fictitious.add_pool(root, "alpha", 1234)
            add_unit(root, "unrelated.service", "ExecStart=/usr/bin/true")
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("No pool found", output)
            self.assertIn("config.server.example.json", output)
            self.assertIsNone(configuration(root))
            self.assertNotIn(lone["config"], output)

    def test_no_key_reaches_the_configuration_or_the_screen(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            entry = add_served_pool(root, "alpha", 1234)
            (Path(entry["keeper"]) / ".env").write_text(
                "CPA_MANAGEMENT_KEY=fictitious-management-key\nCPA_BASE_URL=http://localhost:1234\n")
            code, output = install(scripts, "--yes")
            written = (root / ".config/cpa-management/config.json").read_text()
            self.assertEqual(code, 0, output)
            self.assertNotIn("fictitious-management-key", written + output)

    def test_without_pyyaml_the_server_is_told_to_install_it(self):
        with machine() as (root, scripts), patch.dict(sys.modules, {"yaml": None}):
            add_served_pool(root, "alpha", 1234)
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("PyYAML is required", output)
            self.assertIsNone(configuration(root))


class ClientConfiguration(unittest.TestCase):
    REPORT = {"machine": fictitious.SERVER, "pools": {"alpha": {"service": "active"}, "beta-2": {}},
              "incomplete": ["beta-2", "gamma", "gamma"]}

    def test_a_client_takes_the_server_name_and_the_pool_names_from_the_server(self):
        sent, ssh = fictitious.ssh(self.REPORT, 2)
        with machine() as (root, scripts), patch.object(subprocess, "run", ssh):
            code, output = install(scripts, "--client", fictitious.ALIAS)
            path = root / ".config/cpa-management/config.json"
            self.assertEqual(code, 1, "without --yes and without an answer, nothing is written")
            self.assertIsNone(configuration(root))
            code, output = install(scripts, "--client", fictitious.ALIAS, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root), {"server": fictitious.SERVER, "ssh": fictitious.ALIAS,
                                                   "pools": ["alpha", "beta-2", "gamma"]})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            server, alias, pools = fictitious.load("cpa-inventory")["settings"]()
            self.assertEqual((server, alias, list(pools)),
                             (fictitious.SERVER, fictitious.ALIAS, ["alpha", "beta-2", "gamma"]))
            self.assertEqual(sorted(path.name for path in (root / ".local/bin").iterdir()), list(COMMANDS))
        # O pedido é o que os comandos fazem: pelo atalho do servidor, sem agente e com a chave verificada.
        self.assertEqual(sent[-1], ["ssh", "-oBatchMode=yes", "-oConnectTimeout=5", "-oStrictHostKeyChecking=yes",
                                    "-oForwardAgent=no", "--", fictitious.ALIAS,
                                    'python3 -IB "$HOME/.local/bin/cpa-inventory" --local'])

    def test_an_answer_that_is_not_an_inventory_leaves_the_configuration_as_it_was(self):
        bad = [({"machine": "cpa server", "pools": {"alpha": {}}, "incomplete": []}, 0),
               ({"machine": fictitious.SERVER, "pools": {"-alpha": {}}, "incomplete": []}, 0),
               ({"machine": fictitious.SERVER, "pools": {}, "incomplete": []}, 0),
               ({"pools": {"alpha": {}}}, 0),
               ({"machine": fictitious.SERVER, "pools": "abc", "incomplete": []}, 0),
               ({"machine": fictitious.SERVER, "pools": ["alpha"], "incomplete": []}, 0),
               ({"machine": fictitious.SERVER, "pools": {"alpha": {}}, "incomplete": "abc"}, 0),
               ({"machine": fictitious.SERVER, "pools": {"alpha": {}}, "incomplete": [["beta"]]}, 0),
               ([], 0),
               (self.REPORT, 255)]
        for report, status in bad:
            _, ssh = fictitious.ssh(report, status)
            with machine() as (root, scripts), patch.object(subprocess, "run", ssh):
                before = fictitious.client(root, ["earlier"]).read_text()
                code, output = install(scripts, "--client", fictitious.ALIAS, "--yes")
                self.assertEqual(code, 1, report)
                self.assertIn("did not answer", output)
                self.assertEqual((root / ".config/cpa-management/config.json").read_text(), before)

    def test_ssh_that_fails_to_start_or_never_answers_is_said(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("ssh", 30)):
            with machine() as (root, scripts), patch.object(subprocess, "run", side_effect=error):
                code, output = install(scripts, "--client", fictitious.ALIAS, "--yes")
                self.assertEqual(code, 1)
                self.assertIn("did not answer", output)
                self.assertIsNone(configuration(root))

    def test_an_alias_that_could_pass_for_an_option_never_reaches_ssh(self):
        for alias in ("-oProxyCommand=true", "cpa alias", ""):
            with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
                code, output = install(scripts, "--client=" + alias, "--yes")
                self.assertEqual(code, 1)
                self.assertIsNone(configuration(root))

    def test_a_client_does_not_name_its_server(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            code, output = install(scripts, "--client", fictitious.ALIAS, "--server", "other")
            self.assertEqual(code, 2)
            self.assertFalse((root / ".local/bin").exists())


class SecondRun(unittest.TestCase):
    def test_a_second_run_on_the_server_keeps_the_names_the_order_and_the_shortcuts(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            add_served_pool(root, "beta-2", 1235)
            install(scripts, answers=["my-server", "zulu", "able", "y"])
            path = root / ".config/cpa-management/config.json"
            first = path.read_text()
            self.assertEqual([pool["name"] for pool in json.loads(first)["pools"]], ["zulu", "able"])
            path.chmod(0o644)
            # Um pool que chega depois entra no fim, com o nome da sua pasta.
            add_served_pool(root, "aaa", 1236)
            code, output = install(scripts, "--yes")
            data = configuration(root)
            self.assertEqual(code, 0, output)
            self.assertEqual(data["server"], "my-server")
            self.assertEqual(data["pools"][:2], json.loads(first)["pools"])
            self.assertEqual([pool["name"] for pool in data["pools"]], ["zulu", "able", "pool-of-aaa"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(link.name for link in (root / ".local/bin").iterdir()), list(COMMANDS))
            self.assertEqual([entry.name for entry in path.parent.iterdir()], ["config.json"])
            before = path.read_text()
            self.assertEqual(install(scripts, "--yes")[0], 0)
            self.assertEqual(path.read_text(), before)

    def test_a_second_run_never_drops_a_pool_it_does_not_find_again(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            alpha = add_served_pool(root, "alpha", 1234)
            beta = add_served_pool(root, "beta-2", 1235)
            hand = {"name": "by-hand", "config": "/srv/by-hand/config.yaml", "keeper": "/srv/by-hand-history",
                    "unit": "by-hand.service"}
            fictitious.server(root, [hand, {**beta, "name": "beta-2"}])
            # Um pool que a primeira execução escreveu perde o Keeper; outro foi escrito à mão.
            shutil.rmtree(beta["keeper"])
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root), {"server": fictitious.SERVER, "pools": [
                hand, {**beta, "name": "beta-2"}, {**alpha, "name": "pool-of-alpha"}]})
            self.assertIn("Kept as written: pool by-hand", output)
            self.assertIn("Kept as written: pool beta-2", output)
            self.assertNotIn("Left out", output)

    def test_a_pool_written_before_that_the_installer_now_refuses_is_kept_with_the_reason(self):
        def refused(entry):
            path = Path(entry["config"])
            config = json.loads(path.read_text())
            config["oauth"]["auth-dir"] = "auth"
            path.write_text(json.dumps(config))
            return "oauth.auth-dir has to be the absolute path of the accounts folder"

        def keeperless(entry):
            shutil.rmtree(entry["keeper"])
            return "No Usage Keeper folder"

        for spoil in (refused, keeperless):
            with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
                alpha = add_served_pool(root, "alpha", 1234)
                beta = add_served_pool(root, "beta-2", 1235)
                gone = {"name": "gone", "config": "/srv/gone/config.yaml", "keeper": "/srv/gone-history",
                        "unit": "gone.service"}
                fictitious.server(root, [alpha, beta, gone])
                reason = spoil(beta)
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual(configuration(root)["pools"], [alpha, beta, gone], spoil)
                kept = [line for line in output.splitlines() if "Kept as written: pool beta-2" in line]
                self.assertEqual(len(kept), 1, output)
                self.assertIn(reason, kept[0])
                self.assertNotIn("did not find it again", kept[0])
                self.assertIn("Kept as written: pool gone at /srv/gone/config.yaml. The installer did not find "
                              "it again.", output)
                self.assertNotIn("Left out", output)

    def test_a_pool_found_again_cannot_take_the_name_of_one_kept_as_written(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            fictitious.server(root, [{"name": "pool-of-alpha", "config": "/srv/gone/config.yaml",
                                      "keeper": "/srv/gone-history", "unit": "gone.service"}])
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual([pool["name"] for pool in configuration(root)["pools"]],
                             ["pool-of-alpha", "pool-of-alpha-2"])

    def test_a_second_run_keeps_the_unit_chosen_by_hand_when_two_units_name_the_pool(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            alpha = add_served_pool(root, "alpha", 1234)
            add_unit(root, "zz-also-alpha.service", "WorkingDirectory=" + str(Path(alpha["config"]).parent))
            install(scripts, "--yes")
            self.assertEqual(configuration(root)["pools"][0]["unit"], "unit-of-alpha.service")
            fictitious.server(root, [{**alpha, "unit": "zz-also-alpha.service"}])
            install(scripts, "--yes")
            self.assertEqual(configuration(root)["pools"][0]["unit"], "zz-also-alpha.service")
            fictitious.server(root, [{**alpha, "unit": "no-longer-there.service"}])
            install(scripts, "--yes")
            self.assertEqual(configuration(root)["pools"][0]["unit"], "unit-of-alpha.service")

    def test_a_second_run_keeps_the_keeper_chosen_by_hand_while_it_follows_the_pool(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            alpha = add_served_pool(root, "alpha", 1234)
            second = root / "srv/a-second-history"
            shutil.copytree(alpha["keeper"], second)
            add_unit(root, "a-second-history.service", "WorkingDirectory=" + str(second))
            fictitious.server(root, [alpha])
            install(scripts, "--yes")
            self.assertEqual(configuration(root)["pools"][0]["keeper"], alpha["keeper"])
            # Quando deixa de seguir o pool, o instalador volta a escolher.
            (Path(alpha["keeper"]) / ".env").write_text("CPA_BASE_URL=http://cpa.test:1234\nCPA_MANAGEMENT_KEY=test\n")
            install(scripts, "--yes")
            self.assertEqual(configuration(root)["pools"][0]["keeper"], str(second))

    def test_a_second_run_from_another_folder_moves_the_shortcuts_there(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            install(scripts, "--yes")
            moved = root / "elsewhere/scripts"
            shutil.copytree(scripts, moved)
            code, output = install(moved, "--yes")
            self.assertEqual(code, 0, output)
            for name in COMMANDS:
                self.assertEqual(Path(os.readlink(root / ".local/bin" / name)), moved / name)

    def test_a_machine_that_was_a_client_becomes_a_server_without_the_client_names(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            fictitious.client(root)
            add_served_pool(root, "alpha", 1234)
            code, output = install(scripts, "--yes", "--server", HOSTNAME)
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root)["server"], HOSTNAME)
            self.assertNotIn("ssh", configuration(root))

    def test_a_second_run_on_a_client_follows_the_server(self):
        with machine() as (root, scripts):
            for names in (["alpha"], ["alpha", "beta-2"]):
                _, ssh = fictitious.ssh({"machine": fictitious.SERVER, "pools": dict.fromkeys(names, {}),
                                         "incomplete": []})
                with patch.object(subprocess, "run", ssh):
                    code, output = install(scripts, "--client", fictitious.ALIAS, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual(configuration(root)["pools"], names)

    def test_a_second_run_on_a_client_needs_no_option(self):
        sent, ssh = fictitious.ssh({"machine": fictitious.SERVER, "pools": {"alpha": {}, "gamma": {}},
                                    "incomplete": []})
        with machine() as (root, scripts), patch.object(subprocess, "run", ssh):
            fictitious.client(root)
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(configuration(root), {"server": fictitious.SERVER, "ssh": fictitious.ALIAS,
                                                   "pools": ["alpha", "gamma"]})
            self.assertEqual(sent[0][-2], fictitious.ALIAS)
            self.assertIn("This machine is a client", output)


class WhatIsNotTheInstallers(unittest.TestCase):
    """Os atalhos da instalação versionada e os ficheiros da pessoa ficam onde estão."""

    @contextmanager
    def staged(self):
        """Uma máquina com a instalação versionada: current leva à versão que tem os comandos."""
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            release = root / ".local/opt/cpa-management/versions/3.0.0/plugin/scripts"
            shutil.copytree(scripts, release)
            current = root / ".local/opt/cpa-management/current"
            current.symlink_to(release.parents[1])
            add_served_pool(root, "alpha", 1234)
            yield root, scripts, release, current / "plugin/scripts"

    def link(self, root, folder, names=COMMANDS):
        (root / ".local/bin").mkdir(parents=True, exist_ok=True)
        for name in names:
            (root / ".local/bin" / name).symlink_to(folder / name)

    def links(self, root):
        return {link.name: os.readlink(link) for link in (root / ".local/bin").iterdir()}

    def test_the_shortcuts_of_the_versioned_installation_stay_and_a_missing_one_joins_them(self):
        for names in (COMMANDS, COMMANDS[:1]):
            with self.staged() as (root, scripts, _, current):
                self.link(root, current, names)
                before = {name: (root / ".local/bin" / name).lstat().st_ino for name in names}
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 0, output)
                self.assertEqual(self.links(root), {name: str(current / name) for name in COMMANDS})
                self.assertEqual(before, {name: (root / ".local/bin" / name).lstat().st_ino for name in names})
                self.assertIn("versioned installation", output)

    def test_from_inside_the_versioned_installation_the_shortcuts_follow_its_current_version(self):
        with self.staged() as (root, _, release, current):
            code, output = install(release, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(self.links(root), {name: str(current / name) for name in COMMANDS})

    def test_a_versioned_installation_that_is_incomplete_is_not_taken_over(self):
        with self.staged() as (root, scripts, _, current):
            self.link(root, current)
            (root / ".local/opt/cpa-management/current").unlink()
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("incomplete", output)
            self.assertEqual(self.links(root), {name: str(current / name) for name in COMMANDS})

    def test_a_shortcut_that_leads_elsewhere_stops_the_installer_before_any_change(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            for target in (root / "mine/cpa-status", root / "mine/scripts/other-name"):
                (root / ".local/bin").mkdir(parents=True, exist_ok=True)
                link = root / ".local/bin/cpa-status"
                link.symlink_to(target)
                code, output = install(scripts, "--yes")
                self.assertEqual(code, 1)
                self.assertIn("did not make", output)
                self.assertEqual(self.links(root), {"cpa-status": str(target)})
                self.assertIsNone(configuration(root))
                link.unlink()

    def test_after_the_folder_moves_the_shortcuts_follow_it(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            install(scripts, "--yes")
            moved = root / "elsewhere/scripts"
            shutil.move(scripts, moved)
            code, output = install(moved, "--yes")
            self.assertEqual(code, 0, output)
            self.assertEqual(self.links(root), {name: str(moved / name) for name in COMMANDS})

    def test_a_configuration_that_would_lose_something_is_kept_beside_the_new_one(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            path = fictitious.client(root)
            folder = path.parent
            first = path.read_text()
            (folder / "config.json.bak").write_text("mine")
            code, output = install(scripts, "--yes", "--server", HOSTNAME)
            self.assertEqual(code, 0, output)
            copy = folder / "config.json.bak-2"
            self.assertEqual((copy.read_text(), copy.stat().st_mode & 0o777), (first, 0o600))
            self.assertEqual((folder / "config.json.bak").read_text(), "mine")
            self.assertIn(str(copy), output)
            # Sem nada a perder, não há cópia, e sem nada a mudar, o ficheiro é o mesmo.
            add_served_pool(root, "beta-2", 1235)
            install(scripts, "--yes")
            self.assertEqual(len(configuration(root)["pools"]), 2)
            inode = path.stat().st_ino
            self.assertIn("already up to date", install(scripts, "--yes")[1])
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(len(list(folder.iterdir())), 3)

    def test_a_configuration_that_is_a_link_is_not_replaced(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_served_pool(root, "alpha", 1234)
            install(scripts, "--yes")
            path = root / ".config/cpa-management/config.json"
            mine = root / "dotfiles.json"
            path.rename(mine)
            path.symlink_to(mine)
            before = mine.read_text()
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 0, output)
            add_served_pool(root, "beta-2", 1235)
            code, output = install(scripts, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("is a link to a file of yours", output)
            self.assertEqual((os.readlink(path), mine.read_text()), (str(mine), before))


class Detection(unittest.TestCase):
    def detect(self, root, scripts):
        installer = runpy.run_path(str(scripts / "install.py"))
        found = installer["detect"](root, configuration(root) or {}, scripts)
        return found and found[0]

    def test_the_configuration_says_first_then_the_units(self):
        with machine() as (root, scripts), patch.object(subprocess, "run", no_command):
            add_unit(root, "unrelated.service", "ExecStart=/usr/bin/true")
            self.assertIsNone(self.detect(root, scripts))
            entry = add_served_pool(root, "alpha", 1234)
            self.assertEqual(self.detect(root, scripts), "server")
            with patch.dict(sys.modules, {"yaml": None}):
                self.assertEqual(self.detect(root, scripts), "server")
            fictitious.client(root)
            self.assertEqual(self.detect(root, scripts), "client")
            fictitious.server(root, [entry])
            shutil.rmtree(root / ".config/systemd")
            self.assertEqual(self.detect(root, scripts), "server")


class WhatThePluginBrings(unittest.TestCase):
    PLUGIN = fictitious.SCRIPTS.parent

    def test_the_two_examples_are_configurations_the_commands_accept(self):
        for name, client in (("config.server.example.json", False), ("config.client.example.json", True)):
            with fictitious.home() as root:
                data = json.loads((fictitious.SCRIPTS / name).read_text())
                fictitious.configure(root, data)
                server, ssh, pools = fictitious.load("cpa-inventory")["settings"]()
                self.assertEqual(ssh is not None, client, name)
                self.assertGreaterEqual(len(pools), 2, name)
                for entry in data["pools"] if not client else []:
                    self.assertTrue(Path(entry["config"]).is_absolute() and Path(entry["keeper"]).is_absolute())

    def test_the_two_manifests_name_the_same_plugin(self):
        claude = json.loads((self.PLUGIN / ".claude-plugin/plugin.json").read_text())
        codex = json.loads((self.PLUGIN / ".codex-plugin/plugin.json").read_text())
        self.assertEqual(claude["name"], "cpa-management")
        self.assertEqual({key: codex[key] for key in claude}, claude)
        self.assertEqual(codex["skills"], "./skills/")


if __name__ == "__main__":
    unittest.main()
