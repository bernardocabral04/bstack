"""One disposable VM. Only authenticated polls, a receipt digest and a close acknowledgement."""

import hashlib
import hmac
import json
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOSS_SCENARIOS = ("secondary-reply", "secondary-ack", "both-acks")
ORPHAN_SCENARIOS = ("source", "reserve", "authority", "consume-reply")


class LostMessage(Exception):
    """Laboratory only. Close this HTTP request without a response."""


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def valid_outcome(proof):
    """Terminal record stored by the authority. Never carry raw VM identifiers."""

    def hash_value(v):
        return isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) is not None

    return (
        isinstance(proof, dict)
        and set(proof)
        == {
            "job",
            "generation",
            "receiptId",
            "status",
            "exitCode",
            "epoch",
            "elapsed",
            "ticket",
            "result",
            "identity",
        }
        and isinstance(proof["job"], str)
        and type(proof["generation"]) is int
        and proof["generation"] == 1
        and type(proof["exitCode"]) is int
        and proof["exitCode"] == 0
        and type(proof["epoch"]) is int
        and proof["epoch"] == 2
        and type(proof["elapsed"]) in (int, float)
        and 0 <= proof["elapsed"] <= 120
        and proof["status"] == "succeeded"
        and isinstance(proof["ticket"], list)
        and len(proof["ticket"]) == 2
        and proof["ticket"][0] == digest(proof["job"])
        and hash_value(proof["ticket"][1])
        and all(hash_value(proof[k]) for k in ("receiptId", "result", "identity"))
    )


def tag(key, *parts):
    return hmac.digest(key.encode(), json.dumps(parts).encode(), "sha256").hex()


def reservation(ident, ticket):
    """Public binding only. The one-use owner token never enters a proof."""
    data = {
        "job": ident["requestId"],
        "identity": digest(ident),
        "receiptId": ident["receiptId"],
        "generation": ident["generation"],
        "ticket": ticket,
    }
    assert valid_reservation(data)
    return data


def valid_reservation(data):
    return (
        isinstance(data, dict)
        and set(data) == {"job", "identity", "receiptId", "generation", "ticket"}
        and isinstance(data["job"], str)
        and re.fullmatch("rc32-[0-9a-f]{10}-job1", data["job"])
        and type(data["generation"]) is int
        and data["generation"] == 1
        and isinstance(data["ticket"], list)
        and len(data["ticket"]) == 2
        and data["ticket"][0] == digest(data["job"])
        and all(
            isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s)
            for s in (data["receiptId"], data["identity"], data["ticket"][1])
        )
    )


def void_reservation(job):
    """Names a generation that never reserved a ticket. It cannot match a real binding."""
    ident = dict(job)
    ident.setdefault("receiptId", digest(["void-v1", job]))
    return reservation(
        ident, [digest(job["requestId"]), digest(["void-v1", digest(ident)])]
    )


def cancelled_proof(claim):
    assert valid_reservation(claim)
    return dict(
        claim, status="cancelled", result=digest(["cancel-v1", claim["identity"]])
    )


def order_type(proof):
    return "cancel-v1" if proof.get("status") == "cancelled" else "stop-v1"


def issue_stop(key, proof):
    """One immutable order per committed result. Only the authority signs it."""
    assert valid_outcome(proof) or (
        proof.get("status") == "cancelled"
        and proof
        == cancelled_proof(
            {k: v for k, v in proof.items() if k not in ("status", "result")}
        )
    )
    issued = time.time_ns() // 1_000_000
    fields = [digest(proof), issued, issued + 50_000]
    return [
        *fields,
        tag(
            key,
            order_type(proof),
            proof["job"],
            proof["receiptId"],
            proof["result"],
            *fields,
        ),
    ]


def valid_stop(order, proof, key=None):
    if not (
        isinstance(order, list)
        and len(order) == 4
        and order[0] == digest(proof)
        and type(order[1]) is int
        and type(order[2]) is int
        and order[1] > 0
        and order[2] == order[1] + 50_000
        and isinstance(order[3], str)
        and re.fullmatch("[a-f0-9]{64}", order[3])
    ):
        return False
    return key is None or hmac.compare_digest(
        order[3],
        tag(
            key,
            order_type(proof),
            proof["job"],
            proof["receiptId"],
            proof["result"],
            *order[:3],
        ),
    )


