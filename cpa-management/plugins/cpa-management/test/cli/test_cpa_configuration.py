"""A configuração própria do CLI: no servidor do CPA e num cliente, sem rede e sem SSH."""
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fictitious

INVENTORY = fictitious.load("cpa-inventory")
STATUS = fictitious.load("cpa-status")
REAUTH = fictitious.load("cpa-reauth")
ALICE = dict(type="codex", account_id="id-alice", email="alice@example.org", access_token="secret")
BRUNO = dict(type="claude", account_uuid="id-bruno", email="bruno@example.com", refresh_token="secret")
SSH = ["ssh", "-oBatchMode=yes", "-oConnectTimeout=5", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no", "--",
       fictitious.ALIAS]


def run(command, *args):
    """Corre um comando como no terminal e devolve o código de saída e o que escreveu."""
    output = StringIO()
    with patch.object(sys, "argv", [command["__file__"], *args]), redirect_stdout(output):
        code = command["main"]()
    return code, output.getvalue()


def two_pools(root):
    return fictitious.server(root, [fictitious.add_pool(root, "alpha", 1234, [("alice.json", ALICE)]),
                                    fictitious.add_pool(root, "beta-2", 1235, [("bruno.json", BRUNO)])])


def management(files):
    """O falso da API de gestão: responde a listagem das contas do pool da porta pedida."""
    def fetch(connection, path, key, method="GET", data=None):
        return {"files": files[connection.port]}
    return fetch


class ServerConfiguration(unittest.TestCase):
    def test_inventory_reads_the_pools_the_configuration_names(self):
        asked, systemctl = fictitious.systemd()
        with fictitious.home() as root, patch.object(subprocess, "run", systemctl):
            two_pools(root)
            code, output = run(INVENTORY)
        report = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(report["machine"], fictitious.SERVER)
        self.assertEqual(list(report["pools"]), ["alpha", "beta-2"])
        self.assertEqual(report["pools"]["alpha"]["port"], 1234)
        self.assertEqual(report["pools"]["alpha"]["providers"],
                         {"codex": [dict(email="a…@example.org", disabled=False, identity=1)]})
        self.assertEqual(report["pools"]["beta-2"]["service"], "active")
        self.assertEqual([command[-1] for command in asked], ["unit-of-alpha.service", "unit-of-beta-2.service"])
        self.assertNotIn("secret", output)

    def test_inventory_of_one_pool_and_a_pool_the_configuration_does_not_name(self):
        _, systemctl = fictitious.systemd()
        with fictitious.home() as root, patch.object(subprocess, "run", systemctl), redirect_stderr(StringIO()):
            two_pools(root)
            code, output = run(INVENTORY, "--pool", "beta-2", "--accounts")
            self.assertEqual(json.loads(output)["pools"]["beta-2"]["providers"]["claude"][0]["email"], BRUNO["email"])
            with self.assertRaises(SystemExit) as error:
                run(INVENTORY, "--pool", "personal")
            self.assertEqual(error.exception.code, 2)

    def test_a_pool_whose_folders_are_gone_leaves_the_inventory_incomplete(self):
        _, systemctl = fictitious.systemd()
        with fictitious.home() as root, patch.object(subprocess, "run", systemctl):
            two_pools(root)
            (root / "srv/pool-of-alpha/config.yaml").unlink()
            code, output = run(INVENTORY)
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output)["incomplete"], ["alpha"])
        self.assertIn("beta-2", json.loads(output)["pools"])

    def test_a_pool_whose_own_configuration_gives_no_usable_address_is_incomplete_in_both_reports(self):
        files = {1234: [dict(name="alice.json", provider="codex", auth_index="idx-a", status="active")]}
        for server in ({"host": "localhost", "port": "1235"}, {"host": "", "port": 1235},
                       {"host": None, "port": 1235}, {"host": "localhost", "port": True}):
            _, systemctl = fictitious.systemd()
            with fictitious.home() as root, patch.object(subprocess, "run", systemctl), \
                    patch.object(STATUS["monitor"], "fetch", management(files)):
                two_pools(root)
                path = root / "srv/pool-of-beta-2/config.yaml"
                path.write_text(json.dumps({**json.loads(path.read_text()), "server": server}))
                for command, args in ((INVENTORY, []), (STATUS, ["--alerts", "--json"])):
                    code, output = run(command, *args)
                    self.assertEqual(code, 2, server)
                    self.assertEqual(json.loads(output)["incomplete"], ["beta-2"], server)

    def test_status_reports_each_configured_pool_from_its_own_folders(self):
        now = datetime.now(timezone.utc)
        files = {1234: [dict(name="alice.json", provider="codex", auth_index="idx-a", status="active",
                             quota=dict(observed_at=now.isoformat(), signals={
                                 "X-Codex-Primary-Used-Percent": "40", "X-Codex-Primary-Window-Minutes": "10080",
                                 "X-Codex-Primary-Reset-At": str(int((now + timedelta(hours=2)).timestamp()))}))],
                 1235: [dict(name="bruno.json", provider="claude", auth_index="idx-b", status="active")]}
        with fictitious.home() as root, patch.object(STATUS["monitor"], "fetch", management(files)):
            two_pools(root)
            with closing(sqlite3.connect(root / "keepers/alpha-history/data/app.db")) as db, db:
                db.execute("INSERT INTO usage_events VALUES ('codex','idx-a','test',0,10,?,200,'r','e','t')",
                           (now.isoformat(),))
            code, output = run(STATUS, "--days", "1", "--json")
            _, text = run(STATUS, "--alerts")
        report = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(report["machine"], fictitious.SERVER)
        self.assertEqual(list(report["pools"]), ["alpha", "beta-2"])
        self.assertEqual(report["incomplete"], [])
        alice = report["pools"]["alpha"]["accounts"]["codex-1"]
        self.assertEqual((alice["email"], alice["status"]), ("a…@example.org", "active"))
        self.assertEqual(alice["windows"]["primary"]["remainingPercent"], 60.0)
        self.assertEqual(report["pools"]["alpha"]["total"], {"events": 1, "failures": 0, "tokens": 10})
        self.assertEqual(report["pools"]["beta-2"]["accounts"]["claude-1"]["status"], "active")
        self.assertEqual(report["alerts"], [])
        self.assertRegex(text.splitlines()[0], r"^CPA · \S+ · UTC$")
        self.assertIn("\nalpha\n", text)
        self.assertIn("codex-1 primary (168h) 60.0% remaining", text)
        self.assertIn("Alerts 0", text)

    def test_status_is_incomplete_when_a_pool_keeps_its_history_elsewhere(self):
        files = {1234: [dict(name="alice.json", provider="codex", auth_index="idx-a", status="active")],
                 1235: [dict(name="bruno.json", provider="claude", auth_index="idx-b", status="active")]}
        with fictitious.home() as root, patch.object(STATUS["monitor"], "fetch", management(files)):
            pools = [fictitious.add_pool(root, "alpha", 1234, [("alice.json", ALICE)]),
                     fictitious.add_pool(root, "beta-2", 1235, [("bruno.json", BRUNO)])]
            pools[1]["keeper"] = str(root / "nowhere")
            fictitious.server(root, pools)
            code, output = run(STATUS, "--json")
        report = json.loads(output)
        self.assertEqual(code, 2)
        self.assertEqual(report["incomplete"], ["beta-2"])
        self.assertEqual(report["pools"]["alpha"]["issues"], [])

    def test_reauth_finds_the_account_in_the_configured_pool(self):
        target = STATUS["monitor"].target_id("beta-2", "bruno.json", BRUNO)
        files = {1235: [dict(name="bruno.json", id="bruno.json", provider="claude", email=BRUNO["email"],
                             disabled=False, requires_sign_in=True, status="active")]}
        with fictitious.home() as root, patch.object(REAUTH["monitor"], "fetch", management(files)):
            two_pools(root)
            code, output = run(REAUTH, "--pool", "beta-2", "--target", target)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output),
                         dict(pool="beta-2", provider="claude", email="b…@example.com", eligible=True))


