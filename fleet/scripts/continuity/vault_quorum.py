"""Checkpoint head replicated over independent private disks. Majority or nothing.

Each member keeps one register, agreed with single-value Paxos rounds. A value
accepted by a minority is a local commit. Only a majority confirms it, and only
confirmed values are ever reported to a client. Members trust each other. Workers
only reach `vault.py serve`, which applies the same generation rules as before.
"""
import contextlib
import json
import os
from pathlib import Path
import platform
import random
import re
import sqlite3
import stat
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault
from vault import FIELDS, Refused, decode, digest, encode, private, require

FILE = "quorum.sqlite"  # Never the RC55 name: an old binary must not open it.
ZERO = [0, "", ""]
JUMP = 1_000_000
MAX_PEER = vault.MAX_WIRE + (1 << 20)
BLANK = dict(owner=1, sequence=0, sealed=0, stamp=0, sha="", origin=0, abrupt=0, claimant="",
             next=None, grant="", voided=[], prior=None, recovered=None)


# ------------------------------------------------------------------ policy

def pinned(command):
    require(type(command) is dict and set(command) == {"argv", "sha256"}, "invalid_transport")
    args = command["argv"]
    require(type(args) is list and 1 <= len(args) <= 64 and
            all(type(s) is str and 0 < len(s) <= 4096 for s in args), "invalid_transport")
    exe = Path(args[0])
    info = exe.lstat()
    require(exe.is_absolute() and exe.resolve(strict=True) == exe and stat.S_ISREG(info.st_mode)
            and info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o022
            and digest(exe.read_bytes()) == command["sha256"], "transport_not_pinned")
    return args


def settings(path):
    p = private(path)
    require(p.stat().st_size <= 256 << 10, "invalid_policy")
    q = decode(p.read_bytes())
    require(type(q) is dict and q.get("version") == 1 and not set(q) - {
        "version", "job", "threadId", "member", "directory", "peers", "timeoutSeconds", "graceSeconds"},
        "invalid_policy")
    for key in ("job", "threadId"):
        require(type(q[key]) is str and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9:_.%-]{0,191}", q[key]), "invalid_identity")
    require(type(q["peers"]) is dict and q["member"] not in q["peers"]
            and all(re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", n) for n in (q["member"], *q["peers"])), "invalid_policy")
    for key, default, top in (("timeoutSeconds", 20, 25), ("graceSeconds", 2, 25)):
        q.setdefault(key, default)
        require(type(q[key]) in (int, float) and 0 < q[key] <= top, "invalid_policy")
    return q


# ------------------------------------------------------------ one local disk

COLUMNS = ("job", "thread", "name", "disk", "cluster", "epoch", "token", "members",
           "promised", "accepted", "state", "confirmed", "retired")
JSON = {"members", "promised", "accepted", "state", "confirmed"}


@contextlib.contextmanager
def disk(q):
    path = private(vault.database(q, FILE))
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=10)) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA fullfsync=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.execute("COMMIT")


def load(q, db):
    row = db.execute("SELECT " + ",".join(COLUMNS) + " FROM member WHERE id=1").fetchone()
    require(row, "wrong_store")
    me = {k: json.loads(v) if k in JSON and v is not None else v for k, v in zip(COLUMNS, row)}
    require((me["job"], me["thread"], me["name"]) == (q["job"], q["threadId"], q["member"]), "wrong_store")
    return me


def store(db, **changes):
    db.execute("UPDATE member SET " + ",".join(k + "=?" for k in changes) + " WHERE id=1",
               [encode(v).decode() if k in JSON and v is not None else v for k, v in changes.items()])


def snapshot(q):
    with disk(q) as db:
        return load(q, db)


def payload_of(db, state):
    raw = db.execute("SELECT payload FROM member WHERE id=1").fetchone()[0]
    check(state, raw)
    return raw


