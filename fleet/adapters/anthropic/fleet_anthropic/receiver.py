"""Receiver of session evidence from a self-hosted runner. Runs on the controller's machine.

Each POST carries the session's own token, signed by Anthropic. The token names the session, so a
session can only add evidence about itself. Only FLEET_ lines and turn markers are stored: never a
prompt, a reply, a token or an address. Listens on 127.0.0.1. Reaching it from another machine is the
operator's private tunnel. It sends nothing to Anthropic except the read of the public signing keys.
"""

import base64
from contextlib import contextmanager
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from . import claude
from .protocol import blocked

# https://code.claude.com/docs/en/self-hosted-environments-identity
JWKS_URL = "https://api.anthropic.com/v1/code/.well-known/jwks.json"
PREFIX = "sk-ant-cc-"
OPENSSL = "/usr/bin/openssl"
P256 = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
FRESH, KEEP = 300, 3600
LOCK = ".receiver"
PATH = "/v1/session"
MAX_BODY = 256 << 10
MAX_FILE = 2 << 20
EVENTS = ("prompt", "permission", "stop", "failed", "ended")
EVENT_KEYS = {"id", "event", "marker", "reason", "lines", "machine"}
ID = re.compile(r"[0-9a-f]{32}")
MARKER = re.compile(r"[0-9a-f]{16}")
REASON = re.compile(r"[a-z][a-z_]{0,31}")
MACHINE = re.compile(r"fleet-m-[0-9a-f]{32}")
LINE = re.compile(r"FLEET_[A-Z]{2,16} [0-9a-f]{16} [\x20-\x7e]{1,1000}")


