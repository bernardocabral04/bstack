"""Private, generation-bound checkpoint store. One request per invocation."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

MAX_WIRE = 48 << 20


class Refused(Exception):
    pass


def require(ok, reason="invalid_request"):
    if not ok:
        raise Refused(reason)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def decode(raw):
    def unique(pairs):
        out = dict(pairs)
        require(len(out) == len(pairs))
        return out
    return json.loads(raw, object_pairs_hook=unique)


def private(path, directory=False):
    p = Path(path)
    st = p.lstat()
    require(p.is_absolute() and p.resolve(strict=True) == p and st.st_uid == os.geteuid()
            and not st.st_mode & 0o077 and (stat.S_ISDIR(st.st_mode) if directory
            else stat.S_ISREG(st.st_mode) and st.st_nlink == 1), "unsafe_path")
    return p


def config(path):
    p = private(path)
    require(p.stat().st_size <= 256 << 10, "invalid_policy")
    doc = decode(p.read_bytes())
    require(type(doc) is dict and doc.get("version") == 1, "invalid_policy")
    for key in ("job", "threadId"):
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:_.%-]{0,191}", doc[key]), "invalid_identity")
    require(type(doc["generation"]) is int and 0 < doc["generation"] < 2**31, "invalid_generation")
    return doc


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def identity(cfg):
    return {k: cfg[k] for k in ("job", "threadId", "generation")}


def database(cfg, name="continuity.sqlite"):
    path = private(cfg["directory"], True) / name
    for suffix in ("-journal", "-wal", "-shm"):
        try:
            private(str(path) + suffix)
        except FileNotFoundError:
            # Another writer may remove its journal at any moment. A link may not.
            require(not os.path.islink(str(path) + suffix), "unsafe_path")
    return path


def quorum():
    # Optional module. A single receiver never loads it, and a package without
    # it refuses a replicated policy instead of opening another database.
    folder = str(Path(__file__).resolve().parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    try:
        import vault_quorum
    except ImportError:
        raise Refused("quorum_not_packaged") from None
    return vault_quorum


def initialise(cfg):
    require("quorum" not in cfg, "wrong_store")
    path = database(cfg)
    require(cfg["generation"] == 1, "wrong_generation")
    # Only the operator may create the authority. Missing state is never a
    # fresh start for a writer, even after losing the disk.
    with path.open("xb"):
        pass
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE head (
          id INTEGER PRIMARY KEY CHECK(id=1), job TEXT, thread TEXT, owner INTEGER,
          sequence INTEGER, sealed INTEGER, stamp INTEGER, sha TEXT, payload BLOB,
          origin INTEGER, abrupt INTEGER, claimant TEXT)""")
        db.execute("INSERT INTO head VALUES (1,?,?,1,0,0,0,'',NULL,0,0,'')", (cfg["job"], cfg["threadId"]))


FIELDS = ("owner", "sequence", "sealed", "stamp", "sha", "origin", "abrupt", "claimant")


def validate(cfg, req):
    """Check the shape of a request and return the digest of its claimant."""
    require(type(req) is dict and all(type(req.get(k)) is type(v) and req[k] == v for k, v in identity(cfg).items()),
            "identity_mismatch")
    op = req["op"]
    require(op in ("status", "read", "save", "handoff", "claim"))
    expected = {"op", *identity(cfg)}
    claimant = ""
    if cfg["generation"] > 1:
        expected.add("claimant")
        require(re.fullmatch("[0-9a-f]{64}", req["claimant"]), "invalid_claimant")
        claimant = digest(req["claimant"].encode())
    if op in ("save", "handoff", "claim"):
        expected |= {"sequence", "sha256"}
        require(type(req["sequence"]) is int and req["sequence"] >= 0)
    if op in ("save", "handoff"):
        expected.add("bundle")
    require(set(req) == expected)
    return claimant


def permitted(cfg, head):
    return bool(head["sealed"]) or type(cfg.get("fencedThrough")) is int and cfg["fencedThrough"] == head["owner"]


