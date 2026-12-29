#!/usr/bin/env python3
"""Prepara e desfaz a política mínima de um gestor local, sem autorizar trabalho.

A primeira escrita associa o inventário ao gestor. A partir daí a CLI recusa a base se a política desaparecer,
por isso retirar só o ficheiro não é uma reversão. `prepare` guarda a base anterior e `undo` repõe-na, desde que
nada com efeitos tenha acontecido entretanto. Com uma política mínima criada à mão, `undo` só aceita um inventário
que nunca teve trabalho. Nenhum documento é apagado: ficam na pasta do registo.

  python3 -IB scripts/service/authority.py plan
  python3 -IB scripts/service/authority.py prepare --id daily [--apply]
  python3 -IB scripts/service/authority.py undo [--apply]

Não ativa serviços: ver fleet_service.py e docs/service.md. Só usa a biblioteca padrão.
"""

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from pathlib import Path

spec = importlib.util.spec_from_file_location("fleet_service", Path(__file__).resolve().with_name("fleet_service.py"))
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)
Refused, Conflict, Failed = fs.Refused, fs.Conflict, fs.Failed

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Só a titularidade muda sem trabalho. O resto do documento tem de voltar igual.
VOLATILE = ("leadership", "owner", "heartbeat", "version")
WITHOUT_EFFECT = ("queued", "blocked", "cancelled", "failed")


class Place:
    def __init__(self):
        self.lay = fs.Layout()
        self.db = self.lay.home / ".local/state/fleet/live/fleet.sqlite"
        self.dir = self.lay.home / ".local/state/fleet/authority"
        self.record = self.dir / "record.json"


def minimal(name, seconds):
    """Orçamento zero e nenhum perfil, fornecedor, máquina ou identidade aprovados."""
    return {"version": 1, "budgetCents": 0, "manager": {"id": name, "failoverSeconds": seconds},
            "profiles": {}, "providers": {}, "hosts": {}, "trusted": {}}


@contextlib.contextmanager
def store(path, lock=None):
    """A base do coordenador, com o mesmo bloqueio que a CLI usa. Sem `lock` só lê."""
    fs.read_private(path, "a base")
    mode = "rw" if lock else "ro"
    db = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode={mode}", uri=True, timeout=10, isolation_level=None)
    try:
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA synchronous = FULL")
        db.execute(f"BEGIN {lock}" if lock else "BEGIN")
        yield db
    except sqlite3.Error as e:
        raise Refused(f"base ocupada ou ilegível: {type(e).__name__}")
    finally:
        db.close()  # sem COMMIT, desfaz


def document(db):
    if not db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
        return None  # a CLI trata uma base sem tabela como inventário por criar
    row = db.execute("SELECT doc, sha256 FROM state WHERE id = 1").fetchone()
    if not row or hashlib.sha256(row[0]).hexdigest() != row[1]:
        raise Refused("a base não passa a verificação de integridade")
    return bytes(row[0])


def read(place):
    if not place.db.exists():
        return None
    with store(place.db) as db:
        return document(db)


def summary(doc):
    if doc is None:
        return {"present": False}
    s = json.loads(doc)
    held = s.get("leadership") or {}  # falta nas bases anteriores à reserva do gestor
    count = {}
    for op in s["operations"].values():
        count[op["status"]] = count.get(op["status"], 0) + 1
    return {"present": True, "manager": held.get("id", ""), "epoch": held.get("epoch", 0), "owner": bool(s.get("owner")),
            "machines": len(s["machines"]), "jobs": len(s.get("jobs") or {}), "links": len(s["links"]), "operations": count}


