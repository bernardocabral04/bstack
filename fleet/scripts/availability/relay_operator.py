#!/usr/bin/env -S python3 -IB
"""Operator side of the relay channel. One private folder per provider, on the observer host.

  relay_operator.py FOLDER init                 key pair, after writing FOLDER/channel.json
  relay_operator.py FOLDER check                try the public path as a VM would, before any turn
  relay_operator.py FOLDER prepare NAME N       reserve one launch and write its command
  relay_operator.py FOLDER enrolled NAME N      take the identity made in the VM and open the channel
  relay_operator.py FOLDER usage NAME N         tokens and costCents read at the provider, JSON on stdin
  relay_operator.py FOLDER close|revoke NAME N  signed stop, or erase the key at once
  relay_operator.py FOLDER settle NAME N        what the provider showed after the end, JSON on stdin
  relay_operator.py FOLDER closing              what is proven closed, released and paid, and what is not
  relay_operator.py FOLDER status               launches, budget and what each relay sees

It never contacts a provider. Whoever owns the session sends launch.sh once, with its own
record of uncertain submissions. Every operation here can be repeated.
"""

import argparse
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # also under python3 -I
sys.dont_write_bytecode = True
from guest import IDENTITY, LOCAL, STABLE, WAIT, Denied, Poller, derive, enroll, post, private, sealed, write_new  # noqa: E402
from relay import ENROLL, HEX, LIFE, NAME, Refused, need  # noqa: E402
from relay_probe import fetch, healthy, valid_resolver  # noqa: E402

LAUNCH = """#!/bin/sh
# One generation of the Fleet availability trial. Runs a fixed Git job on request.
# It ends with the signed stop, with its authorization or by itself after {hours} h.
set -eu
umask 077
d=$(mktemp -d "${{TMPDIR:-/tmp}}/fleet-availability.XXXXXXXX")
ok=
for origin in {origins}; do
  if curl --fail --silent --show-error --max-time 60 {proto} --output "$d/guest.py" "$origin/availability/guest.py" &&
    [ "$(openssl dgst -sha256 -r "$d/guest.py" | cut -c1-64)" = {sha} ]; then ok=1; break; fi
done
[ -n "$ok" ] || {{ echo "FLEET_AVAILABILITY denied executor_unavailable"; exit 3; }}
exec python3 -IB "$d/guest.py" enroll <<'FIM'
{document}
FIM
"""


class Lost(Exception):
    """A relay did not answer. The effect is unknown and the operation can be repeated."""


def call(argv, op, q, timeout=30):
    try:
        r = sp.run([*argv, op], input=json.dumps(q).encode(), capture_output=True, timeout=timeout, check=False)
        doc = json.loads(r.stdout)
    except (OSError, ValueError, sp.SubprocessError):
        raise Lost from None
    if r.returncode == 3 and isinstance(doc, dict) and "refused" in doc:
        raise Refused(str(doc["refused"]))
    if r.returncode != 0 or not isinstance(doc, dict):
        raise Lost
    return doc


def channel(folder):
    """The operator writes this file. The probe pins its digest."""
    file = private(Path(folder)) / "channel.json"
    need(file.is_file(), "channel_missing")
    c = json.loads(private(file).read_bytes())
    need(isinstance(c, dict) and set(c) - {"resolver"} == {"version", "provider", "laboratory", "relays", "turnsPerLaunch", "maxTurns"},
         "channel_invalid")  # fmt: skip
    need(c["version"] == 1 and c["provider"] in ("anthropic", "openai"), "channel_invalid")
    need(type(c["laboratory"]) is bool, "channel_invalid")
    need(type(c["turnsPerLaunch"]) is int and 1 <= c["turnsPerLaunch"] <= 100, "channel_invalid")
    need(type(c["maxTurns"]) is int and 0 <= c["maxTurns"] <= 1000, "channel_invalid")
    need(isinstance(c["relays"], dict) and 1 <= len(c["relays"]) <= 4, "channel_invalid")
    if "resolver" in c:
        need(not c["laboratory"] and valid_resolver(c["resolver"]), "resolver_invalid")
    pattern = LOCAL if c["laboratory"] else STABLE
    for origin, argv in c["relays"].items():
        need(pattern.fullmatch(origin) and not origin.endswith(".trycloudflare.com"), "origin_invalid")
        need(isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv), "channel_invalid")
    return c