class ClientConfiguration(unittest.TestCase):
    def test_inventory_asks_the_server_through_the_shortcut(self):
        report = {"machine": fictitious.SERVER, "pools": {"alpha": {"service": "active"}}, "incomplete": []}
        sent, ssh = fictitious.ssh(report)
        with fictitious.home() as root, patch.object(subprocess, "run", ssh):
            fictitious.client(root)
            code, output = run(INVENTORY, "--pool", "alpha", "--accounts")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output), report)
        self.assertEqual(sent, [[*SSH, 'python3 -IB "$HOME/.local/bin/cpa-inventory" --local',
                                 "--pool", "alpha", "--accounts"]])

    def test_status_asks_the_server_through_the_shortcut(self):
        report = {"machine": fictitious.SERVER, "at": "2026-12-15T15:00:00+00:00", "pools": {},
                  "incomplete": ["alpha"], "quotas": {}, "alerts": []}
        sent, ssh = fictitious.ssh(report, 2)
        with fictitious.home() as root, patch.object(subprocess, "run", ssh):
            fictitious.client(root)
            code, output = run(STATUS, "--pool", "beta-2", "--alerts", "--json")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output), report)
        self.assertEqual(sent, [[*SSH, 'env CPA_TIMEZONE=UTC python3 -IB "$HOME/.local/bin/cpa-status" --local --json',
                                 "--pool", "beta-2", "--alerts"]])

    def test_the_client_time_zone_goes_to_the_server_and_heads_the_report(self):
        report = {"machine": fictitious.SERVER, "at": "2026-07-15T11:00:00-04:00", "pools": {}, "incomplete": [],
                  "since": "2026-07-13T00:00:00-04:00", "total": dict(events=0, failures=0, tokens=0),
                  "quotas": {}, "alerts": []}
        sent, ssh = fictitious.ssh(report)
        with fictitious.home() as root, patch.object(subprocess, "run", ssh), \
                patch.dict(os.environ, CPA_TIMEZONE="America/New_York"):
            fictitious.client(root)
            code, output = run(STATUS)
        self.assertEqual(code, 0)
        self.assertEqual(sent, [[*SSH, 'env CPA_TIMEZONE=America/New_York python3 -IB "$HOME/.local/bin/cpa-status" '
                                       '--local --json']])
        self.assertEqual(output.splitlines()[0], "CPA · 2026-07-15T11:00:00-04:00 · America/New_York")

    def test_a_server_that_ignores_or_lacks_the_time_zone_is_named(self):
        # Um servidor anterior à 3.0 responde no seu próprio fuso; outro pode não ter a base completa.
        report = {"machine": fictitious.SERVER, "at": "2026-07-15T15:00:00+00:00", "pools": {}, "incomplete": [],
                  "quotas": {}, "alerts": []}
        for answer, message in ((fictitious.ssh(report), "another time zone"),
                                (fictitious.ssh({}, 1, "CPA_TIMEZONE is not a time zone…"), "does not know")):
            with self.subTest(message), fictitious.home() as root, patch.object(subprocess, "run", answer[1]), \
                    patch.dict(os.environ, CPA_TIMEZONE="America/New_York"):
                fictitious.client(root)
                with self.assertRaisesRegex(STATUS["monitor"].SettingError, message):
                    run(STATUS, "--alerts", "--json")

    def test_reauth_asks_the_server_through_the_shortcut(self):
        target = "a" * 64
        with fictitious.home() as root, patch.object(subprocess, "call", return_value=0) as call:
            fictitious.client(root)
            code, _ = run(REAUTH, "--pool", "alpha", "--target", target, "--start")
        self.assertEqual(code, 0)
        call.assert_called_once_with(
            ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no",
             "-oConnectTimeout=5", "--", fictitious.ALIAS,
             'python3 -IB "$HOME/.local/bin/cpa-reauth" --local --pool', "alpha", "--target", target, "--start"])

    def test_a_server_that_says_another_name_is_refused(self):
        _, ssh = fictitious.ssh({"machine": "another-server", "pools": {}, "incomplete": [],
                                 "at": "", "quotas": {}, "alerts": []})
        for command in (INVENTORY, STATUS):
            with fictitious.home() as root, patch.object(subprocess, "run", ssh):
                fictitious.client(root)
                with self.assertRaises(ValueError):
                    run(command)

    def test_a_client_never_reads_pools_itself(self):
        for command, args in ((INVENTORY, []), (STATUS, []), (REAUTH, ["--pool", "alpha", "--target", "a" * 64])):
            with fictitious.home() as root, patch.object(subprocess, "run") as ssh, \
                    patch.object(subprocess, "call") as call:
                fictitious.client(root)
                with self.assertRaises(ValueError):
                    run(command, "--local", *args)
                ssh.assert_not_called()
                call.assert_not_called()


