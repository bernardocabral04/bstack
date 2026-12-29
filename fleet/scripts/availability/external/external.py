#!/usr/bin/env -S python3 -IB
"""A destination of relay.py outside every computer of the fleet: one temporary Cloudflare Worker.

  external.py FOLDER stage --account ID --subdomain NAME --hours N   write FOLDER/deploy. Contacts nothing
  external.py FOLDER look | up | stop | down [--abandon]   as destination_host.py, one JSON line on stdout
  external.py FOLDER host                                  the same four, as JSON on stdin
  external.py FOLDER OPERATION                             the operations of relay.py, same contract

It never deploys, removes or reads anything in the Cloudflare account. The owner does that with the
commands that `stage` shows. FOLDER stays with the observer and holds the only key that gives orders.
FOLDER/deploy has no secret. See tests/cloud/rc62/external/README.md.
"""

import argparse
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import subprocess as sp
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # also under python3 -I
sys.dont_write_bytecode = True
from guest import LOCAL, STABLE, Stay, canonical, private, write_new  # noqa: E402

AGENT = "fleet-availability/1"  # Cloudflare refuses the default name of urllib with error 1010
RELAY = ("ticket", "enrolment", "open", "close", "revoke", "status", "ask", "place")
HOST = ("look", "up", "stop", "down")
RELAYED = {"active": "running", "paused": "stopped", "inactive": "stopped", "sealed": "sealed"}
BODY = 1 << 15
WAITING = 24  # hours to deploy and activate after `stage`
SOON = 2
# https://www.cloudflare.com/ips/, read on 2026-12-25. An address outside gives `null`, never independence.
CLOUDFLARE = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 "
    "190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 "
    "104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 "
    "2405:b500::/32 2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32").split()]  # fmt: skip


class Refused(Exception):
    """A definite answer without effects."""


class Lost(Exception):
    """No answer, or not from our Worker. The effect is unknown and the order can be repeated."""


def need(ok, reason):
    if not ok:
        raise Refused(reason)


def openssl(*argv):
    return sp.run(["openssl", *map(str, argv)], capture_output=True, timeout=30, check=True).stdout


