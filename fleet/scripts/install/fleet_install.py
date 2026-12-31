#!/usr/bin/env python3
"""Pacote e instalação versionada do Fleet por utilizador, em Linux e macOS.

Ver docs/install.md. Só usa a biblioteca padrão. Sem --apply, cada comando
mostra o plano e não altera nada.
"""

import argparse
import ast
import base64
from collections import namedtuple
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime
import fcntl
import gzip
import hashlib
import io
import json
import os
import platform
import plistlib
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import time
from pathlib import Path

FORMAT = 1
# Maior formato da base do coordenador que a CLI deste checkout lê. Segue no manifest do pacote, em `stateSchema`.
# build_release.py recusa empacotar se diferir de State.schemaVersion em Go.
STATE_SCHEMA = 19
POOL_RECEIPT_SCHEMA = 1
# Um pacote sem `stateSchema` só pode receber de volta uma base até este formato.
UNDECLARED_SCHEMA = 8
LABEL = "local.fleet.daemon"
UNIT = "fleet.service"
MAX_BUNDLE = 256 << 20
MAX_FILE = 64 << 20
MAX_POLICY = 256 << 10
SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/@+_-]+$")
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")
HEX = re.compile(r"^[0-9a-f]{64}$")
OSES = ("linux", "darwin")
ARCHES = ("amd64", "arm64")
EX_TEMPFAIL = 75
BURST, WINDOW = 5, 600

# Conteúdo admitido no pacote. Ficheiros privados como policy.json, hosts.json ou
# cloud-standby.json nunca entram, porque só se copia o que está listado aqui.
# Um grupo opcional só entra se existir algum dos seus executáveis; nesse caso
# tem de estar completo. `optional_exec` entra quando existe.
LAYOUT = {
    "adapters/authority": {"optional": True, "exec": ["fleet-authority"]},
    "adapters/host": {"exec": ["fleet-host"], "files": ["fleet_host.py", "probe.sh", "hosts.example.json"]},
    "adapters/anthropic": {"exec": ["fleet-anthropic"], "optional_exec": ["fleet-anthropic-cli"],
                           "packages": ["fleet_anthropic"]},
    "adapters/openai": {"exec": ["fleet-openai"], "optional_exec": ["fleet-openai-cli", "fleet-openai-ardia"],
                        "packages": ["fleet_openai"]},
    "adapters/mesh": {"exec": ["fleet-mesh"], "files": ["scoped_work.py", "work_channel.py", "transport_manager.py", "transport_standby.py"]},
    "adapters/inference": {"files": ["coordinator.py", "fleet_acp.py", "mailbox.py"]},
    "adapters/compute": {"optional": True, "exec": ["fleet-compute"], "files": ["fleet_compute.py", "agent.py"]},
    "adapters/integrations": {"optional": True, "exec": ["fleet-integrations"]},
    "adapters/issuer": {"optional": True, "exec": ["fleet-issuer"], "optional_exec": ["fleet-cpa-backend"]},
    "adapters/thread": {"optional": True, "exec": ["fleet-thread"]},
    "adapters/cloud-standby": {"optional": True, "exec": ["provision", "guest", "copy"],
                               "optional_exec": ["fleet-cloud-standby"],
                               "packages": ["fleet_cloud_standby"], "pinned_packages": ["fleet_cloud_standby"]},
}
DOCS = "README.md"
SERVICE_SOURCE = "scripts/service/fleet_service.py"
HELPERS = {
    "fleet_service.py": SERVICE_SOURCE,
    "fleet_mesh_link.py": "scripts/mesh/fleet_mesh_link.py",
    "fleet_bun.py": "scripts/rc34_bun.py",
}
# Controlador de `fleet provision`, nos caminhos do checkout porque os scripts os calculam a partir da
# própria pasta. Inclui as dependências fora de LAYOUT. `fleet-lab` é copiado e fixado em cada execução,
# por isso não consta de `adapters` no manifest. O valor indica se é executável.
CONTROLLER = {
    "plugin/skills/manage/SKILL.md": False,
    # O restauro isolado valida o documento com o leitor da mesma versão da CLI.
    "scripts/backup_state.py": False,
    "internal/store/helper.py": False,
    # O lançador resolve o cliente, o plano e o observador a partir da raiz
    # desta mesma versão. As reservas e os perfis privados ficam no HOME.
    "scripts/clients/lab.py": False,
    "tests/cloud/rc61/dispatch.py": False,
    "tests/cloud/rc61/installed.py": False,
    "tests/cloud/rc61/window.py": False,
    "scripts/availability/external/external.py": True,
    "scripts/availability/external/worker.mjs": False,
    "scripts/availability/assurance.py": False,
    "scripts/availability/assurance_records.py": False,
    **{f"scripts/availability/{name}.py": name not in ("observer", "report", "destination_host") for name in (
        "availability", "guest", "observer", "report", "spool_probe", "relay", "relay_operator", "relay_probe",
        "destinations", "destination_host")},
    **{f"scripts/continuity/{name}.py": False for name in (
        "vault", "vault_client", "vault_quorum", "vault_effect", "controller", "thread_state", "workspace", "migrate", "migrate_worker")},
    **{f"scripts/images/{name}.py": False for name in (
        "channel", "channel_config", "channel_operator", "receiver", "availability_executor", "availability_signed",
        "with_availability", "build", "first_use", "with_channel", "with_t3")},
    **{f"scripts/receipt/{name}.py": False for name in (
        "provision", "transport", "mac", "browser", "reserve", "node", "mailbox42", "guest42",
    )},
    "scripts/rc34_wired.py": False,
    "scripts/rc33_provision.py": False,
    "scripts/rc33_provision_location.py": False,
    "scripts/rc32_cloud.py": False,
    "scripts/rc32_cloud_hooks.py": False,
    "scripts/rc32_cloud_link.py": False,
    "scripts/rc21_integrations.py": False,
    "scripts/rc21_mesh.py": False,
    "scripts/images/agent_home.py": False,
    "tests/cloud/rc32/cloud/vm.py": False,
    "tests/cloud/rc32/cloud/route.py": False,
    "examples/pilot.yaml": False,
    "examples/provision.yaml": False,
    "adapters/lab/fleet-lab": True,
}
# Código de adapters/ que fica fora do pacote por decisão. O restante tem de constar de LAYOUT ou de CONTROLLER.
EXCLUDED = {
    "adapters/standby/standby.py": "referência para hipervisor de laboratório",
}
# Ficheiros privados onde o operador fixa o digest de um pacote. Só se leem, com --pin-policy.
PACKAGE_PINS = {"adapters/cloud-standby/fleet_cloud_standby": ("cloud-standby.json", "cloud-standby-guest.json")}
# Regras de control.AdapterDigest: companheiros por ordem fixa ou pacote ordenado.
FIXED = {"fleet-compute": ("fleet_compute.py", "agent.py"), "fleet-host": ("fleet_host.py", "probe.sh")}
PACKAGED = ("fleet-openai", "fleet-anthropic", "fleet-openai-cli", "fleet-anthropic-cli", "fleet-openai-ardia", "fleet-cloud-standby")
# Destes, os que recusam código por aprovar na mesma pasta. O `uv` arranca os dois primeiros.
OFFICIAL = PACKAGED[:-1]
UV_STARTED = PACKAGED[:2]


class Refused(Exception):
    """Pedido recusado sem efeitos."""


class Conflict(Exception):
    """O estado atual difere do que o instalador escreveu."""


# ---------------------------------------------------------------- utilitários

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def host_target():
    system = platform.system().lower()
    machine = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if system not in OSES or not machine:
        raise Refused(f"plataforma não suportada: {platform.system()} {platform.machine()}")
    return system, machine


def safe_path(path, what):
    s = str(path)
    if not SAFE_PATH.match(s) or "/../" in s + "/" or "/./" in s + "/" or "//" in s:
        raise Refused(f"{what} com caracteres não admitidos: {s}")
    return Path(s)


def home_dir():
    home = os.environ.get("HOME", "")
    if not home or not os.path.isabs(home) or not os.path.isdir(home):
        raise Refused("HOME tem de ser uma pasta absoluta existente")
    return safe_path(os.path.realpath(home), "HOME")


def atomic_write(path, data, mode):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.fleet-install.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_link(path, target):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.fleet-install.{os.getpid()}")
    tmp.unlink(missing_ok=True)
    os.symlink(target, tmp)
    os.replace(tmp, path)


def read_link(path):
    try:
        return os.readlink(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise Refused(f"{path} existe e não é uma ligação simbólica")


def remove_tree(path):
    path = Path(path)
    if not path.exists():
        return
    for root, dirs, _ in os.walk(path):
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o700)
    os.chmod(path, 0o700)
    shutil.rmtree(path)


