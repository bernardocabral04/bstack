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
import re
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


def catalog(m, layout, *, diagnostic=None):
    """Bloqueios do Agent Home: a declaração tem de vir de uma revisão publicada e já aplicada."""
    if not (m.agents / "bin/agent-home").is_file():
        return ["sem Agent Home nesta conta"]
    git = ["git", "--no-optional-locks", "-C", m.agents]
    dirty = rollout.call([*git, "status", "--porcelain", "--untracked-files=normal"])
    ahead = rollout.call([*git, "rev-list", "--count", "@{upstream}..HEAD"])
    need(dirty.returncode == 0, f"git status no Agent Home: {rollout.said(dirty)}")
    out = []
    if dirty.stdout.strip():
        if diagnostic is not None and rollout.catalog_sources_clean(git):
            diagnostic.append("alterações locais fora do catálogo do Agent Home. A instalação de clientes continua bloqueada")
        else:
            out.append("o clone do Agent Home tem alterações locais")
    if ahead.returncode or ahead.stdout.strip() != "0":
        out.append("o clone do Agent Home tem commits por publicar ou não tem upstream")
    row = m.agent_home()
    if row is None:
        return [*out, "o catálogo aplicado não declara o plugin fleet: publica-o e atualiza este clone"]
    wanted = {f"{rollout.PLUGIN}:{s}" for s in layout["skills"]}
    if row.get("source") != "linked" or not row.get("available") or row.get("scope") != "global" or set(row["skills"]) != wanted:
        out.append("o Agent Home não mostra as skills da versão ativa na seleção global")
    elif not m.skills_loaded(layout):
        out.append("as skills da versão ativa não aparecem em plugins load. Confirma a lista include no catálogo publicado")
    if fi.read_link(m.agents / "capabilities/plugins" / rollout.PLUGIN / "skills") != str(m.lay.current / layout["root"]):
        out.append("falta a ligação às skills da versão ativa: corre ~/.agents/bin/prepare-sync --apply")
    return out


native, copy_digest, marketplace = rollout.native, rollout.copy_digest, rollout.marketplace


def client(m, name, layout):
    """Estado da cópia de um cliente: absent, unsupported, missing, disabled, stale ou current."""
    have = native(m, name)
    if not have:
        return "unsupported" if name not in layout["harnesses"] else "missing" if shutil.which(name) else "absent"
    if not have["enabled"]:
        return "disabled"
    active = m.active()
    digest = copy_digest(m, name, have["copy"])
    same = digest and digest == rollout.skills_digest(active / layout["root"])
    return "current" if same and have["source"] and os.path.realpath(have["source"]) == str(active) else "stale"


def inspect(m, *, read_only=False):
    active = m.active()
    if active is None:
        raise Refused("não há uma versão ativa do Fleet")
    layout = m.skills(active)
    if layout is None:
        raise Refused(f"{active.name} não inclui skills")
    warnings = []
    blockers = catalog(m, layout, diagnostic=warnings if read_only else None)
    last = m.last()
    if last and last["status"] != "active":
        blockers.append(f"ativação {last['id']} por concluir: usa rollout.py rollback --apply")
    try:
        m.agent()
    except Failed as e:
        blockers.append(str(e))
    states = {name: client(m, name, layout) for name in rollout.HARNESSES}
    return layout, {"version": active.name, "clients": states, "blockers": blockers, "warnings": warnings}


def journal(m):
    return m.lay.prefix / "clients.json"


