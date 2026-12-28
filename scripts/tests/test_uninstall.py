"""Testes da desinstalação: `scripts/install.sh uninstall`.

Correm na mesma caixa de areia dos testes da instalação (`test_install.Sandbox`):
uma cópia dos scripts num repositório de faz de conta, a pasta pessoal trocada
por uma pasta temporária e um `PATH` fechado, só com ferramentas fictícias e uma
lista fechada de ferramentas do sistema. O `security`, o `defaults`, o
`launchctl`, o `pkill` e o `pgrep` são fictícios, e a app instalada é um
executável fictício que regista a retirada dos avisos. Nenhum teste toca em
`~/Applications`, em `~/Library`, no Keychain real, no Notification Center nem
num pool. Os registos de alterações são fictícios, com contas inventadas.
"""

import json
import plistlib
import unittest
from datetime import datetime, timezone
from pathlib import Path

from test_install import Sandbox, write_executable

BUNDLE_ID = "org.cpa-management.quotas"
# A app da Fleet, que vive ao lado desta e é outra instalação.
FLEET_BUNDLE_ID = "org.example.cpa-quotas"

# Ferramentas do sistema que a desinstalação usa além das da instalação. Só
# leem ou mexem nos ficheiros que recebem.
MORE_SYSTEM_TOOLS = ("awk", "cksum", "date", "rmdir")
SYSTEM_FOLDERS = (Path("/bin"), Path("/usr/bin"))

# A app instalada, fictícia: regista a retirada dos avisos e responde o que o
# teste deixou escrito.
FAKE_INSTALLED_APP = """#!/bin/sh
echo "app $*" >>"$SANDBOX/log"
exit "$(cat "$SANDBOX/withdraw-exit")"
"""

UNINSTALL_STUBS = {
    # O Keychain fictício: responde o que o teste deixou escrito (44 é o item
    # que não existe).
    "security": """#!/bin/sh
echo "security $*" >>"$SANDBOX/log"
exit "$(cat "$SANDBOX/security-exit")"
""",
    # Como o `cfprefsd`, apagar o domínio apaga o ficheiro das preferências.
    "defaults": """#!/bin/sh
echo "defaults $*" >>"$SANDBOX/log"
if [ "$1" = delete ]; then rm -f "$HOME/Library/Preferences/$2.plist"; fi
exit "$(cat "$SANDBOX/defaults-exit")"
""",
    # A app está aberta enquanto o ficheiro `running` existir; o `bootout` e o
    # `pkill` fecham-na. Com `late-intent`, fechá-la deixa uma intenção sem
    # desfecho no registo: a app escreveu-a mesmo antes de fechar.
    "launchctl": """#!/bin/sh
echo "launchctl $*" >>"$SANDBOX/log"
if [ "$1" = bootout ]; then
    rm -f "$SANDBOX/running"
    if [ -f "$SANDBOX/late-intent" ]; then
        cp "$SANDBOX/late-intent" "$HOME/Library/Application Support/CPA Management v3 Quotas/change-log.json"
    fi
fi
[ "$1" != print ]
""",
    "pkill": """#!/bin/sh
echo "pkill $*" >>"$SANDBOX/log"
rm -f "$SANDBOX/running"
exit 1
""",
    "pgrep": """#!/bin/sh
[ -f "$SANDBOX/running" ]
""",
}

# 14 Mar 2025 17:58 UTC: mais de uma semana antes de qualquer corrida, por isso
# a hora leva o dia.
INTENT_TIME = datetime(2025, 3, 14, 17, 58, tzinfo=timezone.utc).timestamp()
SHOWN_TIME = "14 Mar 17:58"


def account(masked, before, after, identity="ab12"):
    return {"maskedAddress": masked, "identityHash": identity, "before": before, "after": after}


def action(kind="disable", pool="work", provider="claude", accounts=None, outcome=None, time=INTENT_TIME):
    entry = {
        "id": "6F9619FF-8B86-D011-B42D-00C04FC964FF",
        "time": time,
        "pool": pool,
        "provider": provider,
        "action": kind,
        "accounts": accounts if accounts is not None else [account("w…@example.com", {"disabled": False}, {"disabled": True})],
    }
    if outcome:
        entry["outcome"] = {"result": outcome, "time": time + 4}
    return entry