def file_state(path):
    """None se não existir; recusa ligações e ficheiros especiais."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise Refused(f"{path} não é um ficheiro regular")
    return sha256_file(path)


def is_inside(path, root):
    try:
        Path(path).relative_to(root)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- digest dos adaptadores

def digest_parts(exe, listdir):
    """Ficheiros cobertos por control.AdapterDigest, pela ordem do Go.

    `exe` é um PurePath; `listdir(pasta)` devolve os nomes ou None se faltar.
    """
    name = exe.name
    if name in FIXED:
        return [exe] + [exe.parent / n for n in FIXED[name]]
    if name in PACKAGED:
        pkg = exe.parent / name.removesuffix("-cli").removesuffix("-ardia").replace("-", "_")
        names = listdir(pkg)
        if names is None:
            raise Refused(f"falta o pacote {pkg}")
        py = sorted((n for n in names if n.endswith(".py")), key=lambda n: n.encode())
        if not py:
            raise Refused(f"pacote vazio {pkg}")
        return [exe] + [pkg / n for n in py]
    return [exe]


def framed(items, always=False):
    """SHA-256 com nome e tamanho por ficheiro quando há mais de um, como no Go."""
    h = hashlib.sha256()
    for name, data in items:
        if always or len(items) > 1:
            h.update(f"{name}\x00{len(data)}\x00".encode())
        h.update(data)
    return h.hexdigest()


def fs_listdir(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return None


def blob_listdir(blobs):
    def listdir(folder):
        prefix = f"{folder}/"
        names = [n[len(prefix):] for n in blobs if n.startswith(prefix) and "/" not in n[len(prefix):]]
        return names or None
    return listdir


def stray_python(path):
    """Código importável em `path` ou abaixo dele, como strayPython no Go."""
    name = os.path.basename(path)
    if name.startswith(".") or name in ("__pycache__", "tests"):
        return False
    if name.endswith((".py", ".pyc", ".so")):
        return True
    try:
        return stat.S_ISDIR(os.stat(path).st_mode) and any(stray_python(os.path.join(path, n)) for n in os.listdir(path))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def check_neighbours(exe, pkg):
    """Recusa o que muda o arranque de um adaptador oficial sem constar do resumo."""
    if exe.name in UV_STARTED and os.path.lexists(f"{exe}.lock"):
        raise Refused(f"o uv escolheria dependências por aprovar em {exe}.lock")
    for folder in (exe.parent, pkg):
        names = fs_listdir(folder)
        if names is None:
            raise Refused(f"pasta do adaptador ilegível: {folder}")
        for f in (folder / n for n in sorted(names)):
            covered = f == pkg or folder == pkg and f.name.endswith(".py")
            if not covered and stray_python(str(f)):
                raise Refused(f"código Python fora do resumo do adaptador: {f}")


def adapter_digest(path):
    """Mesmo cálculo de control.AdapterDigest, usado pela política do Fleet."""
    path = Path(path)
    if not path.is_absolute() or os.path.realpath(path) != str(path):
        raise Refused(f"o adaptador tem de ter caminho absoluto real: {path}")
    files = digest_parts(path, fs_listdir)
    if path.name in OFFICIAL:
        check_neighbours(path, files[1].parent)
    items = []
    for i, f in enumerate(files):
        try:
            st = os.lstat(f)
        except FileNotFoundError:
            raise Refused(f"falta o ficheiro do adaptador {f}")
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022 or (i == 0 and not st.st_mode & 0o111) or st.st_size > MAX_FILE:
            raise Refused(f"ficheiro do adaptador inválido: {f}")
        if os.path.realpath(f) != str(f) or st.st_uid not in (0, os.getuid()):
            raise Refused(f"ficheiro do adaptador inválido: {f}")
        items.append((f.name, Path(f).read_bytes()))
    return framed(items)


def package_digest(names, read):
    """Digest próprio de um pacote, como fleet_cloud_standby.integrity.package_digest."""
    py = sorted(n for n in names if n.endswith(".py"))
    if not py:
        raise Refused("pacote sem módulos")
    return framed([(n, read(n)) for n in py], always=True)


# ---------------------------------------------------------------- pacote

def binary_target(data):
    """Devolve (os, arch), 'script' ou None a partir do cabeçalho."""
    if data[:2] == b"#!":
        return "script"
    if data[:4] == b"\x7fELF" and len(data) >= 20:
        machine = int.from_bytes(data[18:20], "little")
        return ("linux", {0x3E: "amd64", 0xB7: "arm64"}.get(machine))
    if data[:4] == b"\xcf\xfa\xed\xfe" and len(data) >= 8:
        cpu = int.from_bytes(data[4:8], "little")
        return ("darwin", {0x01000007: "amd64", 0x0100000C: "arm64"}.get(cpu))
    return None


def unclassified(source, known):
    """Código em adapters/ que não está no pacote nem em EXCLUDED, para nada faltar em silêncio."""
    source, out = Path(source), []
    for f in sorted((source / "adapters").rglob("*")):
        rel = f.relative_to(source)
        if "__pycache__" in rel.parts or "tests" in rel.parts or f.name.startswith("test_") or not f.is_file():
            continue
        code = f.suffix in (".py", ".sh") or f.stat().st_mode & 0o111
        if code and str(rel) not in known and str(rel) not in EXCLUDED:
            out.append(str(rel))
    return out


def layout_files(source, problems=None):
    """Lista (caminho no pacote, origem, executável) dos adaptadores segundo LAYOUT.

    Com `problems`, acrescenta aí os pacotes em falta em vez de recusar no primeiro.
    """
    source = Path(source).resolve()
    out = []
    for rel, spec in LAYOUT.items():
        base = source / rel
        if spec.get("optional") and not any((base / n).exists() for n in spec["exec"]):
            continue
        for n in spec.get("exec", []):
            out.append((f"{rel}/{n}", base / n, True))
        for n in spec.get("optional_exec", []):
            if os.path.lexists(base / n):
                out.append((f"{rel}/{n}", base / n, True))
        for n in spec.get("files", []):
            out.append((f"{rel}/{n}", base / n, False))
        for pkg in spec.get("packages", []):
            root = base / pkg
            if not root.is_dir():
                if problems is None:
                    raise Refused(f"falta o pacote {root}")
                problems.append(f"falta o pacote {rel}/{pkg}")
                continue
            for f in sorted(root.rglob("*.py")):
                parts = f.relative_to(root).parts
                if "__pycache__" in parts or "tests" in parts:
                    continue
                out.append((f"{rel}/{pkg}/{'/'.join(parts)}", f, False))
        if (base / DOCS).is_file():
            out.append((f"{rel}/{DOCS}", base / DOCS, False))
    return out


def adapter_files(source):
    """Como layout_files, mas recusa código de adapters/ por classificar."""
    out = layout_files(source)
    extra = unclassified(source, {name for name, _, _ in out} | set(CONTROLLER))
    if extra:
        raise Refused(f"código fora do pacote: {', '.join(extra)}. Acrescenta-o a LAYOUT ou a EXCLUDED")
    return out


def imported(path, name):
    """Módulos importados por um ficheiro Python, incluindo os imports dentro de funções."""
    try:
        nodes = list(ast.walk(ast.parse(Path(path).read_bytes(), name)))
    except (OSError, SyntaxError, ValueError) as e:
        raise Refused(f"controlador ilegível em {name}: {e}")
    modules = {a.name for n in nodes if isinstance(n, ast.Import) for a in n.names}
    for n in nodes:
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            modules |= {n.module} | {f"{n.module}.{a.name}" for a in n.names}
    return sorted(modules)


def outside_imports(source, name):
    """Módulos do checkout que `name` importa e que não ficam ao seu alcance no pacote.

    Os controladores mantêm os caminhos do checkout. Os auxiliares ficam todos em libexec/, por isso só
    encontram outro auxiliar com o mesmo nome.
    """
    source = Path(source).resolve()
    helper = name in HELPERS.values()
    bases = {str(Path(name).parent), "scripts"}
    reachable = {src for dest, src in HELPERS.items() if Path(src).name == dest} if helper else set(CONTROLLER)
    out = []
    for module in imported(source / name, name):
        for base in sorted(bases):
            stem = f"{base}/{module.replace('.', '/')}"
            out += [rel for rel in (f"{stem}.py", f"{stem}/__init__.py") if (source / rel).is_file() and rel not in reachable]
    return sorted(set(out))


def controller_files(source):
    """Como adapter_files, para CONTROLLER. Recusa um import de scripts/ que não esteja no pacote."""
    source = Path(source).resolve()
    for name in [*CONTROLLER, *HELPERS.values()]:
        if name.endswith(".py"):
            for rel in outside_imports(source, name):
                raise Refused(f"{name} importa {rel}, fora do pacote. Acrescenta-o a CONTROLLER ou a HELPERS")
    return [(name, source / name, exe) for name, exe in CONTROLLER.items()]


def collect(source, fleet):
    """Distribui os auxiliares sem criar unidades, ligações ou políticas. `fleet` a None omite a CLI."""
    out = [("bin/fleet", Path(fleet), True)] if fleet else []
    out.append(("libexec/fleet_install.py", Path(__file__).resolve(), True))
    out.extend((f"libexec/{name}", Path(source) / path, True) for name, path in HELPERS.items())
    out += adapter_files(source) + controller_files(source)
    for name, src, _ in out:
        st = os.lstat(src) if os.path.lexists(src) else None
        if st is None or not stat.S_ISREG(st.st_mode):
            raise Refused(f"falta ou não é ficheiro regular: {src}")
        if st.st_size > MAX_FILE:
            raise Refused(f"ficheiro demasiado grande: {src}")
    return out


def index(files):
    """Chave de cada adaptador e componentes presentes, a partir dos ficheiros do pacote.

    O executável principal mantém o nome do componente quando se acrescenta uma variante opcional.
    """
    adapters, components = {}, []
    for rel, spec in LAYOUT.items():
        exes = [n for n in files if n.startswith(f"{rel}/") and "/" not in n[len(rel) + 1:] and files[n]["exec"]]
        if not any(n.startswith(f"{rel}/") for n in files):
            continue
        name = rel.split("/", 1)[1]
        components.append(name)
        for n in exes:
            main = len(exes) == 1 or spec.get("exec") == [Path(n).name]
            adapters[name if main else f"{name}/{Path(n).name}"] = n
    return adapters, components


def plugin_metadata(version):
    """Keep the plugin version identical to the CLI in every distribution."""
    plugin = {"name": "fleet", "version": version, "description": "Gere máquinas e trabalho pela CLI Fleet."}
    docs = {
        ".claude-plugin/marketplace.json": {"name": "fleet", "owner": {"name": "Fleet"},
                                           "plugins": [dict(plugin, source="./plugin")]},
        ".agents/plugins/marketplace.json": {"name": "fleet", "interface": {"displayName": "Fleet"}, "plugins": [
            {"name": "fleet", "source": {"source": "local", "path": "./plugin"}, "category": "Developer Tools",
             "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}}]},
        "plugin/.claude-plugin/plugin.json": plugin,
        "plugin/.codex-plugin/plugin.json": dict(plugin, skills="./skills/"),
    }
    return {name: (json.dumps(doc, sort_keys=True) + "\n").encode() for name, doc in docs.items()}


def pool_reader(binary):
    # bundle accepts independently built CLIs. An old binary packaged today
    # must not acquire the new declaration just by changing the release name.
    return all(token in binary for token in (b"pool-sends", b"pool-receipts", b".rollout.lock", b"fleet pool receipt "))


def build_bundle(source, fleet, version, target_os, arch, out_dir):
    if not VERSION.match(version):
        raise Refused("versão inválida")
    if target_os not in OSES or arch not in ARCHES:
        raise Refused("sistema ou arquitetura inválidos")
    kind = binary_target(Path(fleet).read_bytes()[:64])
    if kind is None or (kind != "script" and kind != (target_os, arch)):
        raise Refused(f"o executável não corresponde a {target_os}/{arch}")
    entries = collect(source, fleet)
    files, blobs = {}, {}
    for name, src, exe in entries:
        data = Path(src).read_bytes()
        files[name] = {"sha256": sha256_bytes(data), "size": len(data), "exec": exe}
        blobs[name] = data
    for name, data in plugin_metadata(version).items():
        files[name] = {"sha256": sha256_bytes(data), "size": len(data), "exec": False}
        blobs[name] = data
    adapters, components = index(files)
    packages = {}
    for rel, spec in LAYOUT.items():
        for pkg in spec.get("pinned_packages", []) if rel.split("/", 1)[1] in components else []:
            folder = f"{rel}/{pkg}"
            names = blob_listdir(blobs)(folder) or []
            packages[folder] = package_digest(names, lambda x: blobs[f"{folder}/{x}"])
    for key, rel in adapters.items():
        digest_parts(Path(rel), blob_listdir(blobs))
    manifest = {
        "format": FORMAT,
        "version": version,
        "os": target_os,
        "arch": arch,
        "fleet": "script" if kind == "script" else "native",
        "files": dict(sorted(files.items())),
        "adapters": dict(sorted(adapters.items())),
        "components": components,
        "packages": packages,
        "stateSchema": STATE_SCHEMA,
    }
    if pool_reader(blobs["bin/fleet"]):
        manifest["poolReceiptSchema"] = POOL_RECEIPT_SCHEMA
    blobs["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(blobs):
            info = tarfile.TarInfo(name)
            info.size = len(blobs[name])
            info.mode = 0o755 if files.get(name, {}).get("exec") else 0o644
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(blobs[name]))
    packed = io.BytesIO()
    # Python versions use different gzip defaults. Keep the bundle format stable.
    with gzip.GzipFile(fileobj=packed, mode="wb", mtime=0, filename="", compresslevel=6) as gz:
        gz.write(raw.getvalue())
    data = packed.getvalue()
    out_dir = Path(out_dir)
    out = out_dir / f"fleet-{version}-{target_os}-{arch}.tar.gz"
    if out.exists() or Path(f"{out}.sha256").exists():
        raise Refused(f"já existe {out}")
    atomic_write(out, data, 0o644)
    digest = sha256_bytes(data)
    atomic_write(Path(f"{out}.sha256"), f"{digest}  {out.name}\n".encode(), 0o644)
    return out, digest


def clean_name(name):
    if not name or name.startswith("/") or "\\" in name or "//" in name:
        return None
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return name


def read_bundle(path, expected):
    """Valida o pacote e devolve (manifest, {nome: bytes}). Não escreve nada."""
    if not HEX.match(expected or ""):
        raise Refused("--sha256 tem de ter 64 algarismos hexadecimais minúsculos")
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BUNDLE:
        raise Refused("o pacote tem de ser um ficheiro regular até 256 MiB")
    data = Path(path).read_bytes()
    actual = sha256_bytes(data)
    if actual != expected:
        raise Refused(f"SHA-256 do pacote diferente: esperado {expected}, obtido {actual}")
    blobs = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for m in tar:
                name = clean_name(m.name)
                if name is None or not m.isreg() or name in blobs or m.size > MAX_FILE:
                    raise Refused(f"entrada inválida no pacote: {m.name!r}")
                blobs[name] = tar.extractfile(m).read()
    except (tarfile.TarError, OSError, EOFError) as e:
        raise Refused(f"pacote ilegível: {e}")
    try:
        manifest = json.loads(blobs.pop("manifest.json"), object_pairs_hook=unique)
    except (KeyError, ValueError):
        raise Refused("manifest.json ausente ou inválido")
    if manifest.get("format") != FORMAT or not VERSION.match(str(manifest.get("version", ""))):
        raise Refused("formato do manifest não suportado")
    if manifest.get("os") not in OSES or manifest.get("arch") not in ARCHES:
        raise Refused("manifest sem sistema ou arquitetura válidos")
    schema = manifest.get("stateSchema", 1)
    if type(schema) is not int or schema < 1:
        raise Refused("manifest com stateSchema inválido")
    if "poolReceiptSchema" in manifest:
        reader = manifest["poolReceiptSchema"]
        if type(reader) is not int or reader != POOL_RECEIPT_SCHEMA or not pool_reader(blobs.get("bin/fleet", b"")):
            raise Refused("manifest com poolReceiptSchema incompatível com a CLI")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(blobs) or "bin/fleet" not in files:
        raise Refused("o conteúdo do pacote não coincide com o manifest")
    for name, info in files.items():
        if clean_name(name) is None or sha256_bytes(blobs[name]) != info.get("sha256") or len(blobs[name]) != info.get("size"):
            raise Refused(f"digest diferente em {name}")
    for name, rel in manifest.get("adapters", {}).items():
        if rel not in files or not files[rel].get("exec"):
            raise Refused(f"adaptador sem executável: {name}")
        for part in digest_parts(Path(rel), blob_listdir(blobs)):
            if str(part) not in files:
                raise Refused(f"falta {part} para o adaptador {name}")
    for folder, digest in manifest.get("packages", {}).items():
        names = blob_listdir(blobs)(folder) or []
        if package_digest(names, lambda x: blobs[f"{folder}/{x}"]) != digest:
            raise Refused(f"digest do pacote diferente em {folder}")
    return manifest, blobs


def unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"chave repetida {k}")
        out[k] = v
    return out


# ---------------------------------------------------------------- instalação

class Layout:
    def __init__(self, prefix=None):
        self.home = home_dir()
        raw = Path(prefix) if prefix else self.home / ".local/opt/fleet"
        if not raw.is_absolute():
            raise Refused("--prefix tem de ser absoluto")
        parent = raw.parent
        while not parent.exists():
            parent = parent.parent
        real = Path(os.path.realpath(parent)) / raw.relative_to(parent)
        self.prefix = safe_path(real, "prefixo")
        if not is_inside(self.prefix, self.home):
            raise Refused("o prefixo tem de ficar dentro do HOME do utilizador")
        self.versions = self.prefix / "versions"
        self.current = self.prefix / "current"
        self.tx = self.prefix / "transactions"
        self.state = self.prefix / "state.json"
        self.lock = self.prefix / ".lock"
        self.hold = self.prefix / "service.hold"
        self.tripped = self.prefix / "service.tripped"
        self.starts = self.prefix / "service-starts.json"
        self.logs = self.prefix / "logs"
        self.config = self.home / ".config/fleet"
        self.policy = self.config / "policy.json"
        self.bridge = self.config / "agent-home.env"
        self.launcher = self.home / ".local/bin/fleet"
        self.pools = self.home / ".local/state/fleet/inventory/machine-pools.json"
        xdg = os.environ.get("XDG_CONFIG_HOME", "")
        xdg = Path(xdg) if xdg and os.path.isabs(xdg) else self.home / ".config"
        self.systemd = xdg / "systemd/user" / UNIT
        self.launchd = self.home / "Library/LaunchAgents" / f"{LABEL}.plist"

    def load_state(self):
        if not self.state.exists():
            return {"format": FORMAT, "stack": [], "managed": {}, "versions": {}}
        return json.loads(self.state.read_text(), object_pairs_hook=unique)

    def save_state(self, state):
        atomic_write(self.state, (json.dumps(state, indent=2, sort_keys=True) + "\n").encode(), 0o600)

    def check_prefix(self):
        if self.prefix.exists():
            st = os.lstat(self.prefix)
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
                raise Refused("o prefixo tem de ser uma pasta do utilizador sem escrita de grupo ou outros")


def inventory_file(folder, name):
    """Open an existing private inventory file. A plan must not initialise an inventory."""
    path = folder / name
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    parent = folder.lstat()
    if (folder.resolve() != folder or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid()
            or parent.st_mode & 0o077 or not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
            or st.st_mode & 0o077 or st.st_nlink != 1):
        raise Refused("ficheiro do inventário inseguro")
    f = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    if not os.path.samestat(st, os.fstat(f.fileno())):
        f.close()
        raise Refused("o inventário mudou durante a leitura")
    return f


class Lock:
    def __init__(self, layout):
        self.layout = layout
        self.rollout_fd = None
        self.inherited = False

    def __enter__(self):
        # Receipts are shared by all prefixes in this HOME. The sender and
        # receiver take both default locks shared before reserving an ID.
        base = home_dir() / ".local/opt/fleet"
        common = base / self.layout.lock.name
        rollout = base / ".rollout.lock"
        self.stack = ExitStack()
        try:
            for path in dict.fromkeys((rollout, common, self.layout.lock)):
                if path.parent.resolve() != path.parent:
                    raise Refused("pasta de bloqueio da instalação inválida")
                path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                # The rollout controller holds this lock across the plugin and
                # service steps. Only its installer child inherits the open file.
                raw = os.environ.get("FLEET_ROLLOUT_FD") if path == rollout and common != rollout else None
                if raw is not None:
                    if not re.fullmatch(r"[0-9]{1,9}", raw) or int(raw) < 3:
                        raise Refused("bloqueio da ativação inválido")
                    fd = os.dup(int(raw))
                    self.inherited = True
                else:
                    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
                self.stack.callback(os.close, fd)
                st = os.fstat(fd)
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1
                        or stat.S_IMODE(st.st_mode) != 0o600 or not os.path.samestat(st, path.lstat())):
                    raise Refused("bloqueio da instalação inseguro")
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if not os.path.samestat(st, path.lstat()):
                    raise Refused("bloqueio da instalação alterado")
                if path == rollout:
                    self.rollout_fd = fd
            # Native inventory writers take the same file exclusively. A
            # controller and its embedded installer can hold it shared.
            folder = home_dir() / ".local/state/fleet/inventory"
            inventory = inventory_file(folder, ".lock")
            if inventory is not None:
                self.stack.enter_context(inventory)
                try:
                    fcntl.flock(inventory, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Refused("alteração do inventário em curso") from None
                if not os.path.samestat(os.fstat(inventory.fileno()), (folder / ".lock").lstat()):
                    raise Refused("bloqueio do inventário alterado")
            return self
        except BaseException as e:
            self.stack.close()
            if isinstance(e, BlockingIOError):
                raise Refused("outra instalação ou pedido com recibo em curso") from None
            if isinstance(e, OSError):
                raise Refused("bloqueio da instalação indisponível") from None
            raise

    def __exit__(self, *exc):
        self.stack.close()


def make_dir(path, created=None):
    """Cria pastas 0700 e regista as novas para a reversão."""
    missing = []
    p = Path(path)
    while not p.exists():
        missing.append(p)
        p = p.parent
    for d in reversed(missing):
        os.mkdir(d, 0o700)
        if created is not None:
            created.append(str(d))


def version_problems(vdir, manifest, *, exact=False):
    """Compara uma versão extraída com o manifest: conteúdo, modos, ligações e ficheiros a mais."""
    problems = []
    vdir = Path(vdir)
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    expected = dict(manifest["files"], **{"manifest.json": {"sha256": sha256_bytes(raw), "exec": False}})
    for name, info in sorted(expected.items()):
        f = vdir / name
        try:
            st = os.lstat(f)
        except FileNotFoundError:
            problems.append(f"falta {name}")
            continue
        if not stat.S_ISREG(st.st_mode):
            problems.append(f"{name} não é um ficheiro regular")
            continue
        if sha256_file(f) != info["sha256"]:
            problems.append(f"{name} alterado")
        mode = stat.S_IMODE(st.st_mode)
        if mode != (0o500 if info["exec"] else 0o400) or st.st_uid != os.getuid():
            problems.append(f"{name} com dono ou permissões inesperados ({mode:o})")
    for root, dirs, files in os.walk(vdir):
        if not exact:
            dirs[:] = [d for d in dirs if d != "__pycache__"]
        else:
            for name in dirs:
                rel = os.path.relpath(os.path.join(root, name), vdir)
                if not any(path.startswith(rel + "/") for path in expected):
                    problems.append(f"{rel} não consta do manifest")
        for n in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            rel = os.path.relpath(os.path.join(root, n), vdir)
            if rel not in expected:
                problems.append(f"{rel} não consta do manifest")
    return problems


def version_name(manifest):
    return f"{manifest['version']}-{manifest['os']}-{manifest['arch']}"


def bridge_text(layout):
    cli = layout.current / "bin/fleet"
    return (
        "# Gerado por scripts/install/fleet_install.py. Ver docs/install.md.\n"
        "# Ponte Agent Home -> Fleet: list, inspect e route passam para a CLI instalada.\n"
        f"AGENT_HOME_FLEET_CLI='{cli}'\n"
        "export AGENT_HOME_FLEET_CLI\n"
    ).encode()


def service_command(layout, python):
    return [python, "-I", "-B", str(layout.current / "libexec/fleet_install.py"), "service-run", "--prefix", str(layout.prefix)]


def systemd_unit(layout, python):
    cmd = " ".join(service_command(layout, python))
    return (
        "# Gerado por scripts/install/fleet_install.py. Não ativado pelo instalador.\n"
        "[Unit]\n"
        "Description=Fleet daemon (utilizador)\n"
        f"StartLimitIntervalSec={WINDOW}\n"
        f"StartLimitBurst={BURST}\n"
        "\n[Service]\n"
        "Type=simple\n"
        f"ExecStart={cmd}\n"
        "Restart=on-failure\n"
        "RestartSec=30\n"
        "UMask=0077\n"
        "NoNewPrivileges=yes\n"
        "\n[Install]\n"
        "WantedBy=default.target\n"
    ).encode()


def launchd_plist(layout, python):
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": service_command(layout, python),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "Umask": 0o077,
        "ProcessType": "Background",
        "EnvironmentVariables": {"HOME": str(layout.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        "StandardOutPath": str(layout.logs / "daemon.log"),
        "StandardErrorPath": str(layout.logs / "daemon.log"),
    }, sort_keys=True)


def read_policy(layout):
    p = layout.policy
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None, None
    if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.getuid() or st.st_size > MAX_POLICY:
        raise Refused("policy.json tem de ser um ficheiro 0600 do utilizador, sem ligações, até 256 KiB")
    if os.path.realpath(p) != str(p):
        raise Refused("policy.json não pode estar atrás de ligações simbólicas")
    raw = p.read_bytes()
    try:
        return json.loads(raw, object_pairs_hook=unique), raw
    except ValueError as e:
        raise Refused(f"policy.json inválida: {e}")


def repin(node, layout, new_dir, changes, where="$"):
    """Muda path/sha256 das entradas que apontam para versões geridas."""
    if isinstance(node, list):
        for i, v in enumerate(node):
            repin(v, layout, new_dir, changes, f"{where}[{i}]")
        return
    if not isinstance(node, dict):
        return
    path = node.get("path")
    if isinstance(path, str) and "sha256" in node and is_inside(path, layout.versions):
        rel = Path(path).relative_to(layout.versions)
        target = new_dir / Path(*rel.parts[1:])
        if not target.is_file():
            raise Refused(f"{where}: {rel} não existe na nova versão")
        digest = adapter_digest(target)
        if node["path"] != str(target) or node["sha256"] != digest:
            changes.append({"at": where, "path": str(target), "sha256": digest, "before": {"path": path, "sha256": node["sha256"]}})
            node["path"] = str(target)
            node["sha256"] = digest
    for k, v in node.items():
        if k not in ("path", "sha256"):
            repin(v, layout, new_dir, changes, f"{where}.{k}")


def pins(version_dir, manifest):
    out = {}
    for name, rel in manifest["adapters"].items():
        out[name] = {"path": str(version_dir / rel), "sha256": adapter_digest(version_dir / rel)}
    return out


def pins_from_bundle(manifest, blobs, version_dir):
    """Digests previstos sem extrair, para o plano."""
    out = {}
    for name, rel in manifest["adapters"].items():
        parts = digest_parts(Path(rel), blob_listdir(blobs))
        out[name] = {"path": str(version_dir / rel), "sha256": framed([(p.name, blobs[str(p)]) for p in parts])}
    return out


def package_pins(layout, manifest, version_dir, read_private):
    """Digests próprios dos pacotes. Com read_private, compara com os ficheiros privados sem os alterar."""
    out, warnings = {}, []
    for folder, digest in manifest.get("packages", {}).items():
        out[folder] = {"path": str(version_dir / folder), "sha256": digest}
        if not read_private:
            continue
        for name in PACKAGE_PINS.get(folder, ()):
            f = layout.config / name
            if not os.path.lexists(f):
                continue
            try:
                st = os.lstat(f)
                if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_POLICY:
                    raise ValueError
                value = json.loads(f.read_bytes()).get("package")
            except (OSError, ValueError, AttributeError):
                warnings.append(f"{f} ilegível: confirma o campo package manualmente")
                continue
            if value != digest:
                warnings.append(f"{f}: atualiza package para {digest} depois de aplicar (o instalador não o altera)")
    return out, warnings


def managed_conflict(layout, state, path, content):
    """Devolve None se pode escrever, ou o motivo do bloqueio."""
    current = file_state(path)
    if current is None or current == sha256_bytes(content):
        return None
    if state["managed"].get(str(path)) == current:
        return None
    return f"{path} existe e não foi escrito por este instalador"


def plan_install(layout, bundle, expected, options):
    layout.check_prefix()
    manifest, blobs = read_bundle(bundle, expected)
    host = host_target()
    if (manifest["os"], manifest["arch"]) != host:
        raise Refused(f"pacote para {manifest['os']}/{manifest['arch']}, máquina {host[0]}/{host[1]}")
    state = layout.load_state()
    blockers, steps = [], []
    pending = [t for t in state["stack"] if load_tx(layout, t)["status"] != "committed"]
    if pending:
        blockers.append(f"transação por concluir {pending[-1]}: usa rollback --apply")
    name = version_name(manifest)
    blockers.extend(state_blockers(layout, name, manifest.get("stateSchema"),
                                   "adapters/authority/fleet-authority" in blobs))
    blockers.extend(pool_blockers(layout, manifest.get("poolReceiptSchema"), blobs["bin/fleet"]))
    vdir = layout.versions / name
    manifest_sha = sha256_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    if vdir.exists():
        known = state["versions"].get(name, {}).get("manifest")
        if known != manifest_sha:
            blockers.append(f"{vdir} existe com conteúdo diferente")
        else:
            blockers += [f"{vdir.name}: {p}" for p in version_problems(vdir, manifest)]
    else:
        steps.append({"kind": "version", "path": str(vdir)})
    current = read_link(layout.current)
    if current != str(vdir):
        blockers.extend(transfer_blockers(layout, vdir, blobs["bin/fleet"]))
    python = os.path.realpath(sys.executable)
    files = []
    if options.get("agent_home"):
        files.append((layout.bridge, bridge_text(layout), 0o600))
    if options.get("service"):
        safe_path(python, "python3")
        if manifest["os"] == "darwin":
            files.append((layout.launchd, launchd_plist(layout, python), 0o644))
        else:
            files.append((layout.systemd, systemd_unit(layout, python), 0o644))
    for path, content, mode in files:
        why = managed_conflict(layout, state, path, content)
        if why:
            blockers.append(why)
        elif file_state(path) != sha256_bytes(content):
            steps.append({"kind": "file", "path": str(path), "mode": mode, "content": content})
    if options.get("launcher"):
        target = str(layout.current / "bin/fleet")
        existing = read_link(layout.launcher) if os.path.islink(layout.launcher) else None
        if existing is None and os.path.lexists(layout.launcher):
            blockers.append(f"{layout.launcher} existe e não é uma ligação")
        elif existing is not None and existing != target:
            blockers.append(f"{layout.launcher} aponta para {existing}")
        elif existing is None:
            steps.append({"kind": "link", "path": str(layout.launcher), "after": target, "before": None})
    predicted = pins_from_bundle(manifest, blobs, vdir)
    policy_changes = []
    # A direct downgrade also has to understand the existing policy when
    # the operator does not ask us to change any managed adapter pins.
    if options.get("pin_policy") or current != str(vdir):
        try:
            policy, _ = read_policy(layout)
            unknown = policy_unknown(policy, blobs["bin/fleet"])
            if unknown:
                blockers.append(f"esta versão não conhece {', '.join(unknown)} em policy.json e recusaria a política")
            if options.get("pin_policy"):
                policy_changes = preview_repin(layout, policy, vdir, predicted, manifest) if policy is not None else None
                if policy_changes:
                    steps.append({"kind": "policy", "path": str(layout.policy), "changes": policy_changes})
        except Refused as e:
            blockers.append(str(e))
    if current != str(vdir):
        steps.append({"kind": "link", "path": str(layout.current), "after": str(vdir), "before": current})
    package_out, warnings = package_pins(layout, manifest, vdir, options.get("pin_policy"))
    if current is None:
        change = "primeira instalação"
    elif current == str(vdir):
        change = "versão já ativa"
    elif vdir.exists():
        change = f"reativação de versão instalada (sai {Path(current).name})"
    else:
        change = f"atualização (sai {Path(current).name})"
    plan = {
        "action": "install",
        "version": name,
        "change": change,
        "bundleSha256": expected,
        "manifestSha256": manifest_sha,
        "target": str(vdir),
        "current": current,
        "pins": predicted,
        "packages": package_out,
        "warnings": warnings,
        "policy": "ausente" if policy_changes is None else policy_changes,
        "steps": steps,
        "blockers": blockers,
        "activate": activation_hint(layout, manifest["os"]) if options.get("service") else None,
    }
    blockers.extend(install_ardia(layout, plan))
    return plan, manifest, blobs, state


def preview_repin(layout, policy, vdir, predicted, manifest):
    by_rel = {rel: predicted[name]["sha256"] for name, rel in manifest["adapters"].items()}
    changes = []

    def walk(node, where):
        if isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{where}[{i}]")
            return
        if not isinstance(node, dict):
            return
        path = node.get("path")
        if isinstance(path, str) and "sha256" in node and is_inside(path, layout.versions):
            rel = "/".join(Path(path).relative_to(layout.versions).parts[1:])
            if rel in by_rel:
                digest = by_rel[rel]
            elif rel in manifest["files"] and manifest["files"][rel]["exec"]:
                digest = manifest["files"][rel]["sha256"]
            else:
                raise Refused(f"{where}: {rel} não existe na nova versão como executável")
            target = str(vdir / rel)
            if path != target or node["sha256"] != digest:
                changes.append({"at": where, "path": target, "sha256": digest, "before": {"path": path, "sha256": node["sha256"]}})
        for k, v in node.items():
            if k not in ("path", "sha256"):
                walk(v, f"{where}.{k}")

    walk(policy, "$")
    return changes


def activation_hint(layout, target_os):
    if target_os == "darwin":
        return [f"launchctl bootstrap gui/$(id -u) {layout.launchd}", f"launchctl print gui/$(id -u)/{LABEL}"]
    return ["systemctl --user daemon-reload", f"systemctl --user enable --now {UNIT}", f"systemctl --user status {UNIT}"]


# ---------------------------------------------------------------- transações

def new_tx_id():
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}-{os.urandom(3).hex()}"


def load_tx(layout, tx_id):
    return json.loads((layout.tx / tx_id / "journal.json").read_text())


def save_tx(layout, tx):
    atomic_write(layout.tx / tx["id"] / "journal.json", (json.dumps(tx, indent=2, sort_keys=True) + "\n").encode(), 0o600)


def checkpoint(step):
    """Ponto de teste entre passos. Os testes substituem-no para simular falhas."""


def hold(layout, tx_id):
    atomic_write(layout.hold, f"{tx_id}\n".encode(), 0o600)


# Guarda opcional para a troca com gestor local. Uma comparação favorável
# nunca substitui a aprovação de distribuição nem inicia/para o gestor.
def handover_check(ok):
    if not ok:
        raise Refused("estado da transferência não confirmado")


def state_stamp(path):
    for part, kind in ((path.parent, stat.S_IFDIR), (path, stat.S_IFREG)):
        st = part.lstat()
        handover_check(part.is_absolute() and part.resolve() == part and stat.S_IFMT(st.st_mode) == kind
                       and st.st_uid == os.getuid() and not st.st_mode & 0o077)
    handover_check(st.st_nlink == 1)
    return st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns


def handover_document(db):
    ddl = "CREATE TABLE state(id INTEGER PRIMARY KEY CHECK (id = 1), doc BLOB NOT NULL, sha256 TEXT NOT NULL)"
    handover_check(db.in_transaction and db.execute("PRAGMA application_id").fetchone() == (ENGINE_APP,)
                   and db.execute("PRAGMA user_version").fetchone() == (1,)
                   and db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                   and db.execute("SELECT type,name,sql FROM sqlite_master").fetchall() == [("table", "state", ddl)])
    (row,) = db.execute("SELECT id,doc,sha256 FROM state").fetchall()
    raw = row[1]
    handover_check(row[0] == 1 and type(raw) is bytes and sha256_bytes(raw) == row[2])
    data = json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: handover_check(False))
    handover_check(data["simulated"] is False and type(data["version"]) is int and 1 <= data["version"] <= STATE_SCHEMA)
    for records, final in ((data["operations"], FINAL_OPS), (data.get("jobs", {}), FINAL_JOBS)):
        for item in records.values():
            if item["status"] not in (*final, "blocked", "queued") or item.get("pending") is not None or item.get("receipt") is not None:
                raise Refused("trabalho em curso ou efeito por confirmar")
    return raw, data


def handover_clock(data, manager, now):
    leader = data["leadership"]
    handover_check(leader["id"] == manager and all(type(leader[k]) is int and 0 < leader[k] < 2**64
                                                   for k in ("epoch", "pulse")))
    if "owner" not in data:
        handover_check(leader["role"] == "")
        return None
    handover_check(re.fullmatch("[a-f0-9]{24}", data["owner"]) and leader["role"] in ("primary", "standby"))
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z", data["heartbeat"])
    handover_check(m)
    ns = int(datetime.fromisoformat(m[1]+"+00:00").timestamp()) * 10**9 + int((m[2] or "").ljust(9, "0"))
    handover_check(0 < ns <= now)
    return ns, leader["pulse"]


def handover_compare(saved, current, manager):
    before, a = saved
    after, b = current
    now = time.time_ns()
    first, last = handover_clock(a, manager, now), handover_clock(b, manager, now)
    if before == after:
        return "exact", last is None
    handover_check(first and last and first[0] < last[0] and first[1] < last[1])
    # Substituir apenas os dois escalares na forma emitida por Go. Igualdade
    # de dicionários confundiria, por exemplo, um booleano com um número.
    old = b'"heartbeat":"' + a["heartbeat"].encode() + b'"'
    new = b'"heartbeat":"' + b["heartbeat"].encode() + b'"'
    pulse = b'"pulse":' + str(first[1]).encode() + b'}'
    handover_check(before.count(old) == 1 and before.count(pulse) == 1
                   and before.replace(old, new).replace(pulse, b'"pulse":'+str(last[1]).encode()+b'}') == after)
    return "heartbeat_only", False


@contextmanager
def handover_lock(layout, exclusive):
    # Também herdado pelo daemon, até sair, mesmo que o supervisor morra.
    fd = os.open(layout.prefix / ".handover.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("supervisor ou transferência em curso")
        yield fd
    finally:
        os.close(fd)


# O tipo distingue o pedido explícito de cliente. A simples falta de uma
# política nunca converte um gestor em cliente.
ClientCopy = namedtuple("ClientCopy", "path pin")


def handover_options(parser):
    parser.add_argument("--state-copy", type=Path, help="cópia privada de fleet.sqlite para transferência protegida")
    parser.add_argument("--state-sha256", help="SHA-256 da cópia da base, obrigatório com --state-copy")
    parser.add_argument("--state-client", action="store_true", help="cliente sem política, gestor nem liderança")


def handover_spec(args):
    if (args.state_copy is None) != (args.state_sha256 is None) or args.state_client and not args.state_copy:
        raise Refused("--state-copy e --state-sha256 são obrigatórios em conjunto")
    if args.state_client:
        if getattr(args, "service", False):
            raise Refused("um cliente sem gestor não pode instalar o serviço")
        return ClientCopy(args.state_copy, args.state_sha256)
    return (args.state_copy, args.state_sha256) if args.state_copy else None


def machine_reference(layout, name, purpose, guard):
    """Metadados de uma cópia local. O destino volta a conferir os ficheiros e o conteúdo."""
    if not (re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", name) and purpose in ("activate", "rollback") and guard):
        raise Refused("indica a máquina, a operação e a cópia local")
    path, pin = guard
    role = "client" if isinstance(guard, ClientCopy) else "manager"
    live = layout.home / ".local/state/fleet/live/fleet.sqlite"
    if (not HEX.fullmatch(pin) or not path.is_absolute() or path.is_relative_to(live.parent)
            or not path.is_relative_to(layout.home) or not SAFE_PATH.fullmatch(str(path)) or ".." in path.parts):
        raise Refused("esperava uma cópia privada no HOME do destino, fora da base viva")
    try:
        # Os carimbos distinguem duas cópias de conteúdo idêntico em ficheiros ou máquinas diferentes.
        stamp = [1, name, purpose, role, platform.node(), host_target(), os.getuid(), str(layout.home),
                 str(layout.prefix), read_link(layout.current), state_stamp(live), str(path), state_stamp(path), pin]
    except (OSError, ValueError, TypeError) as e:
        raise Refused("não foi possível confirmar a referência local") from e
    binding = sha256_bytes(json.dumps(stamp, separators=(",", ":")).encode())
    return f"{role}:{binding}:{pin}:{path.relative_to(layout.home)}"


def machine_handover(layout, name, purpose, reference):
    """Nunca aceitar a prova de outra máquina, finalidade, função ou instalação."""
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", name) or purpose not in ("activate", "rollback"):
        raise Refused("destino ou operação inválidos")
    if not reference:
        if os.path.lexists(layout.home / ".local/state/fleet/live/fleet.sqlite"):
            raise Refused("a base viva exige uma referência de estado do destino")
        return None
    parts = reference.split(":", 3)
    if len(parts) != 4 or parts[0] not in ("client", "manager") or not HEX.fullmatch(parts[1]):
        raise Refused("referência de estado inválida")
    path, pin = layout.home / parts[3], parts[2]
    guard = ClientCopy(path, pin) if parts[0] == "client" else (path, pin)
    if machine_reference(layout, name, purpose, guard) != reference:
        raise Refused("referência de estado diferente da máquina, operação, papel ou versão")
    return guard


def check_client(layout, data):
    # lstat distingue uma ausência de um erro de leitura ou ligação quebrada.
    for path in (layout.policy, layout.launchd, layout.systemd, layout.prefix / "service/config.json",
                 layout.prefix / "service/journal.json", layout.prefix / "service/run.json"):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise Refused("cliente com política ou serviço de gestor")
    if (any(k in data for k in ("leadership", "owner", "mirror")) or data.get("migrations")
            or data.get("heartbeat") != "0001-01-01T00:00:00Z"
            or any(item["status"] == "queued" for kind in ("operations", "jobs")
                   for item in data.get(kind, {}).values())):
        raise Refused("cliente com liderança, atividade ou trabalho em fila")


@contextmanager
def state_fence(layout, handover, apply=True):
    if handover is None:
        yield lambda plan: None
        return
    path, pin = handover
    client = isinstance(handover, ClientCopy)
    live = layout.home / ".local/state/fleet/live/fleet.sqlite"
    with ExitStack() as stack:
        try:
            handover_check(HEX.fullmatch(pin) and not path.is_relative_to(live.parent))
            if apply:
                stack.enter_context(handover_lock(layout, True))
                # Supervisores antigos ainda não conhecem .handover.lock.
                legacy = layout.prefix / "service/.run.lock"
                if os.path.lexists(legacy):
                    fd = os.open(legacy, os.O_RDONLY | os.O_NOFOLLOW)
                    stack.callback(os.close, fd)
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            initial, proof = state_stamp(live), state_stamp(path)
            if not client:
                policy = read_policy(layout)[0]["manager"]
                manager = policy["id"]
                handover_check(type(manager) is str and manager and not policy.get("path"))

            def check_copy():
                handover_check(state_stamp(path) == proof and sha256_file(path) == pin
                               and not any(os.path.lexists(str(path)+s) for s in ("-wal", "-shm", "-journal")))

            check_copy()
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True, timeout=.25)) as copy:
                copy.execute("PRAGMA trusted_schema = OFF")
                copy.execute("BEGIN")
                saved = handover_document(copy)
                if client:
                    check_client(layout, saved[1])
                    # Restauro isolado a partir da cópia cujo resumo foi fixado.
                    # Não se escreve no original nem na pasta da cópia.
                    with closing(sqlite3.connect(":memory:")) as restored:
                        restored.execute("PRAGMA trusted_schema = OFF")
                        copy.backup(restored)
                        restored.execute("BEGIN")
                        handover_check(handover_document(restored)[0] == saved[0])
            mode = "rw" if apply else "ro"
            db = stack.enter_context(closing(sqlite3.connect(live.as_uri()+"?mode="+mode, uri=True, timeout=.25)))
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as e:
            raise Refused("transferência indisponível: " + type(e).__name__) from e

        def verify(plan):
            try:
                check_copy()
                handover_check(state_stamp(live) == initial)
                current = handover_document(db)
                if client:
                    check_client(layout, current[1])
                    handover_check(saved[0] == current[0])
                    plan.update(stateComparison="exact", stateClient=True, copyRestored=True)
                else:
                    handover_check(read_policy(layout)[0]["manager"] == policy)
                    match, stopped = handover_compare(saved, current, manager)
                    plan.update(stateComparison=match, managerStopped=stopped)
                    if apply and not stopped:
                        raise Refused("para o gestor e cria uma cópia final exata")
                handover_check(state_stamp(live) == initial)
            except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, OverflowError) as e:
                raise Refused("transferência não confirmada: " + type(e).__name__) from e

        verify({})
        yield verify
        # A ligação fecha sem COMMIT. A reserva cobre também a reversão automática.


def apply_install(layout, bundle, expected, options, handover=None):
    # Primeiro valida sem escrever; só depois cria o prefixo e o bloqueio.
    plan = plan_install(layout, bundle, expected, options)[0]
    if plan["blockers"]:
        raise Refused("; ".join(plan["blockers"]))
    with Lock(layout) as lock, state_fence(layout, handover) as verify, ExitStack() as fence:
        plan, manifest, blobs, state = plan_install(layout, bundle, expected, options)
        if plan["blockers"]:
            raise Refused("; ".join(plan["blockers"]))
        verify(plan)
        if not plan["steps"]:
            return plan
        tx = {"id": new_tx_id(), "action": "install", "version": plan["version"], "status": "running", "steps": [],
              "bundleSha256": plan["bundleSha256"], "manifestSha256": plan["manifestSha256"]}
        if lock.inherited:
            # The journal must also identify the owner if the controller dies
            # before receiving the installer's reply.
            folder = Path(__file__).resolve().parent
            if folder.name != "tools" or folder.parent.parent != layout.prefix / "rollouts":
                raise Refused("instalador fora do registo de ativação")
            tx["rollout"] = folder.parent.name
        plan["transaction"] = tx["id"]
        make_dir(layout.tx / tx["id"])
        save_tx(layout, tx)
        state["stack"].append(tx["id"])
        layout.save_state(state)
        hold(layout, tx["id"])
        fenced = False
        try:
            for step in plan["steps"]:
                # Extrair pode demorar. Só a troca reserva a base, até ao fim da eventual reversão.
                if not fenced and (step["kind"] == "policy" or step["path"] == str(layout.current)):
                    fence.enter_context(base_fence(layout, handover))
                    fenced = True
                    late = install_ardia(layout, plan)
                    if plan["current"] != plan["target"]:
                        late.extend(transfer_blockers(layout, plan["target"], blobs["bin/fleet"]))
                    late.extend(state_blockers(layout, plan["version"], manifest.get("stateSchema"),
                                               "adapters/authority/fleet-authority" in blobs))
                    if late:
                        raise Refused("; ".join(late))
                run_step(layout, tx, state, step, manifest, blobs)
                checkpoint(step["kind"] + ":" + step.get("path", ""))
            verify(plan)
            tx["status"] = "committed"
            save_tx(layout, tx)
            state["versions"][plan["version"]] = {"manifest": plan["manifestSha256"], "bundle": expected}
            layout.save_state(state)
        except BaseException as e:
            print(f"falha durante a aplicação: {e}. A reverter.", file=sys.stderr)
            revert(layout, tx, state)
            raise
        finally:
            layout.hold.unlink(missing_ok=True)
        return plan


def record(layout, tx, entry):
    tx["steps"].append(entry)
    save_tx(layout, tx)
    return entry


def run_step(layout, tx, state, step, manifest, blobs):
    kind = step["kind"]
    if kind == "version":
        stage = layout.versions / f".stage-{tx['id']}"
        created = []
        make_dir(layout.versions, created)
        entry = record(layout, tx, {"kind": "version", "path": step["path"], "stage": str(stage), "dirs": created, "done": False})
        extract(stage, manifest, blobs)
        # Se o processo morrer entre rename e save_tx, só esta pasta pode ser reconhecida no destino.
        info = stage.lstat()
        entry["staged"] = [info.st_dev, info.st_ino]
        save_tx(layout, tx)
        os.rename(stage, step["path"])
        entry["done"] = True
        save_tx(layout, tx)
    elif kind == "link":
        created = []
        make_dir(Path(step["path"]).parent, created)
        before = read_link(step["path"])
        entry = record(layout, tx, {"kind": "link", "path": step["path"], "before": before, "after": step["after"], "dirs": created, "done": False})
        atomic_link(step["path"], step["after"])
        entry["done"] = True
        save_tx(layout, tx)
    elif kind in ("file", "policy"):
        path = Path(step["path"])
        if kind == "policy":
            policy, raw = read_policy(layout)
            changes = []
            repin(policy, layout, Path(layout.versions / tx["version"]), changes)
            content = (json.dumps(policy, indent=2, ensure_ascii=False) + "\n").encode()
            mode = 0o600
        else:
            content, mode = step["content"], step["mode"]
        created = []
        make_dir(path.parent, created)
        backup = None
        if path.exists():
            backup = str(layout.tx / tx["id"] / f"backup-{len(tx['steps'])}")
            shutil.copy2(path, backup)
            os.chmod(backup, 0o600)
        entry = record(layout, tx, {"kind": "file", "path": str(path), "backup": backup,
                                    "backupSha256": sha256_file(backup) if backup else None,
                                    "managedBefore": state["managed"].get(str(path)),
                                    "beforeMode": stat.S_IMODE(os.lstat(path).st_mode) if backup else None,
                                    "after": sha256_bytes(content), "dirs": created, "done": False})
        atomic_write(path, content, mode)
        state["managed"][str(path)] = entry["after"]
        layout.save_state(state)
        entry["done"] = True
        save_tx(layout, tx)
    else:
        raise ValueError(kind)


def extract(stage, manifest, blobs):
    remove_tree(stage)
    os.mkdir(stage, 0o700)
    for name, info in manifest["files"].items():
        dest = stage / name
        make_dir(dest.parent)
        mode = 0o500 if info["exec"] else 0o400
        atomic_write(dest, blobs[name], mode)
        if sha256_file(dest) != info["sha256"]:
            raise Refused(f"digest diferente após extrair {name}")
    for d, _, _ in os.walk(stage):
        os.chmod(d, 0o700)
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    atomic_write(stage / "manifest.json", manifest_bytes, 0o400)
    smoke(stage, manifest)


def smoke(stage, manifest):
    """O executável instalado tem de calcular os mesmos digests que o instalador."""
    import subprocess
    fleet = stage / "bin/fleet"
    for name, rel in manifest["adapters"].items():
        path = Path(os.path.realpath(stage / rel))
        mine = adapter_digest(path)
        try:
            r = subprocess.run([str(fleet), "adapter", "digest", str(path)], capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL, env={"HOME": str(home_dir()), "PATH": "/usr/bin:/bin"})
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Refused(f"bin/fleet não executa nesta máquina: {e}")
        if r.returncode != 0 or r.stdout.strip() != mine:
            raise Refused(f"bin/fleet adapter digest discorda em {name}")


def revert(layout, tx, state, force=False):
    """Desfaz os passos registados, do último para o primeiro."""
    problems = []
    for entry in reversed(tx["steps"]):
        if entry.get("undone"):
            continue
        try:
            undo(layout, entry, state, force)
            entry["undone"] = True
            save_tx(layout, tx)
        except Conflict as e:
            problems.append(str(e))
            break
    if problems:
        tx["status"] = "conflict"
        save_tx(layout, tx)
        raise Conflict("; ".join(problems))
    tx["status"] = "reverted"
    save_tx(layout, tx)
    if tx["id"] in state["stack"]:
        state["stack"].remove(tx["id"])
    layout.save_state(state)


def undo(layout, entry, state, force):
    kind, path = entry["kind"], Path(entry["path"])
    if kind == "version":
        if read_link(layout.current) == str(path):
            raise Conflict(f"{path} é a versão atual")
        remove_tree(entry["stage"])
        if entry["done"]:
            remove_tree(path)
            state["versions"].pop(path.name, None)
            layout.save_state(state)
    elif kind == "link":
        now = read_link(path)
        if entry["done"] and now != entry["after"] and not force:
            raise Conflict(f"{path} mudou depois da instalação")
        if entry["before"] is None:
            if now is not None:
                path.unlink()
        else:
            atomic_link(path, entry["before"])
    elif kind == "file":
        now = file_state(path)
        if entry["done"] and now != entry["after"] and not force:
            raise Conflict(f"{path} mudou depois da instalação")
        if entry["backup"]:
            if entry.get("backupSha256") and file_state(entry["backup"]) != entry["backupSha256"]:
                raise Conflict("a cópia de segurança da instalação mudou")
            atomic_write(path, Path(entry["backup"]).read_bytes(), entry["beforeMode"])
        elif now == entry["after"] or force:
            path.unlink(missing_ok=True)
        if entry.get("managedBefore"):
            state["managed"][str(path)] = entry["managedBefore"]
        else:
            state["managed"].pop(str(path), None)
        layout.save_state(state)
    for d in reversed(entry.get("dirs", [])):
        try:
            os.rmdir(d)
        except OSError:
            pass


def policy_refs(node, root):
    """Caminhos `path` da política dentro de `root`."""
    if isinstance(node, list):
        return [r for v in node for r in policy_refs(v, root)]
    if not isinstance(node, dict):
        return []
    path = node.get("path")
    own = [path] if isinstance(path, str) and is_inside(path, root) else []
    return own + [r for k, v in node.items() if k != "path" for r in policy_refs(v, root)]


def policy_unknown(policy, binary):
    """Chaves da política e do grupo cloud ausentes do executável nativo."""
    if not isinstance(policy, dict) or binary_target(binary[:64]) in (None, "script"):
        return []

    def known(key):
        return f'json:"{key}"'.encode() in binary or f'json:"{key},'.encode() in binary

    unknown = [k for k in policy if not known(k)]
    pool = policy.get("cloudPool")
    if isinstance(pool, dict) and "cloudPool" not in unknown:
        unknown += ["cloudPool." + k for k in pool if not known(k)]
    return unknown


def policy_after_rollback(layout, tx):
    """Política tal como ficará depois de reverter `tx`."""
    for entry in tx["steps"]:
        if entry["kind"] == "file" and entry["path"] == str(layout.policy) and not entry.get("undone"):
            if not entry["backup"]:
                return None
            return json.loads(Path(entry["backup"]).read_bytes(), object_pairs_hook=unique)
    return read_policy(layout)[0]


def installed_manifest(layout, previous):
    """Only trust capabilities still bound to the exact installed binary."""
    try:
        raw = (previous / "manifest.json").read_bytes()
        manifest = json.loads(raw, object_pairs_hook=unique)
        known = layout.load_state()["versions"].get(previous.name, {}).get("manifest")
        binary = (previous / "bin/fleet").read_bytes()
        if sha256_bytes(raw) != known or sha256_bytes(binary) != manifest["files"]["bin/fleet"]["sha256"]:
            return {}
        if "poolReceiptSchema" in manifest and not pool_reader(binary):
            return {}
        return manifest
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def declared_schema(layout, previous):
    schema = installed_manifest(layout, previous).get("stateSchema")
    return schema if type(schema) is int else None


def pool_records(layout):
    """Summarise durable sender and receiver records without exporting IDs or content.

    An empty receiver directory is already an exclusive reservation. A short-lived
    heavy permit, by contrast, is consumed during a normal handoff.
    """
    result = {"pool-sends": [], "pool-receipts": []}

    def check(ok):
        if not ok:
            raise Refused("registos de execução com recibo não confirmados")

    def directory(path, private=True):
        st = path.lstat()
        check(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022
              and (not private or stat.S_IMODE(st.st_mode) == 0o700))

    def digest(path):
        st = path.lstat()
        check(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
              and stat.S_IMODE(st.st_mode) == 0o600 and st.st_size <= 8192)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            check(os.path.samestat(st, os.fstat(f.fileno())))
            data = f.read(8193)
            check(len(data) == st.st_size and os.fstat(f.fileno()).st_mtime_ns == st.st_mtime_ns)
        if data:
            try:
                v = json.loads(data, object_pairs_hook=unique).get("version")
            except (ValueError, AttributeError, RecursionError):
                raise Refused("registo de execução com recibo ilegível") from None
            check(type(v) is int and v == POOL_RECEIPT_SCHEMA)
        return sha256_bytes(data)

    base = layout.home
    for name in (".local", "state", "fleet"):
        base /= name
        try:
            directory(base, private=False)
        except FileNotFoundError:
            return result
    for name, entries in result.items():
        folder = base / name
        try:
            directory(folder)
        except FileNotFoundError:
            continue
        for path in folder.iterdir():
            if name == "pool-sends":
                check(path.suffix == ".json" and HEX.fullmatch(path.stem))
                entries.append(sha256_bytes((path.name + digest(path)).encode()))
                continue
            check(HEX.fullmatch(path.name))
            directory(path)
            entries.append(sha256_bytes(path.name.encode()))
            for record in path.iterdir():
                if re.fullmatch(r"permit-[0-9a-f]{64}", record.name):
                    directory(record)
                    continue
                check(record.name in ("claim.json", "done.json"))
                entries.append(sha256_bytes((path.name + record.name + digest(record)).encode()))
        entries.sort()
    return result


def installed_binary(layout, folder, *, receipts=False):
    """Use a reader only while its full installed tree still matches the recorded manifest."""
    if (folder.parent != layout.versions or folder.resolve() != folder
            or not HEX.fullmatch(layout.load_state()["versions"][folder.name]["bundle"])):
        raise Refused("versão fora da instalação")
    manifest = installed_manifest(layout, folder)
    if (not manifest or receipts and manifest.get("poolReceiptSchema") != POOL_RECEIPT_SCHEMA
            or version_name(manifest) != folder.name
            or version_problems(folder, manifest)):
        raise Refused("instalação do leitor alterada")
    binary = (folder / "bin/fleet").read_bytes()
    if sha256_bytes(binary) != manifest["files"]["bin/fleet"]["sha256"]:
        raise Refused("leitor alterado")
    return binary


def split_inventory(layout):
    """Only active Fleet definitions interpret transferSsh. Imports preserve arbitrary extensions."""
    f = inventory_file(layout.pools.parent, "inventory.json")
    if f is None:
        return False
    with f:
        before = os.fstat(f.fileno())
        raw = f.read(MAX_FILE + 1)
        if (len(raw) > MAX_FILE or len(raw) != before.st_size
                or os.fstat(f.fileno()).st_mtime_ns != before.st_mtime_ns):
            raise Refused("inventário incompleto")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)

    def canonical(obj, *fields):
        if not isinstance(obj, dict) or any(k != field and k.casefold() == field.casefold()
                                           for k in obj for field in fields):
            raise Refused("campos ambíguos no inventário")

    canonical(doc, "active", "source", "machines")
    if doc.get("active") is False:
        return False
    source = doc.get("source", {})
    canonical(source, "kind")
    if source.get("kind") == "agent-home":
        return False
    machines = doc.get("machines", {})
    if not isinstance(machines, dict):
        raise Refused("máquinas inválidas")
    split = False
    for machine in machines.values():
        canonical(machine, "transferSsh")
        if "transferSsh" not in machine:
            continue
        canonical(machine, "ssh")
        aliases = machine.get("ssh"), machine["transferSsh"]
        if (doc.get("active") is not True or source.get("kind") != "fleet"
                or not all(isinstance(a, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,252}", a) for a in aliases)
                or aliases[0].lower() == aliases[1].lower()):
            raise Refused("destinos não confirmados")
        split = True
    return split


def verify_transfer_reader(binary):
    """An old CLI can export the field and read receipts while still sending gc to the execution entry."""
    import subprocess
    import tempfile

    if binary_target(binary[:64]) != host_target() or b"transferSsh" not in binary:
        return False
    host = platform.node().split(".")[0].lower()
    limits = dict(jobs=1, reserve_gib=0, free_disk_gib=0, load_per_cpu=1)
    station = dict(host=host, ssh="station.invalid", environment="test-station", limits=limits)
    other = dict(host="peer-invalid" if host != "peer-invalid" else "other-invalid",
                 ssh="exec.invalid", transferSsh="files.invalid", environment="test-peer", limits=limits)
    template = json.dumps(dict(machines=dict(station=station, peer=other), roles={})).encode()
    with tempfile.TemporaryDirectory(prefix="fleet-transfer-") as raw:
        tmp = Path(raw).resolve()
        proof = tmp / "home"
        ident = proof / ".t3/userdata/environment-id"
        ident.parent.mkdir(parents=True, mode=0o700)
        atomic_write(ident, b"test-station\n", 0o600)
        atomic_write(tmp / "lab.json", template, 0o600)
        exe = tmp / sha256_bytes(binary)
        atomic_write(exe, binary, 0o500)
        # PATH contains only the checked candidate and this local transport.
        atomic_write(tmp / "ssh", b"""#!/bin/sh
