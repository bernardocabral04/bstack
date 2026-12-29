"""Results that a session hosted by Anthropic delivers by itself, for targets with `delivery`.

The token of those sessions cannot be verified here, so each message carries a random key of its own. The
command in the VM (guest.DELIVER) signs the FLEET_ lines it prints with that key and posts them to the
operator's public HTTPS address, which ends in this receiver on 127.0.0.1. The key serves one request of
one machine generation, once, for an hour. It opens nothing else and is no account's credential.

A line is stored only with a valid signature, from the session of that generation, for a message that
still has no answer. Then the adapter reads it from the replies folder like any other. Nothing here sends
a message or repeats a turn. Without a delivery, `reply` still stores what a person copied.
"""

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import re
import secrets
import socket
import threading
import time
import urllib.request

from . import guest, journal, presence, receiver
from .journal import SENDING, SENT
from .protocol import SHA256, Stop, blocked
from .receiver import Refusal

PATH = "/v1/result"
LIFE = 3600  # seconds that a key is accepted
MAX_BODY = 4096
CONNECTIONS, DEADLINE = 32, 15  # the address is public: bound both, whatever a client does
GRANT = re.compile(r"[0-9a-f]{16}\.json")


def _folder(state_dir):
    return Path(state_dir) / "deliveries"


def grant(state_dir, cli, name, generation, marker, *, now=time.time, await_session=False):
    """A new key for the message with this marker. Written before the send. A refused send gets another."""
    folder = _folder(state_dir)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for path in folder.iterdir():
        try:
            if GRANT.fullmatch(path.name) and json.loads(path.read_text())["expiresAt"] <= now():
                path.unlink()
        except (OSError, ValueError, KeyError, TypeError):
            pass  # another process removed it, or it is not ours to judge
    key = secrets.token_hex(32)
    record = {"name": name, "generation": generation, "key": key, "expiresAt": int(now()) + LIFE}
    if await_session:
        record["awaitSession"] = True
    journal._write(folder / f"{marker}.json", record)
    return {"url": cli.delivery.url + PATH, "key": key}


def sign(key, lines):
    return hmac.new(bytes.fromhex(key), "\n".join(["fleet-result-v1", *lines]).encode(), hashlib.sha256).hexdigest()


def parse(data):
    """The lines, their proof and the signature. Any other shape is refused."""
    try:
        doc = json.loads(data)
        lines, mac = doc["lines"], doc["mac"]
        good = (set(doc) == {"version", "lines", "mac"} and type(doc["version"]) is int and doc["version"] == 1
                and isinstance(lines, list) and 1 <= len(lines) <= 2 and SHA256.fullmatch(mac)
                and all(receiver.LINE.fullmatch(line) for line in lines))
        proof = good and guest.PROOF.fullmatch(lines[-1])
        good = proof and all(line.split()[1] == proof["marker"] for line in lines)
    except (ValueError, KeyError, TypeError, RecursionError):
        good = False
    if not good:
        raise Refusal(400, "result_invalid")
    return lines, proof, mac


def _waiting(gen, proof):
    """The message that this proof answers was sent, or may have been, and has no answer yet."""
    return any(item and item.get("marker") == proof["marker"] and item.get("kind") == proof["kind"]
               and item.get("phase") in (SENDING, SENT) and not item.get("answered")
               for op in gen["ops"].values() for item in (op, op.get("stop")))