class Refusal(Exception):
    """The HTTP status and the short code returned to the runner. Never carries a value from it."""

    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def _decode(text):
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError("base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _fetch():
    with urllib.request.urlopen(JWKS_URL, timeout=10) as reply:
        return json.loads(reply.read(256 << 10))


class Keys:
    """Anthropic's public keys, refreshed every five minutes and once for an unknown key id. Never
    more than one read in ten seconds, whatever the runner sends."""

    def __init__(self, fetch=_fetch, clock=time.monotonic):
        self.fetch, self.clock = fetch, clock
        self.lock = threading.Lock()
        self.keys, self.at, self.tried = {}, None, None

    def _refresh(self, now):
        self.tried = now
        try:
            found = {k["kid"]: k for k in self.fetch()["keys"]
                     if k.get("kty") == "EC" and k.get("crv") == "P-256" and isinstance(k.get("kid"), str)}
        except Exception:
            return
        if found:
            self.keys, self.at = found, now

    def get(self, kid):
        with self.lock:
            now = self.clock()
            stale = self.at is None or now - self.at >= FRESH or kid not in self.keys
            if stale and (self.tried is None or now - self.tried >= 10):
                self._refresh(now)
            if self.at is None or now - self.at >= KEEP:
                raise Refusal(503, "keys_unavailable")
            if kid not in self.keys:
                raise Refusal(401, "token_key_unknown")
            return self.keys[kid]


def _integer(raw):
    raw = raw.lstrip(b"\0") or b"\0"
    raw = b"\0" + raw if raw[0] & 0x80 else raw
    return bytes([2, len(raw)]) + raw


def _signed(key, message, signature):
    """ES256 through the system OpenSSL: raw r||s and the JWK point become the DER it reads."""
    x, y = _decode(key["x"]), _decode(key["y"])
    if len(x) != 32 or len(y) != 32 or len(signature) != 64:
        return False
    body = _integer(signature[:32]) + _integer(signature[32:])
    pem = base64.encodebytes(P256 + b"\x04" + x + y).decode()
    with tempfile.TemporaryDirectory(prefix="fleet-receiver-") as folder:
        with open(folder + "/key.pem", "w") as f:
            f.write(f"-----BEGIN PUBLIC KEY-----\n{pem}-----END PUBLIC KEY-----\n")
        with open(folder + "/signature", "wb") as f:
            f.write(bytes([0x30, len(body)]) + body)
        done = subprocess.run([OPENSSL, "dgst", "-sha256", "-verify", folder + "/key.pem", "-signature",
                               folder + "/signature"], input=message, capture_output=True, timeout=10,
                              env={"PATH": "/usr/bin:/bin"})
    return done.returncode == 0


def identify(token, keys, cli, *, now=None):
    """The session_ id proven by a token issued for the configured environment and account."""
    if not isinstance(token, str) or not token.startswith(PREFIX) or len(token) > 16384:
        raise Refusal(401, "token_unsupported")
    try:
        head, body, signature = token[len(PREFIX):].split(".")
        header, claims, signature = json.loads(_decode(head)), json.loads(_decode(body)), _decode(signature)
        if header["alg"] != "ES256":
            raise ValueError("alg")
        kid = header["kid"]
        if not isinstance(kid, str) or not isinstance(claims, dict):
            raise ValueError("shape")
    except (ValueError, KeyError, TypeError):
        raise Refusal(401, "token_invalid") from None
    try:
        good = _signed(keys.get(kid), f"{head}.{body}".encode(), signature)
    except (OSError, subprocess.TimeoutExpired):
        raise Refusal(503, "openssl_unavailable") from None
    except (KeyError, ValueError):
        good = False
    if not good:
        raise Refusal(401, "token_invalid")
    now = time.time() if now is None else now
    exp, audience = claims.get("exp"), claims.get("aud")
    if type(exp) not in (int, float) or exp <= now:
        raise Refusal(401, "token_expired")
    pool = cli.create.environmentId
    if (claims.get("iss") != "ccr" or claims.get("ccr:role") != "session_worker"
            or not isinstance(audience, list) or pool not in audience or claims.get("ccr:pool_id") != pool):
        raise Refusal(403, "token_environment")
    # The CLI may create sessions without these two claims. When present they must be ours.
    act = claims.get("act")
    email = act.get("email") if isinstance(act, dict) else None
    if (claims.get("organization_uuid") not in (None, cli.organization)
            or email is not None and str(email).casefold() != cli.account.casefold()):
        raise Refusal(403, "token_account")
    session = str(claims.get("ccr:session_id")).replace("cse_", "session_", 1)
    if not claude.SESSION.fullmatch(claude.CLOUD + "/" + session):
        raise Refusal(403, "token_session")
    return session


def parse(data):
    """A closed batch. Unknown keys, free text or an unfiltered reply are refused."""
    try:
        doc = json.loads(data)
        events = doc["events"]
        good = set(doc) == {"version", "events"} and doc["version"] == 1 and 1 <= len(events) <= 64
        for e in events:
            lines = e.get("lines", [])
            good = good and (set(e) <= EVENT_KEYS and ID.fullmatch(e["id"]) and e["event"] in EVENTS
                             and ("marker" not in e or e["event"] == "prompt" and MARKER.fullmatch(e["marker"]))
                             and ("reason" not in e or REASON.fullmatch(e["reason"]))
                             and ("machine" not in e or MACHINE.fullmatch(e["machine"]))
                             and (not lines or e["event"] == "stop")
                             and isinstance(lines, list) and len(lines) <= 4
                             and all(LINE.fullmatch(line) for line in lines))
    except (ValueError, KeyError, TypeError, AttributeError):
        good = False
    if not good:
        raise Refusal(400, "events_invalid")
    return events


class Store:
    """Append-only files in the replies folder. One receiver owns them, so one lock is enough."""

    def __init__(self, folder):
        self.folder = folder
        self.lock = threading.Lock()

    def _append(self, name, text):
        fd = os.open(self.folder / name, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as f:
            size = f.seek(0, os.SEEK_END)
            if size + len(text) > MAX_FILE:
                raise Refusal(413, "session_full")
            if size:
                f.seek(size - 1)
                if f.read(1) != b"\n":  # a crash left a partial line. It must not absorb this one.
                    text = "\n" + text
            f.write(text.encode())
            f.flush()
            os.fsync(f.fileno())

    def accept(self, session, events):
        path = self.folder / f"{session}.events"
        with self.lock:
            seen = set(re.findall(r'"id":"([0-9a-f]{32})"', path.read_text())) if path.exists() else set()
            # A session that never received a Fleet message leaves no trace here.
            if not path.exists() and not any("marker" in e for e in events):
                return 0
            fresh = [e for e in events if e["id"] not in seen]
            # Lines first: whoever sees the end of a turn must also be able to see its proof.
            if lines := [line for e in fresh for line in e.get("lines", [])]:
                self._append(f"{session}.txt", "\n".join(lines) + "\n")
            if fresh:
                now = int(time.time())
                self._append(path.name, "".join(
                    json.dumps({**{k: v for k, v in e.items() if k != "lines"}, "at": now},
                               separators=(",", ":"), sort_keys=True) + "\n" for e in fresh))
            return len(fresh)


def server(cli, keys, *, log=lambda code: None):
    store, slots = Store(cli.replies), threading.BoundedSemaphore(8)

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_):
            pass

        def do_POST(self):
            try:
                if self.path != PATH:
                    raise Refusal(404, "not_found")
                length = self.headers.get("Content-Length", "")
                if not length.isascii() or not length.isdigit() or not 0 < int(length) <= MAX_BODY:
                    raise Refusal(413, "length_invalid")
                body = self.rfile.read(int(length))
                scheme, _, token = self.headers.get("Authorization", "").partition(" ")
                with slots:
                    session = identify(token if scheme == "Bearer" else "", keys, cli)
                    status, doc = 200, {"accepted": store.accept(session, parse(body))}
            except Refusal as refusal:
                status, doc = refusal.status, {"error": refusal.code}
                log(refusal.code)
            except Exception:
                status, doc = 500, {"error": "internal_error"}
                log("internal_error")
            out = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    ThreadingHTTPServer.daemon_threads = True
    return ThreadingHTTPServer(("127.0.0.1", cli.receiver), Handler)


def _about(cli):
    """What the running receiver and the adapter must agree on. A hosted target has no environment ID."""
    if cli.delivery:
        return {"url": cli.delivery.url, "port": cli.delivery.port,
                **({"presence": True} if getattr(cli.delivery, "presence", False) else {})}
    return {"environmentId": cli.create.environmentId, "port": cli.receiver}


@contextmanager
def owned(cli, **extra):
    """Hold the replies folder. The adapter reads this lock to know that results can arrive."""
    fd = os.open(cli.replies / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        for attempt in range(20):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:  # another receiver, or an adapter looking for one
                time.sleep(0.1)
        else:
            blocked("receiver_running")
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({**_about(cli), **extra}).encode(), 0)
        yield
    finally:
        os.close(fd)


def check(cli):
    """The receiver of this environment is running. Without it a turn would end with no evidence.
    Returns what that receiver wrote about itself."""
    try:
        fd = os.open(cli.replies / LOCK, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        blocked("receiver_unavailable")
    with os.fdopen(fd) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            pass
        else:
            blocked("receiver_unavailable")
        try:
            doc = json.loads(f.read(4096))
        except ValueError:
            blocked("receiver_unavailable")  # it has just started
    about = _about(cli)
    if not isinstance(doc, dict) or {k: v for k, v in doc.items() if k != "instance"} != about:
        blocked("receiver_mismatch")
    return doc


def report(code):
    print(code, file=sys.stderr, flush=True)


def until_signal(http):
    def end(*_):
        threading.Thread(target=http.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    http.serve_forever(poll_interval=0.2)


def serve(cli, *, keys=None):
    """Run in the foreground until SIGTERM or SIGINT. The operator's supervisor restarts it."""
    with owned(cli), server(cli, keys or Keys(), log=report) as http:
        until_signal(http)