def check(state, raw):
    require((state["sequence"] == 0 and raw is None and not state["sha"]) or
            (state["sequence"] > 0 and raw and digest(raw) == state["sha"]), "corrupt_checkpoint")


def noted(db, who):
    row = db.execute("SELECT n FROM seen WHERE disk=?", (who,)).fetchone()
    return row[0] if row else 0


def note(db, who, n):
    db.execute("INSERT INTO seen VALUES (?,?) ON CONFLICT(disk) DO UPDATE SET n=max(n,excluded.n)", (who, n))


def confirm(db, me, record):
    old = me["confirmed"]
    if record and (not old or [record["epoch"], record["ballot"]] > [old["epoch"], old["ballot"]]):
        store(db, confirmed=record)


def summary(state):
    return state and {"sequence": state["sequence"], "sha256": state["sha"], "owner": state["owner"],
                      "origin": state["origin"], "sealed": bool(state["sealed"])}


def view(q, me):
    path = Path(q["directory"])
    accepted, known = summary(me["state"]), me["confirmed"]
    # Without news from a majority, a member can prove its copy but not its rank.
    state = "blank" if not accepted else "confirmed" if known and (
        known["epoch"], known["ballot"]) == (me["epoch"], me["accepted"]) else "unconfirmed"
    return {"member": me["name"], "disk": me["disk"], "cluster": me["cluster"], "epoch": me["epoch"],
            "members": me["members"], "ballot": me["accepted"], "accepted": accepted, "copy": state,
            "lastConfirmed": known and {k: known[k] for k in ("sequence", "sha256")},
            "retired": me["retired"], "peers": sorted(q["peers"]),
            "place": digest(encode([platform.node(), path.stat().st_dev]))}


def handle(q, msg, payload=None):
    """One message from a trusted member, in one transaction on this disk."""
    with disk(q) as db:
        me, op = load(q, db), msg["op"]
        if op == "peek":
            return view(q, me), None
        require(msg["disk"] == me["disk"], "wrong_disk")
        if me["retired"]:
            return {"error": me["retired"]}, None
        if me["promised"][0] < msg.get("seen", 0):
            # An older image of this disk forgot promises that others relied on.
            store(db, retired="member_rolled_back")
            return {"error": "member_rolled_back"}, None
        require(not me["epoch"] or me["cluster"] == msg["cluster"], "foreign_cluster")
        if msg["epoch"] < me["epoch"]:
            return {"newer": {k: me[k] for k in ("epoch", "members", "token")}}, None
        if op == "install":
            require(me["disk"] in msg["members"].values(), "not_member")
            if msg["epoch"] > me["epoch"]:
                kept = me["state"]
                if kept and kept["next"] and kept["next"]["token"] == msg["token"]:
                    fresh = dict(accepted=ZERO, state=dict(kept, next=None))
                else:
                    db.execute("UPDATE member SET payload=NULL")
                    fresh = dict(accepted=None, state=None)
                me.update(fresh)
                store(db, cluster=msg["cluster"], epoch=msg["epoch"], members=msg["members"], token=msg["token"], **fresh)
            if msg.get("state") and not me["state"]:
                check(msg["state"], payload)
                store(db, accepted=ZERO, state=msg["state"])
                db.execute("UPDATE member SET payload=?", (payload,))
            return {"installed": True}, None
        if msg["epoch"] > me["epoch"]:
            return {"behind": True}, None
        if op == "fetch":
            require(me["state"] and me["state"]["sha"] == msg["sha"], "checkpoint_missing")
            return {"fetched": True}, payload_of(db, me["state"])
        confirm(db, me, msg.get("confirmed"))
        if op == "prepare":
            if me["promised"] >= msg["ballot"]:
                return {"preempted": me["promised"][0], "seen": noted(db, msg["ballot"][1])}, None
            store(db, promised=msg["ballot"])
            return {"accepted": me["accepted"], "state": me["state"], "seen": noted(db, msg["ballot"][1])}, None
        require(op == "accept")
        for who in msg["promises"]:
            note(db, who, msg["ballot"][0])
        if me["promised"] > msg["ballot"]:
            return {"preempted": me["promised"][0]}, None
        state = msg["state"]
        if msg["carries"]:
            check(state, payload)
            db.execute("UPDATE member SET payload=?", (payload,))
        else:
            require((me["state"] or BLANK)["sha"] == state["sha"], "checkpoint_missing")
            payload_of(db, state)
        store(db, promised=msg["ballot"], accepted=msg["ballot"], state=state)
        return {"accepted": msg["ballot"]}, None