def accept(state_dir, store, data, *, now=time.time):
    """Store one signed result. True when new, False for an exact repetition after a lost answer.
    None means a signed identity is held privately until the routine identifies its session.

    Runs under the lock of the only receiver. The journal is read as last saved, because the adapter holds
    its lock while it waits for this very result."""
    lines, proof, mac = parse(data)
    path = _folder(state_dir) / f"{proof['marker']}.json"
    try:
        known = json.loads(path.read_text())
    except FileNotFoundError:
        raise Refusal(403, "result_unknown") from None
    body = hashlib.sha256("\n".join([*lines, mac]).encode()).hexdigest()
    if "used" in known:
        if known["used"] == body:
            return False
        raise Refusal(403, "result_already_stored")
    if known["expiresAt"] <= now():
        raise Refusal(403, "key_expired")
    if not hmac.compare_digest(sign(known["key"], lines), mac):
        raise Refusal(403, "signature_invalid")
    gen = journal.peek(state_dir, known["name"], known["generation"])
    if known.get("awaitSession") and proof["kind"] == "ID" and len(lines) == 1:
        pending = {"version": 1, "lines": lines, "mac": mac}
        if known.get("pending", pending) != pending:
            raise Refusal(403, "result_already_stored")
        if not gen or not gen.get("session") and not gen.get("archived"):
            # Never infer the session from a callback. Persist before re-reading so
            # either we see the binding, or its owner sees this signed envelope.
            known["pending"] = pending
            journal._write(path, known)
            gen = journal.peek(state_dir, known["name"], known["generation"])
            if not gen or not gen.get("session") and not gen.get("archived"):
                return None
    if not gen or gen.get("archived") or gen.get("sessionHash") != proof["sid"]:
        raise Refusal(403, "session_mismatch")
    if not _waiting(gen, proof):
        raise Refusal(403, "request_not_pending")
    store._append(f"{gen['session']}.txt", "\n".join(lines) + "\n")
    # Stored first. After a crash here the same delivery adds an equal line, which changes nothing.
    # Bind the stored lines to the verified delivery even after the one-use key is gone.
    # A manual reply can append to the same file, but cannot update this receipt.
    journal._write(path, {**{k: v for k, v in known.items() if k not in ("key", "pending")},
                          "used": body, "signedLines": hashlib.sha256("\n".join(lines).encode()).hexdigest()})
    return True


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(CONNECTIONS)
        super().__init__(*args)

    def process_request(self, request, address):
        if self.slots.acquire(blocking=False):
            super().process_request(request, address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        def cut():
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        limit = threading.Timer(DEADLINE, cut)
        limit.daemon = True
        limit.start()
        try:
            super().process_request_thread(request, address)
        finally:
            limit.cancel()
            self.slots.release()

    def handle_error(self, *_):
        pass  # a broken connection. The default would print the client's address.


def server(cli, state_dir, instance, *, log=lambda code: None):
    store, lock = receiver.Store(cli.replies), threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_):
            pass

        def answer(self, status, doc):
            out = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self):
            """Lets the adapter confirm that the public address ends here, before it spends a turn."""
            if self.path == PATH:
                self.answer(200, {"version": 1, "instance": instance})
            else:
                self.answer(404, {"error": "not_found"})

        def do_POST(self):
            try:
                probe = self.path == presence.PATH and getattr(cli.delivery, "presence", False)
                if self.path != PATH and not probe:
                    raise Refusal(404, "not_found")
                length = self.headers.get("Content-Length", "")
                if (self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,5}", length)
                        or not 0 < int(length) <= MAX_BODY):
                    raise Refusal(413, "length_invalid")
                body = self.rfile.read(int(length))
                if probe:
                    try:
                        challenge = presence.accept(cli, state_dir, body)
                    except (ValueError, KeyError, TypeError, Stop):
                        raise Refusal(403, "presence_invalid")
                    self.answer(200, {"challenge": challenge})
                    return
                with lock:
                    new = accept(state_dir, store, body)
                if new is None:
                    self.answer(202, {"accepted": 0, "pending": True})
                    log("awaiting_session")
                    return
                self.answer(200, {"accepted": int(new)})
                log("result_stored" if new else "result_repeated")
            except Refusal as refusal:
                # A stranger does not learn which check failed. The operator reads it in the log.
                log(refusal.code)
                self.answer(refusal.status, {"error": "refused" if refusal.status == 403 else refusal.code})
            except OSError:
                log("connection_or_storage_error")
                self.answer(500, {"error": "internal_error"})
            except Exception:
                log("internal_error")
                self.answer(500, {"error": "internal_error"})

    return Server(("127.0.0.1", cli.delivery.port), Handler)


def serve(cli, state_dir):
    """Run in the foreground until SIGTERM or SIGINT. The operator's supervisor restarts it."""
    instance = secrets.token_hex(16)
    with receiver.owned(cli, instance=instance), server(cli, state_dir, instance, log=receiver.report) as http:
        receiver.until_signal(http)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def check(cli):
    """The receiver runs here and the public address, with a valid certificate, ends in it. Whether the
    session's own network lets it out is only known by the first result."""
    instance = receiver.check(cli).get("instance")
    ask = urllib.request.Request(cli.delivery.url + PATH, headers={"User-Agent": "fleet-result/1"})
    try:
        with urllib.request.build_opener(NoRedirect).open(ask, timeout=10) as reply:
            found = json.loads(reply.read(1024))
    except (OSError, ValueError, http.client.HTTPException):
        blocked("delivery_unreachable")
    if not instance or found != {"version": 1, "instance": instance}:
        blocked("delivery_mismatch")