def owners(m):
    """Só as versões recentes guardam uma prova da origem e da cópia instalada."""
    path = journal(m)
    if not os.path.lexists(path):
        return {}
    try:
        doc = json.loads(rollout.private_bytes(path), object_pairs_hook=fi.unique)
        if type(doc["format"]) is not int:
            raise ValueError
        if doc["format"] == 1 and set(doc) == {"format", "installed"}:
            names = doc["installed"]
            if not isinstance(names, list) or set(names) - set(rollout.HARNESSES) or len(names) != len(set(names)):
                raise ValueError
            return dict.fromkeys(names)  # registo antigo, sem prova de posse
        if doc["format"] != 2 or set(doc) != {"format", "copies"}:
            raise ValueError
        entries = doc["copies"]
        if not isinstance(entries, dict) or set(entries) - set(rollout.HARNESSES):
            raise ValueError
        for row in entries.values():
            if row is None:
                continue
            if (not isinstance(row, dict) or set(row) != {"phase", "version", "cache", "skills", "source"}
                    or row["phase"] not in ("adding", "installed", "removing")
                    or not fi.VERSION.fullmatch(row["cache"])
                    or not re.fullmatch(r"[A-Za-z0-9._+-]{1,96}", row["version"])
                    or not row["version"].startswith(row["cache"]+"-")
                    or not fi.HEX.fullmatch(row["skills"])
                    or row["source"] not in ("current", "version", None)
                    or row["phase"] == "installed" and not row["source"]):
                raise ValueError
        return entries
    except (ValueError, KeyError, TypeError, OSError):
        raise Refused("registo de instalação dos plugins inválido ou inseguro") from None


def owned(m):
    return sorted(owners(m))


def record(m, entries):
    if entries:
        fi.atomic_write(journal(m), (json.dumps({"format": 2, "copies": entries}, sort_keys=True) + "\n").encode(), 0o600)
    else:
        journal(m).unlink(missing_ok=True)
    rollout.sync_folder(journal(m).parent)


def intent(m, layout):
    active = m.active()
    manifest = rollout.load(active/"manifest.json")
    skills = rollout.skills_digest(active/layout["root"])
    need(manifest and fi.version_name(manifest) == active.name and fi.VERSION.fullmatch(manifest["version"])
         and active.parent == m.lay.versions and skills, "não consegui confirmar a versão das skills")
    return dict(phase="adding", version=active.name, cache=manifest["version"], skills=skills, source=None)


def match(m, name, row):
    """Confirma o catálogo, a versão e os ficheiros. Nunca lê uma cópia noutra pasta."""
    have, source = native(m, name), marketplace(m, name)
    if not have and source is None:
        return "absent"
    if not row:
        return None
    directory = m.lay.versions/row["version"]
    if source == str(directory):
        kind = "version"
    elif source == str(m.lay.current) and m.active() == directory:
        kind = "current"
    else:
        return None
    if row["source"] and row["source"] != kind:
        return None
    if not have:
        return "partial" if row["phase"] != "installed" else None
    copy = m.home/f".{name}/plugins/cache/fleet/fleet"/row["cache"]/"skills"
    if (row["phase"] == "removing" or not have["enabled"] or have["source"] != source
            or have["copy"] != copy or copy_digest(m, name, copy) != row["skills"]):
        return None
    return kind


def detach(m, name, entries):
    """Confirma cada efeito. Após uma interrupção só executa os passos em falta."""
    row = entries[name]
    have = match(m, name, row)
    need(have, f"o plugin do {name} mudou antes da remoção")
    if have != "absent":
        row["phase"] = "removing"
        if have != "partial":
            row["source"] = have
        record(m, entries)
        if have != "partial":
            m.harness_do(name, rollout.HARNESSES[name]["remove"], "fleet@fleet")
            rollout.checkpoint("removed-plugin")
        state = match(m, name, row)
        need(state in ("absent", "partial"), f"o plugin ou catálogo do {name} mudou durante a remoção")
        if state == "partial":
            m.harness_do(name, "marketplace", "remove", "fleet")
        need(match(m, name, row) == "absent", f"o {name} ainda tem o plugin ou o catálogo")
    del entries[name]
    record(m, entries)


def menu(m):
    """O menu do T3 lê um índice próprio, que só o Agent Home atualiza."""
    r = rollout.call([m.agents / "bin/agent-home", "install", "--check"], cwd=m.home)
    return [] if r.returncode == 0 else [f"agent-home install --check: {rollout.said(r)}"]


