"""Testes do script das chaves com pools de qualquer nome: `scripts/keys.sh`.

Correm na caixa de areia dos testes da instalação (`test_install.Sandbox`), com
um `security` fictício que guarda o item num ficheiro da caixa e regista, em cada
escrita, as definições que a app leria nesse momento. As chaves, os nomes e os
endereços são inventados. Nenhum teste toca no Keychain real, em `~/Library`, na
configuração do CLI deste Mac nem num pool.
"""

import json
import os
import pty
import select
import subprocess
import termios
import time
import unittest

from test_install import Sandbox, write_executable

# Sem `keychain-item` não há item (44). `keychain-exit` dá outro resultado à
# leitura; `keychain-refuses` tem o número da primeira escrita que não se guarda.
FAKE_SECURITY = """#!/bin/sh
echo "security $*" >>"$SANDBOX/log"
settings="$HOME/Library/Application Support/CPA Management v3 Quotas/settings.json"
wrote() {
    n=$(($(cat "$SANDBOX/keychain-writes" 2>/dev/null || echo 0) + 1))
    echo "$n" >"$SANDBOX/keychain-writes"
    cat "$settings" >"$SANDBOX/settings-at-write-$n" 2>/dev/null || true
    [ ! -f "$SANDBOX/keychain-refuses" ] || [ "$n" -ne "$(cat "$SANDBOX/keychain-refuses")" ]
}
case $1 in
find-generic-password)
    [ ! -f "$SANDBOX/keychain-exit" ] || exit "$(cat "$SANDBOX/keychain-exit")"
    [ -f "$SANDBOX/keychain-item" ] || exit 44
    cat "$SANDBOX/keychain-item"
    echo
    ;;
delete-generic-password)
    wrote || exit 1
    rm "$SANDBOX/keychain-item"
    ;;
-i)
    while IFS= read -r command; do
        wrote || exit 1
        printf '%s' "${command##* -X }" | /usr/bin/xxd -r -p >"$SANDBOX/keychain-item"
        cat "$SANDBOX/keychain-item" >"$SANDBOX/item-at-write-$n"
    done
    ;;
*) exit 2 ;;
esac
"""


def answers(*lines):
    return "".join(f"{line}\n" for line in lines)


class KeysSandbox(Sandbox):
    def setUp(self):
        super().setUp()
        write_executable(self.tools / "security", FAKE_SECURITY)

    @property
    def app_folder(self):
        return self.home / "Library" / "Application Support" / "CPA Management v3 Quotas"

    @property
    def settings(self):
        return json.loads((self.app_folder / "settings.json").read_text())

    @property
    def item(self):
        path = self.sandbox / "keychain-item"
        return path.read_text() if path.exists() else None

    def store(self, settings, item=None):
        self.app_folder.mkdir(parents=True, exist_ok=True)
        (self.app_folder / "settings.json").write_text(settings if isinstance(settings, str) else json.dumps(settings))
        if item:
            (self.sandbox / "keychain-item").write_text(item)

    def store_two(self):
        self.store(
            {
                "beta": {"address": "b.test", "port": 443, "scheme": "https", "order": 1},
                "alpha": {"address": "a.test", "port": 443, "scheme": "https", "order": 0},
            },
            "alpha=fake-key-alpha beta=fake-key-beta",
        )

    def cli_configuration(self, content):
        path = self.home / ".config" / "cpa-management" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))

    def keys(self, *arguments, answers=""):
        result = self.run_script("keys.sh", *arguments, stdin=answers)
        self.assertNotIn("fake-key", result.stdout + result.stderr)
        self.assertNotIn("fake-key", self.log.read_text())
        # Em nenhum ficheiro da pasta pessoal, nem um provisório esquecido.
        for path in self.home.rglob("*"):
            if path.is_file():
                self.assertNotIn("fake-key", path.read_text(), path)
                self.assertFalse(path.name.startswith(".settings.json."), path)
        return result

    def snapshot(self):
        path = self.app_folder / "settings.json"
        return (path.read_text() if path.exists() else None, self.item)

    def assert_nothing_changed(self, *arguments, answers="", says, status=1):
        before = self.snapshot()
        result = self.keys(*arguments, answers=answers)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertIn(says, result.stderr)
        self.assertEqual(self.snapshot(), before)
        return result