class Mailbox:
    def __init__(self, record=None, drop_first=False):
        if not __debug__:
            raise RuntimeError("validation required")
        self.record = record or (lambda *args: None)
        self.drop_first = drop_first
        self.attempts = 0
        self.keys = {k: secrets.token_hex(32) for k in ("read", "close")}
        self.ready = threading.Event()
        self.received = threading.Event()
        self.closed = threading.Event()
        self.query = None
        self.closing = False
        self.lock = threading.Lock()
        self.seen = set()
        self.before_send = None
        self.after_send = None
        self.on_delivery = None
        self.delivery_proof = None
        self.sent = False
        self.deadline = None
        self.order = None
        self.read_order = None
        self.before_reply = None
        self.recovered = False
        self.cancelling = False
        self.repeat_cancel = False
        self.loss = None
        self.recovery_attempts = 0
        self.trace = lambda event: None

    def recover(self, nonce, value, mac):
        # A fresh challenge can recover a lost response, never mint a new order.
        if self.cancelling or not self.read_order or not self.order or not self.query:
            raise ValueError()
        key = self.keys["ack"]
        if not hmac.compare_digest(mac, tag(key, "vm", nonce, "recover", value)):
            raise ValueError()
        with self.lock:
            if (
                nonce in self.seen
                or len(self.seen) >= 1600
                or not self.closing
                or self.closed.is_set()
                or value != "".join(self.query)
                or time.monotonic() >= self.deadline
                or self.read_order() != self.order
                or not self.order[1] <= time.time_ns() // 1_000_000 < self.order[2]
            ):
                raise ValueError()
            self.seen.add(nonce)
            self.recovery_attempts += 1
            if self.loss == "secondary-reply" and self.recovery_attempts == 1:
                self.trace("secondary_reply_dropped")
                raise LostMessage()
            if self.loss:
                self.trace("secondary_reply")
            self.recovered = True
            rid = self.query[0]
            return [
                "close",
                rid,
                tag(key, "box", nonce, "close", rid, self.order),
                self.order,
            ]

    def ask(self, ident, expected):
        with self.lock:
            assert self.query is None and self.ready.is_set()
            self.query = (ident["receiptId"], digest(expected))

    def close(self, outcome):
        with self.lock:
            assert self.received.is_set() and outcome == "complete" and not self.closing
            self.record("closing", self.query, 0)
            self.closing = True

    def poll(self, body):
        if isinstance(body, list) and len(body) == 2 and body[0] == "received":
            # Test hook only. This is not a shutdown ACK and cannot settle a job.
            with self.lock:
                if not (
                    self.on_delivery
                    and self.sent
                    and self.closing
                    and self.delivery_proof
                    and not self.closed.is_set()
                    and self.deadline
                    and time.monotonic() < self.deadline
                    and isinstance(body[1], str)
                    and hmac.compare_digest(body[1], self.delivery_proof)
                ):
                    raise ValueError()
                self.delivery_proof = None
                self.on_delivery()
                raise InterruptedError()

        nonce, phase, value, mac = body
        assert all(isinstance(s, str) for s in body)
        assert re.fullmatch("[0-9a-f]{32}", nonce)
        if phase == "recover":
            return self.recover(nonce, value, mac)
        # The VM stays in `ready` until it accepts the cancellation. Repeating the
        # same signed order to a new challenge can neither start nor extend work.
        again = (
            self.cancelling
            and self.repeat_cancel
            and phase == "ready"
            and not self.closed.is_set()
        )
        if self.sent and phase != "closed" and not again:
            raise ValueError()
        key = self.keys.get("ack") if phase == "closed" else None
        key = key or self.keys["close" if phase == "closed" else "read"]
        assert hmac.compare_digest(mac, tag(key, "vm", nonce, phase, value))
        with self.lock:
            assert nonce not in self.seen and len(self.seen) < 1600
            self.seen.add(nonce)
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise ValueError()
            if "ack" in self.keys and phase == "closed" and not self.sent:
                raise ValueError()
            if (self.closed.is_set() or self.sent and not again) and phase != "closed":
                raise ValueError()
            if self.order and phase == "closed":
                # The authenticated terminal ACK also names the route used for
                # the decision. An old ACK containing only a result is invalid.
                prefix = self.query[1] + self.order[3]
                via = value[len(prefix) :]
                if not value.startswith(prefix) or via not in ("primary", "secondary"):
                    raise ValueError()
                if self.read_order and (
                    (via == "secondary" and not self.recovered)
                    or self.read_order() != self.order
                ):
                    raise ValueError()
                if not self.order[1] <= time.time_ns() // 1_000_000 < self.order[2]:
                    raise ValueError()
                value = self.query[1]
            if self.cancelling and phase not in ("ready", "closed"):
                raise ValueError()
            if phase == "ready" and not value:
                self.ready.set()
            elif phase == "result" and self.query and value == self.query[1]:
                self.received.set()
            elif phase == "closed" and self.closing and value == self.query[1]:
                if not self.closed.is_set():
                    self.attempts += 1
                    if self.loss == "both-acks" or (
                        self.loss == "secondary-ack"
                        and self.read_order
                        and self.attempts == 1
                    ):
                        self.trace(
                            "secondary_ack_dropped"
                            if self.read_order
                            else "primary_ack_dropped"
                        )
                        raise LostMessage()
                    if self.drop_first and self.attempts == 1:
                        self.record("lost", self.query, 1)
                        raise InterruptedError()
                    if self.read_order:
                        self.record("closed", self.query, self.attempts, via)
                    else:
                        self.record("closed", self.query, self.attempts)
                    self.closed.set()
            else:
                raise ValueError()
            action = "wait"
            if self.cancelling and phase == "ready":
                assert self.order and self.closing and (again or not self.sent)
                assert self.order[1] <= time.time_ns() // 1_000_000 < self.order[2]
                self.sent = True
                rid = self.query[0]
                return [
                    "cancel",
                    rid,
                    tag(self.keys["close"], "box", nonce, "cancel", rid, self.order),
                    self.order,
                ]
            if self.query:
                action = "read"
            if self.closing and phase == "result":
                if self.before_send:
                    self.before_send(self)
                    self.sent = True
                action = "close"
            if phase == "closed":
                action = "done"
            rid = self.query[0] if self.query else ""
            if action == "done" and "ack" in self.keys:
                key = self.keys["ack"]
            else:
                key = self.keys["close" if action in ("close", "done") else "read"]
            signature = tag(key, "box", nonce, action, rid)
            if action == "close" and self.order:
                if not self.order[1] <= time.time_ns() // 1_000_000 < self.order[2]:
                    raise ValueError()
                signature = tag(key, "box", nonce, action, rid, self.order)
                if self.before_reply:
                    self.before_reply()
                if self.loss in ("secondary-reply", "secondary-ack"):
                    # The normal checkpoint and one-shot send guard are already
                    # set. Keep the primary listener alive until its deadline.
                    self.trace("primary_reply_dropped")
                    raise LostMessage()
            if action == "close" and self.on_delivery:
                self.delivery_proof = tag(
                    self.keys["ack"], "received", nonce, rid, signature
                )
            return [action, rid, signature] + (
                [self.order] if action == "close" and self.order else []
            )

    def listen(self, fd=None):
        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(4)
                super().setup()

            def log_message(self, *_):
                pass

            def do_POST(self):
                try:
                    assert self.path == "/poll" and not self.headers.get(
                        "Transfer-Encoding"
                    )
                    n = int(self.headers["Content-Length"])
                    assert 0 < n <= 512
                    reply = box.poll(json.loads(self.rfile.read(n)))
                    status = 200
                except LostMessage:
                    self.close_connection = True
                    return
                except InterruptedError:
                    reply, status = [], 503
                except (AssertionError, ValueError, TypeError, OSError):
                    reply, status = [], 403
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                if reply and reply[0] in ("close", "cancel") and box.after_send:
                    self.wfile.flush()
                    box.after_send()

        box = self
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), Handler, bind_and_activate=fd is None
        )
        if fd is not None:
            server.socket.close()
            server.socket = socket.socket(fileno=fd)
            server.socket.set_inheritable(False)
            server.server_address = server.socket.getsockname()
            assert server.server_address[0] == "127.0.0.1"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