class UninstallSandbox(Sandbox):
    """A desinstalação, com o que a app guardou espalhado pela pasta pessoal fictícia."""

    def setUp(self):
        super().setUp()
        for name in MORE_SYSTEM_TOOLS:
            real = next(folder / name for folder in SYSTEM_FOLDERS if (folder / name).is_file())
            (self.system / name).symlink_to(real)
        for name, content in UNINSTALL_STUBS.items():
            write_executable(self.tools / name, content)
        (self.sandbox / "security-exit").write_text("0")
        (self.sandbox / "defaults-exit").write_text("0")
        (self.sandbox / "withdraw-exit").write_text("0")
        # As horas leem-se sempre da mesma maneira.
        self.environment["TZ"] = "UTC"
        self.environment["LC_ALL"] = "C"

    # O que a app guardou.

    @property
    def app_folder(self):
        return self.home / "Library" / "Application Support" / "CPA Management v3 Quotas"

    @property
    def change_log(self):
        return self.app_folder / "change-log.json"

    def library(self, *parts):
        return self.home.joinpath("Library", *parts)

    def install_app(self):
        """A app instalada em ~/Applications, com o «Open Report» no bundle."""
        executable = self.installed_app / "Contents" / "MacOS" / "CPAQuotas"
        executable.parent.mkdir(parents=True)
        write_executable(executable, FAKE_INSTALLED_APP)
        resources = self.installed_app / "Contents" / "Resources"
        resources.mkdir(parents=True)
        write_executable(resources / "open-report.command", "#!/bin/sh\n")

    def store_everything(self):
        """Tudo o que a app e o macOS guardam, com um registo sem nada por rever."""
        self.install_app()
        self.launch_agent.parent.mkdir(parents=True)
        self.launch_agent.write_text("<plist/>\n")
        self.app_folder.mkdir(parents=True)
        (self.app_folder / "settings.json").write_text('{"work": {"address": "pool.test", "port": 8317}}\n')
        self.write_log([action(outcome="done")])
        (self.app_folder / "notification-memory.json").write_text('{"entries": []}\n')
        (self.app_folder / ".change-log.json.draft").write_text("{")
        (self.app_folder / ".notification-memory.json.draft").write_text("{")
        for path in self.system_paths():
            if path.suffix in (".plist", ".binarycookies"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x")
            else:
                path.mkdir(parents=True)
                (path / "Cache.db").write_text("x")

    def system_paths(self):
        """O que o macOS cria na Biblioteca sob o identificador da app."""
        return [
            self.library("Preferences", f"{BUNDLE_ID}.plist"),
            self.library("Caches", BUNDLE_ID),
            self.library("HTTPStorages", BUNDLE_ID),
            self.library("HTTPStorages", f"{BUNDLE_ID}.binarycookies"),
            self.library("Saved Application State", f"{BUNDLE_ID}.savedState"),
        ]

    def write_log(self, entries):
        self.app_folder.mkdir(parents=True, exist_ok=True)
        self.change_log.write_text(json.dumps({"entries": entries}, ensure_ascii=False))

    def keychain_item_missing(self):
        (self.sandbox / "security-exit").write_text("44")

    def app_running(self):
        (self.sandbox / "running").write_text("")

    def withdrawal_exit(self, status):
        (self.sandbox / "withdraw-exit").write_text(str(status))

    # Correr e ler.

    def uninstall(self, *arguments):
        return self.run_script("install.sh", "uninstall", *arguments)

    def removed_nothing(self):
        """Nada do que a app guardou saiu, e nada foi fechado nem retirado."""
        self.assertTrue(self.installed_app.is_dir())
        self.assertTrue(self.launch_agent.is_file())
        self.assertTrue((self.app_folder / "settings.json").is_file())
        self.assertTrue(self.change_log.is_file())
        self.assertTrue((self.app_folder / "notification-memory.json").is_file())
        for path in self.system_paths():
            self.assertTrue(path.exists(), path)
        for line in self.logged():
            self.assertFalse(line.startswith(("security", "defaults", "app ")), line)

    def removed_everything(self):
        self.assertFalse(self.installed_app.exists())
        self.assertFalse(self.launch_agent.exists())
        self.assertFalse(self.app_folder.exists())
        for path in self.system_paths():
            self.assertFalse(path.exists(), path)
        self.assertIn(f"security delete-generic-password -s {BUNDLE_ID} -a management-keys", self.logged())
        self.assertIn(f"defaults delete {BUNDLE_ID}", self.logged())


class RemovesEverything(UninstallSandbox):
    """Sem nada por rever, um só pedido retira tudo o que a app guardou."""

    def test_removes_everything_the_app_stored_without_asking_anything(self):
        self.store_everything()

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()

    def test_removes_everything_with_pools_of_any_name(self):
        self.store_everything()
        (self.app_folder / "settings.json").write_text(
            '{"client-a": {"address": "a.test", "port": 443, "scheme": "https", "order": 0}}\n'
        )
        # O registo ainda tem um pool que já saiu das definições.
        self.write_log([action(pool="client-a", outcome="done"), action(pool="gone-2", outcome="done")])

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()

    def test_closes_the_app_and_withdraws_its_notifications_before_removing_it(self):
        self.store_everything()
        self.app_running()

        self.uninstall()

        def first(start):
            return next(index for index, line in enumerate(self.logged()) if line.startswith(start))

        self.assertLess(first("launchctl bootout"), first("app --withdraw-notifications"))
        self.assertLess(first("app --withdraw-notifications"), first("security"))
        self.assertFalse((self.sandbox / "running").exists())

    def test_the_folder_of_the_app_stays_with_a_file_the_app_did_not_write_and_the_message_says_so(self):
        self.store_everything()
        (self.app_folder / "notes.txt").write_text("mine\n")

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([path.name for path in self.app_folder.iterdir()], ["notes.txt"])
        self.assertIn(
            "  ~/Library/Application Support/CPA Management v3 Quotas: it holds files CPA Quotas did not write", result.stdout
        )

    def test_removes_a_settings_file_the_keys_script_left_half_written(self):
        self.store_everything()
        (self.app_folder / ".settings.json.4242").write_text("{")

        self.uninstall()

        self.assertFalse(self.app_folder.exists())

    def test_never_touches_the_management_cli_the_repository_or_the_rehearsal_folder(self):
        self.store_everything()
        cli = {
            self.home / ".local" / "bin" / "cpa-status": "#!/bin/sh\n",
            self.home / ".config" / "cpa-management" / "config.json": "{}\n",
            self.root / ".build" / "bundle" / "CPA Quotas.app" / "Contents" / "Info.plist": "<plist/>\n",
            self.root / "local" / "rehearsal" / "change-log.json": json.dumps({"entries": [action()]}),
            self.root / "local" / "rehearsal" / "settings.json": "{}\n",
        }
        for path, content in cli.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({path: path.read_text() for path in cli}, cli)

    def test_never_touches_the_fleet_app(self):
        self.store_everything()
        fleet = {
            self.home / "Applications" / "CPA Quotas.app" / "Contents" / "MacOS" / "CPAQuotas": "fleet\n",
            self.library("Application Support", "CPA Quotas", "settings.json"): "{}\n",
            self.library("Application Support", "CPA Quotas", "change-log.json"): '{"entries": []}\n',
            self.library("LaunchAgents", f"{FLEET_BUNDLE_ID}.plist"): "<plist/>\n",
            self.library("Preferences", f"{FLEET_BUNDLE_ID}.plist"): "<plist/>\n",
            self.library("Caches", FLEET_BUNDLE_ID, "Cache.db"): "x",
        }
        for path, content in fleet.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()
        self.assertEqual({path: path.read_text() for path in fleet}, fleet)
        for line in self.logged():
            self.assertNotIn(FLEET_BUNDLE_ID, line)
            self.assertNotIn("Applications/CPA Quotas.app", line)

    def test_can_run_again_and_what_is_already_gone_is_not_an_error(self):
        self.store_everything()
        self.uninstall()
        self.keychain_item_missing()
        (self.sandbox / "defaults-exit").write_text("1")

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Removed: nothing; CPA Quotas was not found on this Mac", result.stdout)
        self.assertNotIn("Could not remove", result.stdout)

    def test_running_again_with_a_file_the_app_did_not_write_is_not_an_error(self):
        self.store_everything()
        (self.app_folder / "notes.txt").write_text("mine\n")
        self.uninstall()
        self.keychain_item_missing()

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("Could not remove", result.stdout)
        self.assertIn("Removed: nothing; CPA Quotas was not found on this Mac", result.stdout)
        self.assertEqual([path.name for path in self.app_folder.iterdir()], ["notes.txt"])

    def test_a_folder_of_the_app_that_is_a_link_stays_with_what_it_points_to(self):
        self.store_everything()
        elsewhere = self.root / "local" / "rehearsal"
        elsewhere.parent.mkdir(parents=True)
        self.app_folder.rename(elsewhere)
        self.app_folder.symlink_to(elsewhere)
        before = {path.name: path.read_text() for path in elsewhere.iterdir()}

        result = self.uninstall()

        self.assertEqual({path.name: path.read_text() for path in elsewhere.iterdir()}, before)
        self.assertIn(
            "  ~/Library/Application Support/CPA Management v3 Quotas: it is a link to another folder, which stays as it is",
            result.stdout,
        )

    def test_after_uninstalling_an_install_is_a_first_install(self):
        self.store_everything()
        self.uninstall()

        # O script das chaves verdadeiro volta a perguntar tudo.
        self.keychain_item_missing()
        result = self.run_script("keys.sh", "--keep-stored", stdin="client-a\npool.test\n\n\n\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("install over", result.stderr)
        self.assertIn("Pool names, in order, separated by spaces: ", result.stderr)
        self.assertIn("Client-a\n  Address: ", result.stderr)
        self.assertIn("Management key (hidden; Enter leaves Client-a without one)", result.stderr)

    def test_refuses_an_argument_it_does_not_know_and_touches_nothing(self):
        self.store_everything()

        result = self.uninstall("--force")

        self.assertEqual(result.returncode, 64)
        self.assertIn("usage: install.sh [assemble|install|uninstall [--anyway]]", result.stderr)
        self.removed_nothing()
        self.assertEqual(self.logged(), [])


class RefusesAHomeThatIsNotAFolder(UninstallSandbox):
    """Sem uma pasta pessoal verdadeira, os caminhos da app apontavam para outro
    sítio: nada se fecha, nada se lê e nada se retira."""

    def assert_refused(self, home, *command):
        self.store_everything()
        self.environment["HOME"] = home

        result = self.run_script("install.sh", *command)

        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("install.sh: HOME must be the absolute path of an existing folder\n", result.stderr)
        self.assertEqual(self.logged(), [])
        self.environment["HOME"] = str(self.home)
        self.removed_nothing()

    def test_a_relative_home(self):
        (self.sandbox / "relative-home").mkdir()
        self.assert_refused("relative-home", "uninstall")

    def test_a_home_that_does_not_exist(self):
        self.assert_refused(str(self.sandbox / "missing-home"), "uninstall")

    # Estes dois só correm com a guarda já escrita: sem ela, os caminhos da app
    # caíam em `/Applications` e `/Library` deste Mac.

    def test_an_empty_home(self):
        self.assert_refused("", "uninstall", "--anyway")

    def test_the_root_folder_as_home(self):
        self.assert_refused("/", "uninstall")

    def test_the_install_refuses_the_same_way(self):
        self.assert_refused("", "install")


class WhatItSays(UninstallSandbox):
    """A mensagem final: o que retirou, o que deixou e porquê."""

    def test_says_what_it_removed(self):
        self.store_everything()

        result = self.uninstall()

        self.assertIn("== Uninstalled CPA Quotas\nRemoved:\n", result.stdout)
        for line in (
            "  ~/Applications/CPA Management v3 Quotas.app, with Open Report",
            f"  ~/Library/LaunchAgents/{BUNDLE_ID}.plist",
            f"  the management keys in the Keychain ({BUNDLE_ID})",
            "  ~/Library/Application Support/CPA Management v3 Quotas: settings, change log and notification memory",
            f"  ~/Library/Preferences/{BUNDLE_ID}.plist",
            f"  ~/Library/Caches/{BUNDLE_ID}",
            f"  ~/Library/Saved Application State/{BUNDLE_ID}.savedState",
            "  the notifications of CPA Quotas in Notification Center",
        ):
            self.assertIn(line + "\n", result.stdout)

    def test_always_says_that_system_settings_may_still_list_the_app_without_saying_how_to_remove_it(self):
        self.store_everything()

        for result in (self.uninstall(), self.uninstall()):
            self.assertIn(
                "System Settings may still list CPA Quotas. macOS keeps that list, and the entry has no effect "
                "without the app. A reinstall may ask for the permission again or find it as it was.\n",
                result.stdout,
            )

    def test_says_in_one_line_that_the_management_cli_stays_when_it_is_installed(self):
        self.store_everything()
        report = self.home / ".local" / "bin" / "cpa-status"
        report.parent.mkdir(parents=True)
        write_executable(report, "#!/bin/sh\n")

        result = self.uninstall()

        line = "  the management CLI, in ~/.local/bin and ~/.config/cpa-management: a separate program, still working"
        self.assertEqual(result.stdout.count(line + "\n"), 1)

    def test_says_nothing_of_the_management_cli_when_it_is_not_installed(self):
        self.store_everything()

        result = self.uninstall()

        self.assertNotIn("management CLI", result.stdout)

    def test_when_the_notifications_could_not_be_withdrawn_says_they_stayed_and_close_by_hand(self):
        self.store_everything()
        self.withdrawal_exit(1)

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Could not remove:\n  the notifications of CPA Quotas in Notification Center: close them by hand\n",
            result.stdout,
        )
        self.assertNotIn("  the notifications of CPA Quotas in Notification Center\n", result.stdout)
        # O resto sai na mesma.
        self.assertFalse(self.installed_app.exists())
        self.assertFalse(self.app_folder.exists())

    def test_without_the_app_the_notifications_cannot_be_withdrawn_and_it_says_so(self):
        self.store_everything()
        executable = self.installed_app / "Contents" / "MacOS" / "CPAQuotas"
        executable.unlink()

        result = self.uninstall()

        self.assertIn("  the notifications of CPA Quotas in Notification Center: close them by hand\n", result.stdout)

    def test_says_what_it_could_not_remove_and_where(self):
        self.store_everything()
        (self.sandbox / "security-exit").write_text("51")

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"Could not remove:\n  the management keys in the Keychain ({BUNDLE_ID}): "
            "security delete-generic-password ended with status 51\n",
            result.stdout,
        )

    def test_files_of_the_app_it_cannot_remove_are_said_to_stay_for_that_reason(self):
        self.store_everything()
        self.app_folder.chmod(0o500)
        self.addCleanup(self.app_folder.chmod, 0o700)

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn("  ~/Library/Application Support/CPA Management v3 Quotas/settings.json: could not remove it\n", result.stdout)
        self.assertNotIn("did not write", result.stdout)

    def test_an_empty_folder_of_the_app_it_cannot_remove_is_said_to_stay_for_that_reason(self):
        self.store_everything()
        self.app_folder.parent.chmod(0o500)
        self.addCleanup(self.app_folder.parent.chmod, 0o700)

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn("  ~/Library/Application Support/CPA Management v3 Quotas: could not remove it\n", result.stdout)
        self.assertNotIn("did not write", result.stdout)

    def test_a_second_run_that_still_cannot_remove_something_does_not_say_nothing_was_found(self):
        self.store_everything()
        (self.sandbox / "security-exit").write_text("51")
        self.uninstall()

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Removed: nothing\n", result.stdout)
        self.assertNotIn("was not found", result.stdout)
        self.assertIn("Could not remove:\n  the management keys in the Keychain", result.stdout)

    def test_never_writes_a_full_address_a_key_or_the_home_folder(self):
        self.store_everything()
        self.write_log([action(outcome="done")])

        for result in (self.uninstall(), self.uninstall()):
            self.assertNotIn("pool.test", result.stdout + result.stderr)
            self.assertNotIn(str(self.home), result.stdout + result.stderr)

    def test_without_a_change_log_says_nothing_about_it(self):
        self.store_everything()
        self.change_log.unlink()

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("Change log", result.stdout)

    def test_counts_the_preferences_even_when_macos_removes_the_file_with_them(self):
        self.install_app()
        preferences = self.library("Preferences", f"{BUNDLE_ID}.plist")
        preferences.parent.mkdir(parents=True)
        preferences.write_text("x")

        result = self.uninstall()

        self.assertFalse(preferences.exists())
        self.assertIn(f"  ~/Library/Preferences/{BUNDLE_ID}.plist\n", result.stdout)