class TimeZoneSetting(unittest.TestCase):
    INVALID = ("", "Nowhere/City", "europe/berlin", "localtime", "../UTC", "/etc/localtime", "UTC; true",
               "UTC\n", "-oProxyCommand=true")

    def test_an_invalid_time_zone_stops_before_any_reading_or_connection(self):
        for value in self.INVALID:
            for prepare in (fictitious.client, two_pools):
                with self.subTest(value), fictitious.home() as root, patch.dict(os.environ, CPA_TIMEZONE=value), \
                        patch.object(subprocess, "run") as ssh, \
                        patch.object(STATUS["monitor"], "inspect_pool") as inspect:
                    prepare(root)
                    for args in ([], ["--alerts", "--json"], ["--request", "req"]):
                        with self.assertRaisesRegex(STATUS["monitor"].SettingError, "CPA_TIMEZONE"):
                            run(STATUS, *args)
                    ssh.assert_not_called()
                    inspect.assert_not_called()

    def test_the_terminal_shows_what_to_correct(self):
        with fictitious.home() as root:
            two_pools(root)
            environment = {**os.environ, "CPA_TIMEZONE": "Nowhere/City"}
            result = subprocess.run([sys.executable, "-IB", str(fictitious.SCRIPTS / "cpa-status"), "--alerts"],
                                    env=environment, capture_output=True, text=True, timeout=30)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertRegex(result.stderr, r"^CPA_TIMEZONE is not a time zone .*'Nowhere/City'.*IANA")
            self.assertNotIn("Traceback", result.stderr)

    def test_the_server_reports_in_the_time_zone_it_is_given(self):
        now = datetime.now(timezone.utc)
        files = {1234: [dict(name="alice.json", provider="codex", auth_index="idx-a", status="active",
                             quota=dict(observed_at=now.isoformat(), signals={
                                 "X-Codex-Primary-Used-Percent": "90", "X-Codex-Primary-Window-Minutes": "10080",
                                 "X-Codex-Primary-Reset-At": str(int((now + timedelta(hours=2)).timestamp()))}))],
                 1235: []}
        with fictitious.home() as root, patch.object(STATUS["monitor"], "fetch", management(files)), \
                patch.dict(os.environ, CPA_TIMEZONE="Asia/Kolkata"):
            two_pools(root)
            _, output = run(STATUS, "--days", "1", "--json")
            _, text = run(STATUS, "--alerts")
        report = json.loads(output)
        self.assertRegex(report["since"], r"T00:00:00\+05:30$")
        self.assertRegex(report["at"], r"\+05:30$")
        self.assertNotIn("timezone", report)
        alert, = (alert for alert in report["alerts"] if alert["kind"] == "quota")
        for key in ("observedAt", "resetAt"):
            self.assertRegex(alert[key], r"\+05:30$")
        self.assertRegex(text.splitlines()[0], r"^CPA · \S+\+05:30 · Asia/Kolkata$")

    def test_help_is_in_english_and_needs_no_valid_time_zone(self):
        for command in (STATUS, INVENTORY, REAUTH):
            with fictitious.home() as root, redirect_stdout(StringIO()) as output, \
                    patch.dict(os.environ, CPA_TIMEZONE=""):
                fictitious.client(root)
                with self.assertRaises(SystemExit) as error, \
                        patch.object(sys, "argv", [command["__file__"], "--help"]):
                    command["main"]()
            self.assertEqual(error.exception.code, 0)
            self.assertIn("--pool", output.getvalue())
            self.assertTrue(output.getvalue().isascii(), output.getvalue())


