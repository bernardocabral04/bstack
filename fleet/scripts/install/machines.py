#!/usr/bin/env python3
"""Verifica, ativa e reverte uma versão do Fleet em várias máquinas, uma de cada vez, a partir desta.

Leva os pacotes e o rollout.py para uma pasta temporária de cada máquina, por SSH, e retira-a no fim. `check` não
altera instalações e deixa um relatório por máquina. `activate` só aceita relatórios aprovados com as mesmas opções,
pacotes e programas, e para na primeira falha. Sem --apply, `activate` e `rollback` só mostram o plano.
Ver docs/rollout.md. Só usa a biblioteca padrão.
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = ("rollout.py", "rehearse.py", "fleet_install.py")
TARGETS = {"Darwin arm64": "darwin-arm64", "Linux x86_64": "linux-amd64"}
STAGE = re.compile(r"^(/[A-Za-z0-9._-]+)+/fleet-machines-[A-Za-z0-9]{8}$")
# Divergências que a ativação não corrige e que a fariam falhar e reverter. As restantes ficam no relatório.
BLOCKING = ("instalação", "PATH", "agente", "ativação")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")

spec = importlib.util.spec_from_file_location("rollout", HERE / "rollout.py")
rollout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rollout)
fi, Refused, Failed = rollout.fi, rollout.Refused, rollout.Failed


class Host:
    """Uma máquina: `NOME` é esta, `NOME=DESTINO` é um destino SSH. `home` só serve para ensaios."""

    def __init__(self, text, home=None):
        self.name, _, self.ssh = text.partition("=")
        if not NAME.match(self.name) or self.ssh.startswith("-") or "=" in text and not self.ssh:
            raise Refused(f"máquina inválida: {text}")
        self.sockets = None
        # Uma sessão SSH simples não tem ~/.local/bin no PATH. Os agentes têm-no em primeiro lugar.
        self.env = 'umask 077; unset CPA_POOL_KEY; PATH="$HOME/.local/bin:$PATH"; export PATH; '
        # Sem esta variável, o systemctl --user não encontra o gestor da conta numa sessão SSH.
        self.env += 'r=/run/user/$(id -u); if [ -z "$XDG_RUNTIME_DIR" ] && [ -d "$r" ]; then export XDG_RUNTIME_DIR="$r"; fi; '
        self.account = self.env  # a admissão e o ensaio nunca usam o HOME descartável
        if home:
            # A shell de login leria os ficheiros da conta, por isso o ensaio não a verifica.
            self.env += (f"HOME={shlex.quote(home)}; PATH=\"$HOME/.local/bin:$PATH\"; export HOME; "
                         "unset SHELL XDG_CONFIG_HOME XDG_STATE_HOME CLAUDE_CONFIG_DIR CODEX_HOME; ")

    def remote(self):
        """Uma só ligação por máquina: há máquinas que limitam ligações seguidas da mesma origem."""
        if not self.sockets:
            self.sockets = tempfile.mkdtemp(prefix="fleet-ssh-", dir="/tmp")  # o caminho de um socket tem de ser curto
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
                "-o", "ControlMaster=auto", "-o", "ControlPersist=60", "-o", f"ControlPath={self.sockets}/s"]

    def close(self):
        if self.sockets:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run([*self.remote(), "-O", "exit", self.ssh], capture_output=True, timeout=20, check=False)
            shutil.rmtree(self.sockets, ignore_errors=True)
            self.sockets = None

    def sh(self, script, stdin=b"", ok=(0,), timeout=1800, env=None):
        script = (env or self.env) + script
        argv = [*self.remote(), self.ssh, f"/bin/sh -c {shlex.quote(script)}"] if self.ssh else ["/bin/sh", "-c", script]
        try:
            r = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            # O SSH pode ficar à espera de uma pessoa, por exemplo de uma nova autorização do Tailscale.
            said = (getattr(e, "stderr", None) or b"").decode(errors="replace").strip()[-400:]
            raise Failed(f"{self.name}: {type(e).__name__}{': ' + said if said else ''}. O resultado é desconhecido: corre `diagnose` antes de repetir")
        out, err = r.stdout.decode(errors="replace"), r.stderr.decode(errors="replace")
        if r.returncode not in ok:
            lost = ". A ligação falhou e o resultado é desconhecido: corre `diagnose` antes de repetir" if self.ssh and (r.returncode == 255 or r.returncode < 0) else ""
            raise Failed(f"{self.name}: código {r.returncode}: {(err or out).strip()[-600:]}{lost}")
        return out, r.returncode

    def target(self):
        kind = self.sh("uname -sm", timeout=45)[0].strip()
        if kind not in TARGETS:
            raise Refused(f"{self.name}: não há pacote para {kind}")
        return TARGETS[kind]

    @contextlib.contextmanager
    def stage(self, files):
        """Pasta privada com os programas e os pacotes, retirada no fim."""
        folder = self.sh('d=$(mktemp -d /tmp/fleet-machines-XXXXXXXX) && cd "$d" && pwd -P', timeout=45)[0].strip()
        if not STAGE.match(folder):
            raise Failed(f"{self.name}: pasta temporária inesperada")
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), 0o600
                tar.addfile(info, io.BytesIO(data))
        try:
            self.sh(f"tar -xf - -C {folder}", raw.getvalue())
            yield folder
        finally:
            try:
                self.sh(f"rm -rf {folder}", timeout=60)
            except Failed:
                print(f"{self.name}: ficou por retirar {folder}", file=sys.stderr)

    def rollout(self, folder, *args, ok=(0,), via=""):
        """Corre o rollout.py na máquina e devolve (resposta, código)."""
        words = " ".join(shlex.quote(str(a)) for a in args)
        out, code = self.sh(f"cd {folder} && {via} python3 -IB {folder}/rollout.py {words} --json", ok=ok)
        return rollout.parsed(out, f"{self.name}: rollout.py {args[0]}"), code


def tools():
    return {n: (HERE / n).read_bytes() for n in TOOLS}


def digest(files):
    return fi.framed(sorted(files.items()), always=True)


def package(folder, target):
    """O pacote de um destino numa pasta de distribuição, validado contra o resumo ao lado."""
    found = sorted((Path(folder) / target).glob("*.tar.gz"))
    if len(found) != 1:
        raise Refused(f"{folder}/{target} tem de ter um só pacote")
    data = found[0].read_bytes()
    try:
        sha = Path(f"{found[0]}.sha256").read_text().split()[0]
    except (OSError, IndexError):
        raise Refused(f"falta o resumo de {found[0].name}")
    if fi.sha256_bytes(data) != sha:
        raise Refused(f"{found[0].name} não coincide com o resumo")
    return {"name": found[0].name, "data": data, "sha": sha}


def flags(o):
    out = ["--agent-home"] if o.agent_home else []
    out += [w for h in sorted(set(o.harness)) for w in ("--harness", h)]
    return out + (["--service"] if o.service else [])


def write(path, value):
    fi.atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode(), 0o600)


def check(host, o, out):
    """Diagnóstico, ensaio e plano numa máquina. Só escreve na pasta temporária dela."""
    target = host.target()
    old, new = package(o.old, target), package(o.new, target)
    own = tools()
    report = {"format": 1, "kind": "fleet-machine-check", "machine": host.name, "target": target, "toolsSha256": digest(own),
              "from": old["sha"], "to": new["sha"], "flags": flags(o), "ok": False, "blockers": []}
    with host.stage({**own, "old.tar.gz": old["data"], "new.tar.gz": new["data"]}) as d:
        report["diagnosis"] = host.rollout(d, "diagnose", ok=(0, 5))[0]
        if o.rehearsed_on:
            other = rollout.load(out / f"{o.rehearsed_on}.json") or {}
            if any(other.get(k) != report[k] for k in ("target", "toolsSha256", "from", "to")) or not other["rehearsal"]["ok"]:
                raise Refused(f"{o.rehearsed_on} não tem um ensaio aprovado para o sistema e os pacotes de {host.name}")
            report["rehearsedOn"], report["rehearsal"] = o.rehearsed_on, other["rehearsal"]
            host.sh(f"cat > {d}/rehearsal.json", json.dumps(other["rehearsal"]).encode())
        else:
            # O executor de admissão pode escrever na saída. O relatório vem do ficheiro.
            host.sh(f"cd {d} && {o.via or ''} python3 -IB {d}/rollout.py rehearse --from {d}/old.tar.gz --from-sha256 {old['sha']} "
                    f"--to {d}/new.tar.gz --to-sha256 {new['sha']} --out {d}/rehearsal.json >&2", ok=(0, 5), env=host.account)
            report["rehearsal"] = rollout.parsed(host.sh(f"cat {d}/rehearsal.json")[0], f"{host.name}: ensaio")
        report["plan"] = host.rollout(d, "activate", f"{d}/new.tar.gz", "--sha256", new["sha"], "--rehearsal", f"{d}/rehearsal.json",
                                      *report["flags"], ok=(0, 3))[0]
    if report["diagnosis"]["bundleSha256"] != old["sha"]:
        report["blockers"].append("a versão ativa não é a do pacote de partida")
    if not report["rehearsal"]["ok"]:
        report["blockers"].append("o ensaio falhou: " + next((s.get("reason", s["step"]) for s in report["rehearsal"]["steps"] if not s["ok"]), "?"))
    report["blockers"] += [f"{f['part']}: {f['detail']}" for f in report["diagnosis"]["found"] if f["level"] == "problem" and f["part"] in BLOCKING]
    report["blockers"] += report["plan"]["blockers"]
    report["ok"] = not report["blockers"]
    write(out / f"{host.name}.json", report)
    return report


def approved(host, o, out):
    """O relatório de `check`, se ainda descrever esta ativação. Confirma também que a máquina responde."""
    report = rollout.load(out / f"{host.name}.json")
    if not report or not report["ok"]:
        raise Refused(f"{host.name}: sem verificação aprovada")
    new, own = package(o.new, host.target()), tools()
    if (report["to"], report["flags"], report["toolsSha256"]) != (new["sha"], flags(o), digest(own)):
        raise Refused(f"{host.name}: o pacote, as opções ou os programas mudaram depois da verificação: repete `check`")
    return report, new, own


def activate(host, o, out):
    """Ativa uma máquina já verificada e confirma-a com um diagnóstico novo."""
    report, new, own = approved(host, o, out)
    files = {**own, "new.tar.gz": new["data"], "rehearsal.json": json.dumps(report["rehearsal"]).encode()}
    with host.stage(files) as d:
        done, code = host.rollout(d, "activate", f"{d}/new.tar.gz", "--sha256", new["sha"], "--rehearsal", f"{d}/rehearsal.json",
                                  *report["flags"], *(["--apply"] if o.apply else []), ok=(0, 3))
        if code == 0 and o.apply:
            state, _ = host.rollout(d, "diagnose", ok=(0, 5))
            done["diagnosis"] = state
            bad = [f"{f['part']}: {f['detail']}" for f in state["found"] if f["level"] == "problem"]
            if bad or state["bundleSha256"] != new["sha"]:
                write(out / f"{host.name}.activate.json", done)
                raise Failed(f"{host.name}: ativa mas com divergências: {'; '.join(bad[:3])}. Corrige-as ou reverte com rollback --apply")
    if o.apply:
        write(out / f"{host.name}.activate.json", done)
    return {"machine": host.name, "ok": code == 0, **done}


def rollback(host, o, out):
    with host.stage(tools()) as d:
        done, code = host.rollout(d, "rollback", *(["--apply"] if o.apply else []), ok=(0, 3))
        if code == 0 and o.apply:
            done["diagnosis"] = host.rollout(d, "diagnose", ok=(0, 5))[0]
    return {"machine": host.name, "ok": code == 0, **done}


def diagnose(host, o, out):
    with host.stage(tools()) as d:
        state, code = host.rollout(d, "diagnose", ok=(0, 5))
    return {"machine": host.name, "ok": code == 0, **state}


def show(r):
    print(f"{'PASSOU' if r['ok'] else 'BLOQUEADA'} {r['machine']}")
    for line in (r.get("plan") or r).get("steps", []):
        print(f"  {line}")
    for b in r.get("blockers", []):
        print(f"  BLOQUEIO: {b}")
    for f in (r.get("diagnosis") or r).get("found", []):
        print(f"  {'DIVERGÊNCIA' if f['level'] == 'problem' else 'AVISO'} {f['part']}: {f['detail']}")
    for w in (r.get("plan") or r).get("warnings", []):
        print(f"  AVISO: {w}")


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # retira as pastas temporárias antes de sair
    p = argparse.ArgumentParser(prog="machines.py", description="Verificação, ativação e reversão do Fleet em várias máquinas.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, text in (("check", "diagnosticar, ensaiar e planear"), ("activate", "planear ou ativar por ordem"),
                       ("rollback", "planear ou reverter a última ativação, pela ordem inversa"), ("diagnose", "só diagnosticar")):
        s = sub.add_parser(name, help=text)
        s.add_argument("machine", nargs="+", help="NOME para esta máquina, NOME=DESTINO para SSH")
        s.add_argument("--home", help="HOME descartável já preparado, só para ensaios")
        s.add_argument("--json", action="store_true")
        if name in ("check", "activate"):
            s.add_argument("--to", dest="new", required=True, help="pasta de distribuição da candidata")
            s.add_argument("--reports", required=True, help="pasta privada com um relatório por máquina")
            s.add_argument("--agent-home", action="store_true")
            s.add_argument("--harness", action="append", choices=sorted(rollout.HARNESSES), default=[])
            s.add_argument("--service", action="store_true")
        if name == "check":
            s.add_argument("--from", dest="old", required=True, help="pasta de distribuição da versão ativa")
            s.add_argument("--via", help="comando de admissão, por exemplo '~/.agents/bin/agent-home fleet run --'")
            s.add_argument("--rehearsed-on", metavar="NOME", help="reutilizar o ensaio de outra máquina com o mesmo sistema")
        if name in ("activate", "rollback"):
            s.add_argument("--apply", action="store_true")
    o = p.parse_args(argv)
    done, code, hosts = [], 0, []
    try:
        hosts = [Host(m, o.home) for m in o.machine]
        if len({h.name for h in hosts}) != len(hosts):
            raise Refused("máquina repetida")
        out = Path(getattr(o, "reports", None) or ".").resolve()
        if getattr(o, "reports", None):
            out.mkdir(mode=0o700, parents=True, exist_ok=True)
        if o.cmd == "activate":
            for host in hosts:  # nenhuma máquina muda se outra ainda não estiver pronta
                approved(host, o, out)
        for host in reversed(hosts) if o.cmd == "rollback" else hosts:
            r = {"check": check, "activate": activate, "rollback": rollback, "diagnose": diagnose}[o.cmd](host, o, out)
            done.append(r)
            if not o.json:
                show(r)
            if not r["ok"]:
                code = 5 if o.cmd == "diagnose" else 3
                if getattr(o, "apply", False):
                    break
    except (Refused, Failed, OSError) as e:
        code = 2 if isinstance(e, Refused) else 5
        print(f"{'recusado' if code == 2 else 'falhou'}: {e}", file=sys.stderr)
        left = [r["machine"] for r in done]
        if left and getattr(o, "apply", False):
            print(f"já concluídas: {', '.join(left)}", file=sys.stderr)
    finally:
        for host in hosts:
            host.close()
    if o.json:
        print(json.dumps({"format": 1, "kind": "fleet-machines", "command": o.cmd, "machines": done, "ok": code == 0}, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
