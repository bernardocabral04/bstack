"""Guest on the new cloud session C. Only its local template can authorize a policy or a pair.

It answers one mTLS request per connection, from the single pinned client certificate of B:
  hello      boot and session identity
  configure  write the local template once, validate it with the pinned fleet binary
  activate   check revision 1 and start `fleet daemon watch --json --notify-ready` once
  replica    run `fleet replica-io` with the forwarded bytes
Each stage is idempotent for the identical request and is recorded before its effect.
"""

import hashlib
import json
import os
import socket
import ssl
import subprocess as sp
import threading
import time
from pathlib import Path

from . import channel, integrity, wire
from .common import (HEX64, Stop, atomic_write, canonical, keys, load_object, pinned, private_dir, private_file,
                     require, sha256_bytes, strict_json)

BOOT_FILE = "/proc/sys/kernel/random/boot_id"
READY = b"fleet-watch-ready\n"
FLEET_ENV_PATH = "/usr/bin:/bin"


def path():
    return Path(os.environ.get("HOME", "/nonexistent")) / ".config/fleet/cloud-standby-guest.json"


class GuestConfig:
    def __init__(self, file=None, *, verify_package=True):
        self.file = private_file(file or path())
        raw = keys(load_object(self.file), ("version", "package", "fleet", "openssl", "listen", "peer", "template"),
                   ("readySeconds", "stateDir"))
        require(raw["version"] == 1 and isinstance(raw["package"], str) and HEX64.fullmatch(raw["package"]),
                "blocked", "config_invalid")
        if verify_package:
            require(integrity.package_digest() == raw["package"], "blocked", "package_digest_mismatch")
        self.fleet_pin = raw["fleet"]
        self.fleet = pinned(self.fleet_pin)
        self.openssl = pinned(raw["openssl"])
        listen = keys(raw["listen"], ("address", "port"))
        require(listen["address"] in ("127.0.0.1", "::1") or listen["address"].startswith("100."), "blocked",
                "listen_not_private")
        require(type(listen["port"]) is int and 1024 <= listen["port"] <= 65535, "blocked", "config_invalid")
        self.address, self.port = listen["address"], listen["port"]
        peer = keys(raw["peer"], ("certificate",))
        self.peer_certificate = private_file(peer["certificate"])
        self.peer_pin = channel.pem_pin(self.peer_certificate)
        t = raw["template"]
        require(isinstance(t, dict) and "protection" not in t, "blocked", "template_invalid")
        m, r = t.get("manager"), t.get("replica")
        require(isinstance(m, dict) and set(m) == {"id", "failoverSeconds"} and isinstance(r, dict)
                and r == {"id": r.get("id"), "site": "reserve"}, "blocked", "template_invalid")
        self.template = t
        self.ready_seconds = raw.get("readySeconds", 20)
        require(type(self.ready_seconds) is int and 1 <= self.ready_seconds <= 120, "blocked", "config_invalid")
        home = Path(os.environ.get("HOME", "/nonexistent"))
        self.home = home
        self.state = Path(raw.get("stateDir", str(home / ".local/state/fleet/cloud-standby-guest")))


class Refuse(Exception):
    def __init__(self, reason, final=True):
        super().__init__(reason)
        self.reason, self.final = reason, final


def process_start(pid):
    """Start marker of a process, so a reused PID is never mistaken for the observer."""
    try:
        raw = Path("/proc/%d/stat" % pid).read_text()
        fields = raw[raw.rindex(")") + 2:].split()
        return "proc:" + fields[19], fields[0] == "Z"
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = sp.run(["/bin/ps", "-o", "lstart=,stat=", "-p", str(pid)], stdout=sp.PIPE, stderr=sp.DEVNULL,
                     timeout=5, env={"PATH": "/usr/bin:/bin", "LANG": "C"}).stdout.decode().split()
    except (OSError, sp.TimeoutExpired):
        return None, False
    if len(out) < 6:
        return None, False
    return "ps:" + " ".join(out[:5]), out[5].startswith("Z")