set -eu
while [ "$#" -gt 2 ]; do shift; done
printf '%s\\n' "$1" >> "$HOME/target"
/bin/cat > "$HOME/request"
printf '{}\\n'
""", 0o500)
        env = dict(HOME=str(proof), TMPDIR=str(tmp), PATH=str(tmp), FLEET_EXECUTOR="native")
        for args in (("inventory", "init", tmp / "lab.json"), ("inventory", "activate"), ("gc", "peer")):
            if sha256_file(exe) != exe.name:
                return False
            try:
                p = subprocess.run([exe, *args], env=env, cwd=tmp, capture_output=True,
                                   timeout=15, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return False
            if p.returncode or p.stderr:
                return False
        request = json.loads((proof / "request").read_bytes(), object_pairs_hook=unique)
        return ((proof / "target").read_bytes() == b"files.invalid\n" and p.stdout.strip() == b"{}"
                and request == dict(machine="peer", environment="test-peer", op="gc", data=dict(apply=False))
                and request["data"]["apply"] is False)


def transfer_blockers(layout, target, binary=None):
    """Test the destination, allowing a compatible release to repair a misrouted origin."""
    try:
        if not split_inventory(layout):
            return []
        candidate = installed_binary(layout, Path(target)) if binary is None else binary
        if verify_transfer_reader(candidate) and (binary is not None or installed_binary(layout, Path(target)) == candidate):
            return []
    except (Refused, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return ["não consegui confirmar o inventário e a via transferSsh da versão de destino"]
    return ["a versão de destino não confirmou a via transferSsh do inventário ativo"]


def verify_pool_readers(layout, current, target, records):
    """Validate local records using Go and exercise the real readers off the operator's inventory."""
    import subprocess
    import tempfile

    def need(ok):
        if not ok:
            raise Refused("leitura de recibos não confirmada")

    def run(binary, *args, home, code=0, reply=False):
        need(sha256_file(binary) == binary.name)
        env = dict(HOME=str(home), TMPDIR=str(tmp), PATH=str(tmp), FLEET_EXECUTOR="native")
        try:
            p = subprocess.run([binary, *args], env=env, cwd=tmp, capture_output=True,
                               timeout=15, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            raise Refused("leitor de recibos indisponível") from e
        need(p.returncode == code)
        if reply:
            need(0 < len(p.stdout) <= 8192)
            result = json.loads(p.stdout, object_pairs_hook=unique)
            need(isinstance(result, dict))
            return result

    with tempfile.TemporaryDirectory(prefix="fleet-receipt-") as raw:
        tmp = Path(raw).resolve()
        proof = tmp / "home"
        proof.mkdir(mode=0o700)
        readers, auditor = [], None
        for data in dict.fromkeys((target, current)):
            need(binary_target(data[:64]) == host_target() and pool_reader(data))
            exe = tmp / sha256_bytes(data)
            atomic_write(exe, data, 0o500)
            readers.append(exe)
            if auditor is None and b"fleet-pool-record-check" in data:
                auditor = exe
        need(auditor is not None)
        # Only the read-only local check receives the real HOME. No request IDs
        # are exposed in argv, and neither client can reach ssh through PATH.
        report = run(auditor, "pool-record-check", "--json", home=layout.home, reply=True)
        need(report["kind"] == "fleet-pool-record-check" and report["format"] == 1 and report["ok"] is True)
        fields = ("sends", "receivers", "emptySends", "emptyReceivers", "completed", "uncertain", "refused")
        need(all(type(report[k]) is int and report[k] >= 0 for k in fields))
        need(report["sends"] == len(records["pool-sends"]) and report["emptySends"] <= report["sends"])
        done = report["completed"] + report["refused"]
        need(report["receivers"] == done + report["uncertain"] + report["emptyReceivers"]
             and report["receivers"] + 2 * done + report["uncertain"] == len(records["pool-receipts"]))
        # A synthetic local intent created by the verified writer tests both
        # binaries, including a fallback that predates pool-record-check.
        if sys.platform == "darwin":
            for tool in ("/usr/bin/vm_stat", "/usr/sbin/sysctl"):
                (tmp / Path(tool).name).symlink_to(tool)
        ident = proof / ".t3/userdata/environment-id"
        ident.parent.mkdir(parents=True, mode=0o700)
        atomic_write(ident, b"test-station\n", 0o600)
        machine = dict(host=platform.node().split(".")[0].lower(), ssh="station.invalid", environment="test-station",
                       limits=dict(jobs=1, reserve_gib=0, free_disk_gib=0, load_per_cpu=1000))
        template = proof / "lab.json"
        atomic_write(template, json.dumps(dict(machines=dict(station=machine), roles={})).encode(), 0o600)
        run(auditor, "inventory", "init", template, home=proof)
        run(auditor, "inventory", "activate", home=proof)
        base = proof / ".local/state/fleet"
        pools = dict(pools=dict(test=dict(members=["station"], strategy="capacity")))
        atomic_write(base / "inventory/machine-pools.json", json.dumps(pools).encode(), 0o600)
        rid = "test-reader"
        request = ("--machine", "station", "--home", "--request-id", rid, "--", "/bin/sh", "-c", "exit 255")
        for reader in readers:
            eligible = run(reader, "run", "--dry-run", *request, home=proof, reply=True)
            need(eligible["target"] == "station" and eligible["receipt"]["state"] == "missing")
        run(auditor, "run", *request, home=proof, code=255)
        digest = sha256_bytes(rid.encode())
        receipt = base / "pool-receipts" / digest
        for state, code in (("completed", 0), ("uncertain", 5)):
            for reader in readers:
                result = run(reader, "pool", "receipt", rid, "--json", home=proof, code=code, reply=True)["data"]
                need(result["requestId"] == rid and result["state"] == state and result["target"] == "station"
                     and result.get("exitCode") == (255 if state == "completed" else None))
                run(reader, "run", "--dry-run", *request, home=proof, code=3)
            # Only synthetic files can be removed here. Simulate an interrupted
            # terminal write, then the exclusive directory before claim.json.
            (receipt / ("done.json" if state == "completed" else "claim.json")).unlink()
        (base / "pool-sends" / (digest + ".json")).unlink()
        for reader in readers:
            run(reader, "run", "--dry-run", *request, home=proof, code=3)
        need(receipt.is_dir() and not any(receipt.iterdir()))


def pool_blockers(layout, readable, target):
    try:
        records = pool_records(layout)
        if not any(records.values()):
            return []
        if type(readable) is not int or readable != POOL_RECEIPT_SCHEMA:
            return ["há pedidos com recibo e a versão de destino não declara suporte para fleet pool receipt"]
        active = read_link(layout.current)
        current = installed_binary(layout, Path(active), receipts=True)
        candidate = installed_binary(layout, target, receipts=True) if isinstance(target, Path) else target
        verify_pool_readers(layout, current, candidate, records)
        if (pool_records(layout) != records or active != read_link(layout.current)
                or installed_binary(layout, Path(active), receipts=True) != current
                or isinstance(target, Path) and installed_binary(layout, target, receipts=True) != candidate):
            raise Refused("estado alterado durante a verificação de recibos")
    except (Refused, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return ["não consegui confirmar os registos de execução com recibo e a leitura nas duas versões"]
    return []


def state_blockers(layout, name, readable, has_authority):
    """Only the package's own declaration proves which formats its binary reads.

    Bundles without one keep the old rules up to format 8: 7/8 bind jobs to an authority and
    pre-authority bundles cannot read them. The policy's authority field alone is insufficient:
    RC33.3 has it too. Never run a candidate binary on the operator's database during planning.
    """
    blockers = []
    for mode in ("live", "simulation"):
        state = engine_state(layout.home / ".local/state/fleet" / mode / "fleet.sqlite")
        if not state:
            continue
        schema = state["schema"]
        if type(schema) is not int or schema < 1:
            blockers.append(f"formato desconhecido da base ({mode})")
        elif readable is None and schema > UNDECLARED_SCHEMA:
            blockers.append(f"{name} não tem uma declaração válida de que lê a base ({mode}) de formato {schema}")
        elif readable is not None and schema > readable:
            blockers.append(f"{name} só lê até ao formato {readable} e a base ({mode}) tem o formato {schema}")
        elif schema >= 7 and not has_authority:
            blockers.append(f"{name} sem árbitro para a base ({mode}) de formato {schema}")
    return blockers


# Uma operação Ardia fica ligada à política que a aprovou e ao caminho e resumo do adaptador. O formato da base não
# distingue essa versão das outras que também a leem.
ARDIA_OPEN = ("queued", "running", "blocked", "uncertain")
BASE_WAIT = 10


def ardia_closing(doc, op):
    """Entre a criação concluída, o registo do trabalho e o pedido de arquivo há três transações."""
    if not (op.get("action") == "create" and op.get("provider") == "openai" and op.get("jobId")):
        return False
    machine = doc["machines"].get(op["name"])
    if not machine or machine["generation"] != op["generation"] or machine["phase"] != "task_verified":
        return False
    job = doc.get("jobs", {}).get(op["jobId"])
    if job is None:
        return True
    # retireCloud guarda também os cancelamentos. Um pedido terminal nunca é reenviado.
    release_id = "release-" + sha256_bytes(json.dumps(op["jobId"]).encode())
    release = doc["operations"].get(release_id)
    if (release and release.get("action") == "destroy" and release.get("status") in FINAL_OPS
            and release.get("name") == op["name"] and release.get("generation") == op["generation"]):
        return False
    # O motor valida o recibo quando abre a base. Uma recusa selada também precisa de arquivo.
    # Uma falha sem recibo não pode iniciar esse passo (archivable em ardia_archive.go).
    if op.get("task") is not None:
        return job.get("revisionCheck") is not None or job["status"] == "succeeded"
    return (job.get("revisionCheck") is None and job["status"] == "succeeded" and job.get("reason") == "task_verified"
            and bool(re.fullmatch("[0-9a-f]{64}", job.get("receiptId", ""))))


def ardia_pending(layout):
    """Pares (ardiaPolicy, estado) das operações por terminar. Só lê a base `live`, a única que usa adaptadores."""
    try:
        rows = sqlite_rows(layout.home / ".local/state/fleet/live/fleet.sqlite", ENGINE_APP, "SELECT doc, sha256 FROM state")
        if rows is None:
            return []
        (raw, digest), = rows
        if sha256_bytes(bytes(raw)) != digest:
            raise ValueError
        doc = json.loads(bytes(raw), object_pairs_hook=unique)
        operations = doc.get("operations")
        out = []
        for op in ({} if operations is None else operations).values():
            policy, call = op.get("ardiaPolicy", ""), op.get("pending")
            step = "" if call is None else call.get("requestId", "")
            if not isinstance(policy, str) or not isinstance(step, str):
                raise ValueError
            # Antes de `ardiaPolicy`, só o identificador do passo pendente mostra que é do Ardia.
            if not policy and not step.startswith(("ardia-", "archive-")):
                continue
            if op["status"] in FINAL_OPS:
                if op["status"] == "completed" and ardia_closing(doc, op):
                    out.append((policy, "closing"))
                continue
            # O arquivo confirmado ou manual acaba o trabalho do adaptador. A prova de libertação
            # continua em falta, mas nem Resume nem claim retomam cleanup_pending.
            if (op["status"] == "blocked" and op.get("action") == "destroy" and op.get("stage") == "cleanup_pending"
                    and call is None and op.get("reason") in ("archived", "archive_manual")):
                continue
            if op["status"] not in ARDIA_OPEN:
                raise ValueError
            out.append((policy, op["status"]))
        return out
    except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused("não consegui confirmar se há operações Ardia por terminar") from None


def ardia_policy(policy):
    """Resumo de `ownerPolicy` (internal/control/ardia_owner.go). Recusa qualquer forma que não seja a aprovada."""
    def pick(node, *names, optional=()):
        if not set(names) <= set(node) <= {*names, *optional}:
            raise ValueError
        return {k: plain(node[k]) for k in (*optional, *names) if k in node}

    def plain(v):
        # O Go escapa <, > e &. Fora do ASCII visível também não há garantia dos mesmos bytes.
        if isinstance(v, list):
            return [plain(x) for x in v]
        if type(v) is not int and not (isinstance(v, str) and re.fullmatch("[ -%'-;=?-~]+", v)):
            raise ValueError
        return v

    if (policy["version"] != 1 or not set(policy) <= {"version", "budgetCents", "providers", "profiles", "cloudPool"}
            or set(policy["providers"]) != {"openai"} or set(policy["profiles"]) != {"openai-task"}):
        raise ValueError
    driver = pick(policy["providers"]["openai"], "path", "sha256", "mode", "limit", "costCents", "supports")
    pool = dict(policy["cloudPool"])
    grant = {}
    if "revisionCheck" in pool:
        grant = {"revisionCheck": pick(pool.pop("revisionCheck"), "operation", "project", "profileSha256", "revision", "tree")}
    pool = {**grant, **pick(pool, "profile", "file", "commands", "provision")}
    bound = ["ardia-owner-v1", driver, pool, plain(policy["profiles"]["openai-task"]), plain(policy.get("budgetCents", 0))]
    return sha256_bytes(json.dumps(bound, separators=(",", ":")).encode())


def ardia_blockers(layout, policy=None, held=None, *, running_only=False):
    """`policy` e `held` descrevem a instalação depois da mudança. Só não bloqueia se provarem que mantém a retoma."""
    try:
        pending = ardia_pending(layout)
    except Refused as e:
        return [str(e)]
    if running_only:
        pending = [item for item in pending if item[1] == "running"]
    if not pending:
        return []
    if policy and held:
        try:
            after = policy()
            approved, driver = ardia_policy(after), after["providers"]["openai"]
            if all(bound == approved for bound, _ in pending) and held(driver["path"], driver["sha256"]):
                return []
        except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass
    states = [status for _, status in pending]
    counts = ", ".join(f"{s} {states.count(s)}" for s in (*ARDIA_OPEN, "closing") if s in states)
    return [f"há operações Ardia por terminar ({counts}) e só a versão e a política que as aprovaram as podem retomar: "
            "conclui-as aí, ou repõe essa política antes de reinstalar essa versão"]


def restores_removed_package(layout, plan):
    """Prova local do pacote retirado. Um adaptador ainda instalado pode ter sido usado por outro binário."""
    if not any(s["kind"] == "version" and s["path"] == plan["target"] for s in plan["steps"]):
        return False
    for folder in layout.tx.iterdir():
        if not folder.is_dir() or folder.is_symlink() or not (folder / "journal.json").is_file():
            continue
        tx = load_tx(layout, folder.name)
        if (tx["status"] != "reverted" or tx["version"] != plan["version"] or tx.get("bundleSha256") != plan["bundleSha256"]
                or tx.get("manifestSha256") != plan["manifestSha256"]):
            continue
        links = [s for s in tx["steps"] if s["kind"] == "link" and s["path"] == str(layout.current)]
        if (len(links) == 1 and links[0].get("done") and links[0].get("undone")
                and links[0]["before"] == plan["current"] and links[0]["after"] == plan["target"]):
            return True
    return False


def install_ardia(layout, plan):
    """Reinstalar só o pacote exato anteriormente retirado, com a política que já o fixa."""
    if plan["current"] == plan["target"] and plan["policy"] in ([], "ausente"):
        return []
    return ardia_blockers(layout, lambda: read_policy(layout)[0], lambda path, sha:
                          {"path": path, "sha256": sha} in plan["pins"].values() and restores_removed_package(layout, plan))


def rollback_ardia(layout, tx):
    """None se reverter `tx` não mexe na versão ativa nem na política. Senão, a verificação a repetir antes da troca."""
    steps = [e for e in tx["steps"] if not e.get("undone")]
    removed = [e["path"] for e in steps if e["kind"] == "version" and e["done"]]
    now = read_link(layout.current)
    after = next((e["before"] for e in steps if e["kind"] == "link" and e["path"] == str(layout.current)), now)

    def rewrites(entry):
        try:
            return not entry["backup"] or Path(entry["backup"]).read_bytes() != layout.policy.read_bytes()
        except OSError:
            return True

    policy = next((e for e in steps if e["kind"] == "file" and e["path"] == str(layout.policy)), None)
    if after == now and not (policy and rewrites(policy)):
        if not removed:
            return None
        if tx["status"] == "running" or any(e.get("undone") for e in tx["steps"]):
            # Um adaptador ainda pode estar a correr por referência direta à pasta extraída.
            return lambda: ardia_blockers(layout, running_only=True)

    def held(path, sha):
        # ardiaPolicy identifica um adaptador, não o binário que criou o turno. Só aceitar
        # o regresso se a própria transação também repuser a política original, byte a byte.
        if not (after and policy and policy["done"] and policy["backup"] and rewrites(policy)):
            return False
        backup = Path(policy["backup"])
        return (backup == layout.tx / tx["id"] / f"backup-{tx['steps'].index(policy)}"
                and backup.resolve() == backup and file_state(backup) == policy.get("backupSha256")
                and after not in removed and is_inside(path, after) and os.path.realpath(path) == path
                and bool(installed_manifest(layout, Path(after))) and adapter_digest(Path(path)) == sha)

    return lambda: ardia_blockers(layout, lambda: policy_after_rollback(layout, tx), held)


@contextmanager
def base_fence(layout, handover):
    """Nenhuma operação começa ou avança entre a última leitura e a troca. A transferência protegida já reserva a base."""
    path = layout.home / ".local/state/fleet/live/fleet.sqlite"
    with ExitStack() as stack:
        if handover is None and os.path.lexists(path):
            try:
                db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=BASE_WAIT,
                                                                 isolation_level=None)))
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.Error:
                raise Refused("não consegui reservar a base para mudar de versão: repete sem operações em curso") from None
        yield
        # Fecha sem COMMIT: nada foi escrito.