class Operator:
    def __init__(self, folder):
        self.folder = Path(folder).absolute()
        need(self.folder.is_dir(), "channel_missing")
        self.c = channel(self.folder)
        self.launches = self.folder / "launches"

    def launch(self, name, number):
        need(NAME.fullmatch(name) and re.fullmatch("[1-9][0-9]{0,5}", number), "request_invalid")
        return self.launches / f"{name}-g{number}", {"name": name, "generation": int(number)}

    def everywhere(self, op, q):
        """Every relay, one by one. One that is lost does not prevent the others."""
        found = {}
        for origin, argv in self.c["relays"].items():
            try:
                found[origin] = call(argv, op, q)
            except Lost:
                found[origin] = None
        return found

    def outcome(self, found, **fields):
        states = {o: r["state"] if r else "unreachable" for o, r in found.items()}
        return {"uncertain": None in found.values(), "relays": states, **fields}

    def init(self):
        self.launches.mkdir(mode=0o700, exist_ok=True)
        key = self.folder / "key.pem"
        if not key.exists():
            made = sp.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072"],
                          capture_output=True, timeout=60, check=True).stdout  # fmt: skip
            with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(made)
        digest = hashlib.sha256((self.folder / "channel.json").read_bytes()).hexdigest()
        return {"probeArgs": [str(self.folder), digest]}

    def public(self):
        """The half of the operator key that a VM needs to return its own."""
        return base64.b64encode(sp.run(
            ["openssl", "pkey", "-in", self.folder / "key.pem", "-pubout", "-outform", "DER"],
            capture_output=True, timeout=30, check=True).stdout).decode()  # fmt: skip

    def front(self, origin, seen):
        """Read-only. Does the public name lead to our relay, with the executor of this checkout?"""
        if seen is None:
            return "relay_unreachable"
        if (instance := healthy(origin, 15)) is None:
            return "public_name_unreachable"
        if instance != seen["instance"] or seen["origin"] != origin:
            return "public_name_leads_elsewhere"
        program = fetch(origin, "guest.py", 15)
        same = program is not None and hashlib.sha256(program).digest() == hashlib.sha256((HERE / "guest.py").read_bytes()).digest()
        return None if same else "executor_differs"

    def check(self, hold=WAIT):
        """Enrol, one held poll and a signed stop from this computer. Spends no turn.

        The network of a provider is another matter: only its first launch can show it.
        """
        found = {}
        for origin, seen in self.everywhere("status", {}).items():
            found[origin] = problem = {"ok": False, "problem": self.front(origin, seen)}
            if problem["problem"]:
                continue
            argv, ident = self.c["relays"][origin], {"name": f"check-{os.urandom(4).hex()}", "generation": 1}
            proof = os.urandom(32).hex()
            ticket = hashlib.sha256(derive(proof, "ticket").encode()).hexdigest()
            try:
                call(argv, "ticket", {**ident, "ticket": ticket, "ttl": 300})
                with tempfile.TemporaryDirectory() as home:
                    state = enroll({**ident, "version": 1, "provider": "openai", "proof": proof, "relays": [origin],
                                    "public": self.public(), "seconds": 300}, Path(home))  # fmt: skip
                    vm = Poller(state, origin)
                    post(origin, vm.enrolment, 20)
                    vm.enrolled = True
                    call(argv, "open", {**ident, "key": vm.key, "ttl": 300})
                    began = time.monotonic()
                    alive = vm.turn(hold)
                    held = round(time.monotonic() - began, 1)
                    call(argv, "close", ident)
                    found[origin] = {"ok": alive and held >= hold * 0.9 and not vm.turn(0), "problem": None,
                                     "heldSeconds": held}  # fmt: skip
                    if not found[origin]["ok"]:
                        found[origin]["problem"] = "poll_not_held"
            except (Lost, Denied, Refused, OSError, ValueError, KeyError, TypeError, sp.SubprocessError):
                problem["problem"] = "public_poll_failed"
            finally:
                with contextlib.suppress(Lost, Refused):
                    call(argv, "revoke", ident)
        return {"ready": all(r["ok"] for r in found.values()), "relays": found, "providerNetwork": "unproven"}

    def launch_text(self, ident, proof, hours):
        """Render from the channel and the reservation, never from a supplied script."""
        origins = list(self.c["relays"])
        document = {**ident, "version": 1, "provider": self.c["provider"], "proof": proof,
                    "public": self.public(), "relays": origins, "seconds": hours * 3600}  # fmt: skip
        return LAUNCH.format(
            hours=hours,
            origins=" ".join(origins),
            proto="--noproxy 127.0.0.1" if self.c["laboratory"] else "--proto =https",
            sha=hashlib.sha256((HERE / "guest.py").read_bytes()).hexdigest(),
            document=json.dumps(document),
        )

    def prepare(self, name, number, wait, hours=27):
        """The turns are spent here, before anything is sent. A launch without news stays spent."""
        path, ident = self.launch(name, number)
        need(0 < wait <= ENROLL and 0 < hours * 3600 <= LIFE, "request_invalid")
        with (self.folder / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fresh = not (path / "launch.json").exists()
            if fresh:
                committed = len(list(self.launches.glob("*/launch.json"))) * self.c["turnsPerLaunch"]
                need(committed + self.c["turnsPerLaunch"] <= self.c["maxTurns"], "turns_over_budget")
                same = [int(p.name.rsplit("-g", 1)[1]) for p in self.launches.glob(f"{name}-g*")
                        if re.fullmatch(re.escape(name) + "-g[0-9]+", p.name)]  # fmt: skip
                need(all(g <= ident["generation"] for g in same), "generation_stale")
                path.mkdir(mode=0o700, exist_ok=True)
                write_new(path / "launch.json", {**ident, "proof": os.urandom(32).hex(), "at": time.time(),
                                                 "hours": hours})  # fmt: skip
        kept = json.loads((path / "launch.json").read_bytes())
        proof, hours = kept["proof"], kept["hours"]
        ticket = hashlib.sha256(derive(proof, "ticket").encode()).hexdigest()
        found = self.everywhere("ticket", {**ident, "ticket": ticket, "ttl": wait})
        script = path / "launch.sh"
        if not script.exists():
            text = self.launch_text(ident, proof, hours)
            with os.fdopen(os.open(script, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(text)
        # `fresh: false` means the command may already have been sent. Look for it before sending again.
        return self.outcome(found, command=str(script), fresh=fresh)

    def enrolled(self, name, number, hours):
        path, ident = self.launch(name, number)
        need(0 < hours * 3600 <= LIFE, "request_invalid")
        need((path / "launch.json").exists(), "launch_missing")
        # The VM ends by itself at that point. A longer authorization would promise work it cannot do.
        need(hours <= json.loads((path / "launch.json").read_bytes())["hours"], "beyond_local_limit")
        file = path / "identity.json"
        if not file.exists():
            proof = json.loads((path / "launch.json").read_bytes())["proof"]
            found = [r["enrolment"] for r in self.everywhere("enrolment", ident).values() if r and r["enrolment"]]
            if not found:
                return {"enrolled": False, "next": "wait"}
            # Two VMs ran the same command, or a relay is lying. Neither identity can be trusted.
            need(all(e == found[0] for e in found), "enrolment_conflict")
            e = found[0]
            need(sealed(proof, "enrolment", e), "enrolment_invalid")
            need(all(e["identity"][k] == ident[k] for k in ident) and set(e["identity"]) == set(IDENTITY),
                 "enrolment_invalid")  # fmt: skip
            r = sp.run(["openssl", "pkeyutl", "-decrypt", "-inkey", self.folder / "key.pem",
                        "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                       input=base64.b64decode(e["box"], validate=True), capture_output=True, timeout=30, check=False)  # fmt: skip
            need(r.returncode == 0 and len(r.stdout) == 32, "enrolment_invalid")
            with contextlib.suppress(FileExistsError):
                write_new(file, {**e["identity"], "key": r.stdout.hex(), "expiresAt": int(time.time() + hours * 3600)})
        me = json.loads(file.read_bytes())
        left = me["expiresAt"] - time.time()
        need(left > 0, "expired")
        found = self.everywhere("open", {**ident, "key": derive(me["key"], "channel"), "ttl": left})
        return self.outcome(found, enrolled=True, identity=str(file))

    def usage(self, name, number, q):
        """Only what a person or an official report said. Turns stay as reserved."""
        path, _ = self.launch(name, number)
        need((path / "launch.json").exists(), "launch_missing")
        need(isinstance(q, dict) and set(q) == {"tokens", "costCents"}, "request_invalid")
        need(all(v is None or type(v) in (int, float) and v >= 0 for v in q.values()), "request_invalid")
        temp = path / "usage.tmp"
        temp.unlink(missing_ok=True)
        write_new(temp, q)
        temp.replace(path / "usage.json")
        return q

    def settle(self, name, number, q):
        """After the end, what a person saw at the provider. Later facts are added, never replaced."""
        path, _ = self.launch(name, number)
        need((path / "launch.json").exists(), "launch_missing")
        need(isinstance(q, dict) and set(q) == {"archived", "released", "tokens", "costCents", "evidence"},
             "request_invalid")  # fmt: skip
        need(all(type(q[k]) is bool for k in ("archived", "released")), "request_invalid")
        need(all(q[k] is None or type(q[k]) in (int, float) and 0 <= q[k] < 1e12 for k in ("tokens", "costCents")),
             "request_invalid")  # fmt: skip
        # SHA-256 of a private file with the provider's own record. An archive or a policy is not one.
        need(q["evidence"] is None or isinstance(q["evidence"], str) and HEX.fullmatch(q["evidence"]), "request_invalid")
        need(q["evidence"] or not q["released"] and q["costCents"] is None, "evidence_missing")
        with (self.folder / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            known = settled(path)
            if not known or {k: known[-1][k] for k in q} != q:
                write_new(path / f"settled-{len(known) + 1:04d}.json", {**q, "at": time.time()})
        return {**q, "entries": len(settled(path))}

    def closing(self):
        """Every launch, also the ones without news. Each fact stands alone and nothing is inferred."""
        seen = self.everywhere("status", {})
        rows = []
        for file in sorted(self.launches.glob("*/launch.json")):
            launch, path = json.loads(file.read_bytes()), file.parent
            ident = {k: launch[k] for k in ("name", "generation")}
            views = [next((g for g in r["generations"] if all(g[k] == ident[k] for k in ident)), None) if r else None
                     for r in seen.values()]  # fmt: skip
            if views and all(v and v["stopAnswered"] for v in views):
                executor = "stopped"
            elif time.time() > launch["at"] + ENROLL + launch["hours"] * 3600:
                executor = "limit_passed"  # the ticket and the longest life have both ended
            elif any(v and v["stopAnswered"] for v in views):
                executor = "stopping"  # it still polls the relay that did not tell it to stop
            elif all(v and not v["enrolled"] and v["state"] in ("revoked", "expired") for v in views):
                executor = "never_enrolled"
            else:
                executor = "unproven"
            fact = (settled(path) or [{}])[-1]
            missing = []
            if executor in ("stopping", "unproven"):
                missing.append("executor")
            missing += [k for k, ok in (("archive", fact.get("archived")), ("release", fact.get("released")),
                                        ("cost", fact.get("costCents") is not None)) if not ok]  # fmt: skip
            rows.append({**ident, "executor": executor, "archived": fact.get("archived", False),
                         "release": "confirmed" if fact.get("released") else "unproven",
                         "turns": self.c["turnsPerLaunch"], "tokens": fact.get("tokens"),
                         "costCents": fact.get("costCents"), "evidence": fact.get("evidence"),
                         "missing": missing})  # fmt: skip
        costs, tokens = [r["costCents"] for r in rows], [r["tokens"] for r in rows]
        return {
            "provider": self.c["provider"],
            "laboratory": self.c["laboratory"],
            "closed": bool(rows) and not any(r["missing"] for r in rows),
            "launches": rows,
            "total": {
                "turns": len(rows) * self.c["turnsPerLaunch"],
                "tokens": None if None in tokens else sum(tokens),  # unknown is not zero
                "costCents": None if None in costs else sum(costs),
                "knownCostCents": sum(c or 0 for c in costs),
            },
        }

    def end(self, op, name, number):
        _, ident = self.launch(name, number)
        return self.outcome(self.everywhere(op, ident))

    def status(self):
        launched = sorted(p.parent.name for p in self.launches.glob("*/launch.json"))
        spent = len(launched) * self.c["turnsPerLaunch"]
        return {
            "provider": self.c["provider"],
            "laboratory": self.c["laboratory"],
            "launches": launched,
            "turns": {"committed": spent, "limit": self.c["maxTurns"]},
            "launchesLeft": max(0, (self.c["maxTurns"] - spent) // self.c["turnsPerLaunch"]),
            "relays": {o: r["generations"] if r else "unreachable" for o, r in self.everywhere("status", {}).items()},
        }


def settled(path):
    return [json.loads(f.read_bytes()) for f in sorted(path.glob("settled-*.json"))]


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    alone = ("init", "status", "check", "closing")
    for name in (*alone, "prepare", "enrolled", "usage", "close", "revoke", "settle"):
        p = sub.add_parser(name)
        if name not in alone:
            p.add_argument("name")
            p.add_argument("generation")
        if name == "prepare":
            p.add_argument("--wait", type=float, default=3600, help="seconds until the ticket expires")
            p.add_argument("--hours", type=float, default=27, help="limit that the VM enforces alone")
        if name == "enrolled":
            p.add_argument("--hours", type=float, default=26, help="life of this generation")
    o = ap.parse_args(argv)
    try:
        op = Operator(o.folder)
        out = {
            "init": op.init,
            "status": op.status,
            "check": op.check,
            "closing": op.closing,
            "settle": lambda: op.settle(o.name, o.generation, json.load(sys.stdin)),
            "prepare": lambda: op.prepare(o.name, o.generation, o.wait, o.hours),
            "enrolled": lambda: op.enrolled(o.name, o.generation, o.hours),
            "usage": lambda: op.usage(o.name, o.generation, json.load(sys.stdin)),
            "close": lambda: op.end("close", o.name, o.generation),
            "revoke": lambda: op.end("revoke", o.name, o.generation),
        }[o.action]()
        print(json.dumps(out, indent=1))
        return 5 if out.get("uncertain") or out.get("ready") is False or out.get("closed") is False else 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    except (OSError, ValueError, KeyError, TypeError, sp.SubprocessError):
        print(json.dumps({"failed": o.action}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
