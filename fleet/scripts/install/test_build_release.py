"""Testes da compilação congelada com um `go` sintético. Sem rede e sem compilar."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_fleet_install as base

fi = base.fi
ROOT = base.ROOT
BUILDER = "scripts/install/build_release.py"
spec = importlib.util.spec_from_file_location("build_release", ROOT / BUILDER)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
FAKE_GO = """#!@PY@ -I
import hashlib, os, sys
from pathlib import Path
if "CPA_POOL_KEY" in os.environ or os.environ.get("GOPROXY") != "off":
    sys.exit("ambiente inesperado")
a, cwd, goos = sys.argv[1:], Path.cwd(), os.environ.get("GOOS", "")
if a[0] == "list":
    print(cwd / "cmd/fleet/main.go")
    print(cwd / f"cmd/fleet/os_{goos}.go")
    print(cwd / "internal/control/jobs.go")
elif a[0] == "env":
    print(os.environ["GOTOOLCHAIN"])
elif a[0] == "build":
    out = Path(a[a.index("-o") + 1])
    if goos == "@HOST@":
        out.write_bytes(Path("@FLEET@").read_bytes())
    else:
        lines = (cwd / "cmd/fleet/main.go").read_text().count(chr(10))
        # A compilação cruzada precisa do cabeçalho do destino nos dois sentidos.
        if goos == "darwin":
            header = bytes.fromhex("cffaedfe0c000001")
        else:
            header = b"\\x7fELF" + bytes(14) + b"\\x3e\\x00"
        out.write_bytes(header + f"{goos} {lines}".encode())
    out.chmod(0o700)
else:
    sys.exit(2)