def admit(cfg, op, claimant, head):
    gen, owner = cfg["generation"], head["owner"]
    require(gen == owner or gen == owner + 1 and op in ("status", "read", "claim"), "generation_fenced")
    require(gen != owner or head["claimant"] == claimant, "generation_fenced")


def advance(cfg, req, claimant, head):
    """The only rules that change a head. Return the next one and a new payload."""
    op, gen, head = req["op"], cfg["generation"], dict(head)
    admit(cfg, op, claimant, head)
    if op == "read":
        require(head["sequence"] > 0, "checkpoint_missing")
    if op in ("save", "handoff", "claim"):
        require((req["sequence"], req["sha256"]) == (head["sequence"], head["sha"]), "checkpoint_changed")
    if op == "claim":
        require(head["sequence"] > 0, "checkpoint_missing")
        if gen != head["owner"]:
            # The grant for the next generation lives on the trusted receiver.
            # A dead or partitioned worker cannot certify its own fencing.
            require(permitted(cfg, head) and head["origin"] == head["owner"], "source_not_fenced")
            head.update(owner=gen, abrupt=int(not head["sealed"]), sealed=0, claimant=claimant)
        else:
            require(head["origin"] == gen - 1 and not head["sealed"], "already_active")
    if op in ("save", "handoff"):
        require(not head["sealed"], "generation_sealed")
        raw = encode(req["bundle"])
        require(len(raw) <= MAX_WIRE - 4096 and type(req["bundle"]) is dict, "checkpoint_too_large")
        require(req["bundle"]["identity"] == identity(cfg), "identity_mismatch")
        head.update(sequence=head["sequence"] + 1, sealed=int(op == "handoff"), stamp=int(time.time()),
                    sha=digest(raw), origin=gen, abrupt=0)
        return head, raw
    return head, None


def answer(cfg, head):
    gen, seq = cfg["generation"], head["sequence"]
    return dict(identity(cfg), owner=head["owner"], sequence=seq, sealed=bool(head["sealed"]), savedAt=head["stamp"],
                sha256=head["sha"], origin=head["origin"], abrupt=bool(head["abrupt"]),
                claimable=head["origin"] == gen - 1 and seq > 0 and (gen == head["owner"] or permitted(cfg, head)))


def exchange(cfg, req):
    if "quorum" in cfg:
        return quorum().exchange(cfg, req)
    claimant = validate(cfg, req)
    op = req["op"]
    path = private(database(cfg))
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE" if op not in ("status", "read") else "BEGIN")
        row = db.execute("SELECT job,thread,payload," + ",".join(FIELDS) + " FROM head WHERE id=1").fetchone()
        require(row and row[:2] == (cfg["job"], cfg["threadId"]), "wrong_store")
        raw, before = row[2], dict(zip(FIELDS, row[3:]))
        require((before["sequence"] == 0 and raw is None and not before["sha"]) or
                (before["sequence"] > 0 and raw and digest(raw) == before["sha"]), "corrupt_checkpoint")
        head, fresh = advance(cfg, req, claimant, before)
        if head != before:
            db.execute("UPDATE head SET " + ",".join(k + "=?" for k in FIELDS) + " WHERE id=1",
                       [head[k] for k in FIELDS])
        if fresh is not None:
            db.execute("UPDATE head SET payload=? WHERE id=1", (fresh,))
        result = answer(cfg, head)
        if op == "read":
            result["bundle"] = decode(raw)
    return result


def main():
    os.umask(0o077)
    try:
        require(len(sys.argv) == 3)
        cfg = config(sys.argv[2])
        if sys.argv[1] == "init":
            initialise(cfg)
            reply = {"initialised": True}
        else:
            require(sys.argv[1] == "serve")
            raw = sys.stdin.buffer.read(MAX_WIRE + 1)
            require(len(raw) <= MAX_WIRE, "checkpoint_too_large")
            reply = exchange(cfg, decode(raw))
        sys.stdout.buffer.write(encode(reply) + b"\n")
    except Exception as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, Refused) else "vault_unavailable"}))
        return 3
    return 0


if __name__ == "__main__":
    # The optional module must raise this same Refused.
    sys.modules["vault"] = sys.modules[__name__]
    sys.exit(main())
