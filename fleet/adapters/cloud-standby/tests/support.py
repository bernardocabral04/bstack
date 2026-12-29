"""Offline fixtures: a fake provider adapter, a fake Tailscale CLI, a fake fleet and a real mTLS guest."""

import hashlib
import json
import os
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fleet_cloud_standby import channel, common, config, guest, integrity, provision, transport, wire  # noqa: E402

OPENSSL = "/usr/bin/openssl"
BOOT = "0f3c1a52-6b7e-4c1d-9a2b-3c4d5e6f7a8b"
SESSION = "cse_fake-session-0001"
SESSION_HASH = hashlib.sha256(SESSION.encode()).hexdigest()
EXTERNAL = {"anthropic": "ant-" + SESSION_HASH[:32], "openai": "0f8fad5b-d9cb-469f-a165-70867728950e"}
IP = "100.64.0.7"
NODE = "nStableC0001"

PROVIDER = r'''#!/usr/bin/python3 -B
import json, sys, pathlib
ctl = pathlib.Path(__file__).resolve().parent / "ctl"
q = json.load(sys.stdin)
with (ctl / "calls").open("a") as f:
    print(q["action"], q["requestId"], file=f)
state = json.loads((ctl / "state.json").read_text())
mode = state.get(q["action"], "ok")
boot = state["boot"]
if q["action"] == "create":
    if mode == "blocked":
        print(json.dumps({"version": 1, "status": "blocked", "reason": "chrome_unavailable"})); sys.exit(0)
    (ctl / "created").write_text(q["requestId"])
    if mode == "lose":
        sys.exit(1)
    if mode == "uncertain":
        print(json.dumps({"version": 1, "status": "uncertain", "reason": "create_unconfirmed"})); sys.exit(0)
    out = {"version": 1, "status": "ok", "reason": "created", "externalId": state["external"]}
    if state.get("bootOnCreate"):
        out["bootId"] = boot
    print(json.dumps(out)); sys.exit(0)
if q["action"] == "lookup":
    if (ctl / "created").exists():
        print(json.dumps({"version": 1, "status": "ok", "reason": "known", "externalId": state["external"]}))
    else:
        print(json.dumps({"version": 1, "status": "failed", "reason": "not_found"}))
    sys.exit(0)
if q["action"] in ("observe", "bootstrap"):
    assert q["externalId"] == state["external"]
    print(json.dumps({"version": 1, "status": "ok", "reason": "idle", "externalId": state["external"], "bootId": boot}))
    sys.exit(0)
sys.exit(9)
'''

TAILSCALE = r'''#!/usr/bin/python3 -B
import json, sys, pathlib
s = json.loads((pathlib.Path(__file__).resolve().parent / "ts.json").read_text())
if sys.argv[1:] == ["status", "--json"]:
    peers = {"k%d" % i: {"HostName": p["host"], "TailscaleIPs": [p["ip"], "fd7a::1"], "ID": p["id"],
                         "Online": p.get("online", True), "Tags": p.get("tags", [])} for i, p in enumerate(s["peers"])}
    print(json.dumps({"BackendState": "Running", "Peer": peers}))
elif sys.argv[1:3] == ["whois", "--json"]:
    print(json.dumps({"Node": {"StableID": s["whois"].get(sys.argv[3], "nUnknown")}}))
else:
    sys.exit(2)
'''

FLEET = r'''#!/usr/bin/python3 -B
import json, os, sys, time, pathlib
home = pathlib.Path(os.environ["HOME"])
ctl = home / "ctl"
with (ctl / "calls").open("a") as f:
    print(" ".join(sys.argv[1:]), file=f)
args = sys.argv[1:]
if args == ["providers", "--json"]:
    sys.exit(0 if (home / ".config/fleet/policy.json").exists() else 4)
if args == ["replica", "status", "--json"]:
    print(json.dumps({"ok": True, "data": json.loads((ctl / "replica.json").read_text())})); sys.exit(0)
if args == ["replica-io"]:
    data = sys.stdin.buffer.read()
    (ctl / "replica-in").write_bytes(data)
    q = json.loads(data)
    print(json.dumps({"manager": q["manager"], "id": q["id"], "revision": 0, "digest": "", "promoted": False}))
    sys.exit(0)
if args[:2] == ["daemon", "watch"]:
    if not (ctl / "never-ready").exists():
        sys.stderr.write("fleet-watch-ready\n"); sys.stderr.flush()
    while not (ctl / "stop-watch").exists():
        time.sleep(0.05)
    sys.exit(0)
sys.exit(3)
'''