class Guest:
    def __init__(self, cfg, *, boot_file=BOOT_FILE, environ=None):
        self.cfg = cfg
        environ = os.environ if environ is None else environ
        data = Path(boot_file).read_bytes()
        self.boot = data.decode("ascii").strip()
        self.boot_file = sha256_bytes(data)
        session = environ.get("CLAUDE_CODE_REMOTE_SESSION_ID", "")
        self.session = hashlib.sha256(session.encode()).hexdigest() if session else ""
        self.dir = private_dir(cfg.state)
        self.state_path = self.dir / "state.json"
        self.stderr_path = self.dir / "watch.stderr"
        self.lock = threading.Lock()
        self.proc = None
        self.st = self.load()

    # durable state ---------------------------------------------------------------------------
    def load(self):
        if not self.state_path.exists():
            st = {"version": 1, "boot": self.boot}
            self.save(st)
            return st
        try:
            st = strict_json(self.state_path.read_bytes())
        except ValueError:
            raise Stop("blocked", "state_corrupt")
        require(isinstance(st, dict) and st.get("version") == 1, "blocked", "state_corrupt")
        return st

    def save(self, st=None):
        atomic_write(self.state_path, (canonical(st or self.st) + "\n").encode())

    def env(self):
        return {"HOME": str(self.cfg.home), "PATH": FLEET_ENV_PATH, "LANG": "C.UTF-8"}

    def fleet(self, args, *, data=None, timeout=10):
        pinned(self.cfg.fleet_pin)  # the binary must still be the approved one at every call
        return sp.run([self.cfg.fleet] + args, input=data, stdout=sp.PIPE, stderr=sp.DEVNULL, env=self.env(),
                      timeout=timeout, stdin=None if data is not None else sp.DEVNULL)

    # identity --------------------------------------------------------------------------------
    def identity(self):
        """Fresh key per guest state folder. Generated with the pinned openssl, never received."""
        key, cert = self.dir / "key.pem", self.dir / "cert.pem"
        if not (key.exists() and cert.exists()):
            for f in (key, cert):
                if f.exists():
                    f.unlink()
            sp.run([self.cfg.openssl, "req", "-x509", "-newkey", "rsa:3072", "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "30", "-subj",
                    "/CN=fleet-cloud-standby"], stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(self.dir)}, check=True, timeout=30)
            key.chmod(0o600)
            cert.chmod(0o600)
        return cert, key

    def base(self, ok, **extra):
        out = {"ok": ok, "boot": self.boot, "bootFile": self.boot_file, "session": self.session}
        out.update(extra)
        return out

    # dispatch --------------------------------------------------------------------------------
    def handle(self, msg):
        with self.lock:
            try:
                op = msg.get("op")
                if op == "hello" and set(msg) == {"op"}:
                    return self.base(True)
                if op == "replica" and set(msg) == {"op", "payload"}:
                    return self.replica(msg["payload"])
                if op in ("configure", "activate") and set(msg) == {"op", "request"}:
                    q = self.request(msg["request"], op)
                    if self.st.get("boot") != self.boot:
                        raise Refuse("rebooted")
                    return getattr(self, op)(q)
                raise Refuse("unsupported")
            except Refuse as r:
                return self.base(False, reason=r.reason, final=r.final)
            except Stop as s:
                return self.base(False, reason=s.reason, final=s.status == "failed")

    def request(self, q, stage):
        try:
            q = wire.parse(json.dumps(q).encode())
        except Stop:
            raise Refuse("invalid_request")
        if q["stage"] != stage or q["action"] != stage:
            raise Refuse("invalid_request")
        return q

    def accepted(self, q, **extra):
        return self.base(True, stage=q["stage"], requestId=q["requestId"], **extra)

    # configure -------------------------------------------------------------------------------
    def configure(self, q):
        t = self.cfg.template
        if t["manager"] != {"id": q["manager"], "failoverSeconds": q["failoverSeconds"]} or \
                t["replica"] != {"id": q["pair"], "site": "reserve"}:
            raise Refuse("template_mismatch")
        policy = self.cfg.home / ".config/fleet/policy.json"
        body = (json.dumps(t, sort_keys=True, indent=2) + "\n").encode()
        st = self.st
        if st.get("config"):
            if st["config"] != q:
                raise Refuse("configured_differently")
            if st.get("configPhase") == "done":
                return self.accepted(q)
        else:
            if (self.cfg.home / ".local/state/fleet/live/fleet.sqlite").exists() or policy.exists():
                raise Refuse("existing_state")
            st.update(config=q, configPhase="intent", bootId=q["bootId"])
            self.save()
        if policy.exists():
            if policy.read_bytes() != body:
                raise Refuse("policy_conflict")
        else:
            private_dir(policy.parent)
            fd = os.open(policy, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
        try:
            done = self.fleet(["providers", "--json"])
        except sp.TimeoutExpired:
            raise Refuse("policy_check_timeout", final=False)
        if done.returncode != 0:
            raise Refuse("policy_rejected")
        st["configPhase"] = "done"
        self.save()
        return self.accepted(q)

    # activate --------------------------------------------------------------------------------
    def activate(self, q):
        st = self.st
        c = st.get("config")
        if not c or st.get("configPhase") != "done" or q["bootId"] != st.get("bootId"):
            raise Refuse("not_configured")
        if any(q[k] != c[k] for k in ("manager", "pair", "epoch", "target", "failoverSeconds")):
            raise Refuse("request_mismatch")
        if st.get("activation"):
            if st["activation"] != q:
                raise Refuse("activated_differently")
            if st.get("activationPhase") != "started":
                raise Refuse("activation_unconfirmed")  # it may have spawned; never start a second one
            return self.watching(q, wait=0)
        self.check_replica(q)
        st.update(activation=q, activationPhase="intent")
        self.save()
        fd = os.open(self.stderr_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            self.proc = sp.Popen([self.cfg.fleet, "daemon", "watch", "--json", "--notify-ready"], env=self.env(),
                                 stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=fd, start_new_session=True,
                                 cwd=str(self.cfg.home))
        finally:
            os.close(fd)
        start, _ = process_start(self.proc.pid)
        st.update(activationPhase="started", pid=self.proc.pid, start=start)
        self.save()
        return self.watching(q, wait=self.cfg.ready_seconds)

    def check_replica(self, q):
        try:
            done = self.fleet(["replica", "status", "--json"])
        except sp.TimeoutExpired:
            raise Refuse("replica_status_failed", final=False)
        if done.returncode != 0:
            raise Refuse("replica_status_failed", final=False)
        try:
            s = strict_json(done.stdout)["data"]
        except (ValueError, KeyError, TypeError):
            raise Refuse("replica_status_failed", final=False)
        expected = {"digest": q["digest"], "epoch": q["epoch"], "revision": 1, "id": q["pair"],
                    "manager": q["manager"], "site": "reserve", "promoted": False}
        if not isinstance(s, dict) or any(s.get(k) != v for k, v in expected.items()):
            raise Refuse("replica_mismatch")

    def alive(self):
        pid, start = self.st.get("pid"), self.st.get("start")
        if self.proc is not None and self.proc.pid == pid:
            return self.proc.poll() is None
        now, zombie = process_start(pid) if isinstance(pid, int) else (None, False)
        return start is not None and now == start and not zombie

    def watching(self, q, wait):
        deadline = time.monotonic() + wait
        while True:
            if not self.alive():
                raise Refuse("observer_stopped")
            try:
                with open(self.stderr_path, "rb") as f:
                    first = f.readline(64)
            except OSError:
                first = b""
            if first == READY:
                return self.accepted(q, watching=True, digest=q["digest"])
            if time.monotonic() >= deadline:
                raise Refuse("observer_not_ready", final=False)
            time.sleep(0.1)

    # replica ---------------------------------------------------------------------------------
    def replica(self, payload):
        if self.st.get("configPhase") != "done" or self.st.get("boot") != self.boot:
            raise Refuse("not_configured")
        data = channel.unb64(payload)
        if len(data) > (16 << 20) + 1024:
            raise Refuse("invalid_request")
        try:
            done = self.fleet(["replica-io"], data=data, timeout=20)
        except sp.TimeoutExpired:
            raise Refuse("replica_timeout", final=False)
        return self.base(True, exit=done.returncode, stdout=channel.b64(done.stdout[: 16 << 10]))

    # network ---------------------------------------------------------------------------------
    def serve(self, stop=None, ready=None):
        cert, key = self.identity()
        ctx = channel.server_context(cert, key, self.cfg.peer_certificate)
        family = socket.AF_INET6 if ":" in self.cfg.address else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.cfg.address, self.cfg.port))
            srv.listen(8)
            srv.settimeout(0.5)
            if ready:
                ready(srv.getsockname()[1], channel.pem_pin(cert))
            while not (stop and stop.is_set()):
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                self.connection(ctx, conn)

    def connection(self, ctx, conn):
        conn.settimeout(10)
        try:
            with ctx.wrap_socket(conn, server_side=True) as s:
                if channel.peer_pin(s) != self.cfg.peer_pin:
                    return
                s.settimeout(120)
                msg = channel.receive(s)
                channel.send(s, self.handle(msg))
        except (OSError, ssl.SSLError, Stop, ValueError):
            pass
        finally:
            conn.close()


def main():
    cfg = GuestConfig()
    Guest(cfg).serve()
