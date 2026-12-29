#!/usr/bin/env -S python3 -IB
"""Authenticated receiver of the channel in the images. One private folder per stable destination.

It serves POST /poll on loopback only. A separate HTTPS front publishes the stable name.
The operator changes the state with the other commands, as the same user: `receiver.py FOLDER OPERATION`
with a JSON request on stdin and one JSON line on stdout. There is no administration over HTTP.
Needs only channel.py beside it. See docs/image-channel.md.
"""

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also under python3 -I
import channel
from channel import HEX, Refused, match, need, number

ORDER = 50_000  # life of a stop order, in milliseconds. The VM requires this exact value.
LATE = (channel.GRACE + 15) * 1000  # a stop begun at the last moment, without an order that limits it
BODY = 512
POLLS = 2000  # more than the VM can send before its own deadline
ACTIVE = 64  # generations with live keys
THREADS = 32
KEYS = {"primary": {"read", "close", "ack"}, "reserve": {"standby"}}
# The key that must have signed each message, by role. Anything else is refused.
SIGNED = {"primary": {"ready": "read", "result": "read", "closed": "ack"},
          "reserve": {"recover": "standby", "closed": "standby"}}


def clock():
    return time.time_ns() // 1_000_000


# Both functions are part of the protocol in scripts/receipt/guest42.py.
def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def tag(key, *parts):
    return hmac.digest(key.encode(), json.dumps(parts).encode(), "sha256").hex()


def signer(doc, nonce, phase, value, mac):
    """Name of the key that signed the message, or None."""
    name = SIGNED[doc["role"]].get(phase)
    key = doc["keys"].get(name)
    return name if key and hmac.compare_digest(mac, tag(key, "vm", nonce, phase, value)) else None


def last(doc):
    """When nothing else can be accepted. The keys are erased at this moment."""
    if doc["order"]:
        return doc["order"][2]
    return doc["expires"] + (LATE if doc["closing"] else 0)


def answer(doc, nonce, phase, value, now):
    """Reply to one authenticated message and update the record. None is a refusal whose update is kept."""
    order, dual = doc["order"], doc["dual"]
    live = order is not None and order[1] <= now < order[2]

    def reply(action, key, rid, extra=()):
        return [action, rid, tag(doc["keys"][key], "box", nonce, action, rid, *extra), *extra]

    if phase == "closed":
        need(doc["closing"] and (live or not dual), "refused")
        via = "primary"
        if dual:
            prefix, via = value[:128], value[128:]
            need(prefix == doc["result"] + order[3], "refused")
            need(via == "primary" or via == "secondary" and doc["recovered"], "refused")
        else:
            need(value == doc["result"], "refused")
        if not doc["closed"]:
            doc.update(closed=now, via=via)
        return reply("done", "ack" if doc["role"] == "primary" else "standby", doc["receipt"])

    need(now < doc["expires"] and not doc["closed"], "refused")
    if phase == "recover":
        rid, result = value[:64], value[64:]
        need(match(HEX, rid) and match(HEX, result), "refused")
        if not order:
            # The primary may be gone. Keep what the VM reports, so that the operator can still decide.
            need(doc["kind"] != "cancel" and doc["receipt"] in (None, rid) and doc["result"] in (None, result), "refused")
            doc.update(receipt=rid, result=result, received=True)
            return None
        need(doc["kind"] == "stop" and live and (rid, result) == (doc["receipt"], doc["result"]), "refused")
        doc["recovered"] = True
        return reply("close", "standby", rid, [order])

    if phase == "ready":
        need(value == "" and not doc["received"], "refused")
        doc["ready"] = True
        if doc["kind"] == "cancel" and doc["closing"]:
            need(live, "refused")
            return reply("cancel", "close", doc["receipt"], [order])
        if doc["kind"] == "cancel" or not doc["receipt"]:
            return reply("wait", "read", "")
        return reply("read", "read", doc["receipt"])

    need(doc["receipt"] and doc["kind"] != "cancel" and match(HEX, value) and doc["result"] in (None, value), "refused")
    doc.update(result=value, received=True)
    if not doc["closing"]:
        return reply("read", "read", doc["receipt"])
    need(live or not dual, "refused")
    return reply("close", "close", doc["receipt"], [order] if dual else ())


def cancelled(job, receipt):
    """The result that the VM computes for a generation that never worked."""
    return digest(["cancel-v1", digest(dict(job, receiptId=receipt))])


