#!/usr/bin/env -S python3 -IB
"""Relay between the observer and VMs that only make outgoing HTTPS requests.

  relay.py FOLDER init ORIGIN [--laboratory]   one private folder per stable destination
  relay.py FOLDER serve --port PORT            /availability, on 127.0.0.1 only
  relay.py FOLDER OPERATION                    JSON on stdin, one JSON line on stdout

An HTTPS front publishes the stable name and forwards /availability. There is no
administration over HTTP. The relay holds a channel key per generation. It cannot sign
a receipt, starts no session and calls no provider. Needs guest.py beside it, and
destination_host.py to answer `place`.
See docs/availability.md.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import select
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also under python3 -I
sys.dont_write_bytecode = True
from guest import LOCAL, STABLE, WAIT, private, seal, sealed  # noqa: E402

HERE = Path(__file__).resolve().parent
HEX = re.compile(r"[a-f0-9]{64}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
LIFE = 48 * 3600  # longest channel, in seconds. It can only carry the fixed Git job.
ENROLL = 24 * 3600  # longest wait between the launch command and the first contact
LOOKBACK = 600  # an unanswered challenge is only asked about, never run, for this long
BODY = 1 << 15
THREADS = 64
VARIANTS = 2  # enough to prove a conflict

SCHEMA = """
CREATE TABLE destination (origin TEXT, instance TEXT, laboratory INTEGER);
CREATE TABLE generations (name TEXT, generation INTEGER, state TEXT, ticket TEXT, until REAL,
  enrolment TEXT, key TEXT, count INTEGER DEFAULT 0, polled REAL, PRIMARY KEY (name, generation));
CREATE TABLE jobs (trial TEXT, idx INTEGER, challenge TEXT, workers TEXT, expires REAL,
  PRIMARY KEY (trial, idx));
CREATE TABLE answers (trial TEXT, idx INTEGER, name TEXT, generation INTEGER, status TEXT,
  mac TEXT, receipt TEXT, PRIMARY KEY (trial, idx, name, generation, mac));