def issuer_documents(layout):
    """O que fixa o emissor CPA ou o seu backend: a malha, os pools do verificador e a configuração do próprio emissor."""
    out = []

    def read(path, key=None):
        try:
            st = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            return {}
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_POLICY:
            raise Refused(f"{path} tem de ser um ficheiro regular até 256 KiB")
        try:
            doc = json.loads(Path(path).read_bytes())
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            raise Refused(f"{path} ilegível")
        out.append((path, doc.get(key) if key else doc))
        return doc

    # O gestor corre os adaptadores sem estas variáveis. Um operador pode usá-las na sua shell.
    env = os.environ.get
    xdg = env("XDG_CONFIG_HOME") or layout.home / ".config"
    issuers = {layout.config / "issuer"}
    for home in sorted({layout.config / "mesh", Path(env("FLEET_MESH_HOME") or Path(xdg) / "fleet/mesh")}):
        pools = read(home / "cpa.json").get("pools")
        for pool in pools.values() if isinstance(pools, dict) else ():
            folder = pool.get("directory") if isinstance(pool, dict) else None
            if isinstance(folder, str) and os.path.isabs(folder):
                issuers.add(Path(folder))
    # Com um emissor noutra máquina, `directory` não existe aqui.
    for folder in sorted(issuers):
        read(folder / "config.json")
    for folder in sorted({layout.config / "integrations", Path(env("FLEET_INTEGRATIONS_HOME") or layout.config / "integrations")}):
        read(folder / "config.json", "pools")
    return out


