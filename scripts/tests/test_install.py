"""Testes do script de instalação e do script das chaves.

Cada teste corre uma cópia dos scripts num repositório de faz de conta, dentro
de uma pasta temporária, com a pasta pessoal trocada por outra pasta temporária
e com ferramentas fictícias no `PATH`: o `swift`, que «constrói» uma verificação
fictícia no lugar do binário real, o `launchctl`, o `pkill`, o `pgrep`, o
`security`, o `sips`, o `iconutil` e o `git`, que diz o commit e as alterações
que o teste deixou escritos. O `PATH` não tem nenhuma pasta do sistema:
além das fictícias, só uma lista fechada de ferramentas. Nenhum teste toca em
`~/Applications`, em `~/Library`, no Keychain real nem num pool.

Todos os processos dos testes arrancam por `Sandbox.run_in_sandbox`, com o ambiente e a
pasta de trabalho da caixa de areia.
"""

import json
import os
import plistlib
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
APP = "CPA Quotas.app"
INSTALLED_APP = "CPA Management v3 Quotas.app"
BUNDLE_ID = "org.cpa-management.quotas"

# A verificação fictícia: o «binário» que o `swift` fictício constrói. Regista
# de onde correu, com que argumentos e se a app já estava em ~/Applications, e
# responde o que o teste deixou escrito.
FAKE_EXECUTABLE = """#!/bin/sh
if [ -d "$HOME/Applications/CPA Management v3 Quotas.app" ]; then installed=yes; else installed=no; fi
echo "app $0 $* installed=$installed" >>"$SANDBOX/log"
cat "$SANDBOX/verify-output"
exit "$(cat "$SANDBOX/verify-exit")"
"""

STUBS = {
    "swift": """#!/bin/sh
case "$*" in
*--show-bin-path*) echo "$SANDBOX/products" ;;
*)
    echo "swift $*" >>"$SANDBOX/log"
    mkdir -p "$SANDBOX/products"
    cp "$SANDBOX/fake-executable" "$SANDBOX/products/CPAQuotas"
    chmod 755 "$SANDBOX/products/CPAQuotas"
    ;;
esac
""",
    # Nada está carregado nem a correr: `print` e as procuras falham.
    "launchctl": """#!/bin/sh
echo "launchctl $*" >>"$SANDBOX/log"
[ "$1" != print ]
""",
    "pkill": """#!/bin/sh
echo "pkill $*" >>"$SANDBOX/log"
exit 1
""",
    "pgrep": """#!/bin/sh
exit 1
""",
    # 44: o item do Keychain não existe.
    "security": """#!/bin/sh
echo "security $*" >>"$SANDBOX/log"
exit 44
""",
    "sips": """#!/bin/sh
while [ $# -gt 0 ]; do
    if [ "$1" = --out ]; then : >"$2"; fi
    shift
done
""",
    "iconutil": """#!/bin/sh
while [ $# -gt 0 ]; do
    if [ "$1" = --output ]; then echo icon >"$2"; fi
    shift
done
""",
    # O repositório de faz de conta: o commit e as alterações por fazer commit
    # são os que o teste deixou escritos.
    "git": """#!/bin/sh
case "$*" in
*"rev-parse HEAD"*) cat "$SANDBOX/commit" ;;
*"status --porcelain"*) cat "$SANDBOX/changes" ;;
*) exit 1 ;;
esac
""",
}

FIRST_COMMIT = "1" * 40
SECOND_COMMIT = "2" * 40

# As ferramentas do sistema que os scripts e as ferramentas fictícias usam e que
# só mexem nos ficheiros que recebem; o `codesign` só é inofensivo por a
# assinatura ser ad hoc (`--sign -`), sem identidade, Keychain nem rede, e o
# `id` só lê. É uma lista fechada: o `PATH` dos testes
# não tem nenhuma pasta do sistema, por isso um comando fora desta lista e sem
# ferramenta fictícia (`launchctl`, `security`, `pkill`, …) não se encontra.
SYSTEM_TOOLS = (
    "cat", "chmod", "codesign", "cp", "dirname", "ditto", "id", "mkdir", "mv", "od", "plutil", "rm",
    "sed", "sleep", "sort", "stty", "tr",
)  # fmt: skip
SYSTEM_FOLDERS = (Path("/bin"), Path("/usr/bin"))

# O script das chaves fictício dos testes da instalação.
FAKE_KEYS = """#!/bin/sh
echo "keys $*" >>"$SANDBOX/log"
exit "$(cat "$SANDBOX/keys-exit")"
"""