# --------------------------------------------------------------- transport

def channel(args, data, timeout, running=None, limit=MAX_PEER):
    """Run one pinned channel. None means that the outcome is unknown."""
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(Path.home())})
    except OSError:
        return None
    if running is not None:
        running.add(proc)
    try:
        out = proc.communicate(data, timeout=max(0.01, timeout))[0]
        return (proc.returncode, out) if len(out) <= limit else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        if running is not None:
            running.discard(proc)


def frame(header, payload=None):
    return encode(dict(header, bytes=-1 if payload is None else len(payload))) + b"\n" + (payload or b"")


def unframe(data):
    head, _, body = data.partition(b"\n")
    header = decode(head)
    size = header.pop("bytes")
    require(size == -1 and not body or size == len(body))
    return header, None if size == -1 else body


def deliver(q, name, msg, payload=None, running=None):
    """Send to one member. Return None on any doubt, never a guess."""
    if name == q["member"]:
        return handle(q, msg, payload)
    if name not in q["peers"]:
        return None
    done = channel(pinned(q["peers"][name]), frame(msg, payload), q["timeoutSeconds"], running)
    if done is None or done[0] != 0:
        return None
    return unframe(done[1])


def gather(q, jobs, enough=None):
    """Run every job at once. After `enough`, wait only the grace period."""
    done, ready = {}, threading.Condition()

    def work(name, job):
        try:
            value = job()
        except Exception:
            value = None
        with ready:
            done[name] = value
            ready.notify_all()

    for item in jobs.items():
        threading.Thread(target=work, args=item, daemon=True).start()
    end = time.monotonic() + q["timeoutSeconds"] * 1.2
    with ready:
        while len(done) < len(jobs):
            if enough and enough(done):
                end, enough = min(end, time.monotonic() + q["graceSeconds"]), None
            left = end - time.monotonic()
            if left <= 0:
                break
            ready.wait(left)
        return {k: v for k, v in done.items() if v is not None}


# --------------------------------------------------------------- agreement

def majority(members):
    return len(members) // 2 + 1