def pinned_strings(node, sha=None):
    """Todos os textos de um documento. O primeiro de cada `argv` traz o SHA-256 que o fixa."""
    if isinstance(node, str):
        yield node, sha
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from pinned_strings(v, sha if i == 0 else None)
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from pinned_strings(v, node.get("sha256") if k == "argv" else None)


def issuer_blockers(layout, removed, before):
    """Recusa uma reversão que apague ou troque um emissor CPA ainda em uso. `before` é o `current` reposto, ou None."""
    def usable(path, sha):
        return os.path.exists(path) and (sha is None or os.path.isfile(path) and sha256_file(path) == sha)

    def lost(text, sha):
        if any(f"{path}/" in f"{text}/" for path in removed):
            return True
        if not os.path.isabs(text):
            return False
        if is_inside(text, layout.current):
            after = before and Path(before) / Path(text).relative_to(layout.current)
            return usable(text, sha) and not (after and usable(after, sha))
        return any(is_inside(os.path.realpath(text), path) for path in removed)

    try:
        return [f"{path} ainda usa um ficheiro que a reversão apaga ou troca: aponta-o primeiro para uma cópia que fique"
                for path, doc in issuer_documents(layout) if any(lost(*ref) for ref in pinned_strings(doc))]
    except (Refused, OSError, ValueError) as e:
        return [f"não consegui confirmar se o emissor CPA está em uso: {e}"]


