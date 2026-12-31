"""Testes offline do instalador. Usam HOME temporário e executáveis sintéticos.

python3 -B -m unittest discover -s scripts/install -v
"""

import contextlib
import fcntl
import gzip
import hashlib
import importlib.util
import io
import json
import os
import platform
import plistlib
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "fleet_install.py"
ROOT = HERE.parents[1]
spec = importlib.util.spec_from_file_location("fleet_install", SCRIPT)
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)


PROFILE = "sha256:" + "c" * 64


def write(path, text, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.chmod(path, mode)
    return path


def tree(root):
    """Instantâneo de caminhos, tipos e conteúdos."""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_symlink():
            out[rel] = "link:" + os.readlink(p)
        elif p.is_file():
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            out[rel] = "dir"
    return out


class Base(unittest.TestCase):
    def setUp(self):
        os.umask(0o077)
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="fleet-install-")))
        self.addCleanup(self.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.out = self.tmp / "out"
        self.out.mkdir()
        self.calls = self.tmp / "calls.jsonl"
        # A runner may export an absolute XDG_CONFIG_HOME outside the test home.
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": ""})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.os, self.arch = fi.host_target()

    def cleanup(self):
        for root, dirs, _ in os.walk(self.tmp):
            for d in dirs:
                os.chmod(os.path.join(root, d), 0o700)
        shutil.rmtree(self.tmp)

    def source(self, tag, optional=True):
        """Checkout sintético com conteúdo dependente de `tag`."""
        src = self.tmp / f"src-{tag}"
        py = sys.executable
        for helper in fi.HELPERS.values():
            write(src / helper, (ROOT / helper).read_text(), 0o755)
        for name, exe in fi.CONTROLLER.items():
            write(src / name, (ROOT / name).read_text(), 0o755 if exe else 0o644)
        for rel, spec in fi.LAYOUT.items():
            if spec.get("optional") and not optional:
                continue
            for n in spec.get("exec", []):
                write(src / rel / n, f"#!/bin/sh\n# {tag} {n}\nexit 0\n", 0o755)
            for n in spec.get("files", []):
                write(src / rel / n, f"# {tag} {n}\n")
            for pkg in spec.get("packages", []):
                write(src / rel / pkg / "__init__.py", f"# {tag}\n")
                write(src / rel / pkg / "core.py", f"# {tag} core\n")
                write(src / rel / pkg / "__pycache__" / "x.pyc", "lixo")
                write(src / rel / pkg / "tests" / "test_x.py", "# teste\n")
            write(src / rel / "README.md", f"# {tag}\n")
        write(src / "adapters/host/hosts.json", '{"segredo": true}\n', 0o600)
        write(src / "adapters/standby/standby.py", "# privado\n", 0o600)
        if optional:
            write(src / "adapters/cloud-standby/cloud-standby.json", '{"package": "privado"}\n', 0o600)
            write(src / "adapters/compute/tests/test_compute.py", "# teste\n")
        fleet = write(src / "fleet-bin", (
            f"#!{py} -I\n# fleet sintético {tag}\n"
            "import json, subprocess, sys\n"
            "a = sys.argv[1:]\n"
            "if a[:2] == ['adapter', 'digest']:\n"
            f"    sys.exit(subprocess.call([sys.executable, '-I', {str(SCRIPT)!r}, 'digest', a[2]]))\n"
            f"open({str(self.calls)!r}, 'a').write(json.dumps(a) + '\\n')\n"
            "if a[:3] == ['profile', 'show', 'default']:\n"
            f"    print(json.dumps({{'status': 'ok', 'data': {{'digest': {PROFILE!r}}}}}))\n"
            "    sys.exit(0)\n"
        ), 0o755)
        return src, fleet

    def bundle(self, tag, version=None, target_os=None, arch=None, optional=True):
        src, fleet = self.source(tag, optional)
        out = self.out / tag
        out.mkdir()
        path, digest = fi.build_bundle(src, fleet, version or tag, target_os or self.os, arch or self.arch, out)
        return path, digest

    def undeclared(self, path):
        """O mesmo pacote sem `stateSchema`, como os anteriores a essa declaração."""
        raw = io.BytesIO()
        with tarfile.open(path) as old, tarfile.open(fileobj=raw, mode="w") as new:
            for m in old:
                data = old.extractfile(m).read()
                if m.name == "manifest.json":
                    manifest = json.loads(data)
                    del manifest["stateSchema"]
                    data = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
                    m.size = len(data)
                new.addfile(m, io.BytesIO(data))
        path.write_bytes(gzip.compress(raw.getvalue(), mtime=0))
        return path, fi.sha256_file(path)

    def layout(self):
        return fi.Layout()

    def policy(self, layout, data):
        layout.config.mkdir(parents=True, exist_ok=True, mode=0o700)
        raw = (json.dumps(data, indent=2) + "\n").encode()
        layout.policy.write_bytes(raw)
        os.chmod(layout.policy, 0o600)
        return raw

    def cli(self, *args, extra=None):
        env = dict(os.environ, HOME=str(self.home), **(extra or {}))
        return subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), *args], capture_output=True, text=True, env=env)


class BundleTests(Base):
    def test_isolated_backup_with_installed_reader(self):
        layout = fi.Layout()
        fi.apply_install(layout, *self.bundle("92"), {})
        current = layout.current.resolve()
        skill = (current / "plugin/skills/manage/SKILL.md").read_text().lower()
        for personal in ("agent-home", "agent home", "linux-boxes"):
            self.assertNotIn(personal, skill)
        helper = current / "internal/store/helper.py"
        database = self.home / ".local/state/fleet/live/fleet.sqlite"
        database.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        doc = json.dumps({"version": fi.STATE_SCHEMA}).encode()
        saved = subprocess.run([sys.executable, "-IB", helper, "update", database, "1", "2"],
                               input=b"W" + len(doc).to_bytes(8, "big") + doc,
                               check=True, capture_output=True, timeout=10)
        self.assertEqual(saved.stdout, b"NC")
        dest = self.home / "snapshot"
        reports = []
        for action in ("create", "verify"):
            run = subprocess.run([sys.executable, "-IB", current / "scripts/backup_state.py", action, dest],
                                 check=True, cwd=self.home, capture_output=True, timeout=15)
            reports.append(json.loads(run.stdout))
        self.assertEqual(reports[0], reports[1])
        self.assertTrue(reports[1]["restored"])
        self.assertEqual(reports[1]["sha256"], fi.sha256_file(dest / "fleet.sqlite"))

    def test_reproducible_and_private_files_excluded(self):
        src, fleet = self.source("1.0.0")
        a = self.out / "a"
        b = self.out / "b"
        a.mkdir()
        b.mkdir()
        _, d1 = fi.build_bundle(src, fleet, "1.0.0", self.os, self.arch, a)
        _, d2 = fi.build_bundle(src, fleet, "1.0.0", self.os, self.arch, b)
        self.assertEqual(d1, d2)
        path = a / f"fleet-1.0.0-{self.os}-{self.arch}.tar.gz"
        self.assertEqual((a / (path.name + ".sha256")).read_text().split()[0], d1)
        payload = path.read_bytes()
        reference = io.BytesIO()
        with gzip.GzipFile(fileobj=reference, mode="wb", mtime=0, filename="", compresslevel=6) as stream:
            stream.write(gzip.decompress(payload))
        self.assertEqual(payload, reference.getvalue())
        with tarfile.open(path) as tar:
            names = tar.getnames()
        self.assertIn("bin/fleet", names)
        self.assertIn("libexec/fleet_install.py", names)
        for name in fi.HELPERS:
            self.assertIn(f"libexec/{name}", names)
        self.assertIn("adapters/openai/fleet_openai/core.py", names)
        self.assertLessEqual(set(fi.CONTROLLER), set(names))
        names = [n for n in names if n not in fi.CONTROLLER]
        for bad in ("hosts.json", "adapters/standby/", "cloud-standby.json", "__pycache__", "tests/", "scripts/"):
            self.assertFalse([n for n in names if bad in n and "example" not in n], bad)
        with self.assertRaises(fi.Refused):
            fi.build_bundle(src, fleet, "1.0.0", self.os, self.arch, a)

    def test_binary_target_must_match(self):
        src, _ = self.source("x")
        elf = bytearray(b"\x7fELF" + bytes(60))
        elf[18:20] = (0x3E).to_bytes(2, "little")
        native = write(self.tmp / "elf", "", 0o755)
        native.write_bytes(bytes(elf))
        with self.assertRaises(fi.Refused):
            fi.build_bundle(src, native, "1", "darwin", "arm64", self.out)
        with self.assertRaises(fi.Refused):
            fi.build_bundle(src, native, "1", "linux", "arm64", self.out)
        fi.build_bundle(src, native, "1", "linux", "amd64", self.out)

    def test_missing_executable_refused(self):
        src, fleet = self.source("x")
        (src / "adapters/mesh/fleet-mesh").unlink()
        with self.assertRaises(fi.Refused):
            fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)

    def test_helper_sources_must_be_regular(self):
        for index, helper in enumerate(fi.HELPERS.values()):
            with self.subTest(helper=helper):
                src, fleet = self.source(f"x{index}")
                path = src / helper
                path.unlink()
                for missing in (True, False):
                    if not missing:
                        path.symlink_to(ROOT / helper)
                    with self.assertRaisesRegex(fi.Refused, path.name):
                        fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)


class CoverageTests(Base):
    def test_new_code_cannot_be_left_out_silently(self):
        src, fleet = self.source("x")
        for rel in ("adapters/novo/fleet-novo", "adapters/mesh/novo.py", "adapters/mesh/novo.sh"):
            extra = write(src / rel, "# novo\n", 0o755 if rel.endswith("fleet-novo") else 0o644)
            with self.assertRaisesRegex(fi.Refused, rel):
                fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)
            extra.unlink()
        # Dados, testes e o que está em EXCLUDED não bloqueiam.
        write(src / "adapters/mesh/exemplo.json", "{}\n")
        write(src / "adapters/mesh/test_novo.py", "# teste\n")
        write(src / "adapters/lab/README.md", "# laboratório\n")
        path, _ = fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)
        with tarfile.open(path) as tar:
            names = tar.getnames()
        self.assertFalse([n for n in names if "adapters/standby/" in n or "exemplo" in n])
        self.assertEqual([n for n in names if "/lab/" in n], ["adapters/lab/fleet-lab"])

    def test_checkout_is_fully_classified(self):
        if not (ROOT / "adapters").is_dir():
            self.skipTest("sem checkout")
        names = {n for n, _, _ in fi.adapter_files(ROOT)}
        components = {"/".join(n.split("/")[:2]) for n in names}
        self.assertEqual(components, set(fi.LAYOUT))
        for rel in fi.EXCLUDED:
            self.assertTrue((ROOT / rel).is_file(), f"{rel} já não existe: retira-o de EXCLUDED")
            self.assertNotIn(rel, names)