def coordinate(q, step, payload=False):
    """Apply `step` to the confirmed head and confirm the result.

    `step(state)` returns (next state, new payload) and refuses by raising.
    quorum_unavailable means nothing was proposed. transport_uncertain means
    the change may still be confirmed later, by any member that kept it.
    """
    running, proposed, healed, patient, heard = set(), False, False, False, 0
    end = time.monotonic() + 2.2 * q["timeoutSeconds"]

    try:
        for attempt in range(40):
            if attempt:
                if time.monotonic() > end:
                    break
                time.sleep(random.uniform(0, min(0.5, 0.02 * 2 ** min(attempt, 6))))
            me = snapshot(q)
            require(me["epoch"], "not_initialised")
            if me["retired"]:
                raise Refused(me["retired"])
            members, need = me["members"], majority(me["members"])
            ballot = [max(me["promised"][0], heard) + 1, me["disk"], os.urandom(8).hex()]
            base = {"cluster": me["cluster"], "epoch": me["epoch"]}
            with disk(q) as db:
                seen = {n: noted(db, d) for n, d in members.items()}

            def send(name, op, raw=None, **extra):
                return deliver(q, name, dict(base, op=op, disk=members[name], seen=seen[name], **extra), raw, running)

            def ask(name):
                question = dict(ballot=ballot, confirmed=me["confirmed"])
                reply = send(name, "prepare", **question)
                if reply and reply[0].get("behind"):
                    send(name, "install", members=members, token=me["token"])
                    reply = send(name, "prepare", **question)
                return reply and reply[0]

            def promises(replies):
                return {n: r for n, r in replies.items() if r and "state" in r}

            others = {n: (lambda n=n: ask(n)) for n in members if n != q["member"]}
            replies = gather(q, others, lambda d: len(promises(d)) + 1 >= need)
            if len(promises(replies)) + 1 >= need:
                # This disk promises last and never alone. Otherwise it could erase
                # the only proof, kept by the others, that it went back in time.
                seen[q["member"]] = max([seen[q["member"]]] + [r.get("seen", 0) for r in replies.values()])
                replies[q["member"]] = ask(q["member"]) or {"error": "quorum_unavailable"}
                if replies[q["member"]].get("error"):
                    raise Refused(replies[q["member"]]["error"])
            newer = max((r["newer"] for r in replies.values() if r.get("newer")), key=lambda n: n["epoch"], default=None)
            if newer:
                advance_epoch(q, me, newer)
                continue
            given = promises(replies)
            late = [r["preempted"] for r in replies.values() if "preempted" in r]
            require(late or len(given) >= need, "quorum_unavailable")
            if len(given) < need or late and not patient:
                # A new disk starts with low ballots. Ask once more to include everyone.
                patient, heard = True, max(late)
                continue
            top = max((r["accepted"] or [-1] for r in given.values()))
            require(top != [-1], "store_unavailable")
            holders = [n for n, r in given.items() if r["accepted"] == top]
            state = given[holders[0]]["state"]

            def body():
                for name in sorted(holders, key=lambda n: n != q["member"]):
                    if not state["sequence"]:
                        return None
                    try:
                        found = send(name, "fetch", sha=state["sha"])
                        if found and found[0].get("fetched"):
                            check(state, found[1])
                            return found[1]
                    except (Refused, OSError, sqlite3.Error):
                        continue
                raise Refused("copy_unavailable")

            def propose(value, raw, fresh):
                def one(name):
                    has = not fresh and (given[name]["state"] or BLANK)["sha"] == value["sha"]
                    reply = send(name, "accept", None if has else raw, ballot=ballot, state=value, carries=not has,
                                 promises=[members[n] for n in given])
                    return reply and reply[0]
                got = gather(q, {n: (lambda n=n: one(n)) for n in given})
                acks = [n for n, r in got.items() if r.get("accepted") == ballot]
                if len(acks) >= need:
                    with disk(q) as db:
                        confirm(db, load(q, db), {"epoch": me["epoch"], "ballot": ballot,
                                                  "sequence": value["sequence"], "sha256": value["sha"]})
                clear = all(n in got and "preempted" in got[n] for n in given)
                return acks, clear

            settled = len(holders) >= need
            if not settled or len(holders) < len(given) and not healed:
                # Finish what an interrupted writer left behind before judging it.
                healed = True
                lacking = any((r["state"] or BLANK)["sha"] != state["sha"] for r in given.values())
                acks, _ = propose(state, body() if lacking else None, False)
                if len(acks) < need and not settled:
                    heard = ballot[0]
                continue
            if state["next"]:
                open_epoch(q, me, state, body(), running)
                continue
            with disk(q) as db:
                confirm(db, load(q, db), {"epoch": me["epoch"], "ballot": top,
                                          "sequence": state["sequence"], "sha256": state["sha"]})
            value, raw = step(state)
            if value is state:
                raw = body() if payload else None
                return state, raw, dict(copies=len(holders), epoch=me["epoch"], members=members)
            fresh = raw is not None
            if not fresh and any((r["state"] or BLANK)["sha"] != value["sha"] for r in given.values()):
                raw = body()
            acks, clear = propose(value, raw, fresh)
            if len(acks) >= need:
                return value, raw, dict(copies=len(acks), epoch=me["epoch"], members=members)
            proposed = proposed or not clear
            heard = ballot[0]
        raise Refused("quorum_unavailable")
    except (Refused, OSError, sqlite3.Error):
        if proposed:
            # Even a refusal may be judging this very change after it won.
            raise Refused("transport_uncertain") from None
        raise
    finally:
        for proc in list(running):
            with contextlib.suppress(OSError):
                proc.kill()