class StopsOnAnInterruptedAction(UninstallSandbox):
    """O registo de alterações, antes de tudo: uma ação por rever trava a desinstalação."""

    def test_stops_without_removing_or_closing_anything_and_says_which_action_was_left_midway(self):
        self.store_everything()
        self.write_log([action(outcome="done"), action()])

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.removed_nothing()
        self.assertFalse(any(line.startswith(("launchctl", "pkill")) for line in self.logged()))
        self.assertIn("install.sh: not uninstalled: the change log has an action left midway\n", result.stderr)
        self.assertIn(f"  {SHOWN_TIME} · disabling Claude · w…@example.com in Work\n", result.stderr)
        self.assertIn(
            "Open CPA Quotas to review it, with Keep As Is or Restore Previous State, then uninstall again.\n",
            result.stderr,
        )
        self.assertIn(
            "Nothing was removed. To uninstall anyway: scripts/install.sh uninstall --anyway\n", result.stderr
        )

    def test_names_every_account_of_an_interrupted_change_of_priorities(self):
        self.store_everything()
        self.write_log([
            action(
                "changePriorities", pool="personal", provider="codex",
                accounts=[
                    account("a…@example.com", {"priority": 3}, {"priority": 5}),
                    account("m…@example.org", {"priority": 5}, {"priority": 4}, identity="cd34"),
                ],
            ),
        ])  # fmt: skip

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"  {SHOWN_TIME} · changing Codex priorities in Personal: a…@example.com, m…@example.org\n",
            result.stderr,
        )

    def test_a_pool_of_any_name_is_shown_as_the_app_writes_it(self):
        self.store_everything()
        # Noutra língua, um intervalo de letras também apanha maiúsculas.
        self.environment["LC_ALL"] = "pt_PT.UTF-8"
        for pool, shown in (("client-a", "Client-a"), ("z", "Z"), ("home2", "Home2")):
            with self.subTest(pool=pool):
                self.write_log([action(pool=pool)])

                result = self.uninstall()

                self.assertEqual(result.returncode, 1)
                self.removed_nothing()
                self.assertIn(f"  {SHOWN_TIME} · disabling Claude · w…@example.com in {shown}\n", result.stderr)

        self.write_log([action(pool="Client-a")])
        self.assertIn("the change log cannot be read", self.uninstall().stderr)

    def test_an_action_left_midway_without_accounts_names_no_empty_account(self):
        self.store_everything()
        self.write_log([action(accounts=[])])

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn(f"  {SHOWN_TIME} · disabling Claude in Work\n", result.stderr)

    def test_the_time_reads_the_same_in_any_language_of_the_terminal(self):
        self.store_everything()
        self.write_log([action(), action(time=datetime.now(timezone.utc).timestamp() - 3 * 86400)])
        self.environment["LC_ALL"] = "pt_PT.UTF-8"
        weekday = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - 3 * 86400, timezone.utc)

        result = self.uninstall()

        self.assertIn(f"  {SHOWN_TIME} · disabling Claude · w…@example.com in Work\n", result.stderr)
        self.assertIn(f"  {weekday:%a %H:%M} · disabling", result.stderr)

    def test_an_action_of_today_shows_only_the_time(self):
        self.store_everything()
        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        self.write_log([action(time=now.timestamp())])

        result = self.uninstall()

        self.assertIn(f"  {now:%H:%M} · disabling Claude · w…@example.com in Work\n", result.stderr)

    def test_an_action_in_progress_with_the_app_open_stops_it_the_same_way_and_leaves_the_app_open(self):
        self.store_everything()
        self.write_log([action("enable", pool="studio", accounts=[account("k…@example.org", {"disabled": True}, {"disabled": False})])])
        self.app_running()

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.removed_nothing()
        self.assertTrue((self.sandbox / "running").exists())
        self.assertIn(f"  {SHOWN_TIME} · enabling Claude · k…@example.org in Studio\n", result.stderr)
        self.assertIn(
            "CPA Quotas is open: let the action end, or review it there with Keep As Is or Restore Previous State, "
            "then uninstall again.\n",
            result.stderr,
        )

    def test_a_reauthentication_never_counts(self):
        self.store_everything()
        self.write_log([action("reauthenticate", accounts=[])])
        self.app_running()

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()

    def test_an_empty_value_where_the_app_writes_none_reads_as_missing(self):
        self.store_everything()
        entry = action(outcome="done", accounts=[account("w…@example.com", {"disabled": False, "priority": None}, {"disabled": True})])
        entry["outcome"]["result"] = "done"
        self.write_log([entry, dict(action("reauthenticate", accounts=[]), outcome=None)])

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()

    def test_closed_actions_do_not_count(self):
        self.store_everything()
        self.write_log([action(outcome=result) for result in ("done", "kept", "superseded", "notVerified", "restored")])

        result = self.uninstall()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()

    def test_an_intent_written_while_the_app_was_closing_stops_before_removing_anything(self):
        self.store_everything()
        self.app_running()
        # O `launchctl` fictício escreve a intenção no registo ao fechar a app.
        (self.sandbox / "late-intent").write_text(json.dumps({"entries": [action()]}, ensure_ascii=False))

        result = self.uninstall()

        self.assertEqual(result.returncode, 1)
        self.assertIn("install.sh: not uninstalled: the change log has an action left midway\n", result.stderr)
        self.assertIn("CPA Quotas was closed. Open CPA Quotas to review it", result.stderr)
        self.assertTrue(self.installed_app.is_dir())
        self.assertTrue((self.app_folder / "settings.json").is_file())
        self.assertFalse(any(line.startswith(("security", "defaults", "app ")) for line in self.logged()))