def stage(folder, account, name, hours, laboratory=None):
    """Everything that a deployment needs, with a new name and a new key. `laboratory` is a loopback origin."""
    need(re.fullmatch("[a-f0-9]{32}", account) and re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", name), "account_invalid")
    need(1 <= hours <= 168, "hours_invalid")
    folder = Path(folder).absolute()
    folder.mkdir(mode=0o700, exist_ok=True)
    need(not os.listdir(private(folder)), "folder_not_empty")
    ident = os.urandom(6).hex()
    service = f"fleet-availability-{ident}"
    origin = laboratory or f"https://{service}.{name}.workers.dev"
    need((LOCAL if laboratory else STABLE).fullmatch(origin), "origin_invalid")
    key, deploy = folder / "operator.pem", folder / "deploy"
    openssl("genpkey", "-algorithm", "ED25519", "-out", key)
    key.chmod(0o600)
    public = base64.b64encode(openssl("pkey", "-in", key, "-pubout", "-outform", "DER")[-32:]).decode()
    deploy.mkdir(mode=0o700)
    worker, program = (HERE / "worker.mjs").read_bytes(), (HERE.parent / "guest.py").read_bytes()
    build = hashlib.sha256(worker + program).hexdigest()
    (deploy / "worker.mjs").write_bytes(worker)
    (deploy / "guest.txt").write_bytes(program)
    (deploy / "retired.mjs").write_text("export default { fetch: () => new Response(null, { status: 410 }) };\n")
    before = int(time.time() + WAITING * 3600)
    config = {
        "name": service, "account_id": account, "main": "worker.mjs", "compatibility_date": "2026-12-08",
        "compatibility_flags": ["nodejs_compat"], "workers_dev": True, "preview_urls": False, "send_metrics": False,
        "observability": {"enabled": False},
        "vars": {"ID": ident, "ORIGIN": origin, "OPERATOR": public, "BUILD": build, "BEFORE": str(before),
                 "SECONDS": str(int(hours * 3600)), "LABORATORY": "yes" if laboratory else "no"},
        "durable_objects": {"bindings": [{"name": "DESTINATION", "class_name": "Destination"}]},
        "migrations": [{"tag": "v1", "new_sqlite_classes": ["Destination"]}],
    }  # fmt: skip
    retire = {**config, "main": "retired.mjs", "workers_dev": False,
              "migrations": [*config["migrations"], {"tag": "v2", "deleted_classes": ["Destination"]}]}  # fmt: skip
    del retire["vars"], retire["durable_objects"]
    (deploy / "wrangler.json").write_text(json.dumps(config, indent=1))
    (deploy / "retire.json").write_text(json.dumps(retire, indent=1))
    # Written last. Without it the folder is not a destination.
    write_new(folder / "external.json", {"version": 1, "id": ident, "origin": origin, "service": service, "build": build,
                                         "hours": hours, "activateBefore": before, "laboratory": bool(laboratory)})  # fmt: skip
    return {"origin": origin, "service": service, "hours": hours, "activateBefore": before, "deploy": str(deploy),
            "owner": commands()}  # fmt: skip


def commands():
    """For the owner of the account, inside FOLDER/deploy. Shown, never run."""
    return {"check": "wrangler deploy --config wrangler.json --dry-run",
            "deploy": "wrangler deploy --config wrangler.json --strict",
            "retire": "wrangler deploy --config retire.json",
            "remove": "wrangler delete --config retire.json"}  # fmt: skip


class External:
    def __init__(self, folder):
        self.folder = private(Path(folder).absolute())
        file = self.folder / "external.json"
        need(file.is_file(), "external_missing")
        self.c = json.loads(private(file).read_bytes())
        self.origin = self.c["origin"]

    def send(self, path, body=None, headers=None, timeout=20):
        """One request, never repeated here. Returns the status, whether it is our Worker, and the text."""
        request = urllib.request.Request(self.origin + path, body, {"User-Agent": AGENT, **(headers or {})})
        try:
            try:
                r = urllib.request.build_opener(Stay).open(request, timeout=timeout)
            except urllib.error.HTTPError as e:
                r = e
            with r:
                return r.status, r.headers.get("x-fleet-destination") == self.c["id"], r.read(1 << 22)
        except (OSError, ValueError, http.client.HTTPException):
            raise Lost("unreachable") from None

    def order(self, operation, request, timeout=20):
        nonce = os.urandom(16).hex()
        body = canonical({"origin": self.origin, "operation": operation, "request": request, "at": time.time(), "nonce": nonce})
        need(len(body) <= BODY, "request_invalid")
        with tempfile.NamedTemporaryFile(dir=self.folder, prefix=".order-") as f:  # Ed25519 needs a file with a size
            f.write(b"fleet-availability-operator\0" + body)
            f.flush()
            signature = openssl("pkeyutl", "-sign", "-rawin", "-inkey", private(self.folder / "operator.pem"), "-in", f.name)
        status, ours, raw = self.send("/availability/operator", body, {
            "Content-Type": "application/json", "X-Fleet-Signature": base64.b64encode(signature).decode()}, timeout)  # fmt: skip
        if not ours:
            edge = re.search(rb"error code: ([0-9]{4})", raw)
            raise Lost(f"cloudflare_{edge[1].decode()}" if edge else "not_our_worker")
        try:
            doc = json.loads(raw)
            if status == 403:
                raise Refused(str(doc["refused"]))
            if status != 200 or doc["nonce"] != nonce:
                raise Lost("unavailable")
            return doc["reply"]
        except (ValueError, KeyError, TypeError):
            raise Lost("unavailable") from None

    def deployed(self):
        """False only with the 404 that Cloudflare gives for a name without a Worker."""
        status, ours, _ = self.send("/availability/health")
        if not ours and status != 404:
            raise Lost("not_our_worker")
        return ours

    # As destination_host.py

    def where(self, mode, build):
        """What it shares with another destination. Two Workers always share everything.

        `null` means not proven: laboratory, not active, other code, a proxy in between, or an address
        that is not of Cloudflare.
        """
        nothing = {"computer": None, "internet": None}
        name = self.origin.removeprefix("https://")
        if self.c["laboratory"] or mode != "active" or build != self.c["build"] or not name.endswith(".workers.dev"):
            return nothing
        if urllib.request.getproxies().get("https") and not urllib.request.proxy_bypass(name):
            return nothing
        try:
            seen = {ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)}
        except (OSError, ValueError):
            return nothing
        if not seen or not all(any(ip in n for n in CLOUDFLARE) for ip in seen):
            return nothing
        mark = hashlib.sha256(b"cloudflare-workers").hexdigest()[:16]
        return {"computer": mark, "internet": mark}

    def shown(self, d):
        left = None if d["until"] is None or d["mode"] == "sealed" else round((d["until"] - time.time()) / 3600, 2)
        return {"relay": RELAYED[d["mode"]], "mode": d["mode"], "port": None, "instance": d["instance"], "live": d["live"],
                "until": d["until"], "hoursLeft": left, "meter": d["meter"], **self.where(d["mode"], d["build"])}  # fmt: skip

    def look(self, _=None):
        rest = {"system": "cloudflare-workers", "service": self.c["service"], "owner": commands()}
        if not self.deployed():
            entry = {"kind": "cloudflare-workers", "allowed": True, "public": False, "leadsHere": False, "alsoServes": []}
            return {"computer": None, "internet": None, "relay": "absent", "mode": "absent", "port": None, "instance": None,
                    "live": [], "entry": entry, "problems": ["not_deployed"], "warnings": [], **rest}  # fmt: skip
        d = self.order("look", {})
        problems, found = [], self.shown(d)
        if d["build"] != self.c["build"]:
            problems.append("code_differs")
        if d["mode"] == "sealed":
            problems.append("destination_sealed")
        warnings = ["ends_soon"] if found["hoursLeft"] is not None and found["hoursLeft"] < SOON else []
        entry = {"kind": "cloudflare-workers", "allowed": True, "public": d["mode"] == "active", "leadsHere": True,
                 "alsoServes": []}  # fmt: skip
        return {**found, "entry": entry, "problems": problems, "warnings": warnings, **rest}

    def up(self, _=None):
        need(self.deployed(), "not_deployed")
        need(self.order("look", {})["build"] == self.c["build"], "code_differs")
        return self.shown(self.order("activate", {}))

    def stop(self, _=None):
        if not self.deployed():
            return {"relay": "absent"}
        d = self.order("look", {})
        return self.shown(self.order("pause", {}) if d["mode"] in ("active", "paused") else d)

    def down(self, q):
        """First our part, erase and seal. Then the owner removes the Worker and this says `absent`."""
        if not self.deployed():
            return {"relay": "absent", "entryOpen": False}
        d = self.order("seal", {"abandon": q.get("abandon") is True})
        return {"relay": "sealed", "entryOpen": True, "abandoned": d["abandoned"], "service": self.c["service"],
                "owner": commands()}  # fmt: skip

    def host(self, q):
        need(isinstance(q, dict) and q.get("action") in HOST and q.get("origin") == self.origin, "request_invalid")
        return getattr(self, q["action"])(q)

    # As relay.py

    def relay(self, operation, q):
        if operation == "place":
            try:
                d = self.order("look", {})
                return self.where(d["mode"], d["build"])
            except (Refused, Lost):
                return {"computer": None, "internet": None}
        need(isinstance(q, dict), "request_invalid")
        held = q.get("deadline") if operation == "ask" and type(q.get("deadline")) in (int, float) else 0
        try:
            return self.order(operation, q, 20 + min(max(held, 0), 120))
        except Refused as e:
            if str(e) in ("inactive", "sealed"):  # as a relay without its folder: unreachable, not an answer
                raise Lost(str(e)) from None
            raise


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("stage")
    p.add_argument("--account", required=True, help="ID of the Cloudflare account")
    p.add_argument("--subdomain", required=True, help="its workers.dev name, without the suffix")
    p.add_argument("--hours", type=float, required=True, help="life after `up`, from 1 to 168. It cannot be extended")
    for name in ("host", *HOST, *RELAY):
        p = sub.add_parser(name)
        if name == "down":
            p.add_argument("--abandon", action="store_true", help="also with a generation that was not closed")
    o = ap.parse_args(argv)
    try:
        if o.action == "stage":
            out = stage(o.folder, o.account, o.subdomain, o.hours)
        else:
            e = External(o.folder)
            if o.action in HOST:
                out = getattr(e, o.action)({"abandon": getattr(o, "abandon", False)})
            else:
                q = json.loads(sys.stdin.buffer.read(BODY) or b"{}")
                out = e.host(q) if o.action == "host" else e.relay(o.action, q)
        print(json.dumps(out))
        return 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 0 if o.action == "host" else 3  # there, a refusal is part of the reply
    except Lost as e:
        print(json.dumps({"failed": o.action, "why": str(e)}))
        return 1
    except (KeyError, TypeError, ValueError):
        print(json.dumps({"refused": "request_invalid"}))
        return 3
    except (OSError, sp.SubprocessError):
        print(json.dumps({"failed": o.action, "why": "local"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