def advance_epoch(q, me, newer):
    if me["disk"] not in newer["members"].values():
        with disk(q) as db:
            store(db, retired="member_retired")
        raise Refused("member_retired")
    handle(q, dict(newer, op="install", cluster=me["cluster"], disk=me["disk"]))


def open_epoch(q, me, closed, raw, running):
    """A closed head is final. Its successor starts from exactly that head."""
    after = closed["next"]
    msg = {"op": "install", "cluster": me["cluster"], "epoch": me["epoch"] + 1, "members": after["members"],
           "token": after["token"], "state": dict(closed, next=None)}
    jobs = {n: (lambda n=n, d=d: deliver(q, n, dict(msg, disk=d), raw, running)) for n, d in after["members"].items()}
    got = [n for n, r in gather(q, jobs).items() if r[0].get("installed") or "newer" in r[0]]
    require(len(got) >= majority(after["members"]), "transport_uncertain")
    if me["disk"] not in after["members"].values():
        advance_epoch(q, me, after)


# ------------------------------------------------------- the vault protocol

def exchange(cfg, req):
    claimant = vault.validate(cfg, req)
    q = settings(cfg["quorum"])
    require((q["job"], q["threadId"], q["directory"]) == (cfg["job"], cfg["threadId"], cfg["directory"]), "invalid_policy")
    op, gen = req["op"], cfg["generation"]
    sent = digest(encode(req["bundle"])) if op in ("save", "handoff") else ""

    def granted(state):
        grant = cfg.get("grant")
        return not state["grant"] or type(grant) is str and digest(grant.encode()) == state["grant"]

    def step(state):
        head = {k: state[k] for k in FIELDS}
        if sent and state["prior"] == [req["sequence"], req["sha256"]] and (
                head["sha"], head["origin"], bool(head["sealed"])) == (sent, gen, op == "handoff"):
            # The same write, already confirmed. A lost reply is safe to repeat.
            vault.admit(cfg, op, claimant, head)
            return state, None
        if op == "claim" and gen != head["owner"]:
            require(claimant not in state["voided"], "generation_fenced")
            require(granted(state), "source_not_fenced")
        new, raw = vault.advance(cfg, req, claimant, head)
        if new == head:
            return state, None
        # A dispatched tool may still commit. Never seal or replace its holder
        # until the destination has confirmed the exact request.
        if op in ("handoff", "claim"):
            require(not state.get("effectPending"), "effect_unconfirmed")
        if raw is not None:
            return dict(state, **new, prior=[head["sequence"], head["sha"]]), raw
        if state["grant"]:
            new["abrupt"] = 1
        updated = dict(state, **new, grant="")
        updated.pop("effectsRevoked", None)
        return updated, None

    state, raw, seen = coordinate(q, step, payload=op == "read")
    reply = vault.answer(cfg, state)
    reply["claimable"] = reply["claimable"] and (gen == state["owner"] or granted(state))
    if state.get("effectPending") and gen != state["owner"]:
        reply["claimable"] = False
    reply["quorum"] = {"copies": seen["copies"], "members": len(seen["members"]), "required": majority(seen["members"]),
                       "epoch": seen["epoch"], "recovered": state["recovered"]}
    if op == "read":
        reply["bundle"] = decode(raw)
    return reply


# ---------------------------------------------------------------- operator