"""


class Refused(Exception):
    pass


def need(ok, reason):
    if not ok:
        raise Refused(reason)


def generation(q):
    need(isinstance(q.get("name"), str) and NAME.fullmatch(q["name"]), "request_invalid")
    need(type(q.get("generation")) is int and 0 < q["generation"] <= 1_000_000, "request_invalid")
    return q["name"], q["generation"]


def seconds(value, limit):
    need(type(value) in (int, float) and 0 < value <= limit, "request_invalid")
    return value


def slot(q):
    need(isinstance(q.get("trial"), str) and re.fullmatch("[a-f0-9]{16}", q["trial"]), "request_invalid")
    need(type(q.get("index")) is int and 0 <= q["index"] < 100000, "request_invalid")
    return q["trial"], q["index"]


class Relay:
    def __init__(self, folder):
        self.file = private(Path(folder)) / "relay.sqlite"
        need(self.file.is_file() and not self.file.is_symlink(), "state_missing")
        with self.db() as db:
            row = db.execute("SELECT * FROM destination").fetchone()
        self.origin, self.instance, self.laboratory = row["origin"], row["instance"], bool(row["laboratory"])

    @staticmethod
    def create(folder, origin, laboratory):
        # A quick tunnel changes its name on every run, so no network policy can approve it once.
        stable = STABLE.fullmatch(origin) and not origin.endswith(".trycloudflare.com")
        need(LOCAL.fullmatch(origin) if laboratory else stable, "origin_invalid")
        folder = Path(folder)
        folder.mkdir(mode=0o700, exist_ok=True)
        need(not os.listdir(private(folder)), "state_exists")
        with contextlib.closing(sqlite3.connect(folder / "relay.sqlite")) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO destination VALUES (?,?,?)", (origin, os.urandom(16).hex(), laboratory))
        return {"origin": origin, "laboratory": laboratory}

    @contextlib.contextmanager
    def db(self, write=False):
        with contextlib.closing(
            sqlite3.connect(self.file.as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    @staticmethod
    def row(db, ident):
        return db.execute("SELECT * FROM generations WHERE name=? AND generation=?", ident).fetchone()

    @staticmethod
    def update(db, ident, **values):
        fields = ",".join(f"{k}=?" for k in values)
        db.execute(f"UPDATE generations SET {fields} WHERE name=? AND generation=?", (*values.values(), *ident))

    # Operator, on this host or over SSH

    def ticket(self, q, now):
        """Expect one enrolment. The launch command carries the ticket, this side only its digest."""
        ident = generation(q)
        need(isinstance(q.get("ticket"), str) and HEX.fullmatch(q["ticket"]), "request_invalid")
        until = now + seconds(q.get("ttl"), ENROLL)
        with self.db(write=True) as db:
            row = self.row(db, ident)
            if row:
                need(row["ticket"] == q["ticket"], "generation_exists")
                return self.shown(row, now)
            newest = db.execute("SELECT max(generation) FROM generations WHERE name=?", ident[:1]).fetchone()[0]
            need(newest is None or ident[1] > newest, "generation_stale")
            db.execute("INSERT INTO generations (name, generation, state, ticket, until) VALUES (?,?,'expected',?,?)",
                       (*ident, q["ticket"], until))  # fmt: skip
            return self.shown(self.row(db, ident), now)

    def enrolment(self, q, now):
        with self.db() as db:
            row = self.row(db, generation(q))
        return {"enrolment": json.loads(row["enrolment"]) if row and row["enrolment"] else None}

    def open(self, q, now):
        """Accept polls signed with this key. Repeating it, after a lost answer, changes nothing."""
        ident = generation(q)
        need(isinstance(q.get("key"), str) and HEX.fullmatch(q["key"]), "request_invalid")
        until = now + seconds(q.get("ttl"), LIFE)
        with self.db(write=True) as db:
            row = self.row(db, ident)
            need(row, "generation_unknown")
            need(row["state"] in ("expected", "enrolled", "open"), "generation_" + row["state"])
            if row["state"] == "open":
                need(row["key"] == q["key"], "key_mismatch")
            else:
                self.update(db, ident, state="open", key=q["key"], until=until)
            return self.shown(self.row(db, ident), now)

    def close(self, q, now):
        """Tell the VM to stop, with a signed answer to its next poll."""
        ident = generation(q)
        with self.db(write=True) as db:
            row = self.row(db, ident)
            need(row, "generation_unknown")
            if row["state"] == "open":
                self.update(db, ident, state="closing")
            elif row["state"] in ("expected", "enrolled"):
                self.update(db, ident, state="revoked")
            return self.shown(self.row(db, ident), now)

    def revoke(self, q, now):
        """Erase the key at once. The VM finds out by being refused."""
        ident = generation(q)
        with self.db(write=True) as db:
            need(self.row(db, ident), "generation_unknown")
            self.update(db, ident, state="revoked", key=None)
            return self.shown(self.row(db, ident), now)

    def status(self, q, now):
        with self.db() as db:
            rows = db.execute("SELECT * FROM generations ORDER BY name, generation").fetchall()
        return {"origin": self.origin, "instance": self.instance, "laboratory": self.laboratory,
                "generations": [self.shown(r, now) for r in rows]}  # fmt: skip

    def place(self, q, now):
        """What two relays may have in common, for an operator without a shell here. Two digests, nothing else."""
        try:
            from destination_host import computer, internet
        except ImportError:
            return {"computer": None, "internet": None}
        return {"computer": computer(), "internet": internet()}

    @staticmethod
    def shown(row, now):
        age = None if row["polled"] is None else round(now - row["polled"], 1)
        live = row["state"] in ("expected", "enrolled", "open", "closing")
        return {"name": row["name"], "generation": row["generation"], "polledAgo": age,
                # Only a poll signed by the VM leaves these two in the database.
                "stopAnswered": row["state"] in ("closed", "expired"), "enrolled": row["enrolment"] is not None,
                "state": "expired" if live and now >= row["until"] else row["state"]}  # fmt: skip

    # Observer

    def put(self, q, now):
        """One challenge per slot. The same one may arrive twice, another one may not."""
        key = slot(q)
        need(re.fullmatch("[a-f0-9]{32}", str(q.get("challenge"))) and isinstance(q.get("workers"), list),
             "request_invalid")  # fmt: skip
        expires = now + seconds(q.get("deadline"), 120)
        with self.db(write=True) as db:
            row = db.execute("SELECT challenge FROM jobs WHERE trial=? AND idx=?", key).fetchone()
            need(not row or row["challenge"] == q["challenge"], "challenge_reused")
            if not row:
                db.execute("INSERT INTO jobs VALUES (?,?,?,?,?)",
                           (*key, q["challenge"], json.dumps(q["workers"]), expires))  # fmt: skip

    def take(self, q, now):
        """What arrived so far for this slot and for the ones being looked up. Never judged here."""
        trial, index = slot(q)
        wanted = {index, *(x["index"] for x in q.get("lookup", []))}
        with self.db() as db:
            rows = db.execute("SELECT * FROM answers WHERE trial=? AND idx>=?", (trial, min(wanted))).fetchall()
            seen = db.execute("SELECT * FROM generations").fetchall()
        mine = [r for r in rows if r["idx"] in wanted]
        have = {(r["name"], r["generation"]) for r in mine if r["idx"] == index}
        asked = {(w["name"], w["generation"]) for w in q["workers"]}
        return {
            "instance": self.instance,
            "receipts": [json.loads(r["receipt"]) for r in mine if r["receipt"]],
            "notes": sorted({r["status"] for r in mine if not r["receipt"]}),
            "polled": [[r["name"], r["generation"], round(now - r["polled"], 1)]
                       for r in seen if r["polled"] and (r["name"], r["generation"]) in asked],
            "complete": bool(asked) and asked <= have,
        }  # fmt: skip

    def ask(self, q):
        """One call per slot: leave the challenge and wait here for the answers."""
        end = time.monotonic() + seconds(q.get("deadline"), 120)
        self.put(q, time.time())
        while not (got := self.take(q, time.time()))["complete"] and time.monotonic() < end:
            time.sleep(0.1)
        return got

    # VM

    def enroll(self, m, now):
        """First one wins. The same one again gets the same answer."""
        ident, text = generation(m["identity"]), json.dumps(m, sort_keys=True)
        with self.db(write=True) as db:
            row = self.row(db, ident)
            need(row and row["ticket"] == hashlib.sha256(str(m.get("ticket")).encode()).hexdigest(), "refused")
            if row["enrolment"] is None:
                need(row["state"] == "expected" and now < row["until"], "refused")
                self.update(db, ident, state="enrolled", enrolment=text)
            else:
                need(row["enrolment"] == text, "ticket_used")
        return {"enrolled": True}

    def receive(self, m, now):
        """Check one poll and keep its answers. Returns the channel key and the start of the reply."""
        ident = generation(m)
        with self.db() as db:  # strangers never take the write lock
            row = self.row(db, ident)
        need(row and row["key"] and sealed(row["key"], "vm", m), "refused")
        need(type(m.get("count")) is int and isinstance(m.get("answers"), list), "refused")
        with self.db(write=True) as db:
            row = self.row(db, ident)
            need(row["key"] and sealed(row["key"], "vm", m), "refused")  # revoked in between
            if m["count"] <= row["count"]:
                return row["key"], {"count": m["count"], "after": row["count"]}
            self.update(db, ident, count=m["count"], polled=now)
            for a in m["answers"][:8]:
                self.keep(db, ident, a)
            stop = row["state"] == "closing" or now >= row["until"]
            if stop:
                self.update(db, ident, state="closed" if row["state"] == "closing" else "expired", key=None)
        return row["key"], {"count": m["count"], "stop": stop, "jobs": []}

    @staticmethod
    def keep(db, ident, a):
        key = slot(a)
        # Only challenges that the observer left here for this generation.
        row = db.execute("SELECT workers FROM jobs WHERE trial=? AND idx=?", key).fetchone()
        if not row or not any((w["name"], w["generation"]) == ident for w in json.loads(row["workers"])):
            return
        receipt = a.get("receipt")
        text = json.dumps(receipt) if isinstance(receipt, dict) else None
        if text and (len(text) > 4096 or (receipt.get("name"), receipt.get("generation")) != ident):
            return
        count = db.execute("SELECT count(*) FROM answers WHERE trial=? AND idx=? AND name=? AND generation=?",
                           (*key, *ident)).fetchone()[0]  # fmt: skip
        if count < VARIANTS:
            mac = str(receipt.get("mac"))[:64] if text else ""
            db.execute("INSERT OR IGNORE INTO answers VALUES (?,?,?,?,?,?,?)",
                       (*key, *ident, str(a.get("status"))[:40], mac, text))  # fmt: skip

    def jobs(self, ident, now):
        """Unanswered challenges for this generation. An expired one can only be looked up."""
        with self.db() as db:
            rows = db.execute(
                "SELECT * FROM jobs j WHERE expires>? AND NOT EXISTS (SELECT 1 FROM answers a WHERE"
                " a.trial=j.trial AND a.idx=j.idx AND a.name=? AND a.generation=?) ORDER BY expires DESC LIMIT 8",
                (now - LOOKBACK, *ident),
            ).fetchall()
        found = []
        for r in rows:
            workers, left = json.loads(r["workers"]), r["expires"] - now
            if any((w["name"], w["generation"]) == ident for w in workers):
                job = {"trial": r["trial"], "index": r["idx"], "challenge": r["challenge"],
                       "workers": workers, "ttl": max(0, round(left, 3))}  # fmt: skip
                found.append(job if left > 0 else {**job, "lookup": True})
        return found

    def poll(self, m):
        key, reply = self.receive(m, time.time())
        wait = min(m["wait"], WAIT) if type(m.get("wait")) in (int, float) else 0
        end = time.monotonic() + wait
        while "after" not in reply and not reply["stop"]:
            reply["jobs"] = self.jobs(generation(m), time.time())
            if reply["jobs"] or time.monotonic() >= end:
                break
            time.sleep(0.1)
        return seal(key, "relay", reply)

    def serve(self, port):
        relay, program = self, (HERE / "guest.py").read_bytes()

        class Handler(BaseHTTPRequestHandler):
            timeout = 10
            server_version, sys_version = "fleet", ""

            def log_message(self, *_):
                pass

            def reply(self, status, data, kind="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/availability/health":
                    self.reply(200, json.dumps({"instance": relay.instance}).encode())
                elif self.path == "/availability/guest.py":
                    # Public code. The launch command pins its digest.
                    self.reply(200, program, "text/x-python")
                else:
                    self.reply(404, b"{}")

            def do_POST(self):
                try:
                    size = self.headers.get("Content-Length", "")
                    need(self.path == "/availability" and re.fullmatch("[0-9]{1,5}", size), "refused")
                    need(0 < int(size) <= BODY, "refused")
                    m = json.loads(self.rfile.read(int(size)))
                    need(isinstance(m, dict) and m.get("version") == 1, "refused")
                    kind = m.get("kind")
                    need(kind in ("enroll", "poll"), "refused")
                    status, doc = 200, relay.enroll(m, time.time()) if kind == "enroll" else relay.poll(m)
                except Refused as e:
                    status, doc = 403, {"refused": str(e)}
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    status, doc = 403, {"refused": "refused"}
                except sqlite3.Error:
                    status, doc = 503, {}
                self.reply(status, json.dumps(doc).encode())

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            slots = threading.BoundedSemaphore(THREADS)

            def process_request(self, request, address):
                if self.slots.acquire(blocking=False):
                    super().process_request(request, address)
                else:
                    self.shutdown_request(request)

            def process_request_thread(self, request, address):
                try:
                    super().process_request_thread(request, address)
                finally:
                    self.slots.release()

            def handle_error(self, request, address):
                pass  # a traceback could hold request data

        return Server(("127.0.0.1", port), Handler)


OPERATIONS = ("ticket", "enrolment", "open", "close", "revoke", "status", "place", "ask")


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("init")
    p.add_argument("origin")
    p.add_argument("--laboratory", action="store_true")
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, required=True)
    serve.add_argument("--stop-on-eof", action="store_true", help="laboratory only: exit when the test closes stdin")
    for name in OPERATIONS:
        sub.add_parser(name)
    o = ap.parse_args(argv)
    try:
        if o.action == "init":
            print(json.dumps(Relay.create(o.folder, o.origin, o.laboratory)))
            return 0
        relay = Relay(o.folder)
        if o.action == "serve":
            need(not o.stop_on_eof or relay.laboratory, "laboratory_only")
            with relay.serve(o.port) as server:
                print(json.dumps({"origin": relay.origin, "port": server.server_address[1]}), flush=True)
                with contextlib.suppress(KeyboardInterrupt):
                    if o.stop_on_eof:
                        # The test owns the only writer. Even SIGKILL closes it.
                        server.timeout = 0.5  # A client can disconnect between select and accept.
                        while True:
                            ready, _, _ = select.select([sys.stdin, server], [], [])
                            if sys.stdin in ready and not os.read(0, 1):
                                break
                            if server in ready:
                                server.handle_request()
                    else:
                        server.serve_forever()
            return 0
        q = json.loads(sys.stdin.buffer.read(BODY) or b"{}")
        need(isinstance(q, dict), "request_invalid")
        out = relay.ask(q) if o.action == "ask" else getattr(relay, o.action)(q, time.time())
        print(json.dumps(out))
        return 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    except (KeyError, TypeError, ValueError):
        print(json.dumps({"refused": "request_invalid"}))
        return 3
    except (OSError, sqlite3.Error):  # the effect is unknown
        print(json.dumps({"failed": o.action}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