class Setup(KeysSandbox):
    """A primeira configuração, com o CLI ou sem ele."""

    def test_no_arguments_starts_with_user_names_and_https(self):
        result = self.keys(answers=answers("demo", "demo.test", "", "", "fake-key-demo"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings, {"demo": {"address": "demo.test", "port": 443, "scheme": "https", "order": 0}})

    def test_without_the_cli_asks_for_the_names_and_prefers_https(self):
        result = self.keys("setup", answers=answers(
            "zeta client-a", "zeta.test", "", "", "fake-key-z", "192.0.2.7", "http", "8317", "fake-key-c",
        ))  # fmt: skip

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings, {
            "zeta": {"address": "zeta.test", "port": 443, "scheme": "https", "order": 0},
            "client-a": {"address": "192.0.2.7", "port": 8317, "scheme": "http", "order": 1},
        })  # fmt: skip
        self.assertEqual(self.item, "zeta=fake-key-z client-a=fake-key-c")
        self.assertNotIn("CPA Management CLI", result.stderr)

    def test_the_names_of_the_cli_are_used_only_with_a_yes(self):
        self.cli_configuration({"server": "cpa-server", "ssh": "cpa-alias", "pools": ["zeta", "alpha"]})

        refused = self.keys("setup", answers=answers("", "mine", "m.test", "", "", ""))

        self.assertEqual(refused.returncode, 0, refused.stderr)
        self.assertIn("lists these pools: zeta, alpha\n", refused.stderr)
        self.assertEqual(list(self.settings), ["mine"])

    def test_imports_the_ordered_names_of_a_client_and_of_a_server_and_nothing_else(self):
        # Os caminhos do servidor existem, com um segredo: nunca se abrem.
        secret = self.home / "keeper"
        secret.mkdir()
        (secret / "config.yaml").write_text("remote-management: server-secret\n")
        (secret / "config.yaml").chmod(0)
        server = [
            {"name": name, "config": str(secret / "config.yaml"), "keeper": str(secret), "unit": f"{name}.service"}
            for name in ("zeta", "alpha")
        ]
        for pools, arguments, first in ((["zeta", "alpha"], ["setup"], ["y"]), (server, ["setup", "--import-cli"], [])):
            with self.subTest(arguments=arguments):
                self.cli_configuration({"server": "cpa-server", "pools": pools})
                (self.app_folder / "settings.json").unlink(missing_ok=True)

                result = self.run_script("keys.sh", *arguments, stdin=answers(
                    *first, "z.test", "", "", "", "a.test", "", "", "",
                ))  # fmt: skip

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual({name: entry["order"] for name, entry in self.settings.items()}, {"zeta": 0, "alpha": 1})
                for private in ("server-secret", str(secret), "cpa-server"):
                    self.assertNotIn(private, result.stdout + result.stderr)

    def test_a_configuration_of_the_cli_that_does_not_serve_is_never_imported_in_part(self):
        for damaged in ("{", "[]", {"pools": []}, {"pools": "alpha"}, {"pools": ["alpha", "Beta"]}, {"pools": ["alpha", "alpha"]},
                        {"pools": ["alpha", 3]}, {"pools": [{"config": "/c"}]}, {"pools": ["alpha", "a\nb"]}):  # fmt: skip
            with self.subTest(damaged=damaged):
                self.cli_configuration(damaged)
                self.assert_nothing_changed("setup", "--import-cli", says="found no usable pool names")

        # Sem a pedir, segue-se à mão.
        result = self.keys("setup", answers=answers("mine", "m.test", "", "", ""))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.settings), ["mine"])

    def test_without_the_cli_there_is_nothing_to_import(self):
        self.assert_nothing_changed("setup", "--import-cli", says="found no usable pool names")

    def test_a_new_order_keeps_the_pools_it_does_not_name(self):
        self.store_two()

        result = self.keys("setup", "beta", "gamma", answers=answers("", "", "", "", "g.test", "", "", "fake-key-g"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({name: entry["order"] for name, entry in self.settings.items()}, {"beta": 0, "gamma": 1, "alpha": 2})
        self.assertEqual(self.item, "alpha=fake-key-alpha beta=fake-key-beta gamma=fake-key-g")
        self.assertIn("also kept: alpha;", result.stderr)

    def test_refuses_names_the_app_would_not_read(self):
        for name in ("Alpha", "2nd", "-a", "a_b", "a.b", "a=b", "é", "*", ""):
            with self.subTest(name=name):
                self.assert_nothing_changed("add", name, says="a pool name has only")
        self.assert_nothing_changed("setup", answers=answers("alpha *"), says="a pool name has only")
        self.assert_nothing_changed("setup", answers=answers(""), says="no pool named")
        self.assert_nothing_changed("setup", "alpha", "alpha", says="named twice")

    def test_answers_that_end_early_store_nothing(self):
        self.assert_nothing_changed("setup", "alpha", answers=answers("a.test", "", ""), says="the answers ended")
        self.store_two()
        self.assert_nothing_changed("remove", "alpha", says="the answers ended")

    def test_warns_about_plain_http_to_a_full_domain_name_only(self):
        for address, warned in (("pool.example.com", True), ("192.0.2.7", False), ("fd00::7", False), ("mini", False), ("mini.local", False)):
            with self.subTest(address=address):
                result = self.keys("setup", "alpha", answers=answers(address, "http", "8317", ""))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("macOS blocks plain HTTP" in result.stderr, warned)


class Change(KeysSandbox):
    """Juntar, mudar, trocar o nome e retirar."""

    def test_adds_a_pool_at_the_end(self):
        self.store_two()

        result = self.keys("add", "aaa", answers=answers("new.test", "", "8443", "fake-key-new"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings["aaa"], {"address": "new.test", "port": 8443, "scheme": "https", "order": 2})
        self.assertEqual(self.item, "alpha=fake-key-alpha beta=fake-key-beta aaa=fake-key-new")
        self.assert_nothing_changed("add", "aaa", says="already exists")

    def test_a_legacy_file_keeps_its_order_and_plain_http(self):
        self.store('{"work": {"address": "192.0.2.2", "port": 2}, "studio": {"address": "192.0.2.3", "port": 3},'
                   ' "personal": {"address": "192.0.2.1", "port": 1}}', "work=fake-key-w")  # fmt: skip

        result = self.keys("add", "extra", answers=answers("e.test", "", "", ""))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(name, entry["order"], entry["scheme"]) for name, entry in self.settings.items()], [
            ("personal", 0, "http"), ("work", 1, "http"), ("studio", 2, "http"), ("extra", 3, "https"),
        ])  # fmt: skip
        self.assertEqual(self.item, "work=fake-key-w")

    def test_renames_in_place_with_its_key(self):
        self.store_two()

        result = self.keys("rename", "alpha", "client-a")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings, {
            "client-a": {"address": "a.test", "port": 443, "scheme": "https", "order": 0},
            "beta": {"address": "b.test", "port": 443, "scheme": "https", "order": 1},
        })  # fmt: skip
        self.assertEqual(self.item, "client-a=fake-key-alpha beta=fake-key-beta")

    def test_a_rename_never_takes_the_place_or_the_key_of_another(self):
        self.store_two()
        self.assert_nothing_changed("rename", "alpha", "beta", says="already exists")
        self.assert_nothing_changed("rename", "gone", "new", says="there is no pool gone")
        (self.sandbox / "keychain-item").write_text("alpha=fake-key-alpha orphan=fake-key-o")
        self.assert_nothing_changed("rename", "alpha", "orphan", says="still has a key")

    def test_removes_a_pool_and_its_key_only_with_a_yes(self):
        self.store_two()
        self.assert_nothing_changed("remove", "alpha", answers=answers(""), says="not confirmed")

        result = self.keys("remove", "alpha", answers=answers("y"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.settings, {"beta": {"address": "b.test", "port": 443, "scheme": "https", "order": 0}})
        self.assertEqual(self.item, "beta=fake-key-beta")

        # O último: o item sai do Keychain, e as definições ficam vazias.
        self.assertEqual(self.keys("remove", "beta", answers=answers("y")).returncode, 0)
        self.assertEqual((self.settings, self.item), ({}, None))
        self.assertIn("install over", self.keys("--keep-stored").stderr)

    def test_a_key_without_a_pool_can_be_removed(self):
        self.store({}, "orphan=fake-key-o")

        self.assertIn("orphan  no address  key stored", self.keys("list").stdout)
        self.assertEqual(self.keys("remove", "orphan", answers=answers("y")).returncode, 0)

        self.assertIsNone(self.item)

    def test_lists_the_pools_in_order_without_the_keys(self):
        self.store_two()
        self.store({**self.settings, "v6": {"address": "fd00::7", "port": 8317}})

        self.assertEqual(
            self.keys("list").stdout,
            "alpha  https://a.test:443  key stored\nbeta  https://b.test:443  key stored\nv6  http://[fd00::7]:8317  no key\n",
        )

    def test_without_arguments_other_names_are_edited_instead_of_the_first_three(self):
        self.store_two()

        result = self.keys(answers=answers("", "", "", "", "", "", "", "fake-key-new"))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Personal", result.stderr)
        self.assertEqual(self.item, "alpha=fake-key-alpha beta=fake-key-new")

    def test_says_to_reopen_the_installed_app_when_the_list_changes(self):
        self.store_two()
        self.installed_app.mkdir(parents=True)

        self.assertIn("quit it and open it again", self.keys("rename", "alpha", "new").stderr)
        self.assertNotIn("quit it", self.keys("edit", "new", answers=answers("", "", "", "")).stderr)

    def test_refuses_arguments_it_does_not_know(self):
        self.store_two()
        for arguments in (["list", "x"], ["add"], ["add", "a", "b"], ["rename", "alpha"], ["remove"], ["drop", "alpha"],
                          ["edit", "--all"], ["edit", "--import-cli"], ["setup", "--import-cli", "x"], ["setup", "--yes"],
                          ["--keep-stored", "x"]):  # fmt: skip
            with self.subTest(arguments=arguments):
                self.assert_nothing_changed(*arguments, says="usage: keys.sh", status=64)


class StoredKeyAndNewAddress(KeysSandbox):
    """Uma chave guardada só segue para outro endereço com um «sim»."""

    CHANGES = (("other.test", "", ""), ("", "http", ""), ("", "", "8443"))

    def test_a_changed_address_scheme_or_port_needs_a_yes(self):
        for change in self.CHANGES:
            with self.subTest(change=change):
                self.store_two()
                for refusal in ("", "n", "maybe"):
                    self.assert_nothing_changed("edit", "alpha", answers=answers(*change, "", refusal), says="was not confirmed")

                result = self.keys("edit", "alpha", answers=answers(*change, "", "y"))

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Send the stored key of Alpha to http", result.stderr)
                self.assertEqual(self.item, "alpha=fake-key-alpha beta=fake-key-beta")

    def test_the_three_first_pools_need_it_too(self):
        self.store({"personal": {"address": "192.0.2.1", "port": 1}}, "personal=fake-key-p")

        self.assert_nothing_changed("--legacy", answers=answers("", "2", "", "", "", "", "", "", ""), says="was not confirmed")
        self.assert_nothing_changed(answers=answers("", "", "2", "", ""), says="was not confirmed")

    def test_a_key_left_behind_needs_it_for_a_pool_added_with_its_name(self):
        self.store({}, "alpha=fake-key-old")

        self.assert_nothing_changed("add", "alpha", answers=answers("a.test", "", "", "", ""), says="was not confirmed")

    def test_the_same_address_asks_nothing(self):
        self.store_two()

        result = self.keys("edit", "alpha", answers=answers("a.test", "https", "443", ""))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Send the stored key", result.stderr)

    def test_a_new_key_and_the_old_one_never_meet_the_wrong_address(self):
        self.store_two()

        result = self.keys("edit", "alpha", answers=answers("other.test", "", "", "fake-key-new"))

        self.assertEqual(result.returncode, 0, result.stderr)
        # Primeiro sai a chave antiga, ainda com o endereço antigo; a nova só
        # entra com o endereço novo já escrito.
        self.assertEqual((self.sandbox / "item-at-write-1").read_text(), "beta=fake-key-beta")
        self.assertEqual(json.loads((self.sandbox / "settings-at-write-1").read_text())["alpha"]["address"], "a.test")
        self.assertEqual(json.loads((self.sandbox / "settings-at-write-2").read_text())["alpha"]["address"], "other.test")
        self.assertEqual(self.item, "alpha=fake-key-new beta=fake-key-beta")


class NothingIsLost(KeysSandbox):
    """O que não se percebe, ou não se consegue gravar, fica como estava."""

    def test_settings_it_cannot_read_are_never_written_over(self):
        for damaged in ("", "{", "[]", '{"Alpha": {"address": "a.test", "port": 1}}', '{"alpha": 3}', '{"alpha": {"port": 1}}',
                        '{"alpha": {"address": "a.test/x", "port": 1}}', '{"alpha": {"address": "a.test", "port": "1"}}',
                        '{"alpha": {"address": "a.test", "port": 0}}', '{"alpha": {"address": "a.test", "port": 1, "scheme": "ftp"}}',
                        '{"alpha": {"address": "a.test", "port": 1, "order": -1}}',
                        '{"alpha": {"address": "a.test", "port": 1, "order": "0"}}'):  # fmt: skip
            with self.subTest(damaged=damaged):
                self.store(damaged)
                self.assert_nothing_changed("add", "beta", answers=answers("b.test", "", "", ""), says="cannot read the pool settings")

    def test_a_keychain_it_cannot_read_is_never_written_over(self):
        self.store_two()
        (self.sandbox / "keychain-exit").write_text("36")

        self.assert_nothing_changed("add", "gamma", answers=answers("g.test", "", "", "fake-key-g"), says="security ended with status 36")

    def test_when_the_keychain_does_not_store_everything_goes_back(self):
        cases = (
            (["add", "gamma"], ["g.test", "", "", "fake-key-g"], 1),
            (["rename", "alpha", "new"], [], 1),
            (["remove", "alpha"], ["y"], 1),
            # A chave antiga já tinha saído quando a nova falhou.
            (["edit", "alpha"], ["other.test", "", "", "fake-key-new"], 1),
            (["edit", "alpha"], ["other.test", "", "", "fake-key-new"], 2),
        )
        for arguments, lines, refused in cases:
            with self.subTest(arguments=arguments, refused=refused):
                self.store_two()
                stored = self.settings
                (self.sandbox / "keychain-writes").unlink(missing_ok=True)
                (self.sandbox / "keychain-refuses").write_text(str(refused))

                result = self.keys(*arguments, answers=answers(*lines))

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("the Keychain did not store the management keys; the earlier pools and keys stay as they were", result.stderr)
                self.assertEqual((self.settings, self.item), (stored, "alpha=fake-key-alpha beta=fake-key-beta"))

    def test_settings_it_cannot_write_leave_the_keys_as_they_were(self):
        self.store_two()
        # A troca do ficheiro falha.
        write_executable(self.tools / "mv", "#!/bin/sh\nexit 1\n")
        before = self.snapshot()

        result = self.keys("edit", "alpha", answers=answers("other.test", "", "", "fake-key-new"))

        self.assertEqual(result.returncode, 1)
        self.assertIn("could not write the pool settings", result.stderr)
        self.assertEqual(self.snapshot()[0], before[0])
        self.assertNotIn("fake-key-new", self.item)

    def test_a_change_made_in_another_terminal_is_not_lost(self):
        self.store_two()
        settings = self.app_folder / "settings.json"
        process = subprocess.Popen(
            [str(self.root / "scripts" / "keys.sh"), "remove", "alpha"], env=self.environment, cwd=self.sandbox,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        shown = ""
        while "[y/N]" not in shown:
            shown += process.stderr.read(1)
        other = settings.read_text().replace("b.test", "c.test")
        settings.write_text(other)

        _, error = process.communicate("y\n", timeout=60)

        self.assertEqual(process.returncode, 1)
        self.assertIn("changed while this was open", error)
        self.assertEqual(self.snapshot(), (other, "alpha=fake-key-alpha beta=fake-key-beta"))

    def test_keys_too_long_for_one_command_of_security_are_refused_whole(self):
        self.store_two()

        self.assert_nothing_changed("edit", "alpha", answers=answers("", "", "", "fake-key-" + "x" * 1950), says="too long")

    def test_an_action_left_midway_stops_a_change_of_its_pool_only(self):
        self.store_two()
        entry = {"pool": "alpha", "action": "disable", "accounts": []}
        log = self.app_folder / "change-log.json"
        changes = ((["rename", "alpha", "new"], []), (["remove", "alpha"], []), (["edit", "alpha"], ["", "", "8443", "", "y"]))
        for arguments, lines in changes:
            with self.subTest(arguments=arguments):
                log.write_text(json.dumps({"entries": [entry]}))
                self.assert_nothing_changed(*arguments, answers=answers(*lines), says="Alpha has an action left midway")
                log.write_text("{")
                self.assert_nothing_changed(*arguments, answers=answers(*lines), says="cannot read the change log")

        log.write_text(json.dumps({"entries": [entry]}))
        self.assertEqual(self.keys("rename", "beta", "other").returncode, 0)
        log.write_text(json.dumps({"entries": [{**entry, "outcome": {"result": "done", "time": 1}}, {**entry, "action": "reauthenticate"}]}))
        self.assertEqual(self.keys("rename", "alpha", "new").returncode, 0)


class HiddenInput(KeysSandbox):
    """Num terminal, a chave não aparece, e o terminal fica como estava."""

    def test_the_terminal_hides_the_key_and_comes_back(self):
        main, terminal = pty.openpty()
        self.addCleanup(os.close, main)
        process = subprocess.Popen(
            [str(self.root / "scripts" / "keys.sh"), "add", "alpha"], env=self.environment, cwd=self.sandbox,
            stdin=terminal, stdout=terminal, stderr=terminal, start_new_session=True,
        )  # fmt: skip
        self.addCleanup(os.close, terminal)
        self.addCleanup(process.kill)
        shown = b""

        def wait_for(text, hidden=False):
            nonlocal shown
            limit = time.monotonic() + 30
            while time.monotonic() < limit:
                if select.select([main], [], [], 0.05)[0]:
                    shown += os.read(main, 4096)
                echoes = bool(termios.tcgetattr(terminal)[3] & termios.ECHO)
                if text in shown and echoes != hidden:
                    return
            self.fail(shown)

        for prompt, answer in ((b"Address: ", b"a.test\n"), (b"[https]: ", b"\n"), (b"[443]: ", b"\n")):
            wait_for(prompt)
            os.write(main, answer)
        wait_for(b"without one): ", hidden=True)
        os.write(main, b"fake-key-alpha\n")
        # O eco volta logo depois da resposta, antes de se gravar.
        wait_for(b"without one): ")
        while process.poll() is None:
            if select.select([main], [], [], 0.05)[0]:
                shown += os.read(main, 4096)

        self.assertEqual(process.returncode, 0, shown)
        self.assertNotIn(b"fake-key", shown)
        self.assertEqual(self.item, "alpha=fake-key-alpha")


if __name__ == "__main__":
    unittest.main()