def initialise(q):
    path = vault.database(q, FILE)
    with path.open("xb"):
        pass
    name = os.urandom(16).hex()
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE member (id INTEGER PRIMARY KEY CHECK(id=1), job TEXT, thread TEXT, name TEXT,
          disk TEXT, cluster TEXT, epoch INTEGER, token TEXT, members TEXT, promised TEXT, accepted TEXT,
          state TEXT, confirmed TEXT, retired TEXT, payload BLOB)""")
        db.execute("CREATE TABLE seen (disk TEXT PRIMARY KEY, n INTEGER)")
        db.execute("INSERT INTO member (id,job,thread,name,disk,cluster,epoch,token,members,promised) VALUES "
                   "(1,?,?,?,?,'',0,'','{}',?)", (q["job"], q["threadId"], q["member"], name, encode(ZERO).decode()))
    return {"member": q["member"], "disk": name}


def roster(words):
    members = dict(w.split("=", 1) for w in words)
    require(len(members) == len(words) and 3 <= len(members) <= 7 and len(set(members.values())) == len(members)
            and all(re.fullmatch("[a-z0-9][a-z0-9-]{0,31}", n) and re.fullmatch("[0-9a-f]{32}", d)
                    for n, d in members.items()), "invalid_members")
    return members


def peek(q, names):
    got = gather(q, {n: (lambda n=n: deliver(q, n, {"op": "peek"})) for n in names})
    return {n: r[0] for n, r in got.items() if "disk" in r[0]}


def vet(q, members, cluster=None):
    """Every new copy must answer, be empty and know how to reach the rest."""
    found = peek(q, members)
    require(set(found) == set(members), "member_unreachable")
    for name, info in found.items():
        require(info["disk"] == members[name] and info["member"] == name, "wrong_disk")
        require(not info["retired"] and (not info["epoch"] or info["cluster"] == cluster), "member_in_use")
        require(set(members) - {name} <= set(info["peers"]), "peer_not_configured")
    return {"separatePlaces": len({i["place"] for i in found.values()}) == len(members)}


def spread(q):
    """Give the opening head to every founding member. Safe to repeat."""
    with disk(q) as db:
        me = load(q, db)
        raw = payload_of(db, me["state"])
    require(me["accepted"] == ZERO and me["epoch"] == 1, "already_initialised")
    msg = {k: me[k] for k in ("cluster", "epoch", "members", "token", "state")}
    jobs = {n: (lambda n=n, d=d: deliver(q, n, dict(msg, op="install", disk=d), raw)) for n, d in me["members"].items()}
    require(sum(bool(r[0].get("installed")) for r in gather(q, jobs).values()) == len(me["members"]), "transport_uncertain")


def write_opening(db, members, state, raw, **extra):
    store(db, cluster=os.urandom(16).hex(), epoch=1, token="", members=members, accepted=ZERO, state=state, **extra)
    db.execute("UPDATE member SET payload=?", (raw,))


def found(q, members, legacy=None):
    me = snapshot(q)
    require(members.get(q["member"]) == me["disk"], "wrong_disk")
    if me["epoch"]:
        require(me["members"] == members and me["epoch"] == 1, "already_initialised")
    places = vet(q, members, me["cluster"] or None)
    if legacy:
        adopt(q, members, legacy)
    elif not me["epoch"]:
        with disk(q) as db:
            write_opening(db, members, BLANK, None)
    spread(q)
    return dict(places, founded=True, members=len(members), sequence=snapshot(q)["state"]["sequence"])


def adopt(q, members, folder):
    """Move an RC55 receiver here. Its own binary refuses the store afterwards."""
    path = private(vault.database({"directory": folder}))
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=10)) as old:
        old.execute("PRAGMA synchronous=FULL")
        old.execute("BEGIN IMMEDIATE")
        row = old.execute("SELECT job,thread,payload," + ",".join(FIELDS) + " FROM head WHERE id=1").fetchone()
        require(row and row[1] == q["threadId"], "wrong_store")
        me = snapshot(q)
        if me["epoch"] and row[0] == "moved:" + me["cluster"]:
            return
        require(row[0] == q["job"], "wrong_store")
        if me["epoch"]:  # interrupted before the old store was marked, so nobody else has it
            require(not any(i["epoch"] for i in peek(q, [n for n in members if n != q["member"]]).values()),
                    "already_initialised")
        state = dict(BLANK, **dict(zip(FIELDS, row[3:])))
        check(state, row[2])
        with disk(q) as db:
            require(not load(q, db)["epoch"] or me["accepted"] == ZERO, "already_initialised")
            write_opening(db, members, state, row[2])
        old.execute("UPDATE head SET job=? WHERE id=1", ("moved:" + snapshot(q)["cluster"],))
        old.execute("COMMIT")


def change_members(q, members):
    me = snapshot(q)
    require(members.get(q["member"]) == me["disk"], "wrong_disk")
    places = vet(q, members, me["cluster"])

    def step(state):
        if snapshot(q)["members"] == members:
            return state, None
        return dict(state, next={"members": members, "token": os.urandom(16).hex()}), None

    try:
        coordinate(q, step)
        state, _, seen = coordinate(q, step)  # opens the successor and proves it answers
    except Refused as why:
        raise Refused("transport_uncertain" if str(why) == "quorum_unavailable" else str(why)) from None
    require(seen["members"] == members, "transport_uncertain")
    return dict(places, members=len(members), copies=seen["copies"], epoch=seen["epoch"], sequence=state["sequence"])


def reissue(q, generation):
    """Void a substitute that took the thread and died before its first save."""
    grant = os.urandom(32).hex()

    def step(state):
        if state["grant"] == digest(grant.encode()):
            return state, None
        require(not state.get("effectPending"), "effect_unconfirmed")
        require(state["sequence"] > 0 and state["origin"] == generation - 1, "already_active")
        require(state["owner"] == generation or state["grant"], "source_not_fenced")
        voided = state["voided"] + [state["claimant"]] * (state["owner"] == generation)
        return dict(state, owner=generation - 1, claimant="", sealed=1, voided=voided,
                    grant=digest(grant.encode())), None

    state, _, seen = coordinate(q, step)
    return {"grant": grant, "generation": generation, "sequence": state["sequence"], "sha256": state["sha"],
            "copies": seen["copies"]}


def recover(q, members, sequence, sha, fenced, accept_loss):
    """Last resort after losing the majority. The operator answers for the fence.

    The survivor may be behind, so the sequence leaves the old range, the head
    is sealed and only the holder of a new grant can claim it.
    """
    me = snapshot(q)
    state, last = me["state"], me["confirmed"]
    require(state and not me["retired"], "store_unavailable")
    require(not state.get("effectPending"), "effect_unconfirmed")
    require(members.get(q["member"]) == me["disk"], "wrong_disk")
    require(state["sequence"] > 0 and (state["sequence"], state["sha"]) == (sequence, sha), "checkpoint_changed")
    require(fenced >= state["owner"], "source_not_fenced")
    # A change of members may have opened elsewhere without this disk hearing of it.
    known = dict((state["next"] or {"members": {}})["members"], **me["members"])
    there = {n: i for n, i in peek(q, [n for n in known if n != q["member"]]).items() if i["disk"] == known[n]}
    rest = list(there.values())
    require(len(set(there) & set(me["members"])) + 1 < majority(me["members"]), "quorum_available")
    require(all([i["epoch"], i["ballot"] or [-1]] <= [me["epoch"], me["accepted"]] for i in rest), "newer_copy_exists")
    behind = bool(last) and last["sequence"] > sequence
    require(accept_loss or not behind, "confirmed_copy_lost")
    places = vet(q, members, me["cluster"])
    others = peek(q, [n for n in members if n != q["member"]])
    require(not any(i["epoch"] for i in others.values()), "member_in_use")
    grant = os.urandom(32).hex()
    top = max(sequence, last["sequence"] if last else 0)
    opening = dict(state, sequence=(top // JUMP + 1) * JUMP, owner=state["origin"], sealed=1, claimant="", next=None,
                   voided=state["voided"] + [state["claimant"]] * bool(state["claimant"]), prior=None,
                   grant=digest(grant.encode()),
                   recovered={"sequence": sequence, "knownLoss": behind, "fencedThrough": fenced})
    with disk(q) as db:
        now = load(q, db)
        require((now["epoch"], now["accepted"], now["cluster"]) == (me["epoch"], me["accepted"], me["cluster"]),
                "checkpoint_changed")
        write_opening(db, members, opening, payload_of(db, state), confirmed=None)
    result = dict(places, grant=grant, generation=state["origin"] + 1, sequence=opening["sequence"],
                  sha256=sha, recoveredFrom=sequence, knownLoss=behind, spread=True)
    try:
        spread(q)
    except Refused:
        result["spread"] = False  # the grant already counts: repeat `found` with this roster
    return result


def health(q):
    """Read through the majority. This also refreshes any member that lags."""
    out = {"protection": "unreachable", "member": q["member"]}
    try:
        state, _, seen = coordinate(q, lambda s: (s, None))
    except Refused as why:
        out.update(protection="superseded" if str(why) == "member_retired" else "unreachable", reason=str(why))
        return out
    members = seen["members"]
    there = peek(q, members)
    alive = {n for n, i in there.items() if i["disk"] == members[n] and not i["retired"]}
    out.update(summary(state), epoch=seen["epoch"], members=len(members), required=majority(members),
               copies=seen["copies"], absent=sorted(set(members) - alive), awaitingGrant=bool(state["grant"]),
               recovered=state["recovered"], separatePlaces=len({i["place"] for i in there.values()}) == len(members),
               protection="confirmed" if seen["copies"] == len(members) == len(alive) else "reduced")
    return out


def main():
    os.umask(0o077)
    action, args = (sys.argv + ["", ""])[1], sys.argv[3:]
    try:
        require(len(sys.argv) >= 3)
        q = settings(sys.argv[2])
        if action == "peer":
            require(not args)
            data = sys.stdin.buffer.read(MAX_PEER + 1)
            require(len(data) <= MAX_PEER, "checkpoint_too_large")
            try:
                reply, raw = handle(q, *unframe(data))
            except Refused as why:
                reply, raw = {"error": str(why)}, None
            sys.stdout.buffer.write(frame(reply, raw))
            return 0
        if action == "found":
            legacy = args.pop() if len(args) > 1 and args[-2] == "--from" else None
            reply = found(q, roster(args[:-1] if legacy else args), legacy)
        elif action == "members":
            reply = change_members(q, roster(args))
        elif action == "reissue":
            require(len(args) == 1 and re.fullmatch("[0-9]{1,9}", args[0]) and int(args[0]) > 1)
            reply = reissue(q, int(args[0]))
        elif action == "recover":
            loss = "--accept-loss" in args
            args = [a for a in args if a != "--accept-loss"]
            require(len(args) > 3 and re.fullmatch("[0-9]{1,15}", args[0]) and re.fullmatch("[0-9]{1,9}", args[2]))
            reply = recover(q, roster(args[3:]), int(args[0]), args[1], int(args[2]), loss)
        else:
            require(not args and action in ("init", "inspect", "health"))
            reply = {"init": initialise, "inspect": lambda q: view(q, snapshot(q)), "health": health}[action](q)
        print(json.dumps(dict(reply, version=1, status="ok"), sort_keys=True))
        return 3 if reply.get("protection", "confirmed") != "confirmed" else 0
    except Exception as exc:
        why = str(exc) if isinstance(exc, Refused) else "vault_unavailable"
        unsure = why == "transport_uncertain"
        print(json.dumps({"version": 1, "status": "uncertain" if unsure else "blocked", "reason": why}))
        return 5 if unsure else 3


if __name__ == "__main__":
    sys.modules["vault_quorum"] = sys.modules[__name__]
    sys.exit(main())