class ControllerTests(Base):
    """O controlador de `fleet provision` dentro do pacote, com os ficheiros reais do checkout."""

    # Os argumentos de provisionCommand em cmd/fleet/provision.go.
    PYTHON = (sys.executable, "-E", "-s", "-S", "-B", "-X", "pycache_prefix=/dev/null")
    PROBE = """
import json, sys
from pathlib import Path
root, digest = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(root / "scripts"))
import rc34_wired, rc33_provision, rc32_cloud, rc33_provision_location, images.agent_home
import rc21_integrations, rc21_mesh
used = [rc34_wired.HOOK, rc33_provision.PROFILES, rc32_cloud.PROFILE, rc32_cloud.VERIFIER, rc32_cloud.PROVIDER,
        rc32_cloud.LAB / "vm.py", rc32_cloud.LAB / "route.py"]
print(json.dumps({"modules": [m.__file__ for m in sys.modules.values() if getattr(m, "__file__", None)],
                  "stdlib": json.__file__, "used": [str(p) for p in used], "missing": [str(p) for p in used if not p.is_file()],
                  "root": str(rc33_provision.package_root({"path": str(root), "manifestSha256": digest}))}))
"""

    def test_import_outside_the_package_is_refused(self):
        src, fleet = self.source("x")
        target = src / "scripts/rc32_cloud_link.py"
        text = target.read_text()
        write(src / "scripts/rc35_novo.py", "")
        write(src / "scripts/images/novo.py", "")
        for line, name in (("import rc35_novo", "scripts/rc35_novo.py"), ("from images import novo", "scripts/images/novo.py")):
            write(target, f"{text}\n\ndef lazy():\n    {line}\n")
            with self.assertRaisesRegex(fi.Refused, name):
                fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)
        write(target, text)
        (src / "tests/cloud/rc32/cloud/route.py").unlink()
        with self.assertRaisesRegex(fi.Refused, "route.py"):
            fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)

    def test_relocated_package_is_self_contained(self):
        if sys.version_info < (3, 11):
            self.skipTest("o controlador exige Python 3.11")
        _, fleet = self.source("x")
        path, digest = fi.build_bundle(ROOT, fleet, "1", self.os, self.arch, self.out)
        layout = self.layout()
        plan = fi.apply_install(layout, path, digest, {})
        self.assertFalse([n for n in plan["pins"] if "lab" in n])
        root = self.tmp / "noutra pasta/fleet"
        shutil.copytree(os.readlink(layout.current), root)
        before = tree(root)
        env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin"}
        r = subprocess.run([*self.PYTHON, "-c", self.PROBE, str(root), plan["manifestSha256"]], cwd=self.home, env=env,
                           capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual((got["missing"], got["root"]), ([], str(root)))
        self.assertFalse([p for p in got["used"] if not p.startswith(f"{root}/")])
        # Cada módulo vem do pacote ou da biblioteca padrão, nunca do checkout nem de site-packages.
        stdlib = str(Path(got["stdlib"]).parents[1]) + "/"
        self.assertFalse([p for p in got["modules"] if not p.startswith((f"{root}/", stdlib)) or "site-packages" in p])
        self.assertTrue([p for p in got["modules"] if p == f"{root}/scripts/rc21_mesh.py"])
        r = subprocess.run([*self.PYTHON, str(root / "scripts/rc34_wired.py"), "preflight"], cwd=self.home, env=env,
                           capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual((r.returncode, json.loads(r.stdout)["reason"]), (3, "policy_missing"), r.stderr)
        helper = root / "scripts/availability/destination_host.py"
        manager = helper.with_name("destinations.py")
        external = helper.parent / "external/external.py"
        worker = external.with_name("worker.mjs")
        self.assertTrue(os.access(external, os.X_OK))
        self.assertFalse(os.access(worker, os.X_OK))
        self.assertEqual(worker.read_bytes(), (ROOT / worker.relative_to(root)).read_bytes())
        r = subprocess.run([*self.PYTHON, str(external), "--help"], cwd=self.home, env=env,
                           capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(helper.is_file() and not os.access(helper, os.X_OK))
        self.assertTrue(os.access(manager, os.X_OK))
        r = subprocess.run([*self.PYTHON, str(manager), str(self.home), "verify", "openai"], cwd=self.home, env=env,
                           capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual((r.returncode, json.loads(r.stdout)), (3, {"refused": "destinations_missing"}), r.stderr)
        self.check_window(root, env)
        self.assertEqual(tree(root), before)

    def check_window(self, root, env):
        """A prova viaja com a versão. Uma atualização não repõe o orçamento do operador."""
        def run(script, *args):
            return subprocess.run([sys.executable, "-IB", str(root / script), *args],
                                  cwd=self.home, env=env, capture_output=True, text=True, timeout=15)

        for name in ("adapters/anthropic/fleet_anthropic/delivery.py", "scripts/images/availability_signed.py"):
            self.assertEqual((root / name).read_bytes(), (ROOT / name).read_bytes())
        lab = "scripts/clients/lab.py"
        for provider, version in (("openai", "0.177.4"), ("anthropic", "2.1.346")):
            result = run(lab, "plan", provider)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "blocked")
            client = write(self.tmp / provider, f'#!/bin/sh\n[ "$1" = --version ] || exit 1\necho {version}\n', 0o700)
            result = run(lab, "prepare", provider, client)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["reason"], "prepared")
        tools = self.home / ".local/share/fleet-clients"
        self.assertEqual((tools / "lab.py").read_bytes(), (root / lab).read_bytes())
        adapter = "adapters/openai/fleet_openai/config.py"
        self.assertEqual((tools / adapter).read_bytes(), (root / adapter).read_bytes())
        channel = self.home / "openai"
        launcher = "tests/cloud/rc61/dispatch.py"
        result = run(launcher, "status", channel)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["state"], "no_local_reservation")
        state = self.home / ".local/state/fleet/rc61-openai"
        self.assertFalse(state.exists())
        write(state / "reservation.json", '{"at":1}', 0o600)
        write(state / "rc61-openai.jsonl",
              '{"type":"thread.started","thread_id":"12345678-0000-0000-0000-000000000000"}\n'
              '{"type":"turn.started"}\n{"type":"turn.completed"}\n', 0o600)
        before = tree(self.home)
        result = run(launcher, "status", channel)
        self.assertEqual(result.returncode, 5, result.stderr)
        status = json.loads(result.stdout)
        self.assertEqual((status["client"], status["state"], status["canSend"]),
                         ("completed", "reconcile_only", False))
        self.assertFalse(channel.exists())
        self.assertEqual(tree(self.home), before)


class VerifyTests(Base):
    def evil(self, members):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for info, data in members:
                tar.addfile(info, io.BytesIO(data) if data is not None else None)
        data = gzip.compress(raw.getvalue())
        path = self.out / "evil.tar.gz"
        path.write_bytes(data)
        return path, hashlib.sha256(data).hexdigest()

    def test_wrong_digest_refused_without_writes(self):
        path, digest = self.bundle("1.0.0")
        before = tree(self.home)
        with self.assertRaisesRegex(fi.Refused, "SHA-256"):
            fi.plan_install(self.layout(), path, "0" * 64, {})
        r = self.cli("install", str(path), "--sha256", "0" * 64, "--apply")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(tree(self.home), before)

    def test_malicious_entries_refused(self):
        manifest = json.dumps({"format": 1}).encode()
        cases = []
        t = tarfile.TarInfo("../escape")
        t.size = 1
        cases.append([(t, b"x")])
        link = tarfile.TarInfo("bin/fleet")
        link.type = tarfile.SYMTYPE
        link.linkname = "/bin/sh"
        cases.append([(link, None)])
        m = tarfile.TarInfo("manifest.json")
        m.size = len(manifest)
        abs_ = tarfile.TarInfo("/etc/passwd")
        abs_.size = 1
        cases.append([(m, manifest), (abs_, b"x")])
        for members in cases:
            path, digest = self.evil(members)
            with self.assertRaises(fi.Refused):
                fi.read_bundle(path, digest)

    def test_tampered_file_refused(self):
        path, _ = self.bundle("1.0.0")
        with tarfile.open(path) as tar:
            blobs = {m.name: (m, tar.extractfile(m).read()) for m in tar}
        info, data = blobs["bin/fleet"]
        data = data + b"# extra\n"
        info.size = len(data)
        blobs["bin/fleet"] = (info, data)
        evil, digest = self.evil(blobs.values())
        with self.assertRaisesRegex(fi.Refused, "digest"):
            fi.read_bundle(evil, digest)

    def test_other_platform_refused(self):
        other = "linux" if self.os == "darwin" else "darwin"
        path, digest = self.bundle("1.0.0", target_os=other)
        with self.assertRaisesRegex(fi.Refused, "máquina"):
            fi.plan_install(self.layout(), path, digest, {})


class InstallTests(Base):
    def test_availability_reader_uses_only_installed_files(self):
        path, digest = self.bundle("1.0.0")
        layout = self.layout()
        fi.apply_install(layout, path, digest, {})
        folder = layout.current / "scripts/availability"
        for name in ("assurance.py", "assurance_records.py"):
            self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode), 0o400)
        before = tree(self.home)
        proc = subprocess.run(
            [sys.executable, "-IBS", str(folder / "assurance.py"), "missing", "--state", "state"],
            cwd=self.home, env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", "LANG": "C"},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
        )
        self.assertEqual((proc.returncode, proc.stderr), (5, b""))
        result = json.loads(proc.stdout)
        self.assertEqual(result["evidence"], "incomplete")
        self.assertEqual(result["reasons"], ["file_missing"])
        self.assertIs(result["canSend"], False)
        self.assertIs(result["productionAuthorized"], False)
        self.assertEqual(tree(self.home), before)

    def test_plan_is_default_and_writes_nothing(self):
        path, digest = self.bundle("1.0.0")
        before = tree(self.home)
        r = self.cli("install", str(path), "--sha256", digest, "--service", "--agent-home", "--launcher", "--pin-policy")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--apply", r.stdout)
        self.assertEqual(tree(self.home), before)

    def test_apply_installs_and_preserves_private_config(self):
        path, digest = self.bundle("1.0.0")
        layout = self.layout()
        raw = self.policy(layout, {"version": 1, "providers": {}})
        hosts = write(layout.config / "hosts.json", '{"privado": 1}\n', 0o600)
        plan = fi.apply_install(layout, path, digest, {"agent_home": True, "launcher": True, "service": True})
        vdir = layout.versions / f"1.0.0-{self.os}-{self.arch}"
        self.assertEqual(os.readlink(layout.current), str(vdir))
        self.assertEqual(layout.policy.read_bytes(), raw)
        self.assertEqual(hosts.read_text(), '{"privado": 1}\n')
        self.assertEqual(stat.S_IMODE(os.stat(vdir / "bin/fleet").st_mode), 0o500)
        self.assertEqual(stat.S_IMODE(os.stat(vdir / "adapters/host/fleet_host.py").st_mode), 0o400)
        self.assertIn(f"AGENT_HOME_FLEET_CLI='{layout.current}/bin/fleet'", layout.bridge.read_text())
        self.assertEqual(stat.S_IMODE(os.stat(layout.bridge).st_mode), 0o600)
        self.assertEqual(os.readlink(layout.launcher), str(layout.current / "bin/fleet"))
        unit = layout.launchd if self.os == "darwin" else layout.systemd
        self.assertTrue(unit.exists())
        self.assertFalse(layout.hold.exists())
        st = fi.status(layout)
        for name, pin in st["pins"].items():
            self.assertEqual(pin["sha256"], plan["pins"][name]["sha256"], name)
            self.assertTrue(pin["path"].startswith(str(vdir)))
        self.assertTrue(all(v == "ok" for v in st["managed"].values()))
        again = fi.apply_install(layout, path, digest, {"agent_home": True, "launcher": True, "service": True})
        self.assertEqual(again["steps"], [])

    def test_upgrade_repins_and_rollback_restores(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {"launcher": True})
        v1 = layout.versions / f"1.0.0-{self.os}-{self.arch}"
        pins1 = fi.status(layout)["pins"]
        raw = self.policy(layout, {
            "version": 1,
            "budgetCents": 0,
            "providers": {
                "local": {"path": pins1["host"]["path"], "sha256": pins1["host"]["sha256"], "mode": "automatic", "limit": 1, "costCents": 0, "supports": ["t3"]},
                "ssh": {"path": "/opt/outro/fleet-host", "sha256": "f" * 64, "mode": "assisted", "limit": 1, "costCents": 0, "supports": []},
            },
            "mesh": {"path": pins1["mesh"]["path"], "sha256": pins1["mesh"]["sha256"]},
            "trusted": {},
        })
        p2, d2 = self.bundle("2.0.0")
        plan = fi.plan_install(layout, p2, d2, {"pin_policy": True})[0]
        self.assertEqual([c["at"] for c in plan["policy"]], ["$.providers.local", "$.mesh"])
        fi.apply_install(layout, p2, d2, {"pin_policy": True})
        v2 = layout.versions / f"2.0.0-{self.os}-{self.arch}"
        policy = json.loads(layout.policy.read_text())
        self.assertEqual(policy["providers"]["local"]["path"], str(v2 / "adapters/host/fleet-host"))
        self.assertEqual(policy["providers"]["local"]["sha256"], fi.adapter_digest(v2 / "adapters/host/fleet-host"))
        self.assertNotEqual(policy["providers"]["local"]["sha256"], pins1["host"]["sha256"])
        self.assertEqual(policy["providers"]["ssh"]["path"], "/opt/outro/fleet-host")
        self.assertEqual(set(policy["providers"]), {"local", "ssh"})
        self.assertEqual(stat.S_IMODE(os.stat(layout.policy).st_mode), 0o600)
        self.assertEqual(os.readlink(layout.current), str(v2))
        r = self.cli("rollback")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.readlink(layout.current), str(v2))
        fi.apply_rollback(layout)
        self.assertEqual(os.readlink(layout.current), str(v1))
        self.assertEqual(layout.policy.read_bytes(), raw)
        self.assertFalse(v2.exists())
        # A política manual ainda fixa a v1: apagar a v1 exige --force.
        with self.assertRaisesRegex(fi.Refused, "continua a fixar 2"):
            fi.apply_rollback(layout)
        self.assertTrue(v1.exists())
        fi.apply_rollback(layout, force=True)
        self.assertFalse(os.path.lexists(layout.current))
        self.assertFalse(os.path.lexists(layout.launcher))
        self.assertEqual(layout.policy.read_bytes(), raw)
        with self.assertRaises(fi.Refused):
            fi.apply_rollback(layout)

    def test_inventory_and_pools_survive_upgrade_failure_and_rollback(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {"launcher": True})
        folder = layout.pools.parent
        folder.mkdir(parents=True, mode=0o700)
        write(folder / "inventory.json", '{"active": true}\n', 0o600)
        write(layout.pools, '{"pools": {}}\n', 0o600)
        write(folder / "rotation-boxes", "1\n", 0o600)
        write(layout.config / "hosts.json", '{"privado": 1}\n', 0o600)
        self.policy(layout, {"version": 1, "budgetCents": 0})

        def private():
            return tree(folder), tree(layout.config)

        before = private()
        p2, d2 = self.bundle("2.0.0")
        opts = {"launcher": True, "pin_policy": True}
        with mock.patch.object(fi, "checkpoint", side_effect=RuntimeError("falha simulada")), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            fi.apply_install(layout, p2, d2, opts)
        self.assertEqual(private(), before)
        self.assertTrue(os.readlink(layout.current).endswith(f"1.0.0-{self.os}-{self.arch}"))
        fi.apply_install(layout, p2, d2, opts)
        self.assertEqual(private(), before)
        self.assertEqual(fi.verify(layout)["machinePools"], fi.sha256_file(layout.pools))
        fi.apply_rollback(layout)
        self.assertEqual(private(), before)
        self.assertEqual(os.readlink(layout.launcher), str(layout.current / "bin/fleet"))

    def test_policy_unknown_to_the_other_version_blocks(self):
        native = b"\x7fELF" + bytes(14) + b"\x3e\x00" + bytes(50) + b'json:"version" json:"mesh,omitempty"'
        self.assertEqual(fi.policy_unknown({"version": 1, "mesh": {}}, native), [])
        self.assertEqual(fi.policy_unknown({"version": 1, "cloudPool": {}}, native), ["cloudPool"])
        self.assertEqual(fi.policy_unknown({"cloudPool": {}}, b"#!/bin/sh\n"), [])
        layout = self.layout()
        for version in ("1.0.0", "2.0.0"):
            path, digest = self.bundle(version)
            fi.apply_install(layout, path, digest, {})
        old = os.readlink(layout.current).replace("2.0.0", "1.0.0")
        raw = self.policy(layout, {"version": 1, "cloudPool": {}})
        reads = []

        def unknown(policy, binary):
            reads.append(binary)
            return ["cloudPool"]

        with mock.patch.object(fi, "policy_unknown", unknown):
            with self.assertRaisesRegex(fi.Refused, "não conhece cloudPool"):
                fi.apply_rollback(layout)
            self.assertEqual(reads, [Path(old, "bin/fleet").read_bytes()])
            self.assertTrue(fi.plan_install(layout, path, digest, {"pin_policy": True})[0]["blockers"])
        self.assertEqual(layout.policy.read_bytes(), raw)
        fi.apply_rollback(layout)
        self.assertEqual(os.readlink(layout.current), old)

    def test_nested_cloud_pool_compatibility(self):
        native = b"\x7fELF" + bytes(14) + b"\x3e\x00" + bytes(50) + b'json:"version" json:"cloudPool,omitempty" json:"profile"'
        policy = {"version": 1, "cloudPool": {"profile": "pilot", "useWarmProjects": True}}
        self.assertEqual(fi.policy_unknown(policy, native), ["cloudPool.useWarmProjects"])
        self.assertEqual(fi.policy_unknown(policy, native + b'json:"useWarmProjects,omitempty"'), [])
        layout = self.layout()
        first = self.bundle("1.0.0")
        fi.apply_install(layout, *first, {})
        fi.apply_install(layout, *self.bundle("2.0.0"), {})
        self.policy(layout, policy)
        with mock.patch.object(fi, "policy_unknown", return_value=["cloudPool.useWarmProjects"]):
            before = tree(self.home)
            with self.assertRaisesRegex(fi.Refused, "cloudPool.useWarmProjects"):
                fi.apply_install(layout, *first, {})
            for force in (False, True):
                with self.assertRaisesRegex(fi.Refused, "cloudPool.useWarmProjects"):
                    fi.apply_rollback(layout, force=force)
            self.assertEqual(tree(self.home), before)

    def test_repin_refuses_removed_adapter(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        v1 = layout.versions / f"1.0.0-{self.os}-{self.arch}"
        self.policy(layout, {"version": 1, "mesh": {"path": str(v1 / "adapters/mesh/fleet-desaparecido"), "sha256": "a" * 64}})
        p2, d2 = self.bundle("2.0.0")
        plan = fi.plan_install(layout, p2, d2, {"pin_policy": True})[0]
        self.assertTrue(any("não existe" in b for b in plan["blockers"]))

    def test_unsafe_policy_blocks_pinning(self):
        layout = self.layout()
        self.policy(layout, {"version": 1})
        os.chmod(layout.policy, 0o644)
        p1, d1 = self.bundle("1.0.0")
        plan = fi.plan_install(layout, p1, d1, {"pin_policy": True})[0]
        self.assertTrue(any("0600" in b for b in plan["blockers"]))
        with self.assertRaises(fi.Refused):
            fi.apply_install(layout, p1, d1, {"pin_policy": True})
        self.assertFalse(layout.prefix.exists() and os.path.lexists(layout.current))

    def test_unmanaged_files_block(self):
        layout = self.layout()
        write(layout.bridge, "AGENT_HOME_FLEET_CLI=/outro\n", 0o600)
        layout.launcher.parent.mkdir(parents=True)
        write(layout.launcher, "#!/bin/sh\n", 0o755)
        p1, d1 = self.bundle("1.0.0")
        plan = fi.plan_install(layout, p1, d1, {"agent_home": True, "launcher": True})[0]
        self.assertEqual(len(plan["blockers"]), 2, plan["blockers"])
        self.assertEqual(layout.bridge.read_text(), "AGENT_HOME_FLEET_CLI=/outro\n")

    def test_failure_reverts_automatically(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        raw = self.policy(layout, {"version": 1, "mesh": {"path": fi.status(layout)["pins"]["mesh"]["path"], "sha256": "0" * 64}})
        before = tree(self.home)
        p2, d2 = self.bundle("2.0.0")

        def boom(step):
            if step.startswith("policy"):
                raise RuntimeError("falha simulada")

        with mock.patch.object(fi, "checkpoint", boom), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "simulada"):
                fi.apply_install(layout, p2, d2, {"agent_home": True, "pin_policy": True})
        self.assertEqual(layout.policy.read_bytes(), raw)
        def stable(t):
            return {k: v for k, v in t.items() if "transactions" not in k and not k.endswith("state.json")}

        self.assertEqual(stable(tree(self.home)), stable(before))
        self.assertFalse(layout.bridge.exists())
        self.assertFalse(layout.hold.exists())
        self.assertEqual(len(layout.load_state()["stack"]), 1)

    def test_crash_leaves_hold_and_rollback_recovers(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        v1 = os.readlink(layout.current)
        p2, d2 = self.bundle("2.0.0")
        runner = write(self.tmp / "crash.py", (
            "import importlib.util, os, sys\n"
            f"spec = importlib.util.spec_from_file_location('fi', {str(SCRIPT)!r})\n"
            "fi = importlib.util.module_from_spec(spec); spec.loader.exec_module(fi)\n"
            "def crash(step):\n"
            "    if step.startswith('file'):\n"
            "        os._exit(9)\n"
            "fi.checkpoint = crash\n"
            "sys.exit(fi.main(sys.argv[1:]))\n"
        ))
        env = dict(os.environ, HOME=str(self.home))
        r = subprocess.run([sys.executable, "-I", "-B", str(runner), "install", str(p2), "--sha256", d2, "--agent-home", "--apply"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 9, r.stderr)
        self.assertTrue(layout.hold.exists())
        self.assertTrue(layout.bridge.exists())
        self.assertEqual(os.readlink(layout.current), v1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fi.service_run(layout, ["daemon", "start"]), fi.EX_TEMPFAIL)
        plan = fi.plan_install(layout, p2, d2, {})[0]
        self.assertTrue(any("rollback" in b for b in plan["blockers"]))
        fi.apply_rollback(layout)
        self.assertFalse(layout.hold.exists())
        self.assertFalse(layout.bridge.exists())
        self.assertEqual(os.readlink(layout.current), v1)
        self.assertEqual(sorted(p.name for p in layout.versions.iterdir()), [Path(v1).name])

    def test_rollback_detects_later_edits(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {"agent_home": True})
        layout.bridge.write_text("# editado\n")
        plan = fi.plan_rollback(layout)[0]
        self.assertTrue(plan["blockers"])
        r = self.cli("rollback", "--apply")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(layout.bridge.read_text(), "# editado\n")
        fi.apply_rollback(layout, force=True)
        self.assertFalse(layout.bridge.exists())

    def test_lock_refuses_concurrent_apply(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        with fi.Lock(layout):
            with self.assertRaisesRegex(fi.Refused, "curso"):
                fi.apply_install(fi.Layout(), p1, d1, {})

    def test_prefix_outside_home_refused(self):
        with self.assertRaises(fi.Refused):
            fi.Layout(str(self.tmp / "fora"))


class PoolInstallTests(Base):
    def setUp(self):
        super().setUp()
        self.lay = self.layout()
        self.root = self.home / ".local/state/fleet"
        self.name = "e" * 64
        self.send = self.root / "pool-sends" / (self.name + ".json")
        self.claim = self.root / "pool-receipts" / self.name / "claim.json"
        self.done = self.claim.with_name("done.json")
        self.raw = '{"version":1,"private":"test-private-id"}'

    def capable(self, tag):
        src, fleet = self.source(tag)
        with fleet.open("a") as f:
            f.write("# pool-sends pool-receipts .rollout.lock fleet pool receipt ID\n")
        return fi.build_bundle(src, fleet, tag, self.os, self.arch, self.out)

    def denied(self, layout):
        self.assertIn("recibo", " ".join(fi.plan_rollback(layout)[0]["blockers"]))
        for force in (False, True):
            with self.assertRaisesRegex(fi.Refused, "recibo"):
                fi.apply_rollback(layout, force=force)

    def test_incompatible_reinstallation_and_forced_rollback(self):
        legacy = self.bundle("legacy")
        self.assertNotIn("poolReceiptSchema", fi.read_bundle(*legacy)[0])
        fi.apply_install(self.lay, *legacy, {})
        safe = self.capable("new")
        self.assertEqual(fi.read_bundle(*safe)[0]["poolReceiptSchema"], 1)
        fi.apply_install(self.lay, *safe, {})
        self.assertFalse(fi.plan_rollback(self.lay)[0]["blockers"])
        for path in (self.send, self.claim, self.done):
            with self.subTest(path=path):
                write(path, self.raw, 0o600)
                before = tree(self.home)
                self.denied(self.lay)
                self.assertIn("recibo", " ".join(fi.plan_install(self.lay, *legacy, {})[0]["blockers"]))
                with self.assertRaisesRegex(fi.Refused, "recibo"):
                    fi.apply_install(self.lay, *legacy, {})
                self.assertEqual(tree(self.home), before)
                if path == self.send:
                    path.unlink()
        # A script containing the old string markers does not prove a native reader.
        with mock.patch("subprocess.run", side_effect=AssertionError):
            self.assertIn("recibo", " ".join(fi.plan_install(self.lay, *safe, {})[0]["blockers"]))

    def test_first_activation_cannot_remove_only_reader(self):
        fi.apply_install(self.lay, *self.capable("reader"), {})
        self.claim.parent.mkdir(parents=True)
        self.denied(self.lay)
        self.claim.parent.rmdir()
        self.assertFalse(fi.plan_rollback(self.lay)[0]["blockers"])
        write(self.send, "", 0o600)
        self.denied(self.lay)

    def test_launcher_only_rollback_cannot_orphan_receiver(self):
        release = self.capable("new")
        fi.apply_install(self.lay, *release, {})
        fi.apply_install(self.lay, *release, {"launcher": True})
        plan = fi.plan_rollback(self.lay)[0]
        self.assertEqual([entry["path"] for entry in plan["steps"]], [str(self.lay.launcher)])
        self.assertFalse(plan["blockers"])
        write(self.claim, self.raw, 0o600)
        before = tree(self.home)
        self.denied(self.lay)
        self.assertIn("lançador", " ".join(fi.plan_rollback(self.lay)[0]["blockers"]))
        self.assertEqual(tree(self.home), before)

    @mock.patch.object(fi, "verify_pool_readers")
    def test_compatible_upgrade_and_rollback_preserve_uncertainty(self, probe):
        fi.apply_install(self.lay, *self.capable("new"), {})
        prior = self.lay.current.resolve()
        write(self.claim, self.raw, 0o600)
        before = fi.snapshot(self.lay)
        fi.apply_install(self.lay, *self.capable("other"), {})
        self.assertGreaterEqual(probe.call_count, 2)
        with mock.patch.object(fi, "pool_reader", return_value=False):
            self.denied(self.lay)
        binary = prior/"bin/fleet"
        original = binary.read_bytes()
        binary.chmod(0o700)
        binary.write_bytes(original + b"\n")
        self.denied(self.lay)
        binary.write_bytes(original)
        binary.chmod(0o500)
        fi.apply_rollback(self.lay)
        self.assertEqual(before, fi.snapshot(self.lay))

    def test_first_receipt_inside_lock_refuses_upgrade_from_unproven_reader(self):
        fi.apply_install(self.lay, *self.capable("new"), {})
        release = self.capable("other")
        original = fi.Lock.__enter__
        active = os.readlink(self.lay.current)
        history = self.lay.load_state()

        def reserve(lock):
            held = original(lock)
            self.claim.parent.mkdir(parents=True)
            return held

        with mock.patch.object(fi.Lock, "__enter__", reserve):
            with self.assertRaisesRegex(fi.Refused, "recibo"):
                fi.apply_install(self.lay, *release, {})
        self.assertEqual(os.readlink(self.lay.current), active)
        self.assertEqual(self.lay.load_state(), history)
        self.assertEqual(list(self.claim.parent.iterdir()), [])

    def test_recheck_keeps_reader_and_installer_bound_to_the_same_manifest(self):
        fi.apply_install(self.lay, *self.capable("prior"), {})
        installer = self.lay.current.resolve() / "libexec/fleet_install.py"
        fi.apply_install(self.lay, *self.capable("active"), {})
        self.claim.parent.mkdir(parents=True)
        with mock.patch.object(fi, "verify_pool_readers") as probe:
            self.assertFalse(fi.plan_rollback(self.lay)[0]["blockers"])
            probe.assert_called_once()
            probe.reset_mock()
            installer.chmod(0o700)
            installer.write_bytes(installer.read_bytes() + b"\n")
            installer.chmod(0o500)
            self.denied(self.lay)
            probe.assert_not_called()

    def test_refuse_received_result_changed_during_verification(self):
        fi.apply_install(self.lay, *self.capable("prior"), {})
        fi.apply_install(self.lay, *self.capable("active"), {})
        self.claim.parent.mkdir(parents=True)
        active = os.readlink(self.lay.current)
        with mock.patch.object(fi, "verify_pool_readers", side_effect=lambda *_: write(self.claim, self.raw, 0o600)):
            with self.assertRaisesRegex(fi.Refused, "recibo"):
                fi.apply_rollback(self.lay)
        self.assertEqual(os.readlink(self.lay.current), active)
        self.assertEqual(self.claim.read_text(), self.raw)

    def test_snapshots_compare_bytes_and_reservations_without_identifiers(self):
        self.claim.parent.mkdir(parents=True)
        empty = fi.snapshot(self.lay)
        self.claim.parent.rmdir()
        self.assertTrue(fi.preserved(empty, fi.snapshot(self.lay))["problems"])
        write(self.claim, self.raw, 0o600)
        write(self.send, self.raw, 0o600)
        claimed = fi.snapshot(self.lay)
        self.assertFalse(claimed["problems"])
        self.assertNotIn("test-private-id", json.dumps(claimed))
        self.assertNotIn(self.name, json.dumps(claimed))
        write(self.done, self.raw, 0o600)
        finished = fi.snapshot(self.lay)
        self.assertFalse(fi.preserved(claimed, finished)["problems"])
        self.assertTrue(fi.preserved(finished, claimed)["problems"])
        for path in (self.send, self.claim, self.done):
            write(path, self.raw + "\n", 0o600)
            self.assertTrue(fi.preserved(finished, fi.snapshot(self.lay))["problems"])
            write(path, self.raw, 0o600)

    def test_untrusted_or_unknown_record_blocks_any_downgrade(self):
        fi.apply_install(self.lay, *self.capable("new"), {})
        fi.apply_install(self.lay, *self.capable("other"), {})
        target = write(self.tmp/"outside", self.raw, 0o600)
        self.send.parent.mkdir(parents=True)
        for kind in ("symlink", "hardlink", "unknown", "public", "partial", "huge", "fifo"):
            with self.subTest(kind=kind):
                if kind == "symlink":
                    self.send.symlink_to(target)
                elif kind == "hardlink":
                    os.link(target, self.send)
                elif kind == "fifo":
                    os.mkfifo(self.send, 0o600)
                elif kind == "public":
                    write(self.send, self.raw)
                else:
                    write(self.send, {"unknown": '{"version":2}', "partial": "{", "huge": "x"*8193}[kind], 0o600)
                self.assertTrue(fi.snapshot(self.lay)["problems"])
                self.denied(self.lay)
                self.send.unlink()
        self.assertEqual(target.read_text(), self.raw)

    def test_install_excludes_concurrent_receipt_including_custom_prefix(self):
        bundle = self.capable("new")
        fi.apply_install(self.lay, *bundle, {})
        custom = fi.Layout(self.home / "other")
        with self.lay.lock.open("rb") as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            for layout in (self.lay, custom):
                with self.assertRaisesRegex(fi.Refused, "curso"):
                    fi.apply_install(layout, *bundle, {})
                with self.assertRaisesRegex(fi.Refused, "curso"):
                    fi.apply_rollback(layout, force=True)
        self.assertFalse(custom.current.exists())
        fi.apply_rollback(self.lay)


class ServiceTests(Base):
    def install(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {"service": True})
        return layout

    def test_service_run_execs_daemon(self):
        layout = self.install()
        r = self.cli("service-run", "daemon", "start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls.read_text().splitlines(), ['["daemon", "start"]'])

    def test_restart_guard_trips_and_resets(self):
        layout = self.install()
        with mock.patch.object(fi.os, "execv") as execv:
            for i in range(fi.BURST):
                fi.service_run(layout, ["daemon", "start"], now=1000 + i)
            self.assertEqual(execv.call_count, fi.BURST)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(fi.service_run(layout, ["daemon", "start"], now=1010), 0)
                self.assertTrue(layout.tripped.exists())
                self.assertEqual(fi.service_run(layout, ["daemon", "start"], now=5000), 0)
            self.assertEqual(execv.call_count, fi.BURST)
            self.assertEqual(self.cli("service-reset").returncode, 0)
            fi.service_run(layout, ["daemon", "start"], now=5001)
            self.assertEqual(execv.call_count, fi.BURST + 1)

    def test_old_starts_expire(self):
        layout = self.install()
        with mock.patch.object(fi.os, "execv") as execv:
            for i in range(fi.BURST * 3):
                fi.service_run(layout, ["daemon", "start"], now=i * fi.WINDOW)
            self.assertEqual(execv.call_count, fi.BURST * 3)

    def test_tampered_binary_blocks_start(self):
        layout = self.install()
        fleet = Path(os.readlink(layout.current)) / "bin/fleet"
        os.chmod(fleet, 0o700)
        fleet.write_text("#!/bin/sh\necho mau\n")
        with mock.patch.object(fi.os, "execv") as execv, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(fi.service_run(layout, ["daemon", "start"]), 0)
        execv.assert_not_called()
        self.assertTrue(layout.tripped.exists())

    def test_units_are_protected_and_not_activated(self):
        layout = self.layout()
        unit = fi.systemd_unit(layout, "/usr/bin/python3").decode()
        for line in ("Restart=on-failure", f"StartLimitBurst={fi.BURST}", "UMask=0077",
                     f"ExecStart=/usr/bin/python3 -I -B {layout.current}/libexec/fleet_install.py service-run --prefix {layout.prefix}"):
            self.assertIn(line, unit)
        plist = plistlib.loads(fi.launchd_plist(layout, "/usr/bin/python3"))
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(plist["Umask"], 0o077)
        self.assertGreaterEqual(plist["ThrottleInterval"], 30)
        p1, d1 = self.bundle("1.0.0")
        plan = fi.plan_install(layout, p1, d1, {"service": True})[0]
        self.assertTrue(any("systemctl" in c or "launchctl" in c for c in plan["activate"]))


class OptionalAdapterTests(Base):
    OPTIONAL = {"compute", "integrations", "issuer", "thread", "cloud-standby"}

    def manifest(self, path):
        with tarfile.open(path) as tar:
            return json.loads(tar.extractfile("manifest.json").read()), tar.getnames()

    def test_new_adapters_included_with_digests(self):
        path, digest = self.bundle("1.0.0")
        manifest, names = self.manifest(path)
        self.assertTrue(self.OPTIONAL <= set(manifest["components"]))
        for key in ("compute", "integrations", "issuer", "thread", "cloud-standby/provision", "cloud-standby/guest", "cloud-standby/copy"):
            self.assertIn(key, manifest["adapters"])
        self.assertIn("adapters/compute/agent.py", names)
        self.assertIn("adapters/cloud-standby/fleet_cloud_standby/core.py", names)
        layout = self.layout()
        plan = fi.apply_install(layout, path, digest, {})
        vdir = Path(os.readlink(layout.current))
        compute = vdir / "adapters/compute/fleet-compute"
        order = [compute, compute.parent / "fleet_compute.py", compute.parent / "agent.py"]
        h = hashlib.sha256()
        for f in order:
            data = f.read_bytes()
            h.update(f"{f.name}\x00{len(data)}\x00".encode())
            h.update(data)
        self.assertEqual(fi.adapter_digest(compute), h.hexdigest())
        self.assertEqual(plan["pins"]["compute"]["sha256"], h.hexdigest())
        entry = vdir / "adapters/cloud-standby/provision"
        self.assertEqual(plan["pins"]["cloud-standby/provision"]["sha256"], hashlib.sha256(entry.read_bytes()).hexdigest())
        pkg = vdir / "adapters/cloud-standby/fleet_cloud_standby"
        h = hashlib.sha256()
        for n in sorted(x for x in os.listdir(pkg) if x.endswith(".py")):
            data = (pkg / n).read_bytes()
            h.update(f"{n}\x00{len(data)}\x00".encode())
            h.update(data)
        st = fi.status(layout)
        self.assertEqual(st["packages"]["adapters/cloud-standby/fleet_cloud_standby"]["sha256"], h.hexdigest())
        self.assertEqual(manifest["packages"]["adapters/cloud-standby/fleet_cloud_standby"], h.hexdigest())
        self.assertEqual(stat.S_IMODE(os.stat(entry).st_mode), 0o500)

    def test_bundle_without_optional_adapters(self):
        path, digest = self.bundle("1.0.0", optional=False)
        manifest, names = self.manifest(path)
        self.assertFalse(self.OPTIONAL & set(manifest["components"]))
        self.assertEqual(manifest["packages"], {})
        self.assertFalse([n for n in names if n.startswith(tuple(f"adapters/{a}/" for a in self.OPTIONAL))])
        self.assertIn("scripts/continuity/thread_state.py", names)
        layout = self.layout()
        fi.apply_install(layout, path, digest, {})
        self.assertEqual(set(fi.status(layout)["pins"]), {"host", "anthropic", "openai", "mesh"})

    def test_incomplete_optional_group_refused(self):
        for missing in ("adapters/compute/agent.py", "adapters/cloud-standby/copy", "adapters/cloud-standby/fleet_cloud_standby"):
            src, fleet = self.source(missing.replace("/", "-"))
            target = src / missing
            shutil.rmtree(target) if target.is_dir() else target.unlink()
            with self.assertRaises(fi.Refused, msg=missing):
                fi.build_bundle(src, fleet, "1", self.os, self.arch, self.out)

    def rebuild(self, path, change):
        with tarfile.open(path) as tar:
            blobs = {m.name: tar.extractfile(m).read() for m in tar}
        manifest = json.loads(blobs["manifest.json"])
        change(manifest, blobs)
        blobs["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for name, data in blobs.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        data = gzip.compress(raw.getvalue())
        out = self.out / "rebuilt.tar.gz"
        out.write_bytes(data)
        return out, hashlib.sha256(data).hexdigest()

    def test_package_and_companion_integrity(self):
        path, _ = self.bundle("1.0.0")

        def swap_module(manifest, blobs):
            name = "adapters/cloud-standby/fleet_cloud_standby/core.py"
            blobs[name] = b"# alterado\n"
            manifest["files"][name] = {"sha256": hashlib.sha256(blobs[name]).hexdigest(), "size": len(blobs[name]), "exec": False}

        def drop_agent(manifest, blobs):
            del blobs["adapters/compute/agent.py"]
            del manifest["files"]["adapters/compute/agent.py"]

        for change, pattern in ((swap_module, "pacote"), (drop_agent, "falta")):
            evil, digest = self.rebuild(path, change)
            with self.assertRaisesRegex(fi.Refused, pattern):
                fi.read_bundle(evil, digest)

    def test_upgrade_repins_new_adapters_and_rolls_back(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        pins1 = fi.status(layout)["pins"]
        private = write(layout.config / "cloud-standby.json", '{"package": "antigo"}\n', 0o600)
        guest = write(layout.config / "cloud-standby-guest.json", '{"package": "antigo"}\n', 0o600)
        raw = self.policy(layout, {
            "version": 1,
            "providers": {"local": {"path": pins1["compute"]["path"], "sha256": pins1["compute"]["sha256"], "mode": "automatic", "limit": 1}},
            "integrations": {"path": pins1["integrations"]["path"], "sha256": pins1["integrations"]["sha256"]},
            "protection": {"path": pins1["cloud-standby/provision"]["path"], "sha256": pins1["cloud-standby/provision"]["sha256"],
                           "next": {"path": pins1["cloud-standby/guest"]["path"], "sha256": pins1["cloud-standby/guest"]["sha256"]}},
        })
        p2, d2 = self.bundle("2.0.0")
        plan = fi.plan_install(layout, p2, d2, {"pin_policy": True})[0]
        self.assertEqual({c["at"] for c in plan["policy"]},
                         {"$.providers.local", "$.integrations", "$.protection", "$.protection.next"})
        self.assertEqual(len(plan["warnings"]), 2)
        fi.apply_install(layout, p2, d2, {"pin_policy": True})
        policy = json.loads(layout.policy.read_text())
        v2 = Path(os.readlink(layout.current))
        self.assertEqual(policy["protection"]["next"]["path"], str(v2 / "adapters/cloud-standby/guest"))
        self.assertEqual(policy["protection"]["next"]["sha256"], fi.adapter_digest(v2 / "adapters/cloud-standby/guest"))
        self.assertEqual(policy["providers"]["local"]["sha256"], fi.adapter_digest(v2 / "adapters/compute/fleet-compute"))
        self.assertEqual(private.read_text(), '{"package": "antigo"}\n')
        self.assertEqual(guest.read_text(), '{"package": "antigo"}\n')
        fi.apply_rollback(layout)
        self.assertEqual(layout.policy.read_bytes(), raw)
        self.assertFalse(v2.exists())
        self.assertEqual(private.read_text(), '{"package": "antigo"}\n')

    def test_downgrade_to_bundle_without_pinned_adapter_blocks(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        pin = fi.status(layout)["pins"]["thread"]
        self.policy(layout, {"version": 1, "integrations": {"path": pin["path"], "sha256": pin["sha256"]}})
        p2, d2 = self.bundle("2.0.0", optional=False)
        plan = fi.plan_install(layout, p2, d2, {"pin_policy": True})[0]
        self.assertTrue(any("não existe" in b for b in plan["blockers"]))
        plan = fi.plan_install(layout, p2, d2, {})[0]
        self.assertEqual(plan["blockers"], [])

    def test_real_cloud_standby_entry_agrees(self):
        src = ROOT / "adapters/cloud-standby"
        if not (src / "provision").is_file():
            self.skipTest("falta adapters/cloud-standby")
        dest = self.tmp / "cs"
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        out = subprocess.run([sys.executable, "-I", "-B", str(dest / "provision"), "--package-digest"], capture_output=True,
                             text=True, env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"}, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        pkg = dest / "fleet_cloud_standby"
        self.assertEqual(out.stdout.strip(), fi.package_digest(os.listdir(pkg), lambda n: (pkg / n).read_bytes()))


class EffectiveVersionTests(Base):
    def calls_of(self, cmd):
        if not self.calls.exists():
            return []
        return [c for c in map(json.loads, self.calls.read_text().splitlines()) if c[:1] == [cmd]]

    def make_release(self, *bundles, images=None, allow=False):
        out = self.out / f"release-{len(list(self.out.glob('release-*')))}.json"
        return fi.make_release(bundles, out, images, PROFILE if images is None else None, allow) + (out,)

    def test_verify_reports_effective_version(self):
        layout = self.layout()
        p1, d1 = self.bundle("0.2.0-rc27")
        fi.apply_install(layout, p1, d1, {"launcher": True})
        r = fi.verify(layout, "0.2.0-rc27")
        self.assertEqual(r["problems"], [])
        self.assertEqual(r["version"], "0.2.0-rc27")
        self.assertEqual(r["bundleSha256"], d1)
        self.assertEqual(r["profile"], PROFILE)
        self.assertEqual(r["launcher"], str(layout.current / "bin/fleet"))
        self.assertTrue(any("0.2.0-rc26" in p for p in fi.verify(layout, "0.2.0-rc26")["problems"]))
        cli = self.cli("verify", "--version", "0.2.0-rc27", "--json")
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertEqual(json.loads(cli.stdout)["fleetSha256"], r["fleetSha256"])
        self.assertEqual(self.cli("verify", "--version", "outra").returncode, 5)

    def test_verify_without_install_or_with_pending_transaction(self):
        layout = self.layout()
        self.assertIn("sem versão ativa", fi.verify(layout)["problems"])
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        state = layout.load_state()
        tx = fi.load_tx(layout, state["stack"][-1])
        tx["status"] = "running"
        fi.save_tx(layout, tx)
        self.assertTrue(any("transação por concluir" in p for p in fi.verify(layout)["problems"]))

    def test_tampered_binary_detected_and_not_executed(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        vdir = layout.versions / f"1.0.0-{self.os}-{self.arch}"
        fleet = vdir / "bin/fleet"
        os.chmod(fleet, 0o700)
        fleet.write_text(fleet.read_text() + "# alterado\n")
        os.chmod(fleet, 0o500)
        write(vdir / "adapters/host/extra.py", "# a mais\n", 0o400)
        before = len(self.calls_of("profile"))
        r = fi.verify(layout)
        self.assertIn("bin/fleet alterado", r["problems"])
        self.assertIn("adapters/host/extra.py não consta do manifest", r["problems"])
        self.assertNotIn("profile", r)
        self.assertEqual(len(self.calls_of("profile")), before)

    def test_reactivation_checks_existing_version(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        p2, d2 = self.bundle("2.0.0")
        fi.apply_install(layout, p1, d1, {})
        self.assertEqual(fi.plan_install(layout, p2, d2, {})[0]["change"], "atualização (sai 1.0.0-%s-%s)" % (self.os, self.arch))
        fi.apply_install(layout, p2, d2, {})
        plan = fi.plan_install(layout, p1, d1, {})[0]
        self.assertTrue(plan["change"].startswith("reativação"))
        self.assertEqual([s["kind"] for s in plan["steps"]], ["link"])
        v1 = layout.versions / f"1.0.0-{self.os}-{self.arch}"
        host = v1 / "adapters/host/fleet_host.py"
        os.chmod(host, 0o600)
        host.write_text("# alterado\n")
        os.chmod(host, 0o400)
        plan = fi.plan_install(layout, p1, d1, {})[0]
        self.assertIn(f"{v1.name}: adapters/host/fleet_host.py alterado", plan["blockers"])
        with self.assertRaises(fi.Refused):
            fi.apply_install(layout, p1, d1, {})
        self.assertEqual(os.readlink(layout.current), str(layout.versions / f"2.0.0-{self.os}-{self.arch}"))

    def test_release_is_common_and_checked_by_verify(self):
        layout = self.layout()
        other = "linux" if self.os == "darwin" else "darwin"
        here, dh = self.bundle("0.2.0-rc27")
        src, fleet = self.source("0.2.0-rc27")
        (self.out / "x").mkdir()
        there, _ = fi.build_bundle(src, fleet, "0.2.0-rc27", other, "amd64", self.out / "x")
        release, digest, path = self.make_release(here, there)
        self.assertEqual(set(release["targets"]), {f"{self.os}-{self.arch}", f"{other}-amd64"})
        self.assertEqual(release["targets"][f"{self.os}-{self.arch}"]["bundleSha256"], dh)
        fi.apply_install(layout, here, dh, {})
        loaded = fi.load_release(path, digest)
        self.assertEqual(fi.verify(layout, "0.2.0-rc27", loaded)["problems"], [])
        with self.assertRaisesRegex(fi.Refused, "SHA-256 do manifesto"):
            fi.load_release(path, "0" * 64)
        cli = self.cli("verify", "--release", str(path), "--release-sha256", digest)
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        # Pacote de outra versão para o mesmo destino: verify recusa.
        (self.out / "y").mkdir()
        rc26, _ = fi.build_bundle(src, fleet, "0.2.0-rc26", other, "amd64", self.out / "y")
        with self.assertRaisesRegex(fi.Refused, "versões diferentes"):
            self.make_release(here, rc26)

    def test_release_refuses_different_adapters(self):
        other = "linux" if self.os == "darwin" else "darwin"
        here, _ = self.bundle("1.0.0")
        src, fleet = self.source("diferente")
        (self.out / "x").mkdir()
        there, _ = fi.build_bundle(src, fleet, "1.0.0", other, "amd64", self.out / "x")
        with self.assertRaisesRegex(fi.Refused, "difere dos outros pacotes"):
            self.make_release(here, there)

    def test_release_matches_image_binary(self):
        src, fleet = self.source("1.0.0")
        (self.out / "l").mkdir()
        linux, _ = fi.build_bundle(src, fleet, "1.0.0", "linux", "amd64", self.out / "l")
        same = hashlib.sha256(fleet.read_bytes()).hexdigest()
        images = self.out / "images.json"
        for sha in ("d" * 64, same):
            images.unlink(missing_ok=True)
            images.write_text(json.dumps({"kind": "fleet-images", "version": "1.0.0", "fleetSha256": sha,
                                          "profile": PROFILE, "go": "go1.26.6", "scripts": {}}))
            if sha != same:
                with self.assertRaisesRegex(fi.Refused, "difere do pacote linux-amd64"):
                    self.make_release(linux, images=images)
                release = self.make_release(linux, images=images, allow=True)[0]
                self.assertFalse(release["images"]["sameBinaryAsLinuxBundle"])
                self.assertTrue(release["warnings"])
            else:
                release = self.make_release(linux, images=images)[0]
                self.assertTrue(release["images"]["sameBinaryAsLinuxBundle"])
                self.assertEqual(release["profile"], PROFILE)


class CompareTests(Base):
    def setUp(self):
        super().setUp()
        entry = {"bundleSha256": "1" * 64, "manifestSha256": "2" * 64, "fleetSha256": "3" * 64}
        self.release = {"format": 1, "kind": "fleet-release", "version": "2", "profile": PROFILE,
                        "targets": {"darwin-arm64": entry, "linux-amd64": dict(entry, fleetSha256="4" * 64)},
                        "images": {"fleetSha256": "4" * 64, "profile": PROFILE}}
        self.reports = {n: self.report(t) for n, t in (("mac", "darwin-arm64"), ("um", "linux-amd64"), ("dois", "linux-amd64"))}
        self.image = {"fleetSha256": "4" * 64, "profile": PROFILE}

    def report(self, target):
        return dict(self.release["targets"][target], version="2", target=target, profile=PROFILE, prefix="/h/fleet",
                    current=f"/h/fleet/versions/2-{target}", launcher="/h/fleet/current/bin/fleet", running=[],
                    machinePools="5" * 64, problems=[], warnings=[])

    def test_aligned(self):
        r = fi.compare(self.release, self.reports, {"nuvem": self.image})
        self.assertEqual((r["problems"], r["warnings"]), ([], []))

    def test_each_divergence_is_reported(self):
        cases = {
            "versão ativa 1": {"version": "1"},
            "fleetSha256 diferente": {"fleetSha256": "9" * 64},
            "fora do manifesto": {"target": "linux-arm64"},
            "perfil": {"profile": "sha256:" + "0" * 64},
            "não aponta": {"launcher": None},
            "ainda usa 1-linux-amd64": {"running": [{"pid": 7, "version": "1-linux-amd64"}]},
            "machine-pools.json diferente": {"machinePools": None},
            "bin/fleet alterado": {"problems": ["bin/fleet alterado"]},
        }
        for pattern, change in cases.items():
            with self.subTest(pattern):
                r = fi.compare(self.release, dict(self.reports, um=dict(self.reports["um"], **change)))
                self.assertTrue(any(pattern in p for p in r["problems"]), r["problems"])
        r = fi.compare(self.release, self.reports, {"nuvem": dict(self.image, fleetSha256="3" * 64)})
        self.assertEqual(r["problems"], ["nuvem: fleetSha256 diferente do manifesto de versão"])
        r = fi.compare(dict(self.release, images=None), self.reports, {"nuvem": self.image})
        self.assertEqual(len(r["problems"]), 1)

    def test_old_installer_output_is_not_assumed_aligned(self):
        old = {k: v for k, v in self.reports["um"].items() if k not in ("running", "machinePools", "profile")}
        r = fi.compare(self.release, dict(self.reports, um=old))
        self.assertEqual(r["problems"], [])
        self.assertEqual(len(r["warnings"]), 3)

    def test_cli(self):
        release = write(self.out / "release.json", json.dumps(self.release))
        args = [f"{n}={write(self.out / (n + '.json'), json.dumps(v))}" for n, v in self.reports.items()]
        common = ["--release", str(release), "--release-sha256", fi.sha256_file(release), "--expect", "mac,um,dois"]
        ok = self.cli("compare", *args, *common)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn("alinhado", ok.stdout)
        partial = self.cli("compare", *args[:2], *common)
        self.assertEqual(partial.returncode, 5)
        self.assertIn("dois: sem resultado", partial.stdout)
        self.assertEqual(self.cli("compare", args[0], args[0], *common).returncode, 2)

    def test_verify_warns_about_launcher_and_old_process(self):
        layout = self.layout()
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(layout, p1, d1, {})
        exe = str(layout.versions / "0.9-x/bin/fleet")
        listing = subprocess.CompletedProcess([], 0, f"p42\nftxt\nn{exe}\np43\nftxt\nn/usr/bin/fleetd\n", "")
        if self.os == "darwin":
            with mock.patch("subprocess.run", return_value=listing):
                self.assertEqual(fi.running(layout), [{"pid": 42, "version": "0.9-x"}])
        else:
            with mock.patch.object(fi.os, "listdir", return_value=["42", "43", "self"]), \
                    mock.patch.object(fi.os, "readlink", side_effect=[exe + " (deleted)", "/usr/bin/fleetd"]):
                self.assertEqual(fi.running(layout), [{"pid": 42, "version": "0.9-x"}])
        with mock.patch.object(fi, "running", return_value=[{"pid": 42, "version": "0.9-x"}]):
            r = fi.verify(layout, run=False)
        self.assertIsNone(r["launcher"])
        self.assertTrue(any("machine pools" in w for w in r["warnings"]))
        self.assertTrue(any("42 ainda usa 0.9-x" in w for w in r["warnings"]))
        self.assertEqual(r["problems"], [])


class IssuerTests(Base):
    """A reversão nunca apaga nem troca um emissor CPA ainda fixado fora da política."""

    ISSUER, BACKEND = "adapters/issuer/fleet-issuer", "adapters/issuer/fleet-cpa-backend"

    def setUp(self):
        super().setUp()
        self.lay = self.layout()
        self.first, self.second = self.install("1.0.0"), self.install("2.0.0")

    def install(self, tag):
        fi.apply_install(self.lay, *self.bundle(tag), {})
        return Path(fi.read_link(self.lay.current))

    def private(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        return write(path, data if isinstance(data, str) else json.dumps(data), 0o600)

    def cpa(self, *argv, home=None, directory="/srv/emissor-remoto", sha=None):
        return self.private((home or self.lay.config / "mesh") / "cpa.json", {"version": 1, "pools": {"work": {
            "argv": [str(a) for a in argv], "sha256": sha or "0" * 64, "directory": str(directory)}}})

    def refused(self, path):
        before = tree(self.home)
        found = fi.plan_rollback(self.lay)[0]["blockers"]
        self.assertEqual(len(found), 1, found)
        self.assertIn(str(path), found[0])
        with self.assertRaises(fi.Refused):
            fi.apply_rollback(self.lay)
        self.assertEqual(tree(self.home), before)
        path.unlink()
        self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [])

    def test_mesh_reference_to_the_removed_version(self):
        self.refused(self.cpa(self.second / self.ISSUER))
        self.refused(self.cpa("/usr/bin/python3", "-IB", self.second / self.ISSUER))
        link = self.home / "emissor"
        link.symlink_to(self.second / self.ISSUER)
        self.refused(self.cpa(link))
        for name, home in (("FLEET_MESH_HOME", self.home / "malha"), ("XDG_CONFIG_HOME", self.home / "xdg")):
            with mock.patch.dict(os.environ, {name: str(home)}):
                self.refused(self.cpa(self.second / self.ISSUER, home=home if name == "FLEET_MESH_HOME" else home / "fleet/mesh"))

    def test_issuer_and_verifier_configuration(self):
        backend = {"version": 1, "pools": {"work": {"ttlSeconds": 3600, "backend": {
            "argv": [str(self.second / self.BACKEND), "/srv/work.json"], "sha256": "0" * 64}}}}
        self.refused(self.private(self.lay.config / "issuer/config.json", backend))
        # A pasta do emissor é livre: só a malha diz onde está.
        folder = self.home / "emissor-privado"
        self.cpa(self.first / self.ISSUER, directory=folder)
        self.refused(self.private(folder / "config.json", backend))
        self.refused(self.private(self.lay.config / "integrations/config.json", {"pools": {"work": {
            "grant": {"argv": [str(self.second / self.ISSUER), "client", "/srv/client.json"], "sha256": "0" * 64}}}}))

    def test_references_that_survive_do_not_block(self):
        copy = write(self.home / "bin/fleet-issuer", "x", 0o755)
        for argv in ((copy,), (self.first / self.ISSUER,), ("/opt/canal", "ssh"), (f"{self.second}0/fleet-issuer",)):
            self.cpa(*argv)
            self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [], argv)
        self.cpa(self.first / self.ISSUER)
        fi.apply_rollback(self.lay)
        self.assertTrue((self.first / self.ISSUER).is_file())

    def test_reference_through_current(self):
        issuer = self.lay.current / self.ISSUER
        # Com o digest da versão reposta fica a funcionar. Com o da atual, o emissor passaria a ser recusado.
        self.cpa(issuer, sha=fi.sha256_file(self.first / self.ISSUER))
        self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [])
        self.refused(self.cpa(issuer, sha=fi.sha256_file(self.second / self.ISSUER)))
        os.chmod(self.first / "adapters/issuer", 0o700)
        (self.first / self.ISSUER).unlink()
        self.refused(self.cpa("/usr/bin/python3", issuer))

    def test_unreadable_reference_is_not_an_absence(self):
        for text in ("{", "[]"):
            self.refused(self.private(self.lay.config / "mesh/cpa.json", text))
        folder = self.lay.config / "issuer/config.json"
        folder.mkdir(parents=True)
        self.assertIn("não consegui confirmar", fi.plan_rollback(self.lay)[0]["blockers"][0])


class SnapshotTests(Base):
    """Estado do operador antes e depois de uma mudança de versão."""

    def test_only_completed_internal_observations_can_expire(self):
        for change in ({}, {"automaticProbe": False}, {"reason": "busy", "status": "failed"},
                       {"status": "uncertain"}, {"action": "verify"}, {"pending": {"action": "observe"}}):
            with self.subTest(change=change):
                doc = self.doc()
                doc["operations"]["probe-manual"] = dict(
                    {"fingerprint": "p", "automaticProbe": True, "status": "completed", "action": "health",
                     "steps": ["observe"]}, **change)
                self.engine(doc)
                self.before = fi.snapshot(self.lay)
                self.engine(self.doc())
                self.assertEqual(bool(self.after()["problems"]), bool(change))

    def engine(self, doc, mode="live", app=fi.ENGINE_APP):
        path = self.home / f".local/state/fleet/{mode}/fleet.sqlite"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        raw = json.dumps(doc).encode()
        db = sqlite3.connect(path)
        with db:
            db.execute(f"PRAGMA application_id = {app}")
            db.execute("CREATE TABLE state(id INTEGER PRIMARY KEY, doc BLOB, sha256 TEXT)")
            db.execute("INSERT INTO state VALUES (1, ?, ?)", (raw, hashlib.sha256(raw).hexdigest()))
        db.close()
        return path

    def tickets(self, *rows):
        path = self.home / ".local/state/fleet/authority/tickets.sqlite"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        db = sqlite3.connect(path)
        with db:
            db.execute("CREATE TABLE tickets (key TEXT, binding TEXT, owner TEXT, phase TEXT, outcome TEXT)")
            db.executemany("INSERT INTO tickets VALUES (?, 'b', 'segredo-dono', ?, '')", rows)
        db.close()

    def doc(self):
        def op(rid, status, action="create", name="maquina-privada"):
            return {"status": status, "fingerprint": rid, "action": action, "name": name, "generation": 1}
        return {"version": 3, "machines": {"viva": {"generation": 2}}, "generations": {"viva": 2, "maquina-privada": 1}, "links": {},
                "operations": {"feita": op("f", "completed"), "fila": op("q", "queued"), "retira": op("r", "completed", "destroy")},
                "jobs": {"trabalho": {"status": "succeeded", "intent": "i"}, "ativo": {"status": "running", "intent": "j"}}}

    def setUp(self):
        super().setUp()
        self.lay = self.layout()
        folder = self.lay.pools.parent
        write(folder / "inventory.json", '{"machines": {"peer": {"ssh": "endereco-privado"}}}\n', 0o600)
        write(self.lay.pools, "{}\n", 0o600)
        write(self.lay.config / "hosts.json", '{"token": "segredo-hosts"}\n', 0o600)
        write(self.lay.config / "nome-privado.json", "{}\n", 0o600)
        write(self.home / ".local/state/fleet/executor/incoming/tarefa.json", "{}\n", 0o600)
        self.engine(self.doc())
        self.tickets(("gasto", "spent"), ("cancelado", "cancelled"))
        self.before = fi.snapshot(self.lay)

    def after(self):
        return fi.preserved(self.before, fi.snapshot(self.lay))

    def test_read_only_and_without_private_text(self):
        before = tree(self.home)
        r = self.cli("snapshot", "--json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout), self.before)
        self.assertEqual(before, tree(self.home))
        for text in ("privad", "segredo", "endereco", "tarefa", str(self.home), platform.node()):
            self.assertNotIn(text, r.stdout)
        self.assertIn("2 por terminar, 1 gerações retiradas", self.cli("snapshot").stdout)
        # O instalador entra por stdin nas máquinas que ainda não têm este comando.
        with open(SCRIPT, "rb") as source:
            r = subprocess.run([sys.executable, "-IB", "-", "snapshot", "--json"], stdin=source, capture_output=True, text=True)
        self.assertEqual(json.loads(r.stdout), self.before)

    def test_upgrade_and_rollback_preserve(self):
        p1, d1 = self.bundle("1.0.0")
        fi.apply_install(self.lay, p1, d1, {})
        self.policy(self.lay, {"version": 1, "mesh": fi.status(self.lay)["pins"]["mesh"]})
        self.before = fi.snapshot(self.lay)
        p2, d2 = self.bundle("2.0.0")
        fi.apply_install(self.lay, p2, d2, {"pin_policy": True})
        r = self.after()
        self.assertEqual(r["problems"], [])
        self.assertEqual((r["from"][:5], r["to"][:5]), ("1.0.0", "2.0.0"))
        self.assertEqual(r["checked"]["live"]["operations"], {"completed": 2, "queued": 1})
        fi.apply_rollback(self.lay)
        self.assertEqual(fi.snapshot(self.lay), self.before)
        self.policy(self.lay, {"version": 1, "budgetCents": 5})
        self.assertEqual(self.after()["problems"], ["política, além dos pins geridos mudou"])

    def test_rollback_to_pre_authority_bundle_refuses_new_job_formats(self):
        for version in ("0.2.0-rc33.3", "0.2.0-rc54.1"):
            path, _ = self.bundle(version, optional=version != "0.2.0-rc33.3")
            fi.apply_install(self.lay, *self.undeclared(path), {})
        for schema in (7, 8, 9, 10, 11, 12):
            self.engine(dict(self.doc(), version=schema))
            before = tree(self.home)
            plan, _, _ = fi.plan_rollback(self.lay)
            self.assertTrue(any("base (live)" in b for b in plan["blockers"]), plan)
            with self.assertRaises(fi.Refused):
                fi.apply_rollback(self.lay)
            self.assertEqual(tree(self.home), before)
        self.engine(dict(self.doc(), version=5))
        self.assertFalse(fi.plan_rollback(self.lay)[0]["blockers"])

    def blocked(self, schemas):
        """Formatos da base que impedem a reversão, sem a executar."""
        out = []
        for schema in schemas:
            self.engine(dict(self.doc(), version=schema))
            if fi.plan_rollback(self.lay)[0]["blockers"]:
                out.append(schema)
        return out

    def test_undeclared_bundle_only_gets_formats_1_to_8_back(self):
        """Ter migrate.py não prova que o executável lê os formatos 9 e 10."""
        path, _ = self.bundle("1.0.0")
        fi.apply_install(self.lay, *self.undeclared(path), {})
        self.assertTrue((Path(fi.read_link(self.lay.current)) / "scripts/continuity/migrate.py").is_file())
        fi.apply_install(self.lay, *self.bundle("2.0.0"), {})
        self.assertEqual(self.blocked(range(1, 14)), [9, 10, 11, 12, 13])
        self.assertEqual(self.blocked([0, True, "9", None]), [0, True, "9", None])

    def test_direct_install_checks_both_databases_before_switching(self):
        fi.apply_install(self.lay, *self.bundle("3.0.0"), {})
        current = fi.read_link(self.lay.current)
        with mock.patch.object(fi, "STATE_SCHEMA", 10):
            older = self.bundle("2.0.0")
        legacy = self.undeclared(self.bundle("1.0.0")[0])
        self.engine(dict(self.doc(), version=9))
        self.engine(dict(self.doc(), version=12), "simulation")
        self.assertEqual(len(fi.plan_install(self.lay, *legacy, {})[0]["blockers"]), 2)
        self.assertIn("simulation", fi.plan_install(self.lay, *older, {})[0]["blockers"][0])
        with self.assertRaises(fi.Refused):
            fi.apply_install(self.lay, *older, {})
        self.assertEqual(fi.read_link(self.lay.current), current)
        self.engine(dict(self.doc(), version=10), "simulation")
        self.assertFalse(fi.plan_install(self.lay, *older, {})[0]["blockers"])

    def test_declared_schema_decides_the_rollback(self):
        with mock.patch.object(fi, "STATE_SCHEMA", 10):
            fi.apply_install(self.lay, *self.bundle("1.0.0"), {})
        first = Path(fi.read_link(self.lay.current))
        fi.apply_install(self.lay, *self.bundle("2.0.0"), {})
        self.assertEqual(self.blocked(range(1, 14)), [11, 12, 13])
        self.engine(dict(self.doc(), version=11))
        self.assertIn("só lê até ao formato 10", fi.plan_rollback(self.lay)[0]["blockers"][0])
        fi.apply_install(self.lay, *self.bundle("3.0.0"), {})
        self.assertEqual(self.blocked(range(1, fi.STATE_SCHEMA + 2)), [fi.STATE_SCHEMA + 1])
        self.engine(dict(self.doc(), version=fi.STATE_SCHEMA))
        fi.apply_rollback(self.lay)
        # Uma declaração que já não é a do pacote instalado não conta.
        for name, text in (("manifest.json", (first / "manifest.json").read_text().replace('"stateSchema": 10', '"stateSchema": 99')),
                           ("bin/fleet", "#!/bin/sh\n")):
            keep = (first / name).read_bytes()
            os.chmod(first / name, 0o600)
            (first / name).write_text(text)
            self.assertEqual(self.blocked([8, 9, 10]), [9, 10], name)
            (first / name).write_bytes(keep)
        self.assertEqual(self.blocked([8, 9, 10]), [])

    def test_project_queue_incompatible_even_with_force(self):
        with mock.patch.object(fi, "STATE_SCHEMA", 14):
            older = self.bundle("0.2.0-rc87.1")
        fi.apply_install(self.lay, *older, {})
        fi.apply_install(self.lay, *self.bundle("0.2.0-rc109.1"), {})
        for mode in ("live", "simulation"):
            self.engine(dict(self.doc(), version=16), mode)
            before = tree(self.home)
            with self.assertRaisesRegex(fi.Refused, f"base .*{mode}.*formato 16"):
                fi.apply_rollback(self.lay, force=True)
            self.assertEqual(tree(self.home), before)
            self.engine(dict(self.doc(), version=11), mode)
        fi.apply_rollback(self.lay)

    def test_rollback_preserves_revocation_and_ardia_policy(self):
        with mock.patch.object(fi, "STATE_SCHEMA", 16):
            older = self.bundle("0.2.0-rc127.1")
        fi.apply_install(self.lay, *older, {})
        fi.apply_install(self.lay, *self.bundle("0.2.0-rc128.1"), {})
        for mode in ("live", "simulation"):
            self.engine(dict(self.doc(), version=17), mode)
            before = tree(self.home)
            with self.assertRaisesRegex(fi.Refused, f"base .*{mode}.*formato 17"):
                fi.apply_rollback(self.lay, force=True)
            self.assertEqual(tree(self.home), before)
            self.engine(dict(self.doc(), version=16), mode)
        fi.apply_rollback(self.lay)

    def test_rc60_rollback_protects_diagnostics_and_provider_evidence(self):
        with mock.patch.object(fi, "STATE_SCHEMA", 12):
            fi.apply_install(self.lay, *self.bundle("0.2.0-rc60.2"), {})
        fi.apply_install(self.lay, *self.bundle("0.2.0-rc87.1"), {})
        self.assertEqual(self.blocked([12, 13, 14]), [13, 14])
        with self.assertRaises(fi.Refused):
            fi.apply_rollback(self.lay)

    def test_manifest_with_invalid_schema_is_refused(self):
        for bad in (0, "12", True):
            with mock.patch.object(fi, "STATE_SCHEMA", bad):
                path, digest = self.bundle(f"x{bad}")
            with self.assertRaisesRegex(fi.Refused, "stateSchema"):
                fi.read_bundle(path, digest)

    def test_normal_progress_is_accepted(self):
        doc = self.doc()
        doc["operations"]["fila"]["status"] = "completed"
        doc["operations"]["nova"] = dict(doc["operations"]["feita"], name="nova", fingerprint="n")
        doc["jobs"]["ativo"]["status"] = "failed"
        doc["machines"]["maquina-privada"], doc["generations"]["maquina-privada"] = {"generation": 2}, 2
        self.engine(doc)
        self.tickets(("gasto", "complete"), ("cancelado", "cancelled"), ("novo", "reserved"))
        folder = self.home / ".local/state/fleet/executor"
        (folder / "finished").mkdir()
        (folder / "incoming/tarefa.json").rename(folder / "finished/tarefa.json")
        self.assertEqual((self.after()["problems"], self.after()["warnings"]), ([], []))
        self.engine(dict(doc, version=7))
        self.assertTrue(any("de 3 para 7" in w for w in self.after()["warnings"]))

    def test_each_loss_is_reported(self):
        def lost(doc):
            del doc["operations"]["fila"]

        def reopened(doc):
            doc["operations"]["feita"]["status"] = "running"

        def replaced(doc):
            doc["jobs"]["trabalho"]["intent"] = "outra"

        def restored(doc):
            doc["machines"]["maquina-privada"] = {"generation": 1}

        def rewound(doc):
            doc["generations"]["viva"] = 1

        for change, pattern in ((lost, "operação .* desapareceu"), (reopened, "de completed para running"), (replaced, "outra intenção"),
                                (restored, "retirada .* voltou"), (rewound, "geração .* recuou")):
            with self.subTest(change.__name__):
                doc = self.doc()
                change(doc)
                self.engine(doc)
                problems = self.after()["problems"]
                self.assertEqual(len(problems), 1, problems)
                self.assertRegex(problems[0], pattern)
        self.engine(self.doc())
        self.tickets(("gasto", "reserved"), ("cancelado", "spent"))
        self.assertEqual(len(self.after()["problems"]), 2)
        (self.home / ".local/state/fleet/authority/tickets.sqlite").unlink()
        self.lay.pools.unlink()
        write(self.lay.config / "hosts.json", "{}\n", 0o600)
        (self.home / ".local/state/fleet/executor/incoming/tarefa.json").unlink()
        text = "\n".join(self.after()["problems"])
        for expected in ("árbitro desapareceu", "machine-pools.json desapareceu", "hosts.json mudou", "executor-incoming"):
            self.assertIn(expected, text)

    def test_unreadable_state_is_a_problem_and_not_an_absence(self):
        cases = {"aberta": lambda p: os.chmod(p, 0o644), "outra aplicação": lambda p: self.engine(self.doc(), app=1),
                 "ficheiro": lambda p: p.write_bytes(b"lixo" * 1000)}
        for name, spoil in cases.items():
            with self.subTest(name):
                spoil(self.engine(self.doc()))
                now = fi.snapshot(self.lay)
                self.assertEqual(len(now["problems"]), 1, now["problems"])
                self.assertNotIn(str(self.home), now["problems"][0])
                self.assertTrue(fi.preserved(self.before, now)["problems"])

    def test_cli_compares_two_files(self):
        a = write(self.out / "a.json", json.dumps(self.before))
        self.assertEqual(self.cli("preserved", str(a), str(a)).returncode, 0)
        b = write(self.out / "b.json", json.dumps(dict(self.before, inventory=None)))
        r = self.cli("preserved", str(a), str(b), "--json")
        self.assertEqual((r.returncode, json.loads(r.stdout)["problems"]), (5, ["inventário desapareceu"]))
        for bad in (dict(self.before, machine="outra"), dict(self.before, kind="x"), {"format": 1, "kind": "fleet-snapshot"}):
            b.write_text(json.dumps(bad))
            self.assertEqual(self.cli("preserved", str(a), str(b)).returncode, 2)


class DigestRules(Base):
    def test_optional_ardia_has_its_own_pin_and_covers_all_openai_modules(self):
        src, fleet = self.source("1.0.0")
        root = src / "adapters/openai"
        exe = root / "fleet-openai-ardia"
        exe.unlink(missing_ok=True)
        old = fi.index({n: {"sha256": "", "exec": e} for n, _, e in fi.adapter_files(src)})[0]
        write(exe, "#!/bin/sh\n", 0o755)
        path, digest = fi.build_bundle(src, fleet, "1.0.0", self.os, self.arch, self.out)
        adapters = fi.read_bundle(path, digest)[0]["adapters"]
        self.assertIn("openai/fleet-openai-ardia", adapters)
        self.assertEqual({k:v for k,v in adapters.items() if k != "openai/fleet-openai-ardia"}, old)
        before = fi.adapter_digest(exe)
        module = write(root / "fleet_openai/ardia_controller.py", "# one\n")
        added = fi.adapter_digest(exe)
        self.assertNotEqual(before, added)
        module.write_text("# two\n")
        self.assertNotEqual(fi.adapter_digest(exe), added)
        module.unlink()
        self.assertEqual(fi.adapter_digest(exe), before)

    def test_cli_variant_keeps_the_main_key_and_covers_the_package(self):
        src, fleet = self.source("1.0.0")
        for name in ("anthropic", "openai"):
            (src / f"adapters/{name}/fleet-{name}-cli").unlink(missing_ok=True)
        old = {n: {"sha256": "", "exec": e} for n, _, e in fi.adapter_files(src)}
        exe = write(src / "adapters/openai/fleet-openai-cli", "#!/bin/sh\n", 0o755)
        path, digest = fi.build_bundle(src, fleet, "1.0.0", self.os, self.arch, self.out)
        adapters = fi.read_bundle(path, digest)[0]["adapters"]
        self.assertEqual({k: v for k, v in adapters.items() if k != "openai/fleet-openai-cli"}, fi.index(old)[0])
        before = fi.adapter_digest(exe)
        write(src / "adapters/openai/fleet_openai/core.py", "# outro\n")
        self.assertNotEqual(fi.adapter_digest(exe), before)

    def test_official_adapters_refuse_unapproved_neighbours(self):
        for name in fi.OFFICIAL:
            src, _ = self.source(name)
            root = src / "adapters" / name.split("-")[1]
            pkg = root / f"fleet_{root.name}"
            exe = write(root / name, "#!/bin/sh\n", 0o755)
            clean = fi.adapter_digest(exe)
            for rel in ("notes/plan.txt", "other-tool", "other.lock", "uv.lock", ".venv/lib/site.py", "tests/test_x.py",
                        "__pycache__/json.pyc", f"{pkg.name}/data/prices.json"):
                write(root / rel, "outro\n")
            (root / "dangling").symlink_to("missing")
            self.assertEqual(fi.adapter_digest(exe), clean, name)
            lock = write(root / f"{name}.lock", "version = 1\n")
            if name in fi.UV_STARTED:
                with self.assertRaisesRegex(fi.Refused, "uv"):
                    fi.adapter_digest(exe)
            else:
                self.assertEqual(fi.adapter_digest(exe), clean, name)
            lock.unlink()
            for rel in ("extra.py", "extra.pyc", "extra.abi3.so", "extra/__init__.py", "extra/deep/er/module.py",
                        f"{pkg.name}/core/__init__.py", f"{pkg.name}/core.abi3.so"):
                plant = write(root / rel, "")
                with self.subTest(name=name, plant=rel), self.assertRaisesRegex(fi.Refused, "código Python"):
                    fi.adapter_digest(exe)
                plant.unlink()
            self.assertEqual(fi.adapter_digest(exe), clean, name)

    def test_package_with_unapproved_code_is_not_activated(self):
        src, fleet = self.source("1.0.0")
        write(src / "adapters/openai/fleet_openai/extra/__init__.py", "")
        path, digest = fi.build_bundle(src, fleet, "1.0.0", self.os, self.arch, self.out)
        layout = self.layout()
        with self.assertRaisesRegex(fi.Refused, "código Python"):
            fi.apply_install(layout, path, digest, {})
        self.assertFalse(os.path.lexists(layout.current))


class DigestConformance(Base):
    """Compara com `fleet adapter digest` do executável Go, quando existe."""

    # Executáveis com regra própria no Go mais recente. Um binário anterior trata-os como
    # ficheiros autónomos; nesse caso o teste salta-os em vez de falhar.
    NEWER = {"compute/fleet-compute", "anthropic/fleet-anthropic-cli", "openai/fleet-openai-cli"}

    def test_matches_go_cli(self):
        cli = Path(os.environ.get("FLEET_TEST_BIN") or ROOT / "bin/fleet")
        if not os.access(cli, os.X_OK) or fi.binary_target(cli.read_bytes()[:64]) != fi.host_target():
            self.skipTest("bin/fleet para esta máquina não está compilado")
        dest = self.tmp / "real"
        exes = []
        for rel, spec in fi.LAYOUT.items():
            src = ROOT / rel
            names = [n for n in spec.get("exec", []) + spec.get("optional_exec", []) if (src / n).is_file()]
            if not names:
                continue
            shutil.copytree(src, dest / Path(rel).name, ignore=shutil.ignore_patterns("__pycache__", "tests"))
            exes += [f"{Path(rel).name}/{n}" for n in names]
        execs = {Path(e).name for e in exes}
        for d, _, files in os.walk(dest):
            for f in files:
                os.chmod(os.path.join(d, f), 0o755 if f in execs else 0o644)
        stale = []
        for exe in exes:
            path = dest / exe
            go = subprocess.run([str(cli), "adapter", "digest", str(path)], capture_output=True, text=True,
                                env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"}, timeout=30)
            self.assertEqual(go.returncode, 0, go.stderr)
            if exe in self.NEWER and go.stdout.strip() == hashlib.sha256(path.read_bytes()).hexdigest():
                stale.append(exe)
                continue
            self.assertEqual(go.stdout.strip(), fi.adapter_digest(path), exe)
        if stale:
            self.skipTest(f"{cli} anterior às regras de {', '.join(stale)}; os restantes coincidem")


if __name__ == "__main__":
    unittest.main()