"""


class BuildReleaseTests(base.Base):
    def setUp(self):
        super().setUp()
        if (self.os, self.arch) not in (("darwin", "arm64"), ("linux", "amd64")):
            self.skipTest("máquina fora dos destinos")
        self.src, fleet = self.source("9")
        # Grande e sem compressão possível, para exercitar a divisão das imagens.
        base.write(self.src / "cmd/fleet/main.go", f'package main\n\n// nota\nvar s = "{os.urandom(60000).hex()}"\n')
        for name in ("darwin", "linux"):
            base.write(self.src / f"cmd/fleet/os_{name}.go", "package main\n")
        self.go_schema(fi.STATE_SCHEMA)
        base.write(self.src / "go.mod", "module fleet\n")
        base.write(self.src / "go.sum", "\n")
        # A lista vem do construtor: uma ferramenta nova em TOOLS entra aqui sem mais alterações.
        for rel in builder.TOOLS:
            if not (self.src / rel).exists():
                base.write(self.src / rel, (ROOT / rel).read_text())
        go = FAKE_GO.replace("@PY@", sys.executable).replace("@HOST@", self.os).replace("@FLEET@", str(fleet))
        base.write(self.tmp / "bin/go", go, 0o755)
        self.env = dict(os.environ, HOME=str(self.home), PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}", CPA_POOL_KEY="segredo")
        self.result = self.tmp / "resultado"

    def go_schema(self, highest):
        base.write(self.src / "internal/control/jobs.go",
                   "package control\n\nfunc (s State) schemaVersion() int {\n\tif s.Mirror != nil {\n"
                   f"\t\treturn {highest}\n\t}}\n\tv := 1\n\treturn v\n}}\n\nfunc other() int {{\n\treturn 99\n}}\n")

    def run_builder(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(self.src / BUILDER), *map(str, args)], env=self.env,
                              capture_output=True, text=True, timeout=120, check=False)

    def module(self):
        spec = importlib.util.spec_from_file_location("build_release_copy", self.src / BUILDER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_build_install_and_drift(self):
        # O `go` sintético só produz um ELF quando o destino Linux não é esta máquina.
        images = self.os == "darwin"
        r = self.run_builder("build", self.result, "--version", "9", "--rebuild", *([] if images else ["--no-images"]))
        self.assertEqual(r.returncode, 0, r.stderr)
        sources = self.result / "sources.json"
        release = json.loads((self.result / "fleet-9-release.json").read_text())
        self.assertEqual(release["sourcesSha256"], fi.sha256_file(sources))
        self.assertEqual(set(release["targets"]), {"darwin-arm64", "linux-amd64"})
        self.assertIn("issuer", release["components"])
        if images:
            self.assertTrue(release["images"]["sameBinaryAsLinuxBundle"])
            self.assertEqual(release["images"]["scripts"]["anthropic"]["file"], "first-use.sh")
        for line in (self.result / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(fi.sha256_file(self.result / name), digest)
        names = set(json.loads(sources.read_text())["files"])
        client = "scripts/install/clients.py"
        self.assertIn(client, names)
        self.assertEqual((self.result / "src" / client).read_bytes(), (self.src / client).read_bytes())
        self.assertTrue({"cmd/fleet/os_darwin.go", "cmd/fleet/os_linux.go", "go.sum", BUILDER,
                         "adapters/issuer/fleet-issuer", fi.SERVICE_SOURCE} <= names)
        self.assertLessEqual(set(fi.CONTROLLER), names)
        self.assertFalse([n for n in names if "adapters/standby/" in n or n.endswith("hosts.json")])
        self.assertFalse([p for p in self.result.rglob("*") if p.stat().st_mode & 0o077 and p.suffix not in (".gz", ".sha256")
                          and not p.name.endswith("release.json")])
        # O pacote desta máquina instala-se e é o que o manifesto descreve.
        layout, key = self.layout(), f"{self.os}-{self.arch}"
        bundle = self.result / key / release["targets"][key]["bundle"]
        fi.apply_install(layout, bundle, release["targets"][key]["bundleSha256"], {"launcher": True})
        self.assertEqual(fi.verify(layout, "9", release)["problems"], [])
        service = layout.current / "libexec/fleet_service.py"
        for name, src in fi.HELPERS.items():
            self.assertIn(src, names)
            self.assertEqual((layout.current / "libexec" / name).read_bytes(), (self.src / src).read_bytes())
        before = base.tree(self.home)
        r = subprocess.run([sys.executable, "-IB", service, "health", "--json"], cwd=self.home,
                           capture_output=True, text=True, timeout=15)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertEqual(json.loads(r.stdout)["state"], "absent")
        self.assertEqual(before, base.tree(self.home))

        self.assertEqual(self.run_builder("drift", sources).returncode, 0)
        base.write(self.src / client, "# revisão diferente\n")
        base.write(self.src / "adapters/mesh/fleet-mesh", "#!/bin/sh\n# novo\n", 0o755)
        base.write(self.src / "adapters/openai/fleet_openai/novo.py", "# novo\n")
        r = self.run_builder("drift", sources)
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn("changed: adapters/mesh/fleet-mesh\n", r.stdout)
        self.assertIn("changed: scripts/install/clients.py\n", r.stdout)
        self.assertIn("added: adapters/openai/fleet_openai/novo.py\n", r.stdout)

    def test_declared_schema_must_match_the_go_sources(self):
        for highest in (fi.STATE_SCHEMA - 1, fi.STATE_SCHEMA + 1):
            self.go_schema(highest)
            r = self.report("check", code=5)
            self.assertTrue(any("STATE_SCHEMA" in p for p in r["problems"]), r["problems"])
        r = self.run_builder("build", self.result, "--version", "9", "--no-images")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("STATE_SCHEMA", r.stderr)
        self.assertFalse(list(self.result.rglob("*.tar.gz")))
        base.write(self.src / "internal/control/jobs.go", "package control\n")
        self.assertTrue(any("schemaVersion" in p for p in self.report("check", code=5)["problems"]))

    def test_refuses_change_during_copy(self):
        with mock.patch.dict(os.environ, self.env):
            module = self.module()
            os.environ.pop("CPA_POOL_KEY")
            real, calls = module.digests, []

            def digests(root, names):
                calls.append(root)
                if len(calls) == 2:
                    base.write(self.src / "adapters/mesh/fleet-mesh", "#!/bin/sh\n# outra frente\n", 0o755)
                return real(root, names)

            with mock.patch.object(module, "digests", digests), self.assertRaisesRegex(module.Refused, "mudou durante"):
                module.freeze(module.ROOT, self.tmp / "copia")

    def test_refuses_missing_component_and_bad_destination(self):
        r = self.run_builder("build", self.src / "saida", "--version", "9")
        self.assertEqual(r.returncode, 2)
        self.assertIn("fora do checkout", r.stderr)
        self.assertEqual(self.run_builder("build", self.out, "--version", "9").returncode, 2)
        shutil.rmtree(self.src / "adapters/issuer")
        r = self.run_builder("build", self.result, "--version", "9")
        self.assertEqual(r.returncode, 2)
        self.assertIn("adapters/issuer", r.stderr)

    def git(self, *args):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home)}
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                       cwd=self.src, env=env, check=True, capture_output=True)

    def report(self, *args, code=0):
        r = self.run_builder(*args, "--json")
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        # O diagnóstico pode sair da máquina: sem caminhos locais nem segredos.
        self.assertNotIn(str(self.tmp), r.stdout)
        self.assertNotIn("segredo", r.stdout)
        return json.loads(r.stdout)

    def test_nested_checkout_tracks_only_fleet_inputs(self):
        self.git("init", "-q", "..")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base.write(self.src.parent / "other" / "go.sum", "outside")
        self.assertTrue(self.report("check", "--committed")["reproducibleFromCommit"])
        base.write(self.src / "go.sum", "changed")
        result = self.report("check", "--committed", code=5)
        self.assertEqual(result["git"]["modified"], ["go.sum"])

    def test_check_reports_what_a_clone_would_miss(self):
        r = self.report("check")
        self.assertTrue(r["ready"], r["problems"])
        self.assertIsNone(r["reproducibleFromCommit"])
        self.assertEqual(set(r["components"]), {n.split("/", 1)[1] for n in fi.LAYOUT})
        self.git("init", "-q")
        base.write(self.src / ".gitignore", "cmd/fleet/os_linux.go\nadapters/thread/\n")
        self.git("add", ".gitignore", "go.mod", "go.sum", "cmd/fleet/main.go", "adapters/host")
        self.git("commit", "-qm", "base")
        base.write(self.src / "go.sum", "alterado\n")
        self.git("add", "adapters/mesh/fleet-mesh")
        before = base.tree(self.src)
        r = self.report("check")
        self.assertEqual(before, base.tree(self.src))
        git = r["git"]
        self.assertEqual((r["ready"], r["reproducibleFromCommit"], git["modified"]), (True, False, ["go.sum"]))
        self.assertEqual([n for n in git["ignored"] if n.startswith("cmd/")], ["cmd/fleet/os_linux.go"])
        self.assertIn("adapters/thread/fleet-thread", git["ignored"])
        self.assertLessEqual({"adapters/mesh/fleet-mesh", "adapters/issuer/fleet-issuer", BUILDER}, set(git["untracked"]))
        self.assertEqual(git["committed"] + sum(len(git[k]) for k in ("modified", "untracked", "ignored")), r["files"])
        self.assertTrue(any(".gitignore" in w for w in r["warnings"]))
        self.assertFalse(self.report("check", "--committed", code=5)["ready"])
        base.write(self.src / ".gitignore", "")
        self.git("add", "-A")
        self.git("commit", "-qm", "tudo")
        r = self.report("check", "--committed")
        self.assertEqual((r["reproducibleFromCommit"], r["git"]["committed"]), (True, r["files"]))

    def test_check_lists_every_gap_at_once(self):
        shutil.rmtree(self.src / "adapters/issuer")
        shutil.rmtree(self.src / "adapters/openai/fleet_openai")
        (self.src / "adapters/mesh/work_channel.py").unlink()
        (self.src / "scripts/receipt/node.py").unlink()
        base.write(self.src / "adapters/novo/fleet-novo", "#!/bin/sh\n", 0o755)
        base.write(self.src / "scripts/service/extra.py", "")
        base.write(self.src / "scripts/service/solto.py", "")
        service = self.src / fi.SERVICE_SOURCE
        base.write(service, service.read_text() + "\n\ndef lazy():\n    import extra\n", 0o755)
        base.write(self.src / "tests/ensaio.py", "")
        base.write(self.src / "cmd/fleet/os_linux.go", 'package main\n\nvar script = "tests/ensaio.py"\n')
        r = self.report("check", code=5)
        text = "\n".join(r["problems"])
        for expected in ("componente adapters/issuer", "pacote adapters/openai/fleet_openai", "adapters/mesh/work_channel.py",
                         "scripts/receipt/node.py", "adapters/novo/fleet-novo", "importa scripts/service/extra.py"):
            self.assertIn(expected, text)
        self.assertIn("cmd/fleet/os_linux.go refere tests/ensaio.py, fora do pacote", r["warnings"])
        self.assertTrue(any("scripts/service/solto.py" in w for w in r["warnings"]))
        base.write(self.src / "scripts/receipt/node.py", "")
        with self.assertRaisesRegex(fi.Refused, "extra.py"):
            fi.controller_files(self.src)

    def test_check_without_go_is_not_ready(self):
        base.write(self.tmp / "bin/go", "#!/bin/sh\necho \"$HOME/privado\" >&2\nexit 1\n", 0o755)
        r = self.report("check", code=5)
        self.assertEqual(len([p for p in r["problems"] if p.startswith("fontes Go")]), 2)

    def test_diff_installed_and_bundles(self):
        r = self.run_builder("build", self.result, "--version", "9", "--no-images")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.report("diff", code=2)["kind"], "fleet-refused")
        key = f"{self.os}-{self.arch}"
        bundle = next((self.result / key).glob("*.tar.gz"))
        sha, sources = fi.sha256_file(bundle), self.result / "sources.json"
        layout = self.layout()
        fi.apply_install(layout, bundle, sha, {})
        before = base.tree(self.home)
        r = self.report("diff", "--sources", sources)
        self.assertEqual((r["different"], r["cli"], r["base"]["bundleSha256"]), (False, "mesmas fontes", sha))

        base.write(self.src / "adapters/compute/agent.py", "# novo\n")
        base.write(self.src / "adapters/thread/README.md", "# só texto\n")
        base.write(self.src / "cmd/fleet/main.go", "package main\n")
        shutil.rmtree(self.src / "adapters/issuer")
        r = self.report("diff", "--sources", sources, code=5)
        self.assertEqual(r["adapters"], {"added": [], "removed": ["issuer"], "changed": ["compute"]})
        self.assertEqual((r["cli"], r["go"]["changed"]), ("muda", ["cmd/fleet/main.go"]))
        self.assertEqual(r["package"]["changed"], ["adapters/compute/agent.py", "adapters/thread/README.md"])
        self.assertTrue(any("deixa de haver issuer" in w for w in r["warnings"]))
        self.assertIsNone(self.report("diff", code=5)["go"])
        self.assertEqual(before, base.tree(self.home))

        # A versão instalada pode ter sido alterada, e sources.json pode ser de outra versão.
        record = json.loads(sources.read_text())
        other = base.write(self.tmp / "outra.json", json.dumps(dict(record, version="8")))
        self.assertIn("não corresponde", self.report("diff", "--sources", other, code=2)["reason"])
        target = layout.versions / f"9-{key}" / "adapters/host/probe.sh"
        os.chmod(target, 0o600)
        r = self.report("diff", code=5)
        self.assertEqual(len(r["base"]["problems"]), 1)

        there, digest = self.bundle("10")
        r = self.report("diff", "--from", bundle, "--from-sha256", sha, "--to", there, "--to-sha256", digest, code=5)
        self.assertEqual((r["base"]["origin"], r["candidate"]["version"], r["cli"]), ("bundle", "10", "muda"))
        self.report("diff", "--from", bundle, "--from-sha256", "0" * 64, code=2)


if __name__ == "__main__":
    unittest.main()