def files_of(folder):
    """Cada ficheiro de uma pasta, pelo caminho relativo, com o conteúdo e o modo."""
    return {
        str(path.relative_to(folder)): (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def write_executable(path, content):
    path.write_text(content)
    path.chmod(0o755)


class Sandbox(unittest.TestCase):
    """O repositório de faz de conta, a pasta pessoal e as ferramentas fictícias."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # O caminho verdadeiro: o macOS põe as pastas temporárias atrás de um atalho.
        self.sandbox = Path(folder.name).resolve()
        self.home = self.sandbox / "home"
        self.root = self.sandbox / "repository"
        self.tools = self.sandbox / "tools"
        self.system = self.sandbox / "system"
        self.log = self.sandbox / "log"
        for path in (self.home, self.root / "scripts", self.tools, self.system):
            path.mkdir(parents=True)
        self.log.write_text("")

        for name in ("install.sh", "keys.sh", "app-icon.svg"):
            shutil.copy2(REPOSITORY / "scripts" / name, self.root / "scripts" / name)
        for name, content in STUBS.items():
            write_executable(self.tools / name, content)
        for name in SYSTEM_TOOLS:
            real = next(folder / name for folder in SYSTEM_FOLDERS if (folder / name).is_file())
            (self.system / name).symlink_to(real)
        (self.sandbox / "fake-executable").write_text(FAKE_EXECUTABLE)
        self.at_commit(FIRST_COMMIT)
        self.with_changes("")

        self.environment = {
            "HOME": str(self.home),
            # Só pastas da caixa de areia: nenhuma pasta do sistema.
            "PATH": f"{self.tools}:{self.system}",
            "SANDBOX": str(self.sandbox),
        }

    def run_in_sandbox(self, command, stdin=""):
        """O único sítio que arranca processos: sempre com o ambiente e a pasta
        de trabalho da caixa de areia."""
        return subprocess.run(
            command,
            input=stdin,
            capture_output=True,
            text=True,
            env=self.environment,
            cwd=self.sandbox,
            timeout=120,
        )

    def run_script(self, name, *arguments, stdin=""):
        return self.run_in_sandbox([str(self.root / "scripts" / name), *arguments], stdin=stdin)

    def at_commit(self, commit):
        (self.sandbox / "commit").write_text(f"{commit}\n")

    def with_changes(self, changes):
        (self.sandbox / "changes").write_text(changes)

    def without_stubs(self, *names):
        """Tira ferramentas fictícias; sem nomes, tira todas."""
        for name in names or STUBS:
            (self.tools / name).unlink()

    def logged(self):
        return self.log.read_text().splitlines()

    @property
    def assembled_app(self):
        return self.root / ".build" / "bundle" / APP

    @property
    def installed_app(self):
        return self.home / "Applications" / INSTALLED_APP

    @property
    def launch_agent(self):
        return self.home / "Library" / "LaunchAgents" / f"{BUNDLE_ID}.plist"


class ClosedSandbox(Sandbox):
    """A caixa de areia fecha por omissão: sem a ferramenta fictícia, um comando
    que mexe no Mac não se encontra, em vez de cair no verdadeiro."""

    DANGEROUS = (
        "launchctl", "security", "pkill", "pgrep", "open", "osascript", "killall", "defaults",
        "swift", "sips", "iconutil", "tccutil", "sudo", "curl",
    )  # fmt: skip

    def resolve(self, command):
        return self.run_in_sandbox(["/bin/sh", "-c", 'command -v "$1"', "sh", command]).stdout.strip()

    def test_without_its_stub_no_command_that_touches_the_mac_resolves(self):
        self.without_stubs()

        self.assertEqual({command: self.resolve(command) for command in self.DANGEROUS}, dict.fromkeys(self.DANGEROUS, ""))

    def test_every_folder_of_the_path_is_inside_the_sandbox(self):
        for folder in self.environment["PATH"].split(":"):
            self.assertEqual(Path(folder).parent, self.sandbox, folder)

    def test_no_command_that_touches_the_mac_is_among_the_system_tools(self):
        self.assertEqual(set(SYSTEM_TOOLS) & set(self.DANGEROUS), set())

    def test_processes_start_in_the_sandbox_folder(self):
        self.assertEqual(self.run_in_sandbox(["/bin/sh", "-c", "pwd -P"]).stdout.strip(), str(self.sandbox))

    def test_without_the_stubs_the_keys_script_finds_no_keychain_tool(self):
        self.without_stubs()

        result = self.run_script("keys.sh", "--legacy", stdin="\n\n\n\n\n\n")

        # Sem `security` não há Keychain: nada guardado, nada para guardar.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Enter leaves Personal without one", result.stderr)
        self.assertIn("keys.sh: no management key given; nothing stored in the Keychain", result.stderr)

    def test_without_the_stubs_assembling_stops_on_a_command_it_does_not_find(self):
        self.without_stubs()

        result = self.run_script("install.sh", "assemble")

        self.assertEqual(result.returncode, 127, result.stderr)
        self.assertIn("swift: command not found", result.stderr)
        self.assertFalse(self.assembled_app.exists())

    def test_without_the_stubs_the_install_refuses_with_no_assembled_bundle(self):
        self.without_stubs()

        result = self.run_script("install.sh", "install")

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("install.sh: not installed: there is no assembled bundle", result.stderr)
        self.assertFalse((self.home / "Applications").exists())
        self.assertFalse((self.home / "Library" / "LaunchAgents").exists())


class InstallSandbox(Sandbox):
    """A instalação, com um script das chaves fictício e a verificação fictícia."""

    def setUp(self):
        super().setUp()
        write_executable(self.root / "scripts" / "keys.sh", FAKE_KEYS)
        self.keys_exit(0)
        self.verification(0, "Personal: contract OK\nContract verification passed\n")

    def keys_exit(self, status):
        (self.sandbox / "keys-exit").write_text(str(status))

    def verification(self, status, output):
        (self.sandbox / "verify-exit").write_text(str(status))
        (self.sandbox / "verify-output").write_text(output)

    def assemble(self):
        result = self.run_script("install.sh", "assemble")
        self.assertEqual(result.returncode, 0, result.stderr)

    def install(self, assemble=True):
        """Monta, como antes do ensaio, e instala o bundle montado. O registo das
        ferramentas fictícias recomeça entre os dois: os passos são os da instalação."""
        if assemble:
            self.assemble()
            self.log.write_text("")
        return self.run_script("install.sh", "install")

    @property
    def record(self):
        return self.root / ".build" / "bundle" / "assembled-from"

    def cdhash(self, bundle):
        """A CDHash de um bundle assinado, como o `codesign` a mostra."""
        shown = self.run_in_sandbox(["codesign", "--display", "--verbose=4", str(bundle)])
        return next(line.split("=", 1)[1] for line in shown.stderr.splitlines() if line.startswith("CDHash="))

    def resign(self, bundle, executable="#!/bin/sh\necho another build\n"):
        """Troca o executável de um bundle e assina-o outra vez, ad hoc: a
        assinatura confere, mas a CDHash é outra."""
        write_executable(bundle / "Contents" / "MacOS" / "CPAQuotas", executable)
        signed = self.run_in_sandbox(["codesign", "--force", "--sign", "-", str(bundle)])
        self.assertEqual(signed.returncode, 0, signed.stderr)

    def during_the_keys(self, script):
        """Corre `script` no lugar do script das chaves, entre a primeira
        conferência e a cópia, como outro terminal a meio da instalação."""
        write_executable(self.root / "scripts" / "keys.sh", FAKE_KEYS.replace("exit ", f"{script}\nexit ", 1))

    def already_installed(self):
        """Deixa em ~/Applications uma app de uma versão anterior."""
        executable = self.installed_app / "Contents" / "MacOS" / "CPAQuotas"
        executable.parent.mkdir(parents=True)
        executable.write_text("previous version\n")
        return executable

    def steps(self):
        """Os passos da instalação, pela ordem em que correram.

        Entra tudo o que as ferramentas fictícias registaram: uma ferramenta sem
        nome de passo aparece pelo seu próprio nome.
        """
        names = {"swift": "build", "app": "verify"}
        steps = []
        for line in self.logged():
            tool = line.split()[0]
            step = names.get(tool, tool)
            if tool == "launchctl":
                step = f"launchctl {line.split()[1]}"
            if not steps or steps[-1] != step:
                steps.append(step)
        return steps


class ReportCommandFile(InstallSandbox):
    """O ficheiro de comando que «Open Report» abre."""

    def command_file(self):
        return self.assembled_app / "Contents" / "Resources" / "open-report.command"

    def test_assembling_puts_the_executable_command_file_in_the_bundle_resources(self):
        result = self.run_script("install.sh", "assemble")

        self.assertEqual(result.returncode, 0, result.stderr)
        mode = self.command_file().stat().st_mode
        self.assertTrue(stat.S_ISREG(mode))
        self.assertEqual(stat.S_IMODE(mode), 0o755)

    def test_the_command_file_runs_the_report_command_of_the_home_folder(self):
        self.run_script("install.sh", "assemble")
        report = self.home / ".local" / "bin" / "cpa-status"
        report.parent.mkdir(parents=True)
        write_executable(report, "#!/bin/sh\necho report of $0\n")

        result = self.run_in_sandbox([str(self.command_file())])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"report of {report}\n")

    def test_the_command_file_has_the_same_content_on_every_assembly(self):
        self.run_script("install.sh", "assemble")
        first = self.command_file().read_bytes()
        self.environment["HOME"] = str(self.sandbox / "another-home")

        self.run_script("install.sh", "assemble")

        self.assertEqual(self.command_file().read_bytes(), first)
        self.assertNotIn(b"home", first)

    def test_the_command_file_is_in_place_before_the_bundle_is_signed(self):
        self.run_script("install.sh", "assemble")

        # A assinatura cobre o ficheiro: foi posto antes de assinar.
        verified = self.run_in_sandbox(["codesign", "--verify", "--strict", str(self.assembled_app)])
        self.assertEqual(verified.returncode, 0, verified.stderr)
        sealed = plistlib.loads((self.assembled_app / "Contents" / "_CodeSignature" / "CodeResources").read_bytes())
        self.assertIn("Resources/open-report.command", sealed["files2"])

    def test_assembling_runs_neither_the_keys_script_nor_the_verification(self):
        self.run_script("install.sh", "assemble")

        self.assertEqual(self.steps(), ["build"])


class Install(InstallSandbox):
    """O que a instalação decide: a ordem, recusar, avisar e continuar."""

    def test_runs_the_keys_script_then_verifies_from_the_assembled_bundle_before_copying(self):
        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.steps()[:2], ["keys", "verify"])
        verification = next(line for line in self.logged() if line.startswith("app "))
        self.assertEqual(
            verification,
            f"app {self.assembled_app}/Contents/MacOS/CPAQuotas --verify-contract installed=no",
        )
        self.assertTrue((self.installed_app / "Contents" / "MacOS" / "CPAQuotas").is_file())

    def test_installs_the_bundle_that_was_verified(self):
        self.install()

        for part in ("Contents/MacOS/CPAQuotas", "Contents/Info.plist", "Contents/_CodeSignature/CodeResources"):
            self.assertEqual(
                (self.installed_app / part).read_bytes(), (self.assembled_app / part).read_bytes(), part
            )
        self.assertTrue(os.access(self.installed_app / "Contents" / "Resources" / "open-report.command", os.X_OK))

    def test_installs_the_assembled_bundle_byte_for_byte_without_building(self):
        self.assemble()
        assembled = files_of(self.assembled_app)
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 0, result.stderr)
        # O bundle ensaiado é o instalado: nada se constrói nem se monta outra vez.
        self.assertNotIn("build", self.steps())
        self.assertEqual(files_of(self.assembled_app), assembled)
        self.assertEqual(files_of(self.installed_app), assembled)

    def test_refuses_without_an_assembled_bundle_before_asking_for_the_keys(self):
        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "install.sh: not installed: there is no assembled bundle; "
            "run scripts/install.sh assemble, rehearse it, then install",
            result.stderr,
        )
        self.assertEqual(self.steps(), [])
        self.assertFalse(self.installed_app.exists())
        self.assertFalse(self.launch_agent.exists())

    def test_refuses_a_bundle_assembled_from_another_commit(self):
        self.assemble()
        self.log.write_text("")
        self.at_commit(SECOND_COMMIT)

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            f"install.sh: not installed: the bundle was assembled from commit {FIRST_COMMIT}, "
            f"and the repository is at {SECOND_COMMIT}; assemble again and rehearse the new bundle",
            result.stderr,
        )
        self.assertEqual(self.steps(), [])
        self.assertFalse(self.installed_app.exists())

    def test_refuses_a_bundle_assembled_from_uncommitted_changes(self):
        self.with_changes(" M Sources/CPAQuotas/CPAQuotasApp.swift\n")
        self.assemble()
        self.log.write_text("")
        self.with_changes("")

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "install.sh: not installed: the bundle was assembled from uncommitted changes; "
            "commit them, assemble again and rehearse the new bundle",
            result.stderr,
        )
        self.assertEqual(self.steps(), [])
        self.assertFalse(self.installed_app.exists())

    def test_refuses_when_git_cannot_tell_the_commit(self):
        self.without_stubs("git")
        self.assemble()
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1)
        self.assertIn("install.sh: not installed: git could not tell which commit the bundle was assembled from", result.stderr)
        self.assertFalse(self.installed_app.exists())

    def test_refuses_a_bundle_changed_after_it_was_assembled(self):
        self.assemble()
        self.log.write_text("")
        (self.assembled_app / "Contents" / "Resources" / "open-report.command").write_text("#!/bin/sh\nexit 0\n")

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "install.sh: not installed: the assembled bundle no longer matches its signature; "
            "assemble again and rehearse the new bundle",
            result.stderr,
        )
        self.assertFalse(self.installed_app.exists())

    def test_writes_and_loads_the_launch_agent_after_the_copy(self):
        self.install()

        agent = plistlib.loads(self.launch_agent.read_bytes())
        self.assertEqual(agent["ProgramArguments"], [f"{self.installed_app}/Contents/MacOS/CPAQuotas"])
        self.assertEqual(self.steps()[-1], "launchctl bootstrap")

    def test_refuses_to_install_when_a_pool_that_was_read_fails_the_contract_and_names_it(self):
        self.verification(
            1,
            "Personal: contract OK\n"
            "Work: contract FAILED\n"
            "  mismatch: files[].priority: expected integer, found string\n"
            "Contract verification failed: Work\n",
        )

        result = self.install()

        self.assertEqual(result.returncode, 1)
        self.assertIn("Work: contract FAILED", result.stdout)
        self.assertIn("install.sh: not installed: Work failed the contract", result.stderr)
        self.assertFalse(self.installed_app.exists())
        self.assertFalse(self.launch_agent.exists())
        self.assertEqual(self.steps(), ["keys", "verify"])

    def test_a_refusal_leaves_the_installed_app_running_and_as_it_was(self):
        executable = self.already_installed()
        self.verification(1, "Work: contract FAILED\nContract verification failed: Work\n")

        result = self.install()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(executable.read_text(), "previous version\n")
        self.assertEqual(self.steps(), ["keys", "verify"])

    def test_a_pool_of_any_name_that_fails_the_contract_is_named(self):
        self.verification(1, "Contract verification failed: Client-a, Zeta-2\n")

        result = self.install()

        self.assertEqual(result.returncode, 1)
        self.assertIn("install.sh: not installed: Client-a, Zeta-2 failed the contract", result.stderr)
        self.assertFalse(self.installed_app.exists())

    def test_a_first_install_with_the_real_keys_script_sets_up_the_pools_it_is_given(self):
        shutil.copy2(REPOSITORY / "scripts" / "keys.sh", self.root / "scripts" / "keys.sh")
        self.assemble()

        result = self.run_script("install.sh", "install", stdin="client-a zeta\na.test\n\n\n\n192.0.2.7\nhttp\n8317\n\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.installed_app.is_dir())
        settings = self.home / "Library" / "Application Support" / "CPA Management v3 Quotas" / "settings.json"
        self.assertEqual(json.loads(settings.read_text()), {
            "client-a": {"address": "a.test", "port": 443, "scheme": "https", "order": 0},
            "zeta": {"address": "192.0.2.7", "port": 8317, "scheme": "http", "order": 1},
        })  # fmt: skip

    def test_refuses_to_install_when_the_verification_does_not_finish(self):
        self.verification(70, "")

        result = self.install()

        self.assertEqual(result.returncode, 1)
        self.assertIn("install.sh: not installed: the contract verification ended with status 70", result.stderr)
        self.assertFalse(self.installed_app.exists())

    def test_a_pool_without_a_key_or_that_does_not_respond_only_warns(self):
        self.verification(
            0,
            "Personal: contract OK\n"
            "Work: not read\n"
            "  warning: no management key stored for Work\n"
            "Studio: not read\n"
            "  warning: no connection to Studio\n"
            "Contract verification passed\n",
        )

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("warning: no management key stored for Work", result.stdout)
        self.assertIn("warning: no connection to Studio", result.stdout)
        self.assertTrue(self.installed_app.is_dir())

    def test_a_pool_that_gives_no_version_warns_and_the_install_goes_on(self):
        warning = "warning: Work gave no CLIProxyAPI version; actions with effect will be unavailable in Work"
        self.verification(0, f"Work: contract OK\n  {warning}\nContract verification passed\n")

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(warning, result.stdout)
        self.assertTrue(self.installed_app.is_dir())

    def test_without_the_launchctl_stub_the_install_never_reaches_launchd(self):
        self.already_installed()
        self.without_stubs("launchctl", "pkill", "pgrep")

        result = self.install()

        # Os comandos em falta não se encontram: o LaunchAgent não se carrega.
        self.assertEqual(result.returncode, 1)
        self.assertIn("launchctl: command not found", result.stderr)
        self.assertIn("macOS did not load its LaunchAgent", result.stderr)
        self.assertEqual(self.steps(), ["keys", "verify"])

    def test_stops_before_verifying_when_the_keys_script_fails(self):
        self.keys_exit(1)

        result = self.install()

        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.steps(), ["keys"])
        self.assertFalse(self.installed_app.exists())

    def test_installs_the_same_way_with_or_without_a_rehearsal_folder(self):
        # A instalação exige uma montagem do commit atual, mas não sabe se o
        # bundle foi ensaiado: a pasta do ensaio não muda o que a instalação
        # faz, e a instalação não lhe toca.
        without = (self.install().returncode, self.steps())
        self.log.write_text("")
        shutil.rmtree(self.home / "Applications")
        settings = self.root / "local" / "rehearsal" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"personal": {"address": "127.0.0.1", "port": 18317}}\n')

        with_rehearsal = (self.install().returncode, self.steps())

        self.assertEqual(without, (0, ["keys", "verify", "launchctl bootout", "pkill", "launchctl print", "launchctl bootstrap"]))
        self.assertEqual(with_rehearsal, without)
        self.assertEqual([path.name for path in settings.parent.iterdir()], ["settings.json"])


class InstallChecksTheBundle(InstallSandbox):
    """A identidade do bundle até à cópia: o commit, a árvore e a CDHash que a
    montagem registou conferem-se antes das chaves e outra vez imediatamente
    antes do `ditto`, e a CDHash da app instalada depois da cópia."""

    def assert_nothing_installed(self, result):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.installed_app.exists())
        self.assertFalse(self.launch_agent.exists())
        self.assertNotIn("launchctl bootstrap", self.steps())

    def test_assembling_records_the_cdhash_of_the_signed_bundle(self):
        self.assemble()

        self.assertEqual(
            self.record.read_text(),
            f"commit {FIRST_COMMIT}\ntree clean\ncdhash {self.cdhash(self.assembled_app)}\n",
        )

    def test_installs_when_the_bundle_and_its_copy_match_the_record(self):
        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        cdhash = self.cdhash(self.assembled_app)
        self.assertIn(f"== Installing the assembled bundle from commit {FIRST_COMMIT}, CDHash {cdhash}", result.stdout)
        self.assertEqual(self.cdhash(self.installed_app), cdhash)

    def test_a_refusal_before_the_installed_app_is_quit_does_not_say_it_was(self):
        self.already_installed()
        self.assemble()
        self.record.write_text("")
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1)
        self.assertIn("the record of the assembled bundle is empty or damaged", result.stderr)
        self.assertNotIn("quit it", result.stderr)
        self.assertEqual(self.steps(), [])

    def test_refuses_a_bundle_signed_again_with_another_cdhash_before_asking_for_the_keys(self):
        self.assemble()
        recorded = self.cdhash(self.assembled_app)
        self.resign(self.assembled_app)
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn(
            f"install.sh: not installed: the assembled bundle is not the one the assembly signed: "
            f"its CDHash is {self.cdhash(self.assembled_app)}, and the record has {recorded}; "
            "assemble again and rehearse the new bundle",
            result.stderr,
        )
        self.assertEqual(self.steps(), [])

    def test_refuses_a_bundle_assembled_again_in_another_terminal_between_the_two_checks(self):
        self.assemble()
        first = self.cdhash(self.assembled_app)
        # Durante o prompt das chaves, outra montagem do mesmo commit, de outro código.
        self.during_the_keys(
            'echo "#!/bin/sh\necho another build" >"$SANDBOX/fake-executable"\n'
            '"$SANDBOX/repository/scripts/install.sh" assemble >/dev/null 2>&1'
        )
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        second = self.cdhash(self.assembled_app)
        self.assertNotEqual(second, first)
        self.assertIn(
            f"install.sh: not installed: the assembled bundle changed during the install: "
            f"commit {FIRST_COMMIT} and CDHash {first} when the install began, "
            f"commit {FIRST_COMMIT} and CDHash {second} now; nothing was copied; "
            "assemble again and rehearse the new bundle",
            result.stderr,
        )

    def test_refuses_a_bundle_swapped_and_signed_again_between_the_two_checks(self):
        self.assemble()
        recorded = self.cdhash(self.assembled_app)
        self.during_the_keys(
            'printf "#!/bin/sh\\necho swapped\\n" >"$SANDBOX/repository/.build/bundle/CPA Quotas.app/Contents/MacOS/CPAQuotas"\n'
            'codesign --force --sign - "$SANDBOX/repository/.build/bundle/CPA Quotas.app" 2>/dev/null'
        )
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn(
            "install.sh: not installed: the assembled bundle is not the one the assembly signed: "
            f"its CDHash is {self.cdhash(self.assembled_app)}, and the record has {recorded}",
            result.stderr,
        )

    def test_the_second_check_runs_after_the_installed_app_was_stopped(self):
        self.assemble()
        self.already_installed()
        # O bundle muda enquanto a app instalada fecha: depois das chaves e da verificação.
        write_executable(
            self.tools / "pkill",
            '#!/bin/sh\necho "pkill $*" >>"$SANDBOX/log"\n'
            'printf "#!/bin/sh\\necho swapped\\n" >"$SANDBOX/repository/.build/bundle/CPA Quotas.app/Contents/MacOS/CPAQuotas"\n'
            'codesign --force --sign - "$SANDBOX/repository/.build/bundle/CPA Quotas.app" 2>/dev/null\nexit 1\n',
        )
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("install.sh: not installed: the assembled bundle is not the one the assembly signed", result.stderr)
        self.assertIn(
            "install.sh: ~/Applications/CPA Management v3 Quotas.app is as it was, but the install quit it if it was open; "
            "open it again from there",
            result.stderr,
        )
        self.assertEqual(
            (self.installed_app / "Contents" / "MacOS" / "CPAQuotas").read_text(), "previous version\n"
        )
        self.assertNotIn("launchctl bootstrap", self.steps())

    def test_refuses_a_commit_made_between_the_two_checks(self):
        self.assemble()
        self.during_the_keys(f'echo {SECOND_COMMIT} >"$SANDBOX/commit"')
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn(
            f"install.sh: not installed: the bundle was assembled from commit {FIRST_COMMIT}, "
            f"and the repository is at {SECOND_COMMIT}",
            result.stderr,
        )

    def test_refuses_and_removes_a_copy_whose_cdhash_is_not_the_bundle_checked(self):
        self.already_installed()
        self.launch_agent.parent.mkdir(parents=True)
        self.launch_agent.write_text("the LaunchAgent of the previous version\n")
        self.assemble()
        checked = self.cdhash(self.assembled_app)
        # Um `ditto` que copia e deixa na cópia outro executável, assinado outra vez.
        write_executable(
            self.tools / "ditto",
            f'#!/bin/sh\n"{self.system}/ditto" "$@" || exit\n'
            'printf "#!/bin/sh\\necho altered\\n" >"$2/Contents/MacOS/CPAQuotas"\n'
            'codesign --force --sign - "$2" 2>/dev/null\n',
        )
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn(
            "install.sh: not installed: the copy in ~/Applications/CPA Management v3 Quotas.app does not match "
            f"the assembled bundle: its CDHash is ",
            result.stderr,
        )
        self.assertIn(
            f", and the bundle checked has {checked}; the copy and the LaunchAgent were removed, "
            "and CPA Quotas is not installed; run scripts/install.sh install again",
            result.stderr,
        )

    def test_refuses_a_copy_that_no_longer_matches_its_signature(self):
        self.assemble()
        write_executable(
            self.tools / "ditto",
            f'#!/bin/sh\n"{self.system}/ditto" "$@" || exit\n'
            'echo altered >"$2/Contents/Resources/open-report.command"\n',
        )
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn("install.sh: not installed: the copy in ~/Applications/CPA Management v3 Quotas.app does not match", result.stderr)

    def test_refuses_an_empty_record_with_its_own_message(self):
        self.assemble()
        self.record.write_text("")
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn(
            "install.sh: not installed: the record of the assembled bundle is empty or damaged "
            "(.build/bundle/assembled-from); assemble again and rehearse the new bundle",
            result.stderr,
        )
        self.assertNotIn("uncommitted changes", result.stderr)
        self.assertEqual(self.steps(), [])

    def test_refuses_a_damaged_record_with_its_own_message(self):
        self.assemble()
        good = self.record.read_text()
        damaged = {
            "without the cdhash": f"commit {FIRST_COMMIT}\ntree clean\n",
            "a cdhash that is not one": good.replace("cdhash ", "cdhash xyz"),
            "a commit that is not one": good.replace(FIRST_COMMIT, "HEAD"),
            "a tree it does not know": good.replace("tree clean", "tree tidy"),
            "a line too many": good + "commit " + SECOND_COMMIT + "\n",
            "a line it does not know": good + "signed by someone\n",
            "the lines in another order": "".join(reversed(good.splitlines(keepends=True))),
            "garbage": "\x00\x01 not a record\n",
        }
        for case, content in damaged.items():
            with self.subTest(case):
                self.record.write_text(content)
                self.log.write_text("")

                result = self.install(assemble=False)

                self.assert_nothing_installed(result)
                self.assertIn("install.sh: not installed: the record of the assembled bundle is empty or damaged", result.stderr)
                self.assertEqual(self.steps(), [])

    def test_a_bundle_without_its_record_is_refused(self):
        self.assemble()
        self.record.unlink()
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn(
            "install.sh: not installed: the assembled bundle has no record of its assembly, "
            "as after an assembly that did not finish; assemble again and rehearse the new bundle",
            result.stderr,
        )
        self.assertEqual(self.steps(), [])

    def test_a_failed_assembly_after_a_good_one_leaves_the_install_refusing(self):
        self.assemble()
        # A segunda montagem falha no `swift build`: o bundle da primeira fica, sem registo.
        write_executable(self.tools / "swift", "#!/bin/sh\necho 'swift: build failed' >&2\nexit 1\n")
        failed = self.run_script("install.sh", "assemble")
        self.assertEqual(failed.returncode, 1)
        self.assertTrue(self.assembled_app.is_dir())
        self.log.write_text("")

        result = self.install(assemble=False)

        self.assert_nothing_installed(result)
        self.assertIn("install.sh: not installed: the assembled bundle has no record of its assembly", result.stderr)
        self.assertEqual(self.steps(), [])


class InstallOver(InstallSandbox):
    """A instalação por cima: troca a app e mantém tudo o que ela guardou."""

    def test_a_first_install_asks_for_the_keys(self):
        self.install()

        self.assertEqual(self.logged()[0], "keys setup")

    def test_an_install_over_tells_the_keys_script_to_keep_what_is_stored(self):
        self.already_installed()

        self.install()

        self.assertEqual(self.logged()[0], "keys --keep-stored")

    def test_an_install_over_swaps_the_app_and_keeps_what_it_stored(self):
        executable = self.already_installed()
        folder = self.home / "Library" / "Application Support" / "CPA Management v3 Quotas"
        folder.mkdir(parents=True)
        stored = {
            "settings.json": '{"personal": {"address": "pool.test", "port": 8317}}\n',
            "change-log.json": '{"actions": []}\n',
            "notification-memory.json": '{"situations": []}\n',
        }
        for name, content in stored.items():
            (folder / name).write_text(content)

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(executable.read_text(), FAKE_EXECUTABLE)
        self.assertEqual({path.name: path.read_text() for path in folder.iterdir()}, stored)
        self.assertEqual(
            self.steps(),
            ["keys", "verify", "launchctl bootout", "pkill", "launchctl print", "launchctl bootstrap"],
        )

    def test_an_install_over_with_the_real_keys_script_asks_nothing_and_never_reads_the_keychain(self):
        shutil.copy2(REPOSITORY / "scripts" / "keys.sh", self.root / "scripts" / "keys.sh")
        self.already_installed()
        folder = self.home / "Library" / "Application Support" / "CPA Management v3 Quotas"
        folder.mkdir(parents=True)
        settings = '{\n  "personal": {"address": "pool.test", "port": 8317}\n}\n'
        (folder / "settings.json").write_text(settings)

        result = self.install()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Management key (", result.stderr)
        self.assertIn("keys.sh: install over", result.stderr)
        self.assertEqual((folder / "settings.json").read_text(), settings)
        self.assertEqual(
            self.steps(), ["verify", "launchctl bootout", "pkill", "launchctl print", "launchctl bootstrap"]
        )


class KeysScript(Sandbox):
    """O script das chaves numa instalação por cima, com um `security` fictício."""

    def test_keeping_what_is_stored_asks_nothing_and_touches_nothing(self):
        folder = self.home / "Library" / "Application Support" / "CPA Management v3 Quotas"
        folder.mkdir(parents=True)
        settings = '{\n  "personal": {"address": "pool.test", "port": 8317}\n}\n'
        (folder / "settings.json").write_text(settings)

        result = self.run_script("keys.sh", "--keep-stored", stdin="other.test\n9000\nnew-key\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertNotIn("Address", result.stderr)
        self.assertNotIn("Management key", result.stderr)
        self.assertIn("keys.sh: install over: the stored management keys and pool addresses stay as they are", result.stderr)
        self.assertEqual({path.name: path.read_text() for path in folder.iterdir()}, {"settings.json": settings})
        # Nem lê o Keychain.
        self.assertEqual(self.logged(), [])

    def test_keeping_what_is_stored_asks_as_a_first_install_when_nothing_is_stored(self):
        # Uma app instalada antes de haver chaves: não há nada para manter.
        result = self.run_script("keys.sh", "--keep-stored", stdin="alpha\npool.test\n\n\n\n")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Pool names, in order", result.stderr)
        self.assertIn("Address", result.stderr)
        self.assertIn("Management key", result.stderr)
        self.assertNotIn("install over", result.stderr)

    def test_refuses_an_argument_it_does_not_know_before_asking_anything(self):
        result = self.run_script("keys.sh", "--keep", stdin="pool.test\n8317\nkey\n")

        self.assertEqual(result.returncode, 64)
        self.assertIn("usage: keys.sh [--keep-stored | --legacy]", result.stderr)
        self.assertEqual(self.logged(), [])
        self.assertFalse((self.home / "Library").exists())


if __name__ == "__main__":
    unittest.main()