def valid_order(order):
    return (isinstance(order, list) and len(order) == 4 and match(HEX, order[0]) and match(HEX, order[3])
            and number(order[1], 1, 1 << 53) and number(order[2], 1, 1 << 53) and order[2] == order[1] + ORDER)


def fields(q, required, optional=()):
    need(isinstance(q, dict) and set(required) <= set(q) <= set(required) | set(optional), "request_invalid")


class Receiver:
    def __init__(self, folder):
        self.path = folder / "channels.sqlite"
        channel.private(folder, "state_missing")
        need(self.path.is_file() and not self.path.is_symlink(), "state_missing")
        with self.open_db() as db:
            self.origin = db.execute("SELECT origin FROM destination").fetchone()[0]

    @staticmethod
    def create(folder, origin):
        need(match(channel.ORIGIN, origin) and not origin.endswith(".trycloudflare.com"), "origin_invalid")
        with contextlib.suppress(FileExistsError):
            folder.mkdir(mode=0o700)
        channel.private(folder, "state_insecure")
        need(not os.listdir(folder), "state_exists")
        with contextlib.closing(sqlite3.connect(folder / "channels.sqlite")) as db, db:
            db.execute("CREATE TABLE destination (origin TEXT NOT NULL)")
            db.execute("INSERT INTO destination VALUES (?)", (origin,))
            db.execute("CREATE TABLE channels (name TEXT, generation INTEGER, active INTEGER, doc TEXT,"
                       " PRIMARY KEY (name, generation))")
            db.execute("CREATE TABLE seen (name TEXT, generation INTEGER, nonce TEXT,"
                       " PRIMARY KEY (name, generation, nonce))")
        return {"origin": origin}

    @contextlib.contextmanager
    def open_db(self):
        with contextlib.closing(sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10,
                                                isolation_level=None)) as db:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db

    @contextlib.contextmanager
    def change(self, now):
        """One writer at a time. The reply leaves only after the commit."""
        with self.open_db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self.sweep(db, now)
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def sweep(self, db, now):
        for (doc,) in db.execute("SELECT doc FROM channels WHERE active").fetchall():
            doc = json.loads(doc)
            if now >= last(doc):
                self.save(db, dict(doc, keys={}))

    @staticmethod
    def load(db, name, generation):
        row = db.execute("SELECT doc FROM channels WHERE name=? AND generation=?", (name, generation)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def save(db, doc):
        ident = doc["name"], doc["generation"]
        db.execute("INSERT OR REPLACE INTO channels VALUES (?,?,?,?)", (*ident, bool(doc["keys"]), json.dumps(doc)))
        if not doc["keys"]:
            db.execute("DELETE FROM seen WHERE name=? AND generation=?", ident)

    def poll(self, message, now=None):
        """The message names no generation. Its signature does: each generation has its own keys."""
        need(isinstance(message, list) and len(message) == 4 and all(isinstance(v, str) for v in message)
             and re.fullmatch("[0-9a-f]{32}", message[0]) and match(HEX, message[3]), "refused")
        with self.open_db() as db:  # strangers never take the write lock
            docs = [json.loads(d) for (d,) in db.execute("SELECT doc FROM channels WHERE active")]
        found = [d for d in docs if signer(d, *message)]
        need(len(found) == 1, "refused")
        ident = found[0]["name"], found[0]["generation"]
        now = now or clock()
        with self.change(now) as db:
            doc = self.load(db, *ident)
            need(signer(doc, *message), "refused")  # revoked or renewed in between
            used = db.execute("SELECT count(*), sum(nonce=?) FROM seen WHERE name=? AND generation=?",
                              (message[0], *ident)).fetchone()
            need(used[0] < POLLS and not used[1], "refused")
            reply = answer(doc, *message[:3], now)
            db.execute("INSERT INTO seen VALUES (?,?,?)", (*ident, message[0]))
            self.save(db, doc)
        need(reply, "refused")
        return reply

    def state(self, doc, now):
        if doc["revoked"]:
            return "revoked"
        if doc["closed"]:
            return "closed"
        if now < last(doc):
            return "open"
        return "unconfirmed" if doc["closing"] else "expired"

    def public(self, doc, now):
        """No keys and no order. Safe to print and to keep."""
        shown = ("name", "generation", "role", "ready", "receipt", "result", "received", "kind", "via", "expires")
        return dict({k: doc.get(k) for k in shown}, origin=self.origin, state=self.state(doc, now))

    def operate(self, op, q, now=None):
        now = now or clock()
        if op == "check":
            fields(q, set())
            # A preflight cannot grant a lease, sweep a key or acknowledge a message.
            with self.open_db() as db:
                used = db.execute("SELECT count(*) FROM channels WHERE active").fetchone()[0]
            return {"version": 1, "origin": self.origin, "free": max(0, ACTIVE - used)}
        with self.change(now) as db:
            if op == "open":
                doc, result = self.op_open(db, q, now), None
            else:
                extra = {"ask": ({"receipt"}, {"result"}), "fence": ({"receipt"}, ()), "close": ((), {"order"}),
                         "decide": ({"kind", "receipt"}, {"result"})}.get(op, ((), ()))
                fields(q, {"name", "generation", *extra[0]}, extra[1])
                need(match(channel.NAME, q["name"]) and number(q["generation"], 1, 1_000_000), "request_invalid")
                need(all(match(HEX, q[k]) for k in ("receipt", "result") if k in q), "request_invalid")
                doc = self.load(db, q["name"], q["generation"])
                if op == "revoke":
                    doc, result = self.op_revoke(q, doc), None
                else:
                    need(doc, "generation_unknown")
                    if op != "status":
                        need(not doc["revoked"], "generation_revoked")
                        need(not doc["closed"], "generation_closed")
                        need(now < last(doc) and now < doc["expires"], "generation_expired")
                    result = getattr(self, "op_" + op)(doc, q, now)
            self.save(db, doc)
        return dict(self.public(doc, now), **(result or {}))

    def op_open(self, db, q, now):
        """Accept the keys of one signed configuration. A renewal replaces the earlier ones."""
        fields(q, {"job", "url", "standby", "expires", "keys"})
        job, keys = q["job"], q["keys"]
        channel.check_job(job)
        need(q["url"] != q["standby"] and self.origin in (q["url"], q["standby"]), "destination_denied")
        role = "primary" if q["url"] == self.origin else "reserve"
        need(isinstance(keys, dict) and set(keys) == KEYS[role] and all(match(HEX, v) for v in keys.values())
             and len(set(keys.values())) == len(keys), "keys_invalid")
        need(number(q["expires"], now + 1, now + channel.WINDOW + channel.SKEW), "expiry_invalid")
        ident = job["name"], job["generation"]
        newest = db.execute("SELECT max(generation) FROM channels WHERE name=?", ident[:1]).fetchone()[0]
        need(newest is None or ident[1] >= newest, "generation_stale")
        old = self.load(db, *ident)
        doc = {"name": ident[0], "generation": ident[1], "job": job, "role": role, "dual": bool(q["standby"]),
               "expires": q["expires"], "keys": keys, "receipt": None, "result": None, "kind": None, "ready": False,
               "received": False, "recovered": False, "closing": False, "order": None, "closed": None, "via": None,
               "revoked": False}
        if old:
            need(not old["revoked"], "generation_revoked")
            need(not old["closed"], "generation_closed")
            need(old["job"] == job, "identity_mismatch")
            if all(old[k] == doc[k] for k in ("role", "dual", "expires", "keys")):
                return old  # the same request again: its answer was lost
            need(not old["closing"] or now >= last(old), "stop_in_progress")
            # A renewal can finish what was decided, never change it.
            doc.update({k: old[k] for k in ("receipt", "result", "kind")})
            db.execute("DELETE FROM seen WHERE name=? AND generation=?", ident)
        active = db.execute("SELECT count(*) FROM channels WHERE active AND NOT (name=? AND generation=?)", ident)
        need(active.fetchone()[0] < ACTIVE, "capacity")
        return doc

    @staticmethod
    def op_revoke(q, doc):
        """Exactly this generation, even one that never arrived here. A newer one is not affected."""
        doc = doc or {"name": q["name"], "generation": q["generation"], "closing": False, "order": None, "closed": None}
        return dict(doc, keys={}, revoked=not doc["closed"])

    def op_status(self, doc, q, now):
        return None

    def op_ask(self, doc, q, now):
        need(doc["role"] == "primary", "role_mismatch")
        need(doc["kind"] != "cancel", "generation_cancelled")
        need(doc["receipt"] in (None, q["receipt"]), "work_mismatch")
        need("result" not in q or doc["result"] in (None, q["result"]), "result_mismatch")
        doc.update(receipt=q["receipt"], result=q.get("result", doc["result"]))

    def op_fence(self, doc, q, now):
        """First step of a cancellation. From here on, this generation cannot be asked for work."""
        need(doc["role"] == "primary" and doc["dual"], "role_mismatch")
        need(doc["receipt"] is None or (doc["kind"], doc["receipt"]) == ("cancel", q["receipt"]), "work_requested")
        doc.update(kind="cancel", receipt=q["receipt"], result=cancelled(doc["job"], q["receipt"]))

    def op_decide(self, doc, q, now):
        """Only the reserve signs an order. The same decision always returns the same order."""
        need(doc["role"] == "reserve", "role_mismatch")
        kind, rid = q["kind"], q["receipt"]
        need(kind in ("stop", "cancel") and ("result" in q) == (kind == "stop"), "request_invalid")
        result = q["result"] if kind == "stop" else cancelled(doc["job"], rid)
        need(doc["kind"] in (None, kind) and doc["receipt"] in (None, rid), "decision_mismatch")
        need(doc["result"] in (None, result), "result_mismatch")
        if not doc["order"]:
            proof = digest({"kind": kind, "job": doc["job"], "receiptId": rid, "result": result})
            limits = [proof, now, now + ORDER]
            sign = tag(doc["keys"]["standby"], kind + "-v1", doc["job"]["requestId"], rid, result, *limits)
            doc.update(kind=kind, receipt=rid, result=result, closing=True, order=[*limits, sign])
        return {"order": doc["order"]}

    def op_close(self, doc, q, now):
        """Deliver the decision through the primary. It cannot sign the order, only repeat it."""
        need(doc["role"] == "primary", "role_mismatch")
        need(doc["kind"] == "cancel" or doc["received"], "result_missing")
        order = q.get("order")
        need(valid_order(order) and order[1] <= now + channel.SKEW and now < order[2] if doc["dual"] else order is None,
             "order_invalid")
        need(doc["order"] in (None, order), "decision_mismatch")
        doc.update(kind=doc["kind"] or "stop", closing=True, order=order)

    def serve(self, port):
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 4
            server_version, sys_version = "fleet", ""

            def log_message(self, *_):
                pass

            def do_POST(self):
                try:
                    need(self.path == "/poll" and not self.headers.get("Transfer-Encoding"), "refused")
                    size = self.headers.get("Content-Length", "")
                    need(re.fullmatch("[0-9]{1,3}", size) and 0 < int(size) <= BODY, "refused")
                    status, reply = 200, receiver.poll(json.loads(self.rfile.read(int(size))))
                except (Refused, ValueError, RecursionError):
                    status, reply = 403, []
                except sqlite3.Error:
                    status, reply = 503, []
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

        class Server(ThreadingHTTPServer):
            slots = threading.BoundedSemaphore(THREADS)
            swept = 0.0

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

            def service_actions(self):
                # Erase expired keys even when nobody calls.
                if time.monotonic() - self.swept > 5:
                    self.swept = time.monotonic()
                    with contextlib.suppress(sqlite3.Error), receiver.change(clock()):
                        pass

        return Server(("127.0.0.1", port), Handler)


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description="Receiver of the image channel for one stable destination.")
    p.add_argument("folder", type=Path, help="private folder with the state")
    sub = p.add_subparsers(dest="op", required=True)
    sub.add_parser("init", help="create the state for one destination").add_argument("origin")
    sub.add_parser("serve", help="answer POST /poll on 127.0.0.1").add_argument("--port", type=int, required=True)
    for op, text in (("open", "accept the keys of one generation"), ("ask", "ask the VM for one result"),
                     ("fence", "refuse any later work before a cancellation"), ("decide", "sign the stop order, on the reserve"),
                     ("close", "deliver the stop order, on the primary"), ("revoke", "erase the keys of one generation"),
                     ("status", "show one generation without its keys"), ("check", "read origin and spare capacity")):
        sub.add_parser(op, help=text + ". JSON on stdin")
    a = p.parse_args(argv)
    try:
        folder = a.folder.absolute()
        folder = folder.parent.resolve() / folder.name  # the folder itself may not be a link
        if a.op == "init":
            print(json.dumps(Receiver.create(folder, a.origin)))
            return 0
        receiver = Receiver(folder)
        if a.op == "serve":
            with receiver.serve(a.port) as server:
                print(json.dumps({"origin": receiver.origin, "port": server.server_address[1]}), flush=True)
                with contextlib.suppress(KeyboardInterrupt):
                    server.serve_forever()
            return 0
        print(json.dumps(receiver.operate(a.op, channel.strict(sys.stdin.read(channel.LIMIT + 1))), sort_keys=True))
        return 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    except (OSError, sqlite3.Error):  # the effect is unknown
        print(json.dumps({"failed": a.op}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