def make_cert(folder, name, ca=True):
    key, cert = folder / (name + ".key"), folder / (name + ".pem")
    args = [OPENSSL, "req", "-x509", "-newkey", "rsa:3072", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "2", "-subj", "/CN=" + name]
    if ca:
        args += ["-addext", "basicConstraints=critical,CA:TRUE",
                 "-addext", "keyUsage=critical,digitalSignature,keyCertSign"]
    sp.run(args, check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    key.chmod(0o600)
    cert.chmod(0o600)
    return cert, key


def program(path, text):
    path.write_text(text)
    path.chmod(0o700)
    return {"path": str(path), "sha256": common.file_digest(str(path))}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_json(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)


class Lab(unittest.TestCase):
    provider = "anthropic"

    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="fcs-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home_b = self.tmp / "b"
        self.home_c = self.tmp / "c"
        for d in (self.home_b / ".config/fleet", self.home_c / ".config/fleet", self.home_c / "ctl"):
            d.mkdir(parents=True, mode=0o700)
        os.chmod(self.home_b / ".config", 0o700)
        os.chmod(self.home_c / ".config", 0o700)
        self.ids = self.home_b / ".config/fleet/cloud-standby"
        self.ids.mkdir(mode=0o700)
        self.b_cert, self.b_key = make_cert(self.ids, "b")
        # Provider adapter, same layout as adapters/<provider>/ so the Fleet digest covers its package.
        pdir = self.tmp / "provider"
        (pdir / "ctl").mkdir(parents=True)
        pkg = pdir / ("fleet_" + self.provider)
        pkg.mkdir()
        (pkg / "x.py").write_text("# fake\n")
        (pkg / "x.py").chmod(0o600)
        exe = pdir / ("fleet-" + self.provider)
        exe.write_text(PROVIDER)
        exe.chmod(0o700)
        self.provider_ctl = pdir / "ctl"
        boot = BOOT if self.provider == "anthropic" else hashlib.sha256((BOOT + "\n").encode()).hexdigest()
        self.provider_state({"boot": boot, "external": EXTERNAL[self.provider]})
        tsdir = self.tmp / "ts"
        tsdir.mkdir()
        self.ts_file = tsdir / "ts.json"
        self.tailnet(peers=[{"host": "fleet-standby-c", "ip": IP, "id": NODE, "tags": ["tag:fleet-standby"]}],
                     whois={IP: NODE})
        ts = program(tsdir / "tailscale", TAILSCALE)
        self.port = free_port()
        plan = {"manager": "pool", "pair": "pair-bc", "failoverSeconds": 8, "provider": self.provider,
                "adapter": {"path": str(exe), "sha256": common.adapter_digest(str(exe))},
                "providerTarget": "default", "name": "standby-c", "generation": 1, "port": 18900,
                "profile": {"tools": {"git": "required"}, "os": "linux"},
                "node": {"hostname": "fleet-standby-c", "tags": ["tag:fleet-standby"]},
                "guestPort": self.port, "bindSeconds": 6}
        self.b_raw = {"version": 1, "package": integrity.package_digest(), "tailscale": ts,
                      "identity": {"certificate": str(self.b_cert), "key": str(self.b_key)},
                      "plans": {"fresh": plan}, "budgetSeconds": 60}
        self.b_config = self.home_b / ".config/fleet/cloud-standby.json"
        write_json(self.b_config, self.b_raw)
        # Guest side.
        fleet = program(self.home_c / "fleet", FLEET)
        self.boot_file = self.tmp / "boot_id"
        self.boot_file.write_text(BOOT + "\n")
        peer = self.home_c / ".config/fleet/peer.pem"
        shutil.copy(self.b_cert, peer)
        peer.chmod(0o600)
        self.c_raw = {"version": 1, "package": integrity.package_digest(), "fleet": fleet,
                      "openssl": {"path": OPENSSL, "sha256": common.file_digest(OPENSSL)},
                      "listen": {"address": "127.0.0.1", "port": self.port},
                      "peer": {"certificate": str(peer)}, "readySeconds": 5,
                      "template": {"version": 1, "manager": {"id": "pool", "failoverSeconds": 8},
                                   "replica": {"id": "pair-bc", "site": "reserve"}}}
        self.c_config = self.home_c / ".config/fleet/cloud-standby-guest.json"
        write_json(self.c_config, self.c_raw)
        self.digest = "d" * 64
        write_json(self.home_c / "ctl/replica.json",
                   {"digest": self.digest, "epoch": 2, "revision": 1, "id": "pair-bc", "manager": "pool",
                    "site": "reserve", "promoted": False})
        original = channel.dial
        channel.dial = lambda ip, port: ("127.0.0.1", port)
        self.addCleanup(setattr, channel, "dial", original)
        self.env = dict(os.environ)
        self.addCleanup(self.restore_env)
        self.guests = []

    def restore_env(self):
        (self.home_c / "ctl/stop-watch").touch()
        for g in self.guests:
            g[1].set()
            g[2].join(5)
            if g[0].proc is not None:
                g[0].proc.wait(10)
        os.environ.clear()
        os.environ.update(self.env)

    def provider_state(self, value):
        (self.provider_ctl / "state.json").write_text(json.dumps(value))

    def provider_calls(self):
        f = self.provider_ctl / "calls"
        return [line.split() for line in f.read_text().splitlines()] if f.exists() else []

    def fleet_calls(self):
        f = self.home_c / "ctl/calls"
        return f.read_text().splitlines() if f.exists() else []

    def tailnet(self, peers, whois):
        self.ts_file.write_text(json.dumps({"peers": peers, "whois": whois}))

    # B side -------------------------------------------------------------------------------------
    def b(self):
        os.environ["HOME"] = str(self.home_b)
        return config.Config(self.b_config)

    def request(self, stage, action=None, rid=None, boot=None, **change):
        q = {"version": 1, "action": action or stage, "stage": stage,
             "target": "fresh", "manager": "pool", "pair": "pair-bc", "failoverSeconds": 8, "epoch": 2}
        q["requestId"] = rid or {"create": "a" * 24, "configure": "b" * 24, "activate": "c" * 24}[stage]
        if stage != "create":
            q["bootId"] = boot
        if stage == "activate":
            q["digest"] = self.digest
        q.update(change)
        return q

    def provision(self, q):
        raw = json.dumps(q).encode()
        out = provision.handle(self.b(), raw)
        self.assertTrue(wire.fleet_accepts(q, json.dumps(out).encode()), out)
        return out

    def journal(self):
        files = list((self.home_b / ".local/state/fleet/cloud-standby/receipts").glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        return json.loads(files[0].read_text())

    # C side -------------------------------------------------------------------------------------
    def guest(self, env=None):
        os.environ["HOME"] = str(self.home_c)
        cfg = guest.GuestConfig(self.c_config)
        os.environ["HOME"] = str(self.home_b)
        g = guest.Guest(cfg, boot_file=str(self.boot_file),
                        environ={"CLAUDE_CODE_REMOTE_SESSION_ID": SESSION} if env is None else env)
        started, stop = threading.Event(), threading.Event()
        t = threading.Thread(target=g.serve, kwargs={"stop": stop, "ready": lambda *a: started.set()}, daemon=True)
        t.start()
        self.assertTrue(started.wait(20))
        self.guests.append((g, stop, t))
        return g

    def stop_guests(self):
        for g in self.guests:
            g[1].set()
            g[2].join(5)
        self.guests = []

    def full(self):
        self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        self.provision(self.request("configure", boot=boot))
        self.provision(self.request("activate", boot=boot))
        return boot

    def stop_reason(self, fn, *args):
        with self.assertRaises(common.Stop) as cm:
            fn(*args)
        return cm.exception.status, cm.exception.reason

    def copy(self, data=None):
        q = {"manager": "pool", "id": "pair-bc", "failoverSeconds": 8}
        if data is not None:
            q["data"] = data
        return transport.handle(self.b(), json.dumps(q).encode())