class StopsOnAnUnreadableChangeLog(UninstallSandbox):
    """Um registo que não se consegue ler trava a desinstalação como uma ação por rever."""

    def assert_stops_on_an_unreadable_log(self, result):
        self.assertEqual(result.returncode, 1)
        self.removed_nothing()
        self.assertIn(
            "install.sh: not uninstalled: the change log cannot be read "
            "(~/Library/Application Support/CPA Management v3 Quotas/change-log.json)\n",
            result.stderr,
        )
        self.assertIn("It may hide an action left midway.\n", result.stderr)
        self.assertIn(
            "Nothing was removed. To uninstall anyway: scripts/install.sh uninstall --anyway\n", result.stderr
        )

    def test_a_file_that_is_not_a_change_log(self):
        self.store_everything()
        self.change_log.write_text("{")

        self.assert_stops_on_an_unreadable_log(self.uninstall())

    def test_a_value_this_version_does_not_know(self):
        self.store_everything()
        for entry in (
            action(kind="rename"),
            # O nome de um pool é texto, como a app o aceita: `[a-z][a-z0-9-]*`.
            *(action(pool=pool) for pool in ("Home", "2nd", "-a", "a_b", "a b", "é", "", 5, True, None, ["work"], {"work": 1})),
            action(provider="gemini"),
            action(outcome="vanished"),
            {k: v for k, v in action().items() if k != "accounts"},
            # Uma ação fechada também: a app dá o registo inteiro por ilegível.
            action(outcome="done", accounts=[{"maskedAddress": "w…@example.com", "before": {}, "after": {}}]),
            action(outcome="done", accounts=[account("w…@example.com", {"priority": "3"}, {"priority": 5})]),
            action(outcome="done", accounts=[account("w…@example.com", {"disabled": 0}, {"disabled": True})]),
            dict(action(outcome="done"), id="not-a-uuid"),
            dict(action(outcome="done"), time="17:58"),
        ):
            with self.subTest(entry=entry):
                self.write_log([action(outcome="done"), entry])

                self.assert_stops_on_an_unreadable_log(self.uninstall())

    def test_a_file_the_app_would_not_read_as_json(self):
        midway = json.dumps(action(), ensure_ascii=False)
        done = json.dumps(action(outcome="done"), ensure_ascii=False)
        self.store_everything()
        for content in (
            plistlib.dumps({"entries": [action(outcome="done")]}).decode(),
            '{"entries": [] // nothing yet\n}',
            '/* log */ {"entries": []}',
            # Com a chave repetida, a app lê a primeira e o `plutil` a última.
            f'{{"entries": [{midway}], "entries": []}}',
            '{"entries": [' + done[:-1] + ', "outcome": {"result": "done", "time": 1}}]}',
            f'{{"entries": [{done},]}}',
            f'{{"entries": [{done}]}} {{}}',
        ):
            with self.subTest(content=content):
                self.change_log.write_text(content)

                self.assert_stops_on_an_unreadable_log(self.uninstall())

    def test_a_file_it_cannot_open(self):
        self.store_everything()
        self.change_log.chmod(0)
        self.addCleanup(self.change_log.chmod, 0o600)

        self.assert_stops_on_an_unreadable_log(self.uninstall())