def plan_rollback(layout, *, require_compatible=False):
    layout.check_prefix()
    state = layout.load_state()
    if not state["stack"]:
        return {"action": "rollback", "steps": [], "blockers": ["não há transações para reverter"]}, None, state
    tx = load_tx(layout, state["stack"][-1])
    steps, blockers = [], []
    for entry in reversed(tx["steps"]):
        if entry.get("undone"):
            continue
        if entry["kind"] == "version" and not entry["done"] and entry.get("staged") and os.path.lexists(entry["path"]):
            path = Path(entry["path"])
            st = path.lstat()
            if (not stat.S_ISDIR(st.st_mode) or [st.st_dev, st.st_ino] != entry["staged"]
                    or os.path.lexists(entry["stage"]) or path != layout.versions / tx["version"]
                    or not tx.get("manifestSha256") or file_state(path / "manifest.json") != tx["manifestSha256"]
                    or version_problems(path, json.loads((path / "manifest.json").read_bytes()), exact=True)):
                raise Refused("a pasta extraída não corresponde à transação interrompida")
            entry["done"] = True
        steps.append({"kind": entry["kind"], "path": entry["path"], "restore": entry.get("before") or entry.get("backup")})
        try:
            if entry["kind"] == "file" and entry["done"] and file_state(entry["path"]) != entry["after"]:
                blockers.append(f"{entry['path']} mudou depois da instalação")
            if entry["kind"] == "link" and entry["done"] and read_link(entry["path"]) != entry["after"]:
                blockers.append(f"{entry['path']} mudou depois da instalação")
        except Refused as e:
            blockers.append(str(e))
    removed = [e["path"] for e in tx["steps"] if e["kind"] == "version" and e["done"] and not e.get("undone")]
    back = [e["before"] for e in tx["steps"] if e["kind"] == "link" and e["path"] == str(layout.current) and not e.get("undone")]
    for path in filter(None, back):
        guarded = transfer_blockers(layout, path)
        if guarded and require_compatible:
            raise Refused("; ".join(guarded))
        blockers.extend(guarded)
    # A launcher-only transaction can make the remote reader unreachable
    # even if current would still point at a compatible version.
    remove_launcher = any(e["kind"] == "link" and e["path"] == str(layout.launcher)
                          and not e.get("undone") and e["before"] is None for e in tx["steps"])
    # Also refuse removing the only reader, including a forced uninstall.
    for path in ([None] if remove_launcher else back):
        previous_manifest = installed_manifest(layout, Path(path)) if path else {}
        guarded = pool_blockers(layout, previous_manifest.get("poolReceiptSchema"), Path(path) if path else None)
        if guarded and remove_launcher:
            guarded = ["a reversão retiraria o lançador usado para consultar recibos por SSH"]
        if guarded and require_compatible:
            raise Refused("; ".join(guarded))
        blockers.extend(guarded)
    ardia = rollback_ardia(layout, tx)
    guarded = ardia() if ardia else []
    if guarded and require_compatible:
        raise Refused("; ".join(guarded))
    blockers.extend(guarded)
    for entry in tx["steps"]:
        if (entry["kind"] == "file" and not entry.get("undone") and entry.get("backupSha256")
                and file_state(entry["backup"]) != entry["backupSha256"]):
            if require_compatible:
                raise Refused("a cópia de segurança da instalação mudou")
            blockers.append("a cópia de segurança da instalação mudou")
    if removed or any(back):
        blockers += issuer_blockers(layout, removed, back[0] if back else read_link(layout.current))
        compatibility = []
        try:
            policy = policy_after_rollback(layout, tx)
            for old in filter(None, back):
                previous = Path(old)
                compatibility.extend(state_blockers(layout, previous.name, declared_schema(layout, previous),
                                                   (previous / "adapters/authority/fleet-authority").is_file()))
                unknown = policy_unknown(policy, (previous / "bin/fleet").read_bytes()) if policy else []
                if unknown:
                    compatibility.append(f"{previous.name} não conhece {', '.join(unknown)} em policy.json e recusaria a política")
            for path in removed:
                refs = policy_refs(policy, Path(path))
                if refs:
                    compatibility.append(f"policy.json continua a fixar {len(refs)} caminho(s) em {Path(path).name}, que a reversão apaga")
        except (Refused, OSError, ValueError) as e:
            compatibility.append(f"não consegui confirmar a compatibilidade da versão anterior: {e}")
        # --force permits reverting subsequent file changes. It cannot make
        # an old binary read new durable records or unsupported policy keys,
        # nor leave another version active with a policy pinning what it deletes.
        if compatibility and require_compatible and (any(back) or not back and read_link(layout.current)):
            raise Refused("; ".join(compatibility))
        blockers.extend(compatibility)
    return {"action": "rollback", "transaction": tx["id"], "version": tx["version"], "status": tx["status"],
            "steps": steps, "blockers": blockers}, tx, state


def apply_rollback(layout, force=False, handover=None):
    if force and handover is not None:
        raise Refused("--force incompatível com a transferência protegida")
    with Lock(layout), state_fence(layout, handover) as verify:
        plan, tx, state = plan_rollback(layout, require_compatible=force)
        if tx is None or (plan["blockers"] and not force):
            raise Refused("; ".join(plan["blockers"]))
        switch = rollback_ardia(layout, tx) is not None
        with base_fence(layout, handover) if switch else ExitStack():
            if switch:
                # Uma nova reserva pode ter aumentado o formato depois do plano.
                late, checked, latest = plan_rollback(layout, require_compatible=force)
                if checked != tx or latest != state:
                    raise Refused("a transação mudou durante a verificação")
                if late["blockers"] and not force:
                    raise Refused("; ".join(late["blockers"]))
            verify(plan)
            hold(layout, tx["id"])
            try:
                revert(layout, tx, state, force)
                verify(plan)
            finally:
                layout.hold.unlink(missing_ok=True)
        return plan


def status(layout):
    state = layout.load_state()
    current = read_link(layout.current)
    out = {"prefix": str(layout.prefix), "current": current, "versions": sorted(state["versions"]),
           "transactions": state["stack"], "hold": layout.hold.exists(), "tripped": layout.tripped.exists(),
           "managed": {}, "pins": {}}
    for path, digest in state["managed"].items():
        try:
            out["managed"][path] = "ok" if file_state(path) == digest else "alterado"
        except Refused:
            out["managed"][path] = "alterado"
    if current and not (Path(current) / "manifest.json").is_file():
        out["error"] = f"{current} sem manifest.json: corre verify"
    elif current:
        manifest = json.loads((Path(current) / "manifest.json").read_text())
        out["pins"] = pins(Path(current), manifest)
        out["packages"] = {}
        for folder, digest in manifest.get("packages", {}).items():
            d = Path(current) / folder
            actual = package_digest(os.listdir(d), lambda x: (d / x).read_bytes())
            out["packages"][folder] = {"path": str(d), "sha256": actual, "manifest": "ok" if actual == digest else "alterado"}
    return out


# ---------------------------------------------------------------- versão efetiva e versão comum

def run_profile(fleet):
    """Executa `fleet profile show default --json` sem configuração. Devolve o digest ou levanta Refused."""
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="fleet-verify-") as home:
        try:
            r = subprocess.run([str(fleet), "profile", "show", "default", "--json"], capture_output=True, text=True,
                               timeout=30, stdin=subprocess.DEVNULL, env={"HOME": home, "PATH": "/usr/bin:/bin"})
            v = json.loads(r.stdout)
            if r.returncode == 0 and v.get("status") == "ok" and str(v["data"]["digest"]).startswith("sha256:"):
                return v["data"]["digest"]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as e:
            raise Refused(f"bin/fleet não respondeu a profile show: {e}")
    raise Refused(f"bin/fleet profile show falhou com {r.returncode}")


