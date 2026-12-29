#!/usr/bin/env python3
"""Ensaia a atualização e a reversão entre dois pacotes num HOME temporário.

Usa os executáveis e o instalador dos próprios pacotes. Cria inventário, política e operações simuladas com a
versão de partida, atualiza, interrompe, reverte e volta a atualizar. Sem rede, contas, serviços ou acesso à
instalação real. Ver docs/install.md.
"""

import argparse
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
POOLS = {"pools": {"boxes": {"members": ["station"], "strategy": "capacity"}}, "routes": {"build": ["boxes"]}}
# Interrompe o processo logo depois de trocar `current`, o último passo e o mais difícil de recuperar.
CRASH = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("fi", sys.argv[1])
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)
fi.checkpoint = lambda step: os._exit(9) if step.startswith("link:") and step.endswith("/current") else None
sys.exit(fi.main(sys.argv[2:]))
"""

spec = importlib.util.spec_from_file_location("fleet_install", HERE / "fleet_install.py")
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)
Refused = fi.Refused


class Failed(Exception):
    """Um passo do ensaio não deu o resultado exigido."""


def need(ok, why):
    if not ok:
        raise Failed(why)


class Lab:
    def __init__(self, root, old, new):
        self.root = root
        self.home = root / "home"
        self.home.mkdir(mode=0o700)
        self.env = {"HOME": str(self.home), "PATH": PATH, "TMPDIR": str(root), "PYTHONDONTWRITEBYTECODE": "1"}
        self.old, self.new = old, new
        # O instalador da candidata faz a atualização, como numa máquina real.
        self.tool = root / "fleet_install.py"
        self.tool.write_bytes(new["blobs"]["libexec/fleet_install.py"])
        self.prefix = self.home / ".local/opt/fleet"
        self.current = self.prefix / "current"
        self.launcher = self.home / ".local/bin/fleet"
        self.config = self.home / ".config/fleet"
        self.state = self.home / ".local/state/fleet"

    def call(self, *args, expected=(0,), stdin=None):
        try:
            r = subprocess.run([str(a) for a in args], env=self.env, cwd=self.root, capture_output=True, text=True, timeout=120,
                               check=False, input=stdin or "")
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Failed(f"{Path(str(args[0])).name}: {type(e).__name__}")
        need(r.returncode in expected, f"código {r.returncode}: {(r.stderr or r.stdout).strip()[-400:]}")
        return r.stdout

    def data(self, *args, **options):
        try:
            return json.loads(self.call(*args, **options))
        except ValueError:
            raise Failed("resposta que não é JSON")

    def installer(self, *args, **options):
        return self.data(sys.executable, "-IB", self.tool, *args, "--json", **options)

    def fleet(self, *args, **options):
        """Chama a versão ativa e devolve `data`."""
        args = list(args)
        args.insert(args.index("--") if "--" in args else len(args), "--json")
        return self.data(self.launcher, *args, **options).get("data")

    def private(self):
        """Todos os ficheiros fora da instalação, byte a byte."""
        out = {}
        for base in (self.config, self.state, self.home / ".t3"):
            for f in sorted(base.rglob("*")):
                if f.is_file() and f.name != ".lock":
                    out[str(f.relative_to(self.home))] = (fi.sha256_file(f), f.stat().st_mode & 0o777)
        return out

    def snapshot(self):
        """Só lê. Usa o instalador ao lado deste ficheiro porque as versões anteriores não têm `snapshot`."""
        return self.data(sys.executable, "-IB", HERE / "fleet_install.py", "snapshot", "--json")

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(value if isinstance(value, str) else json.dumps(value, indent=2) + "\n")
        path.chmod(0o600)

    def active(self, side):
        need(Path(os.readlink(self.current)).name == fi.version_name(side["manifest"]), "a versão ativa não é a esperada")
        state = self.installer("verify", "--version", side["manifest"]["version"])
        need(state["bundleSha256"] == side["sha"], "verify devolveu outro pacote")
        # O PATH do ensaio é fixo e pode ter outro fleet. Os restantes avisos contam.
        need(not [w for w in state["warnings"] if "do PATH" not in w], f"verify: {state['warnings']}")

    def kept(self, before, after):
        result = fi.preserved(before, after)
        need(not result["problems"], "; ".join(result["problems"][:5]))
        return result

    def readable(self, expected):
        """A versão ativa lê o inventário, a rota, as operações e o trabalho já existentes."""
        need(self.answers(expected) == expected, "a versão ativa devolve outros estados")

    def answers(self, want=None):
        ops = list(want["operations"]) if want else ["create-a", "create-b", "proof", "retire-b"]
        live = self.fleet("status")
        return {
            "inventory": fi.sha256_bytes(json.dumps(self.fleet("list"), sort_keys=True).encode()),
            "route": self.data(self.launcher, "route", "build", "--json")["data"]["target"],
            "operations": {i: self.fleet("operation", "get", i, "--simulate")["status"] for i in ops},
            "simulated": sorted(self.fleet("status", "--simulate")["machines"]),
            "job": self.fleet("job", "status", "work", "--simulate")["status"],
            "live": sorted(live["operations"]) + sorted(live["machines"]),
        }


def seed(lab):
    """Estado do operador criado pela versão de partida."""
    lab.installer("install", lab.old["path"], "--sha256", lab.old["sha"], "--launcher", "--apply")
    lab.active(lab.old)
    limits = {"jobs": 1, "reserve_gib": 0, "free_disk_gib": 0, "load_per_cpu": 1000}
    host = platform.node().split(".")[0].lower()
    lab.write(lab.home / ".t3/userdata/environment-id", "test-env")
    lab.write(lab.home / "definition.json", {
        "machines": {"station": {"host": host, "ssh": "station.invalid", "environment": "test-env", "limits": limits}},
        "devices": {}, "roles": {}})
    for args in (("init", lab.home / "definition.json"), ("verify",), ("activate",)):
        lab.fleet("inventory", *args)
    lab.write(lab.state / "inventory/machine-pools.json", POOLS)
    pins = lab.installer("status")["pins"]
    lab.write(lab.config / "hosts.json", {"private": True})
    lab.write(lab.config / "policy.json", {"version": 1, "budgetCents": 0, "mesh": pins["mesh"], "providers": {
        "local": dict(pins["host"], limit=1, mode="assisted", costCents=0),
        "ssh": {"path": "/opt/other/fleet-host", "sha256": "f" * 64, "limit": 1, "mode": "assisted", "costCents": 0}}})
    lab.write(lab.state / "executor/finished" / ("a" * 32 + ".json"), {"verified": "0" * 40, "include": [], "expires": 0})
    for provider, name in (("anthropic", "a"), ("openai", "b")):
        lab.fleet("create", provider, "--name", name, "--request-id", f"create-{name}", "--simulate")
    lab.fleet("mesh", "verify", "--request-id", "proof", "--simulate")
    lab.fleet("destroy", "b", "--generation", "1", "--request-id", "retire-b", "--simulate")
    lab.fleet("run", "--on", "default", "--simulate", "--provision", "auto", "--name", "worker", "--request-id", "work",
              "--", "echo", "ok", expected=(0, 3))
    need(lab.fleet("job", "status", "work", "--simulate")["status"] == "succeeded", "o trabalho simulado não terminou")
    live_copy(lab)


def live_copy(lab):
    """Histórico terminado em `live`, com o formato que a versão de partida gravou. Só será lido."""
    import sqlite3
    source, target = lab.state / "simulation/fleet.sqlite", lab.state / "live/fleet.sqlite"
    target.parent.mkdir(mode=0o700, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o600)
    db = sqlite3.connect(target)
    with db:
        doc = json.loads(bytes(db.execute("SELECT doc FROM state").fetchone()[0]))
        doc["simulated"] = False
        raw = json.dumps(doc, separators=(",", ":")).encode()
        db.execute("UPDATE state SET doc = ?, sha256 = ?", (raw, fi.sha256_bytes(raw)))
    db.close()


def upgrade(lab):
    lab.installer("install", lab.new["path"], "--sha256", lab.new["sha"], "--launcher", "--pin-policy", "--apply")
    lab.active(lab.new)


def rollback(lab):
    lab.installer("rollback", "--apply")
    lab.active(lab.old)


def authority(lab, action, key, **extra):
    """Pede uma decisão ao árbitro da candidata sobre uma base local."""
    exe = Path(os.path.realpath(lab.current)) / "adapters/authority/fleet-authority"
    if action == "init":
        return lab.call(exe, "init")
    request = {"version": 1, "key": fi.sha256_bytes(key.encode()), "binding": "b" * 64, "nonce": os.urandom(12).hex(), "action": action, **extra}
    return lab.data(exe, stdin=json.dumps(request))["decision"]


def rehearse(old, new):
    """Corre os passos por ordem e para no primeiro que falhar. Devolve um relatório sem dados da máquina."""
    steps, seen = [], {}
    report = {"format": 1, "kind": "fleet-rehearsal", "target": f"{old['manifest']['os']}-{old['manifest']['arch']}",
              **{k: {"version": s["manifest"]["version"], "bundleSha256": s["sha"]} for k, s in (("from", old), ("to", new))},
              "ok": False, "steps": steps, "warnings": []}

    def step(name, fn):
        started = time.monotonic()
        entry = {"step": name, "ok": False}
        steps.append(entry)
        try:
            fn()
            entry["ok"] = True
        except (Failed, Refused, OSError, KeyError, TypeError, ValueError) as e:
            reason = str(e) if isinstance(e, (Failed, Refused)) else type(e).__name__
            entry["reason"] = fi.public(reason.replace(str(lab.root), "ENSAIO").replace(platform.node(), "ANFITRIÃO"))
        entry["seconds"] = round(time.monotonic() - started, 2)
        return entry["ok"]

    def baseline():
        seed(lab)
        seen["answers"] = lab.answers()
        need(seen["answers"]["route"] == "station", "a rota não escolheu a máquina do inventário")
        seen["bytes"], seen["state"] = lab.private(), lab.snapshot()
        need(seen["state"]["problems"] == [], "; ".join(seen["state"]["problems"]))

    def plan():
        before = lab.private()
        lab.installer("install", lab.new["path"], "--sha256", lab.new["sha"], "--launcher", "--pin-policy")
        need(lab.private() == before, "o plano alterou ficheiros")
        lab.active(lab.old)

    def interrupted():
        lab.call(sys.executable, "-IB", "-c", CRASH, lab.tool, "install", lab.new["path"], "--sha256", lab.new["sha"],
                 "--launcher", "--pin-policy", "--apply", expected=(9,))
        state = lab.installer("verify", expected=(5,))
        need(any("transação por concluir" in p for p in state["problems"]), "verify não assinalou a interrupção")
        rollback(lab)
        need(lab.private() == seen["bytes"], "a recuperação não repôs todos os ficheiros")

    def upgraded():
        upgrade(lab)
        after = lab.private()
        changed = {n for n in seen["bytes"].keys() | after.keys() if seen["bytes"].get(n) != after.get(n)}
        need(changed <= {".config/fleet/policy.json"}, f"a atualização mudou {len(changed)} ficheiros privados")
        lab.kept(seen["state"], lab.snapshot())

    def helpers():
        folder = Path(os.path.realpath(lab.current)) / "libexec"
        for name in sorted(n for n in lab.new["manifest"]["files"] if n.startswith("libexec/")):
            # Sem argumentos, cada auxiliar recusa com a ajuda. Um import em falta termina com 1.
            lab.call(sys.executable, "-IB", folder / Path(name).name, expected=(2,))

    def immediate():
        rollback(lab)
        need(lab.private() == seen["bytes"], "a reversão não repôs todos os ficheiros")
        lab.readable(seen["answers"])

    def used():
        upgrade(lab)
        need(lab.fleet("create", "anthropic", "--name", "a", "--request-id", "create-a", "--simulate")["status"] == "completed",
             "repetir um pedido concluído não devolveu a operação guardada")
        lab.fleet("create", "openai", "--name", "c", "--request-id", "create-c", "--simulate")
        lab.fleet("destroy", "a", "--generation", "1", "--request-id", "retire-a", "--simulate")
        if "adapters/authority/fleet-authority" in lab.new["manifest"]["files"]:
            authority(lab, "init", "")
            need(authority(lab, "reserve", "um", ticket="1" * 24) == "reserved", "o árbitro não reservou")
            need(authority(lab, "reconcile", "um") == "cancelled", "o árbitro não cancelou")
        seen["used"] = lab.snapshot()
        lab.kept(seen["state"], seen["used"])
        want = dict(seen["answers"], operations=dict(seen["answers"]["operations"], **{"create-c": "", "retire-a": ""}))
        seen["used-answers"] = lab.answers(want)
        need(all(v == "completed" for v in seen["used-answers"]["operations"].values()), "há operações novas por terminar")

    def after_use():
        before = lab.private()
        rollback(lab)
        now = lab.private()
        need({n for n in before.keys() | now.keys() if before.get(n) != now.get(n)} <= {".config/fleet/policy.json"},
             "a reversão alterou o estado das operações")
        report["warnings"] += lab.kept(seen["used"], lab.snapshot())["warnings"]
        lab.readable(seen["used-answers"])

    with tempfile.TemporaryDirectory(prefix="fleet-rehearse-") as d:
        lab = Lab(Path(os.path.realpath(d)), old, new)
        for name, fn in (("instalar a versão de partida e criar inventário, política e operações", baseline),
                         ("planear sem alterar nada", plan),
                         ("interromper a atualização e recuperar", interrupted),
                         ("atualizar preservando o estado", upgraded),
                         ("abrir os auxiliares do pacote", helpers),
                         ("ler o estado anterior com a candidata", lambda: lab.readable(seen["answers"])),
                         ("reverter antes de usar e ler com a versão de partida", immediate),
                         ("atualizar de novo, trabalhar e retirar uma máquina", used),
                         ("reverter depois de usar e ler com a versão de partida", after_use)):
            if not step(name, fn):
                break
        else:
            report["ok"] = True
    return report


def side(path, sha):
    """Lê e valida um pacote. O resumo vem do argumento ou do ficheiro .sha256 ao lado."""
    path = Path(path).resolve()
    if sha is None:
        try:
            sha = Path(f"{path}.sha256").read_text().split()[0]
        except (OSError, IndexError):
            raise Refused(f"falta o resumo de {path.name}: usa --from-sha256 ou --to-sha256")
    manifest, blobs = fi.read_bundle(path, sha)
    if (manifest["os"], manifest["arch"]) != fi.host_target():
        raise Refused(f"{path.name} é para {manifest['os']}/{manifest['arch']}: ensaia numa máquina desse destino")
    return {"path": path, "sha": sha, "manifest": manifest, "blobs": blobs}


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    p = argparse.ArgumentParser(description="Ensaia a atualização e a reversão entre dois pacotes num HOME temporário.")
    p.add_argument("--from", dest="old", required=True, help="pacote da versão em uso")
    p.add_argument("--from-sha256")
    p.add_argument("--to", dest="new", required=True, help="pacote candidato")
    p.add_argument("--to-sha256")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        old, new = side(a.old, a.from_sha256), side(a.new, a.to_sha256)
        if old["sha"] == new["sha"] or fi.version_name(old["manifest"]) == fi.version_name(new["manifest"]):
            raise Refused("os dois pacotes têm de ser de versões diferentes")
        report = rehearse(old, new)
    except (Refused, OSError) as e:
        reason = fi.public(e)
        if a.json:
            print(json.dumps({"format": 1, "kind": "fleet-refused", "reason": reason}, indent=2))
        print(f"recusado: {reason}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"{report['from']['version']} -> {report['to']['version']} ({report['target']})")
        for s in report["steps"]:
            print(f"{'PASSOU' if s['ok'] else 'FALHOU'} {s['step']} ({s['seconds']} s)" + (f": {s['reason']}" if "reason" in s else ""))
        for w in report["warnings"]:
            print(f"AVISO: {w}")
        print("ensaio completo" if report["ok"] else "ensaio interrompido")
    return 0 if report["ok"] else 5


if __name__ == "__main__":
    sys.exit(main())
