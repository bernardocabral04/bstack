#!/usr/bin/env python3
"""Instala no Claude e no Codex o plugin `fleet` da versão ativa, sem escrever no clone do Agent Home.

O catálogo do Agent Home declara a skill como origem `linked` e chega às máquinas pelo Git. Este programa trata
só da cópia nativa dos dois clientes, depois de essa revisão estar aplicada. `status` não altera nada. Sem
--apply, `install` e `remove` só mostram o plano. Ver tests/cloud/rc61/agent/README.md. Só usa a biblioteca padrão.
"""

import argparse
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = ("clients.py", "rollout.py", "fleet_install.py")


def module(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    found = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(found)
    return found


rollout = module("rollout")
fi, Refused, Failed, need = rollout.fi, rollout.Refused, rollout.Failed, rollout.need


def catalog(m, layout):
    """Bloqueios do Agent Home: a declaração tem de vir de uma revisão publicada e já aplicada."""
    if not (m.agents / "bin/agent-home").is_file():
        return ["sem Agent Home nesta conta"]
    git = ["git", "--no-optional-locks", "-C", m.agents]
    dirty = rollout.call([*git, "status", "--porcelain", "--untracked-files=normal"])
    ahead = rollout.call([*git, "rev-list", "--count", "@{upstream}..HEAD"])
    need(dirty.returncode == 0, f"git status no Agent Home: {rollout.said(dirty)}")
    out = ["o clone do Agent Home tem alterações locais"] if dirty.stdout.strip() else []
    if ahead.returncode or ahead.stdout.strip() != "0":
        out.append("o clone do Agent Home tem commits por publicar ou não tem upstream")
    row = m.agent_home()
    if row is None:
        return [*out, "o catálogo aplicado não declara o plugin fleet: publica-o e atualiza este clone"]
    wanted = {f"{rollout.PLUGIN}:{s}" for s in layout["skills"]}
    if row.get("source") != "linked" or not row.get("available") or row.get("scope") != "global" or set(row["skills"]) != wanted:
        out.append("o Agent Home não mostra as skills da versão ativa na seleção global")
    if fi.read_link(m.agents / "capabilities/plugins" / rollout.PLUGIN / "skills") != str(m.lay.current / layout["root"]):
        out.append("falta a ligação às skills da versão ativa: corre ~/.agents/bin/prepare-sync --apply")
    return out


def client(m, name, layout):
    """Estado da cópia de um cliente: absent, unsupported, missing, disabled, stale ou current."""
    have = m.harness(name)
    if not have:
        return "unsupported" if name not in layout["harnesses"] else "missing" if shutil.which(name) else "absent"
    if not have["enabled"]:
        return "disabled"
    active = m.active()
    same = have["copy"] and rollout.skills_digest(have["copy"]) == rollout.skills_digest(active / layout["root"])
    return "current" if same and have["source"] and os.path.realpath(have["source"]) == str(active) else "stale"


def inspect(m):
    active = m.active()
    if active is None:
        raise Refused("não há uma versão ativa do Fleet")
    layout = m.skills(active)
    if layout is None:
        raise Refused(f"{active.name} não inclui skills")
    blockers = catalog(m, layout)
    last = m.last()
    if last and last["status"] != "active":
        blockers.append(f"ativação {last['id']} por concluir: usa rollout.py rollback --apply")
    try:
        m.agent()
    except Failed as e:
        blockers.append(str(e))
    states = {name: client(m, name, layout) for name in rollout.HARNESSES}
    return layout, {"version": active.name, "clients": states, "blockers": blockers, "warnings": []}


def journal(m):
    return m.lay.prefix / "clients.json"


def owned(m):
    return (rollout.load(journal(m)) or {}).get("installed", [])


def record(m, names):
    if names:
        fi.atomic_write(journal(m), (json.dumps({"format": 1, "installed": sorted(names)}) + "\n").encode(), 0o600)
    else:
        journal(m).unlink(missing_ok=True)


def menu(m):
    """O menu do T3 lê um índice próprio, que só o Agent Home atualiza."""
    r = rollout.call([m.agents / "bin/agent-home", "install", "--check"], cwd=m.home)
    return [] if r.returncode == 0 else [f"agent-home install --check: {rollout.said(r)}"]


def install(m, names, apply):
    layout, out = inspect(m)
    wrong = [n for n in names if out["clients"][n] in ("absent", "unsupported")]
    out["blockers"] += [f"{n}: cliente fora do PATH ou sem plugin neste pacote" for n in wrong]
    out["warnings"] += [f"{n}: plugin desativado no cliente, fica como está" for n in names if out["clients"][n] == "disabled"]
    todo = [n for n in names if out["clients"][n] in ("missing", "stale")]
    out["steps"] = [f"{n}: {'instalar' if out['clients'][n] == 'missing' else 'renovar'}" for n in todo]
    if out["blockers"] or not apply:
        return out
    fresh = []
    try:
        for name in todo:
            if out["clients"][name] == "missing":
                fresh.append(name)
                record(m, {*owned(m), name})  # antes do efeito, para `remove` o encontrar após uma interrupção
            m.harness_remove(name)
            m.harness_add(name)
            rollout.checkpoint("client")
            need(client(m, name, layout) == "current", f"o {name} não ficou com as skills da versão ativa")
        # Os clientes não podem ter tocado no clone que recebe as atualizações.
        after = catalog(m, layout)
        need(not after, "; ".join(after))
    except (Failed, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        for name in fresh:
            m.harness_remove(name)
        record(m, set(owned(m)) - set(fresh))
        left = ", ".join(f"{n} {client(m, n, layout)}" for n in todo)
        raise Failed(f"{e}. Retirei os plugins instalados agora: {left}")
    out["clients"] = {n: client(m, n, layout) for n in rollout.HARNESSES}
    out["warnings"] += menu(m)
    return out


def remove(m, names, apply):
    """Retira só o que `install` acrescentou. Não depende do estado do Agent Home, para servir também após uma falha."""
    mine = [n for n in names if n in owned(m)]
    out = {"version": m.active() and m.active().name, "blockers": [], "steps": [f"{n}: retirar" for n in mine],
           "warnings": [f"{n}: não foi instalado por este programa, fica como está" for n in names if n not in mine and m.harness(n)]}
    if apply:
        for name in mine:
            m.harness_remove(name)
            need(not m.harness(name), f"o {name} ainda tem o plugin")
            record(m, set(owned(m)) - {name})
        out["warnings"] += menu(m) if mine else []
    return out


def here(o):
    m = rollout.Machine()
    if o.cmd == "status":
        out = inspect(m)[1]
        out["warnings"] += menu(m)
        done = not out["blockers"] and all(out["clients"][n] == "current" for n in o.harness)
        return out, 0 if done else 5
    with m.lock():
        out = {"install": install, "remove": remove}[o.cmd](m, o.harness, o.apply)
    return out, 3 if out["blockers"] else 0


def there(name, o):
    """Leva os programas para uma pasta temporária da máquina e corre-os lá."""
    machines = module("machines")
    host = machines.Host(name, o.home)
    words = ["here", o.cmd, *(w for h in o.harness for w in ("--harness", h)), *(["--apply"] if getattr(o, "apply", False) else [])]
    try:
        with host.stage({n: (HERE / n).read_bytes() for n in TOOLS}) as folder:
            text, code = host.sh(f"cd {folder} && python3 -IB clients.py {shlex.join(words)}", ok=(0, 2, 3, 5))
        return {"machine": host.name, "ok": code == 0, **rollout.parsed(text, host.name)}, code
    finally:
        host.close()


def show(r):
    print(f"{'PASSOU' if r['ok'] else 'POR RESOLVER'} {r['machine']} {r.get('version') or ''}".rstrip())
    for name, state in r.get("clients", {}).items():
        print(f"  {name}: {state}")
    for title, key in (("PASSO", "steps"), ("BLOQUEIO", "blockers"), ("AVISO", "warnings")):
        for line in r.get(key, []):
            print(f"  {title} {line}")


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    argv = list(sys.argv[1:] if argv is None else argv)
    local = argv[:1] == ["here"]
    p = argparse.ArgumentParser(prog="clients.py", description="Plugin nativo do Fleet no Claude e no Codex.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, text in (("status", "comparar com a versão ativa"), ("install", "planear ou instalar"), ("remove", "planear ou retirar")):
        s = sub.add_parser(name, help=text)
        if not local:
            s.add_argument("machine", nargs="+", help="NOME para esta máquina, NOME=DESTINO para SSH")
            s.add_argument("--home", help="HOME descartável já preparado, só para ensaios")
            s.add_argument("--json", action="store_true")
        s.add_argument("--harness", action="append", choices=sorted(rollout.HARNESSES))
        if name != "status":
            s.add_argument("--apply", action="store_true")
    o = p.parse_args(argv[1:] if local else argv)
    o.harness = o.harness or list(rollout.HARNESSES)
    if local:
        try:
            out, code = here(o)
        except (Refused, Failed, fi.Conflict, OSError) as e:
            out, code = {"blockers": [fi.public(e)]}, 2 if isinstance(e, Refused) else 5
        print(json.dumps(out, ensure_ascii=False))
        return code
    done, worst = [], 0
    for name in o.machine:
        try:
            r, code = there(name, o)
        except (Refused, Failed, OSError) as e:
            r, code = {"machine": name.partition("=")[0], "ok": False, "blockers": [str(e)]}, 2 if isinstance(e, Refused) else 5
        done.append(r)
        worst = worst or code
        if not o.json:
            show(r)
        if code and getattr(o, "apply", False):
            break  # a máquina seguinte só muda se esta tiver ficado bem
    if o.json:
        print(json.dumps({"format": 1, "kind": "fleet-clients", "command": o.cmd, "ok": not worst, "machines": done}, indent=2, ensure_ascii=False))
    return worst


if __name__ == "__main__":
    sys.exit(main())