def claude_menu_matches(m):
    """O T3 lê um índice gerado. Uma cópia nativa atual não garante a mesma versão no menu."""
    path = m.home / ".local/share/agent-home/claude-catalog/installed_plugins.json"
    if not os.path.lexists(path):
        return None  # o catálogo separado não está instalado nesta conta
    if path.resolve() != path or not path.is_file():
        return False
    doc = rollout.load(path)
    if not isinstance(doc, dict) or doc.get("version") != 2 or not isinstance(doc.get("plugins"), dict):
        return False
    entries = doc["plugins"].get("fleet@fleet")
    have = m.harness("claude")
    return bool(have and have["copy"] and isinstance(entries, list) and len(entries) == 1
                and isinstance(entries[0], dict) and entries[0].get("scope") == "user"
                and entries[0].get("installPath") == str(have["copy"].parent))


def install(m, names, apply):
    layout, out = inspect(m)
    wrong = [n for n in names if out["clients"][n] in ("absent", "unsupported")]
    out["blockers"] += [f"{n}: cliente fora do PATH ou sem plugin neste pacote" for n in wrong]
    out["warnings"] += [f"{n}: plugin desativado no cliente, fica como está" for n in names if out["clients"][n] == "disabled"]
    entries = owners(m)
    todo = [n for n in names if out["clients"][n] in ("missing", "stale")]
    out["steps"] = [f"{n}: {'instalar' if out['clients'][n] == 'missing' else 'renovar'}" for n in todo]
    for name in names:
        row = entries.get(name)
        if row and row["phase"] != "installed":
            out["blockers"].append(f"{name}: instalação ou remoção interrompida, confirma o plano de remove")
        elif name in todo:
            have = match(m, name, row)
            if have not in (("absent",) if out["clients"][name] == "missing" else ("current", "version")):
                out["blockers"].append(f"{name}: plugin ou catálogo sem prova de posse, conserva a configuração existente")
    if out["blockers"] or not apply:
        return out
    fresh = []
    try:
        for name in todo:
            row = intent(m, layout)
            if out["clients"][name] == "stale":
                detach(m, name, entries)
            need(match(m, name, None) == "absent", f"{name}: o plugin ou o catálogo já existe")
            entries[name] = row
            record(m, entries)  # antes do efeito. A origem e a cópia esperadas limitam a recuperação.
            fresh.append(name)
            m.harness_add(name)
            rollout.checkpoint("client")
            source = match(m, name, row)
            need(source in ("current", "version") and client(m, name, layout) == "current",
                 f"o {name} não ficou com as skills da versão ativa")
            row.update(phase="installed", source=source)
            record(m, entries)
        # Os clientes não podem ter tocado no clone que recebe as atualizações.
        after = catalog(m, layout)
        need(not after, "; ".join(after))
    except (Failed, Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        for name in reversed(fresh):
            if match(m, name, entries[name]):
                detach(m, name, entries)
        left = ", ".join(f"{n} {client(m, n, layout)}" for n in todo)
        raise Failed(f"{e}. Estado após a tentativa de reposição: {left}")
    out["clients"] = {n: client(m, n, layout) for n in rollout.HARNESSES}
    out["warnings"] += menu(m)
    return out


def remove(m, names, apply):
    """Retira só a cópia confirmada. O Agent Home pode estar ausente após uma falha."""
    entries = owners(m)
    mine = [n for n in names if n in entries]
    out = {"version": m.active() and m.active().name, "blockers": [], "steps": [f"{n}: retirar" for n in mine],
           "warnings": [f"{n}: não foi instalado por este programa, fica como está" for n in names if n not in mine and native(m, n)]}
    for name in mine:
        if not match(m, name, entries[name]):
            why = "o registo antigo não identifica a cópia" if entries[name] is None else "o plugin ou catálogo mudou"
            out["blockers"].append(f"{name}: {why}, confirma a instalação no cliente")
    if apply and not out["blockers"]:
        for name in mine:
            detach(m, name, entries)
        out["warnings"] += menu(m) if mine else []
    return out


def here(o):
    m = rollout.Machine()
    rollout.check_profiles(m)
    if o.cmd == "status":
        out = inspect(m, read_only=True)[1]
        out["warnings"] += menu(m)
        if "claude" in o.harness and out["clients"]["claude"] == "current" and claude_menu_matches(m) is False:
            out["blockers"].append("o catálogo do T3 para Claude diverge do plugin Fleet instalado. Revê o índice no Agent Home")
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
    o.harness = list(dict.fromkeys(o.harness or rollout.HARNESSES))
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