def running(layout):
    """Processos do utilizador com o executável em versions/. None se o sistema não o permitir saber."""
    import subprocess
    found = []
    if platform.system() == "Linux":
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return None
        for pid in pids:
            try:
                found.append((int(pid), os.readlink(f"/proc/{pid}/exe")))
            except OSError:
                continue
    else:
        try:
            r = subprocess.run(["/usr/sbin/lsof", "-nP", "-a", "-u", str(os.getuid()), "-c", "fleet", "-d", "txt", "-Fpn"],
                               capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        pid = 0
        for line in r.stdout.splitlines():
            if line[:1] == "p":
                pid = int(line[1:])
            elif line[:1] == "n":
                found.append((pid, line[1:]))
    out = []
    for pid, exe in sorted(found):
        exe = exe[:-len(" (deleted)")] if exe.endswith(" (deleted)") else exe
        if is_inside(exe, layout.versions) and exe.endswith("/bin/fleet"):
            out.append({"pid": pid, "version": Path(exe).relative_to(layout.versions).parts[0]})
    return out


def load_release(path, expected=None):
    raw = Path(path).read_bytes()
    if len(raw) > MAX_POLICY:
        raise Refused("manifesto de versão demasiado grande")
    if expected is not None and sha256_bytes(raw) != expected:
        raise Refused(f"SHA-256 do manifesto de versão diferente: obtido {sha256_bytes(raw)}")
    try:
        release = json.loads(raw, object_pairs_hook=unique)
    except ValueError as e:
        raise Refused(f"manifesto de versão inválido: {e}")
    if release.get("kind") != "fleet-release" or release.get("format") != FORMAT or not isinstance(release.get("targets"), dict):
        raise Refused("manifesto de versão não suportado")
    return release


def verify(layout, version=None, release=None, run=True):
    """Confirma a versão efetivamente ativa. Só executa bin/fleet se coincidir com o manifest."""
    layout.check_prefix()
    state = layout.load_state()
    current = read_link(layout.current)
    out = {"prefix": str(layout.prefix), "current": current, "problems": [], "warnings": []}
    problems, warnings = out["problems"], out["warnings"]
    pending = [t for t in state["stack"] if load_tx(layout, t)["status"] != "committed"]
    if pending:
        problems.append(f"transação por concluir {pending[-1]}: usa rollback --apply")
    if layout.hold.exists():
        problems.append("instalação ou reversão em curso (service.hold)")
    if layout.tripped.exists():
        warnings.append("arranque do serviço suspenso (service.tripped): usa service-reset")
    if not current:
        problems.append("sem versão ativa")
        return out
    vdir = Path(current)
    if vdir.parent != layout.versions or not vdir.is_dir() or os.path.islink(vdir):
        problems.append(f"current aponta para fora das versões geridas: {current}")
        return out
    known = state["versions"].get(vdir.name)
    if not known:
        problems.append(f"{vdir.name} não está registada em state.json")
    try:
        raw = (vdir / "manifest.json").read_bytes()
        manifest = json.loads(raw, object_pairs_hook=unique)
        target = (manifest["os"], manifest["arch"])
        fleet_sha = manifest["files"]["bin/fleet"]["sha256"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        problems.append(f"manifest.json ilegível: {e}")
        return out
    manifest_sha = sha256_bytes(raw)
    out.update({"version": manifest["version"], "target": f"{target[0]}-{target[1]}", "bundleSha256": (known or {}).get("bundle"),
                "manifestSha256": manifest_sha, "fleetSha256": fleet_sha})
    if known and known.get("manifest") != manifest_sha:
        problems.append("manifest.json difere do registado na instalação")
    if target != host_target():
        problems.append(f"versão para {target[0]}/{target[1]} nesta máquina {'/'.join(host_target())}")
    integrity = version_problems(vdir, manifest)
    problems += integrity
    if version is not None and manifest["version"] != version:
        problems.append(f"versão ativa {manifest['version']}, esperada {version}")
    expected_profile = None
    if release is not None:
        if release.get("version") != manifest["version"]:
            problems.append(f"manifesto de versão para {release.get('version')}, ativa {manifest['version']}")
        entry = release["targets"].get(out["target"])
        if not isinstance(entry, dict):
            problems.append(f"o manifesto de versão não inclui {out['target']}")
        else:
            for key in ("bundleSha256", "manifestSha256", "fleetSha256"):
                if entry.get(key) != out.get(key):
                    problems.append(f"{key} diferente do manifesto de versão")
        expected_profile = release.get("profile")
    if run and not any(p.startswith("bin/fleet ") or p == "falta bin/fleet" for p in integrity):
        try:
            out["profile"] = run_profile(vdir / "bin/fleet")
            if expected_profile and out["profile"] != expected_profile:
                problems.append(f"perfil {out['profile']}, esperado {expected_profile}")
        except Refused as e:
            problems.append(str(e))
    cli = str(layout.current / "bin/fleet")
    if os.path.islink(layout.launcher):
        out["launcher"] = os.readlink(layout.launcher)
        if out["launcher"] != cli:
            warnings.append(f"{layout.launcher} aponta para {out['launcher']}")
    else:
        out["launcher"] = None
        warnings.append(f"{layout.launcher} não é uma ligação para a versão ativa: os pedidos remotos de machine pools usam esse caminho")
    on_path = shutil.which("fleet")
    out["path"] = on_path
    if on_path and os.path.realpath(on_path) != os.path.realpath(vdir / "bin/fleet"):
        warnings.append(f"o fleet do PATH ({on_path}) não é a versão ativa")
    # Só o resumo: a definição dos pools tem de ser igual em todos os participantes.
    try:
        out["machinePools"] = file_state(layout.pools)
    except (Refused, OSError):
        out["machinePools"] = None
        warnings.append(f"{layout.pools} ilegível")
    out["running"] = running(layout)
    if out["running"] is None:
        warnings.append("não consegui listar os processos do Fleet")
    for p in out["running"] or []:
        if p["version"] != vdir.name:
            warnings.append(f"o processo {p['pid']} ainda usa {p['version']}")
    return out


DIGESTS = ("bundleSha256", "manifestSha256", "fleetSha256")


def compare(release, machines, images=None):
    """Junta os resultados de `verify --json` das máquinas e das imagens. Não contacta nenhuma."""
    problems, warnings, rows = [], [], {}
    for name, r in machines.items():
        def bad(text, name=name):
            problems.append(f"{name}: {text}")

        rows[name] = {"version": r.get("version"), "target": r.get("target"), "fleetSha256": r.get("fleetSha256")}
        for p in r.get("problems") or []:
            bad(p)
        if r.get("version") != release.get("version"):
            bad(f"versão ativa {r.get('version')}, esperada {release.get('version')}")
        entry = release["targets"].get(r.get("target"))
        if not isinstance(entry, dict):
            bad(f"destino {r.get('target')} fora do manifesto de versão")
        else:
            for key in DIGESTS:
                if r.get(key) != entry.get(key):
                    bad(f"{key} diferente do manifesto de versão")
        if r.get("profile") is None:
            warnings.append(f"{name}: perfil por confirmar, o executável não foi corrido")
        elif release.get("profile") and r["profile"] != release["profile"]:
            bad(f"perfil {r['profile']}, esperado {release['profile']}")
        if r.get("launcher") != f"{r.get('prefix')}/current/bin/fleet":
            bad("~/.local/bin/fleet não aponta para a versão ativa")
        if r.get("running") is None:
            warnings.append(f"{name}: processos do Fleet por confirmar")
        active = Path(str(r.get("current"))).name
        for p in r.get("running") or []:
            if p.get("version") != active:
                bad(f"o processo {p.get('pid')} ainda usa {p.get('version')}")
    pools = {}
    for name, r in machines.items():
        if "machinePools" in r:
            pools.setdefault(r["machinePools"], []).append(name)
        else:
            warnings.append(f"{name}: machine pools por confirmar, resultado de um instalador anterior")
    if len(pools) > 1:
        problems.append("machine-pools.json diferente entre máquinas: "
                        + "; ".join(f"{(k or 'ausente')[:12]} em {', '.join(v)}" for k, v in pools.items()))
    expected = release.get("images")
    for name, r in (images or {}).items():
        rows[name] = {"version": None, "target": "imagem", "fleetSha256": r.get("fleetSha256")}
        if not isinstance(expected, dict):
            problems.append(f"{name}: o manifesto de versão não inclui imagens")
            continue
        for key in ("fleetSha256", "profile"):
            if not r.get(key) or r.get(key) != expected.get(key):
                problems.append(f"{name}: {key} diferente do manifesto de versão")
    return {"version": release.get("version"), "machines": rows, "problems": problems, "warnings": warnings}


def named_reports(values):
    """Lê argumentos NOME=FICHEIRO com um objeto JSON cada."""
    out = {}
    for v in values or []:
        name, sep, path = v.partition("=")
        if not sep or not name or name in out:
            raise Refused(f"usa NOME=FICHEIRO, com nomes distintos: {v}")
        try:
            out[name] = json.loads(Path(path).read_bytes(), object_pairs_hook=unique)
        except (OSError, ValueError) as e:
            raise Refused(f"resultado de {name} ilegível: {e}")
        if not isinstance(out[name], dict):
            raise Refused(f"resultado de {name} inválido")
    return out


def make_release(bundles, out, images=None, profile=None, allow_image_diff=False, sources=None):
    """Junta os pacotes de uma versão num manifesto comum e confirma que só bin/fleet difere."""
    targets, common, version, components = {}, None, None, []
    for b in bundles:
        b = Path(b)
        side = Path(f"{b}.sha256")
        try:
            expected = side.read_text().split()[0]
        except (OSError, IndexError):
            raise Refused(f"falta {side.name}")
        manifest, _ = read_bundle(b, expected)
        key = f"{manifest['os']}-{manifest['arch']}"
        if key in targets:
            raise Refused(f"destino repetido {key}")
        if version not in (None, manifest["version"]):
            raise Refused(f"versões diferentes: {version} e {manifest['version']}")
        version = manifest["version"]
        shared = {n: i["sha256"] for n, i in manifest["files"].items() if n != "bin/fleet"}
        shared["adapters"] = json.dumps(manifest["adapters"], sort_keys=True)
        shared["packages"] = json.dumps(manifest.get("packages", {}), sort_keys=True)
        if "stateSchema" in manifest:
            shared["stateSchema"] = manifest["stateSchema"]
        if common is not None and shared != common:
            diff = sorted(k for k in set(shared) | set(common) if shared.get(k) != common.get(k))
            raise Refused(f"{key} difere dos outros pacotes em {', '.join(diff[:5])}")
        common, components = shared, manifest.get("components", [])
        targets[key] = {
            "bundle": b.name,
            "bundleSha256": expected,
            "manifestSha256": sha256_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()),
            "fleetSha256": manifest["files"]["bin/fleet"]["sha256"],
            "fleet": manifest["fleet"],
        }
    if not targets:
        raise Refused("indica pelo menos um pacote")
    release = {"format": FORMAT, "kind": "fleet-release", "version": version, "profile": profile,
               "commonSha256": sha256_bytes(json.dumps(common, sort_keys=True).encode()),
               "components": components, "sourcesSha256": sha256_file(sources) if sources else None,
               "targets": dict(sorted(targets.items())), "images": None, "warnings": []}
    if images:
        img = json.loads(Path(images).read_bytes(), object_pairs_hook=unique)
        if img.get("kind") != "fleet-images" or img.get("version") != version:
            raise Refused(f"images.json não é da versão {version}")
        if profile and img.get("profile") != profile:
            raise Refused("perfil das imagens diferente de --profile")
        release["profile"] = release["profile"] or img.get("profile")
        same = targets.get("linux-amd64", {}).get("fleetSha256") == img.get("fleetSha256")
        if "linux-amd64" in targets and not same:
            if not allow_image_diff:
                raise Refused("o executável das imagens difere do pacote linux-amd64: compila-o uma vez com as flags das imagens")
            release["warnings"].append("imagens com executável diferente do pacote linux-amd64")
        release["images"] = {k: img.get(k) for k in ("go", "sourceSha256", "fleetSha256", "profile", "buildChecked", "scripts")}
        release["images"]["sameBinaryAsLinuxBundle"] = same
    if release["profile"] is not None and not re.match(r"^sha256:[0-9a-f]{64}$", release["profile"]):
        raise Refused("--profile tem de ser sha256:<64 hex>")
    data = (json.dumps(release, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
    out = Path(out)
    if os.path.lexists(out):
        raise Refused(f"já existe {out}")
    atomic_write(out, data, 0o644)
    return release, sha256_bytes(data)


# ---------------------------------------------------------------- estado privado antes e depois

# Só se leem as formas abaixo. A saída usa contagens, estados e resumos, sem nomes, IDs, endereços ou conteúdo.
ENGINE_APP = 0x464C5431
CONFIG_NAMES = ("anthropic.json", "cloud-standby-guest.json", "cloud-standby.json", "compute.json", "hosts.json",
                "integrations.json", "issuer.json", "mesh.json", "openai.json", "openai-ardia.json")
# Estados finais: não podem mudar depois de registados.
FINAL_OPS = ("completed", "failed", "cancelled")
FINAL_JOBS = ("succeeded", "failed")
FINAL_TICKETS = ("spent", "cancelled", "complete")
TICKET_NEXT = {"spent": ("spent", "complete")}


def public(text):
    """Texto para diagnóstico: sem o caminho do HOME e com tamanho limitado."""
    text = str(text)
    for home in {os.path.realpath(os.environ.get("HOME") or "/"), os.environ.get("HOME") or "/"} - {"/"}:
        text = text.replace(home, "~")
    return text if len(text) <= 600 else text[:600] + "…"


def tag(*parts):
    return sha256_bytes("\x00".join(str(p) for p in parts).encode())[:16]


def sqlite_rows(path, app, query):
    """Lê uma base privada sem a alterar. None se não existir."""
    import urllib.parse
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Refused(f"{path} tem de ser um ficheiro privado do utilizador")
    db = None
    try:
        db = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True, timeout=5)
        if app is not None and db.execute("PRAGMA application_id").fetchone()[0] != app:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
                return None
            raise Refused(f"{path} não é uma base do Fleet")
        return db.execute(query).fetchall()
    except sqlite3.Error as e:
        raise Refused(f"{path} ilegível ({type(e).__name__}): repete sem operações em curso")
    finally:
        if db is not None:
            db.close()


def engine_state(path):
    """Resumo da base do coordenador: operações, trabalhos, gerações e gerações retiradas."""
    rows = sqlite_rows(path, ENGINE_APP, "SELECT doc, sha256 FROM state")
    if not rows:
        return None
    try:
        if len(rows) != 1 or sha256_bytes(bytes(rows[0][0])) != rows[0][1]:
            raise ValueError
        doc = json.loads(bytes(rows[0][0]), object_pairs_hook=unique)
        ops, jobs, machines = doc.get("operations") or {}, doc.get("jobs") or {}, doc.get("machines") or {}
        def operation(o):
            entry = {"status": o["status"], "intent": tag(o["fingerprint"])}
            # Only completed internal observations may age out during an
            # upgrade. Never infer this from a user-controlled request ID.
            if (o.get("automaticProbe") is True and o.get("action") == "health" and o.get("steps") == ["observe"]
                    and o["status"] in FINAL_OPS and o.get("reason") != "busy" and not o.get("jobId")
                    and not o.get("pending") and not o.get("receipt")):
                entry["expiringProbe"] = True
            return entry

        return {
            "schema": doc["version"],
            "operations": {tag(k): operation(o) for k, o in ops.items()},
            "jobs": {tag(k): {"status": j["status"], "intent": tag(j["intent"])} for k, j in jobs.items()},
            "generations": {tag(k): g for k, g in (doc.get("generations") or {}).items()},
            "machines": sorted(tag(k, m["generation"]) for k, m in machines.items()),
            "retired": sorted(tag(o["name"], o["generation"]) for o in ops.values()
                              if o.get("action") in ("destroy", "remove") and o["status"] == "completed" and o.get("generation")),
            "links": len(doc.get("links") or {}),
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused(f"{path}: documento inválido")


def unfinished(engine):
    """Quantos registos ainda dependem de um processo ou de reconciliação."""
    return sum(r["status"] in ("queued", "running", "uncertain") for kind in ("operations", "jobs") for r in engine[kind].values())


def neutral_policy(node, versions):
    """Política sem a versão nos caminhos geridos, para só se notar uma mudança do operador."""
    if isinstance(node, list):
        return [neutral_policy(v, versions) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: neutral_policy(v, versions) for k, v in node.items()}
    path = node.get("path")
    if isinstance(path, str) and "sha256" in node and is_inside(path, versions):
        out["path"] = "/".join(Path(path).relative_to(versions).parts[1:])
        out["sha256"] = "gerido"
    return out


def snapshot(layout):
    """Resumo do inventário, da configuração e das operações. Não escreve nem executa nada."""
    layout.check_prefix()
    state_dir = layout.home / ".local/state/fleet"
    out = {"format": FORMAT, "kind": "fleet-snapshot", "machine": tag(platform.node()), "problems": []}

    def read(what, fn):
        try:
            return fn()
        except (Refused, OSError) as e:
            out["problems"].append(public(f"{what}: {e}"))
            return None

    current = read("current", lambda: read_link(layout.current))
    out["version"] = Path(current).name if current else None
    out["inventory"] = read("inventário", lambda: file_state(layout.pools.with_name("inventory.json")))
    out["machinePools"] = read("machine pools", lambda: file_state(layout.pools))
    policy = read("política", lambda: read_policy(layout)[0])
    out["policy"] = None if policy is None else sha256_bytes(
        json.dumps(neutral_policy(policy, layout.versions), sort_keys=True).encode())
    out["config"] = {}
    for f in read("configuração", lambda: sorted(layout.config.iterdir()) if layout.config.is_dir() else []) or []:
        if f.name not in (layout.policy.name, layout.bridge.name) and not f.is_dir():
            label = f.name if f.name in CONFIG_NAMES else f"outro-{tag(f.name)}"
            out["config"][label] = read("configuração", lambda f=f: file_state(f))
    out["engine"] = {mode: read(f"operações ({mode})", lambda mode=mode: engine_state(state_dir / mode / "fleet.sqlite"))
                     for mode in ("live", "simulation")}
    tickets = read("árbitro", lambda: sqlite_rows(state_dir / "authority/tickets.sqlite", None, "SELECT key, binding, phase FROM tickets"))
    out["tickets"] = None if tickets is None else {tag(k): {"status": p, "intent": tag(b)} for k, b, p in tickets}
    # Recibos em ficheiro: basta que o identificador continue conhecido.
    out["receipts"] = {}
    out["receipts"].update(read("pedidos com recibo", lambda: pool_records(layout)) or {})
    for name, folders in {"executor-incoming": ["executor/incoming", "executor/finished"], "executor-finished": ["executor/finished"],
                          "executor-outgoing": ["executor/outgoing"], "compute": ["compute/jobs"],
                          "inference": ["live/inference"]}.items():
        found = [read(name, lambda d=state_dir / f: os.listdir(d) if d.is_dir() else []) or [] for f in folders]
        out["receipts"][name] = sorted({tag(n) for names in found for n in names if not n.startswith(".") and not n.endswith("-journal")})
    return out


def preserved(before, after):
    """Confirma que nada do que existia em `before` se perdeu ou recuou em `after`."""
    problems, warnings = [], []
    for name, s in (("antes", before), ("depois", after)):
        if s.get("format") != FORMAT or s.get("kind") != "fleet-snapshot":
            raise Refused(f"{name}: não é uma saída de snapshot --json")
        problems += [f"{name}: {p}" for p in s["problems"]]
    if before["machine"] != after["machine"]:
        raise Refused("os dois registos são de máquinas diferentes")
    for key, label in (("inventory", "inventário"), ("machinePools", "machine-pools.json"), ("policy", "política, além dos pins geridos")):
        if before[key] != after[key]:
            problems.append(f"{label} {'desapareceu' if after[key] is None else 'mudou'}")
    for name in sorted(set(before["config"]) | set(after["config"])):
        if before["config"].get(name) != after["config"].get(name):
            if name.startswith("cloud-standby") and after["config"].get(name):
                warnings.append(f"{name} mudou: confirma que só alteraste o campo package")
            else:
                problems.append(f"configuração {name} {'mudou' if after['config'].get(name) else 'desapareceu'}"
                                if name in before["config"] else f"configuração {name} apareceu")

    def records(label, old, new, final, following):
        counts = {}
        for key, was in old.items():
            now = new.get(key)
            counts[was["status"]] = counts.get(was["status"], 0) + 1
            if now is None and final is FINAL_OPS and was.get("expiringProbe") is True:
                continue
            if now is None:
                problems.append(f"{label} {key} desapareceu")
            elif now["intent"] != was["intent"]:
                problems.append(f"{label} {key} tem outra intenção")
            elif was["status"] in final and now["status"] not in following.get(was["status"], (was["status"],)):
                problems.append(f"{label} {key} passou de {was['status']} para {now['status']}")
        return counts

    checked = {}
    for mode in ("live", "simulation"):
        old, new = before["engine"][mode], after["engine"][mode]
        if old is None:
            continue
        if new is None:
            problems.append(f"operações ({mode}): a base desapareceu ou ficou ilegível")
            continue
        checked[mode] = {"operations": records("operação", old["operations"], new["operations"], FINAL_OPS, {}),
                         "jobs": records("trabalho", old["jobs"], new["jobs"], FINAL_JOBS, {}), "retired": len(old["retired"])}
        for key, generation in old["generations"].items():
            if new["generations"].get(key, 0) < generation:
                problems.append(f"a geração da máquina {key} recuou")
        for key in sorted(set(old["retired"]) & set(new["machines"])):
            problems.append(f"a geração retirada {key} voltou a estar ativa")
        if new["schema"] != old["schema"]:
            warnings.append(f"o formato da base ({mode}) passou de {old['schema']} para {new['schema']}: "
                            "a versão anterior pode recusá-la")
        if unfinished(new):
            warnings.append(f"{unfinished(new)} operação(ões) ou trabalho(s) por terminar ({mode})")
    if before["tickets"] is not None:
        if after["tickets"] is None:
            problems.append("a base do árbitro desapareceu: para os envios e reconcilia")
        else:
            checked["tickets"] = records("bilhete", before["tickets"], after["tickets"], FINAL_TICKETS, TICKET_NEXT)
    for name, keys in before["receipts"].items():
        lost = set(keys) - set(after["receipts"].get(name, []))
        if lost:
            problems.append(f"{len(lost)} recibo(s) de {name} desapareceram ou mudaram")
    return {"from": before["version"], "to": after["version"], "checked": checked, "problems": problems, "warnings": warnings}


# ---------------------------------------------------------------- serviço

def service_run(layout, args, burst=BURST, window=WINDOW, now=None):
    """Arranque protegido do daemon. Devolve um código; só regressa se não fizer exec."""
    os.umask(0o077)
    with handover_lock(layout, False) as fd:
        os.set_inheritable(fd, True)
        return service_exec(layout, args, burst, window, now)


def service_exec(layout, args, burst, window, now):
    if layout.hold.exists():
        print("fleet-install: instalação em curso, adio o arranque", file=sys.stderr)
        return EX_TEMPFAIL
    if layout.tripped.exists():
        print(f"fleet-install: arranque bloqueado por {layout.tripped}; usa service-reset", file=sys.stderr)
        return 0
    now = time.time() if now is None else now
    try:
        starts = [t for t in json.loads(layout.starts.read_text()) if now - t < window]
    except (FileNotFoundError, ValueError):
        starts = []
    starts.append(now)
    atomic_write(layout.starts, json.dumps(starts).encode(), 0o600)
    if len(starts) > burst:
        atomic_write(layout.tripped, f"{len(starts)} arranques em {window} s\n".encode(), 0o600)
        print("fleet-install: demasiados arranques, serviço suspenso", file=sys.stderr)
        return 0
    current = read_link(layout.current)
    if not current:
        print("fleet-install: sem versão atual", file=sys.stderr)
        return 0
    manifest = json.loads((Path(current) / "manifest.json").read_text())
    fleet = Path(current) / "bin/fleet"
    if sha256_file(fleet) != manifest["files"]["bin/fleet"]["sha256"]:
        atomic_write(layout.tripped, b"digest do executavel diferente\n", 0o600)
        print("fleet-install: digest de bin/fleet diferente do manifest", file=sys.stderr)
        return 0
    os.execv(fleet, ["fleet", *args])


# ---------------------------------------------------------------- CLI

def show(plan, as_json, applied):
    if as_json:
        printable = json.loads(json.dumps(plan, default=lambda b: base64.b64encode(b).decode()))
        for s in printable.get("steps", []):
            s.pop("content", None)
        printable["applied"] = applied
        print(json.dumps(printable, indent=2, ensure_ascii=False))
        return
    print(("Aplicado" if applied else "Plano") + f": {plan['action']}" + (f" {plan['version']}" if plan.get("version") else ""))
    if plan.get("stateClient"):
        print("  cliente sem gestor, cópia restaurada e documento exato")
    elif "stateComparison" in plan:
        print(f"  base: {plan['stateComparison']}, gestor parado: {plan['managerStopped']}")
    if plan.get("change"):
        print(f"  mudança: {plan['change']}")
    for s in plan.get("steps", []):
        extra = ""
        if s["kind"] == "link":
            extra = f" -> {s['after']}" if "after" in s else (f" -> {s['restore']}" if s.get("restore") else " (remover)")
        elif s["kind"] in ("file", "version") and "restore" in s:
            extra = " (repor cópia)" if s["restore"] else " (remover)"
        if s["kind"] == "policy":
            extra = f" ({len(s['changes'])} alterações)"
        print(f"  {s['kind']:8} {s['path']}{extra}")
    if not plan.get("steps") and not plan.get("blockers"):
        print("  nada a fazer")
    for name, p in (plan.get("pins") or {}).items():
        print(f"  pin {name}: {p['path']} sha256 {p['sha256']}")
    for name, p in (plan.get("packages") or {}).items():
        print(f"  pacote {name}: sha256 {p['sha256']}")
    for w in plan.get("warnings") or []:
        print(f"  AVISO: {w}")
    if plan.get("policy") == "ausente":
        print("  política ausente: nada para fixar")
    for b in plan.get("blockers", []):
        print(f"  BLOQUEIO: {b}")
    for c in plan.get("activate") or []:
        print(f"  para ativar (manual): {c}")
    if plan.get("managerStopped") is False:
        print("Só para consulta. Para o gestor e cria uma cópia final exata antes de aplicar.")
    elif not applied and plan.get("steps") and not plan.get("blockers"):
        print("Sem alterações. Repete com --apply para aplicar.")


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="fleet_install.py", description="Instalação versionada do Fleet por utilizador.")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bundle", help="criar um pacote verificável")
    b.add_argument("--source", required=True, help="raiz do checkout Fleet")
    b.add_argument("--fleet", required=True, help="executável fleet já compilado")
    b.add_argument("--version", required=True)
    b.add_argument("--os", required=True, choices=OSES)
    b.add_argument("--arch", required=True, choices=ARCHES)
    b.add_argument("--out", required=True, help="pasta de saída existente")
    i = sub.add_parser("install", help="planear ou aplicar uma versão")
    i.add_argument("bundle")
    i.add_argument("--sha256", required=True)
    i.add_argument("--prefix")
    i.add_argument("--service", action="store_true", help="escrever a unidade launchd/systemd sem a ativar")
    i.add_argument("--agent-home", action="store_true", help="escrever ~/.config/fleet/agent-home.env")
    i.add_argument("--launcher", action="store_true", help="criar ~/.local/bin/fleet")
    i.add_argument("--pin-policy", action="store_true", help="refixar path/sha256 já geridos na política")
    i.add_argument("--apply", action="store_true")
    i.add_argument("--json", action="store_true")
    r = sub.add_parser("rollback", help="planear ou reverter a última transação")
    r.add_argument("--prefix")
    r.add_argument("--apply", action="store_true")
    r.add_argument("--force", action="store_true", help="repor alterações posteriores sem ignorar incompatibilidades da base ou da política")
    r.add_argument("--json", action="store_true")
    for command in (i, r):
        handover_options(command)
    s = sub.add_parser("status")
    s.add_argument("--prefix")
    s.add_argument("--json", action="store_true")
    d = sub.add_parser("digest", help="digest de adaptador igual ao do Fleet")
    d.add_argument("path")
    v = sub.add_parser("verify", help="confirmar a versão efetivamente ativa")
    v.add_argument("--prefix")
    v.add_argument("--version", dest="expect", help="versão esperada, por exemplo 0.2.0-rc27")
    v.add_argument("--release", help="manifesto de versão criado por release")
    v.add_argument("--release-sha256", help="resumo do manifesto de versão, transmitido em separado")
    v.add_argument("--no-run", action="store_true", help="não executar bin/fleet")
    v.add_argument("--json", action="store_true")
    rl = sub.add_parser("release", help="manifesto comum dos pacotes de uma versão")
    rl.add_argument("bundles", nargs="+", help="pacotes, cada um com o .sha256 ao lado")
    rl.add_argument("--out", required=True, help="ficheiro novo, por exemplo fleet-VERSÃO-release.json")
    rl.add_argument("--images", help="images.json de scripts/images/build.py")
    rl.add_argument("--profile", help="digest de fleet profile show default --json")
    rl.add_argument("--sources", help="sources.json de build_release.py, para registar o resumo")
    rl.add_argument("--allow-image-binary-diff", action="store_true")
    c = sub.add_parser("compare", help="comparar a versão efetiva de várias máquinas e imagens")
    c.add_argument("machines", nargs="+", metavar="NOME=FICHEIRO", help="saída de verify --json de cada máquina")
    c.add_argument("--release", required=True)
    c.add_argument("--release-sha256", required=True)
    c.add_argument("--expect", help="nomes obrigatórios, separados por vírgulas")
    c.add_argument("--image", action="append", metavar="NOME=FICHEIRO", help="JSON com fleetSha256 e profile de uma sessão")
    c.add_argument("--json", action="store_true")
    sn = sub.add_parser("snapshot", help="resumir o inventário e as operações, sem nomes nem conteúdo")
    sn.add_argument("--prefix")
    sn.add_argument("--json", action="store_true")
    pr = sub.add_parser("preserved", help="confirmar que nada se perdeu entre dois snapshots da mesma máquina")
    pr.add_argument("before")
    pr.add_argument("after")
    pr.add_argument("--json", action="store_true")
    sr = sub.add_parser("service-run", help="arranque protegido usado pela unidade")
    sr.add_argument("--prefix")
    sr.add_argument("args", nargs="*", default=["daemon", "start"])
    sx = sub.add_parser("service-reset", help="retirar o bloqueio de arranques")
    sx.add_argument("--prefix")
    a = p.parse_args(argv)
    try:
        if a.cmd == "bundle":
            out, digest = build_bundle(a.source, a.fleet, a.version, a.os, a.arch, a.out)
            print(f"{digest}  {out}")
            return 0
        if a.cmd == "digest":
            print(adapter_digest(Path(a.path)))
            return 0
        if a.cmd == "release":
            release, digest = make_release(a.bundles, a.out, a.images, a.profile, a.allow_image_binary_diff, a.sources)
            for key, t in release["targets"].items():
                print(f"{key}: pacote {t['bundleSha256']} fleet {t['fleetSha256']}")
            if release["images"]:
                print(f"imagens: fleet {release['images']['fleetSha256']} mesmo executável que linux-amd64: "
                      f"{'sim' if release['images']['sameBinaryAsLinuxBundle'] else 'não'}")
            for w in release["warnings"]:
                print(f"AVISO: {w}")
            print(f"{digest}  {a.out}")
            return 0
        if a.cmd == "compare":
            machines = named_reports(a.machines)
            result = compare(load_release(a.release, a.release_sha256), machines, named_reports(a.image))
            for name in sorted({n for n in (a.expect or "").split(",") if n} - set(machines)):
                result["problems"].append(f"{name}: sem resultado")
            if a.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                for name, row in result["machines"].items():
                    print(f"{name}: {row['version'] or '-'} {row['target']} {row['fleetSha256']}")
                for w in result["warnings"]:
                    print(f"AVISO: {w}")
                for p in result["problems"]:
                    print(f"DIVERGÊNCIA: {p}")
                print("alinhado" if not result["problems"] else "NÃO alinhado")
            return 5 if result["problems"] else 0
        if a.cmd == "preserved":
            pair = named_reports([f"antes={a.before}", f"depois={a.after}"])
            try:
                result = preserved(pair["antes"], pair["depois"])
            except (KeyError, TypeError, AttributeError):
                raise Refused("snapshot incompleto ou inválido")
            if a.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"{result['from']} -> {result['to']}")
                for name, counts in result["checked"].items():
                    print(f"{name}: {json.dumps(counts, sort_keys=True)}")
                for w in result["warnings"]:
                    print(f"AVISO: {w}")
                for p in result["problems"]:
                    print(f"PROBLEMA: {p}")
                print("preservado" if not result["problems"] else "NÃO preservado")
            return 5 if result["problems"] else 0
        layout = Layout(a.prefix)
        if a.cmd == "snapshot":
            result = snapshot(layout)
            if a.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                print(f"versão: {result['version'] or '-'}")
                for k in ("inventory", "machinePools", "policy"):
                    print(f"{k}: {result[k] or 'ausente'}")
                for mode, e in result["engine"].items():
                    if e:
                        print(f"{mode}: {len(e['operations'])} operações, {len(e['jobs'])} trabalhos, "
                              f"{unfinished(e)} por terminar, {len(e['retired'])} gerações retiradas, formato {e['schema']}")
                print(f"bilhetes: {len(result['tickets']) if result['tickets'] is not None else 'sem árbitro'}")
                for name, keys in result["receipts"].items():
                    if keys:
                        print(f"recibos {name}: {len(keys)}")
                for p in result["problems"]:
                    print(f"PROBLEMA: {p}")
            return 5 if result["problems"] else 0
        if a.cmd in ("install", "rollback"):
            handover = handover_spec(a)
            if handover and getattr(a, "force", False):
                raise Refused("--force incompatível com a transferência protegida")
        if a.cmd == "install":
            opts = {"service": a.service, "agent_home": a.agent_home, "launcher": a.launcher, "pin_policy": a.pin_policy}
            if a.apply:
                plan = apply_install(layout, a.bundle, a.sha256, opts, handover)
            else:
                plan = plan_install(layout, a.bundle, a.sha256, opts)[0]
                with state_fence(layout, handover, apply=False) as verify_state:
                    verify_state(plan)
            show(plan, a.json, a.apply)
            return 3 if plan["blockers"] else 0
        if a.cmd == "rollback":
            if a.apply:
                plan = apply_rollback(layout, a.force, handover)
            else:
                plan = plan_rollback(layout)[0]
                with state_fence(layout, handover, apply=False) as verify_state:
                    verify_state(plan)
            show(plan, a.json, a.apply)
            return 3 if plan["blockers"] and not (a.apply and a.force) else 0
        if a.cmd == "status":
            st = status(layout)
            print(json.dumps(st, indent=2, ensure_ascii=False) if a.json else "\n".join(f"{k}: {v}" for k, v in st.items()))
            return 0
        if a.cmd == "verify":
            release = load_release(a.release, a.release_sha256) if a.release else None
            result = verify(layout, a.expect, release, not a.no_run)
            if a.release and not a.release_sha256:
                result["warnings"].append("manifesto de versão sem --release-sha256: confirma-o por outro canal")
            if a.json:
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                for k in ("version", "target", "current", "bundleSha256", "fleetSha256", "profile", "launcher", "path"):
                    if result.get(k):
                        print(f"{k}: {result[k]}")
                for w in result["warnings"]:
                    print(f"AVISO: {w}")
                for p in result["problems"]:
                    print(f"PROBLEMA: {p}")
                print("verificado" if not result["problems"] else "NÃO verificado")
            return 5 if result["problems"] else 0
        if a.cmd == "service-run":
            return service_run(layout, a.args)
        if a.cmd == "service-reset":
            layout.tripped.unlink(missing_ok=True)
            layout.starts.unlink(missing_ok=True)
            return 0
    except Refused as e:
        print(f"recusado: {e}", file=sys.stderr)
        return 2
    except Conflict as e:
        print(f"conflito: {e}", file=sys.stderr)
        return 4
    return 1


if __name__ == "__main__":
    sys.exit(main())