class ConfigurationFile(unittest.TestCase):
    def refused(self, prepare):
        for command, args in ((INVENTORY, []), (STATUS, []), (REAUTH, ["--pool", "alpha", "--target", "a" * 64])):
            with fictitious.home() as root, patch.object(subprocess, "run") as ssh, \
                    patch.object(subprocess, "call") as call:
                prepare(root)
                with self.assertRaises(Exception):
                    run(command, *args)
                ssh.assert_not_called()
                call.assert_not_called()

    def test_without_the_file_nothing_runs(self):
        self.refused(lambda root: None)

    def test_a_file_others_can_read_is_refused(self):
        for mode in (0o640, 0o604, 0o660):
            self.refused(lambda root: fictitious.client(root).chmod(mode))

    def test_pool_names_are_checked_before_they_reach_a_command(self):
        for pools in ([], ["alpha", "alpha"], ["Alpha"], ["alpha; true"], ["-alpha"]):
            self.refused(lambda root: fictitious.client(root, pools))

    def test_the_server_name_and_the_alias_are_checked_before_they_reach_a_command(self):
        for change in ({"ssh": "-oProxyCommand=true"}, {"ssh": ""}, {"ssh": None}, {"ssh": "cpa alias"},
                       {"server": "cpa server"}, {"server": ""}, {"server": 7}):
            self.refused(lambda root: fictitious.configure(
                root, {"server": fictitious.SERVER, "ssh": fictitious.ALIAS, "pools": ["alpha"], **change}))

    def test_a_file_that_mixes_the_two_forms_is_refused(self):
        self.refused(lambda root: fictitious.configure(
            root, {"server": fictitious.SERVER, "ssh": fictitious.ALIAS,
                   "pools": [fictitious.add_pool(root, "alpha", 1234)]}))
        self.refused(lambda root: fictitious.configure(root, {"server": fictitious.SERVER, "pools": ["alpha"]}))

    def test_a_server_entry_without_its_folders_or_with_an_unsafe_unit_is_refused(self):
        for change in ({"keeper": None}, {"config": ""}, {"unit": "-Hcpa.test"}, {"unit": "unit of alpha"}):
            def prepare(root):
                entry = fictitious.add_pool(root, "alpha", 1234)
                fictitious.server(root, [{**entry, **change}])
            self.refused(prepare)
        def missing(root):
            entry = fictitious.add_pool(root, "alpha", 1234)
            del entry["keeper"]
            fictitious.server(root, [entry])
        self.refused(missing)

    def test_notify_is_gone(self):
        with fictitious.home() as root, redirect_stderr(StringIO()) as errors:
            fictitious.client(root)
            with self.assertRaises(SystemExit) as error:
                run(STATUS, "--notify")
        self.assertEqual(error.exception.code, 2)
        self.assertIn("--notify", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