def plan(place, name, seconds):
    """O que impede ou condiciona um gestor novo neste HOME. Só lê."""
    out = {"action": "prepare", "blockers": [], "warnings": [], "policy": minimal(name, seconds)}
    block = out["blockers"].append
    if not ID.match(name) or not 3 <= seconds <= 3600:
        raise Refused("--id aceita minúsculas, algarismos e hífens e --failover vai de 3 a 3600 segundos")
    if place.lay.home != Path(os.environ["HOME"]):
        block("o HOME não pode ter ligações: a CLI recusaria a política")
    if os.path.lexists(place.lay.policy):
        block("já existe uma política: revê-a à mão, este programa nunca a altera")
    if os.path.lexists(place.record):
        block("há uma preparação anterior por desfazer: usa undo")
    sup = fs.supervisor(place.lay)
    if os.path.lexists(sup.old) or os.path.lexists(place.lay.journal):
        block("já há um serviço do gestor nesta conta")
    try:
        version = fs.active_version(place.lay)
        out["fleet"] = version["version"]
        if not fs.supports_resume(version):
            block(f"a versão {version['version']} não suporta a retoma do gestor")
    except Refused as e:
        block(str(e))
    doc = read(place)
    out["inventory"] = found = summary(doc)
    if found["present"]:
        busy = {k: v for k, v in found["operations"].items() if k in ("queued", "running", "uncertain")}
        if found["manager"]:
            block(f"o inventário já pertence ao gestor {found['manager']}")
        if found["owner"]:
            block("o inventário tem um coordenador ativo ou perdido")
        if busy:
            block(f"operações por concluir: {busy}. Resolve-as antes de entregar a fila a um gestor")
        if found["machines"] or found["operations"]:
            out["warnings"].append("inventário com histórico: a CLI anterior à reserva do gestor deixa de poder escrever nele")
    return out