class UninstallsAnyway(UninstallSandbox):
    """O pedido explícito: mostra uma vez o estado anterior e retira tudo."""

    def test_shows_the_previous_state_once_and_removes_everything(self):
        self.store_everything()
        self.write_log([
            action(outcome="done"),
            action(),
            action(
                "changePriorities", pool="personal",
                accounts=[
                    account("a…@example.com", {"priority": 3}, {"priority": 5}),
                    account("m…@example.org", {"priority": 5}, {"priority": 4}, identity="cd34"),
                ],
            ),
        ])  # fmt: skip
        self.app_running()

        result = self.uninstall("--anyway")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()
        shown = (
            "install.sh: uninstalling anyway. The change log has these actions left midway, with the previous state:\n"
            f"  {SHOWN_TIME} · Work · Claude · disable\n"
            "    w…@example.com: disabled false before, true requested\n"
            f"  {SHOWN_TIME} · Personal · Claude · change priorities\n"
            "    a…@example.com: priority 3 before, 5 requested\n"
            "    m…@example.org: priority 5 before, 4 requested\n"
        )
        self.assertEqual((result.stdout + result.stderr).count(shown), 1)

    def test_one_action_left_midway_is_shown_on_its_own(self):
        self.store_everything()
        self.write_log([action("enable", accounts=[account("k…@example.org", {"disabled": True}, {"disabled": False})])])

        result = self.uninstall("--anyway")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "install.sh: uninstalling anyway. The change log has this action left midway, with the previous state:\n"
            f"  {SHOWN_TIME} · Work · Claude · enable\n"
            "    k…@example.org: disabled true before, false requested\n",
            result.stderr,
        )

    def test_from_an_unreadable_change_log_there_is_nothing_to_show(self):
        self.store_everything()
        self.change_log.write_text("{")

        result = self.uninstall("--anyway")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()
        self.assertIn("install.sh: uninstalling anyway. The change log cannot be read: nothing to show.\n", result.stderr)

    def test_a_folder_of_the_app_it_cannot_read_is_said_to_stay_every_time(self):
        self.store_everything()
        self.app_folder.chmod(0)
        self.addCleanup(self.app_folder.chmod, 0o700)

        for result in (self.uninstall("--anyway"), self.uninstall("--anyway")):
            self.assertEqual(result.returncode, 1)
            self.assertIn("Could not remove:\n", result.stdout)
            self.assertIn(
                "\n  ~/Library/Application Support/CPA Management v3 Quotas: could not read it; "
                "the files of CPA Quotas may still be there\n",
                result.stdout,
            )
            self.assertNotIn("did not write", result.stdout)
            self.assertNotIn("was not found", result.stdout)

    def test_with_nothing_to_review_it_is_a_plain_uninstall(self):
        self.store_everything()

        result = self.uninstall("--anyway")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.removed_everything()
        self.assertNotIn("uninstalling anyway", result.stderr)


if __name__ == "__main__":
    unittest.main()