def prepare(place, name, seconds):
    with fs.locked(place.lay):
        out = plan(place, name, seconds)
        if out["blockers"]:
            raise Refused("; ".join(out["blockers"]))
        policy = (json.dumps(out["policy"], indent=1) + "\n").encode()
        created = fs.make_dirs(place.dir) + fs.make_dirs(place.lay.policy.parent)
        os.chmod(place.dir, 0o700)
        doc = read(place)
        if doc is not None:
            fs.write(place.dir / "before.json", doc)
        record = {"version": 1, "status": "prepared", "at": fs.now_iso(), "manager": name, "failoverSeconds": seconds,
                  "policySha256": fs.digest(policy), "before": fs.digest(doc) if doc is not None else None, "createdDirs": created}
        fs.write_json(place.record, record)
        # Nunca substitui: outra frente pode ter criado a política depois do plano.
        try:
            fd = os.open(place.lay.policy, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            place.record.unlink()
            raise Conflict("apareceu uma política entretanto: não lhe toquei")
        with os.fdopen(fd, "wb") as f:
            f.write(policy)
            f.flush()
            os.fsync(f.fileno())
        return out


def effects(before, now):
    """O que mudou além da titularidade. Um pedido recusado antes do primeiro passo não conta."""
    old = json.loads(before) if before is not None else {}
    new = json.loads(now)
    out = [k for k in sorted(old.keys() | new.keys()) if k not in (*VOLATILE, "operations", "simulated") and (old.get(k) or {}) != (new.get(k) or {})]
    was = old.get("operations") or {}
    for key, op in new["operations"].items():
        harmless = op["step"] == 0 and not op.get("pending") and not op.get("receipt") and op["status"] in WITHOUT_EFFECT
        if op != was.get(key) and (key in was or not harmless):
            out.append(f"operação {key}")
    return out + [f"operação {key} em falta" for key in was if key not in new["operations"]]


def plan_undo(place):
    out = {"action": "undo", "blockers": [], "warnings": [], "inventory": {}}
    block = out["blockers"].append
    raw = fs.read_private(place.lay.policy, "policy.json")
    record = fs.read_json(place.record, "registo da preparação")
    if not record:
        view = fs.policy_view(place.lay)  # recusa sem política ou sem `manager`
        if fs.authorises(place.lay):
            block("a política autoriza trabalho e não foi criada por prepare: revê-a à mão")
        record = {"version": 1, "status": "prepared", "at": None, "failoverSeconds": view["failover"], "policySha256": fs.digest(raw), "before": None, "createdDirs": [str(place.lay.policy.parent)]}
        out["warnings"].append("política criada à mão: o estado de partida é um HOME sem inventário")
    if os.path.lexists(place.lay.journal):
        block("retira primeiro o serviço: fleet_service.py uninstall --apply")
    if raw is None and record["status"] != "undoing":
        block("a política já não existe: repõe-a antes de desfazer")
    elif raw is not None and fs.digest(raw) != record["policySha256"]:
        block("a política mudou depois da preparação: pode autorizar trabalho. Revê-a à mão")
    before = fs.read_private(place.dir / "before.json", "cópia da base")
    if (fs.digest(before) if before is not None else None) != record["before"]:
        block("a cópia da base não coincide com o registo")
    doc = read(place)
    out["inventory"] = summary(doc)
    if doc is not None:
        lost(doc, record, block)
        changed = effects(before, doc)
        if changed:
            block(f"há trabalho posterior que uma reposição perderia: {', '.join(changed[:5])}. Mantém a política e o inventário")
        refused = len(json.loads(doc)["operations"]) - len((json.loads(before) if before else {}).get("operations") or {})
        if refused > 0:
            out["warnings"].append(f"{refused} pedidos sem efeitos ficam só na cópia after-*.json")
    return out, record, before


def lost(doc, record, block):
    s = json.loads(doc)
    beat = fs.parse_time(s["heartbeat"]) or 0
    if s.get("owner") and time.time() - beat < 2 * record["failoverSeconds"]:
        block("ainda há um gestor titular: para-o e espera pela libertação")


def undo(place):
    with fs.locked(place.lay):
        out, record, before = plan_undo(place)
        if out["blockers"]:
            raise Refused("; ".join(out["blockers"]))
        fs.make_dirs(place.dir)
        policy = fs.read_private(place.lay.policy, "policy.json")
        if policy is not None:
            fs.write(place.dir / f"policy-{fs.digest(policy)[:12]}.json", policy)
        record["status"] = "undoing"
        fs.write_json(place.record, record)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        if place.db.exists():
            # Com a base presa, nenhuma CLI escreve entre a verificação e a reposição.
            with store(place.db, "EXCLUSIVE") as db:
                doc = document(db)
                blockers = []
                if doc is not None and doc != before:
                    lost(doc, record, blockers.append)
                    if blockers or effects(before, doc):
                        raise Conflict("o inventário mudou durante a reversão: repete undo")
                    fs.write(place.dir / f"after-{stamp}.json", doc)
                    if before is None:
                        # Apagar o ficheiro perderia em silêncio o pedido de uma CLI à espera do bloqueio.
                        db.execute("DROP TABLE state")
                        db.execute("PRAGMA application_id = 0")
                        db.execute("PRAGMA user_version = 0")
                    else:
                        db.execute("UPDATE state SET doc = ?, sha256 = ? WHERE id = 1", (before, record["before"]))
                    db.execute("COMMIT")
        place.lay.policy.unlink(missing_ok=True)
        now = read(place)
        if summary(now).get("manager"):
            raise Failed("outro processo voltou a associar o inventário: para-o e repete undo")
        os.replace(place.record, place.dir / f"undone-{stamp}.json")
        for d in reversed(record["createdDirs"]):
            with contextlib.suppress(OSError):  # uma pasta com outros ficheiros, como a do registo, fica
                os.rmdir(d)
        return out


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="authority.py", description="Política mínima e reversível de um gestor Fleet local.")
    p.add_argument("cmd", choices=("plan", "prepare", "undo"))
    p.add_argument("--id", default="daily", help="identificador do gestor. Não pode mudar enquanto o inventário existir")
    p.add_argument("--failover", type=int, default=60, metavar="SEGUNDOS")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        place = Place()
        if a.cmd == "undo":
            out = undo(place) if a.apply else plan_undo(place)[0]
        elif a.cmd == "prepare" and a.apply:
            out = prepare(place, a.id, a.failover)
        else:
            out = plan(place, a.id, a.failover)
        fs.show(out, a.json)
        return 3 if out["blockers"] else 0
    except Refused as e:
        print(f"recusado: {e}", file=sys.stderr)
        return 2
    except Conflict as e:
        print(f"conflito: {e}", file=sys.stderr)
        return 4
    except Failed as e:
        print(f"falhou: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
