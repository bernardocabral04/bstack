#!/usr/bin/env python3
"""Probe over relay.py. The VM comes for its work, so no slot costs a model turn.

  relay_probe.py FOLDER SHA256    one JSON request on stdin, one JSON reply on stdout

FOLDER is the operator folder of this provider and SHA256 pins its channel.json. This
file opens no session and never judges a receipt. One file, standard library only.
"""

import hashlib
import http.client
import ipaddress
import json
import os
import re
import signal
import subprocess as sp
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

RECENT = 40  # longer than one held poll plus the longest pause of the executor


def fetch(origin, name, timeout):
    try:
        request = urllib.request.Request(f"{origin}/availability/{name}", headers={"User-Agent": "fleet-availability/1"})
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return r.read(1 << 18)
    except urllib.error.HTTPError as error:
        error.close()
        return None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def healthy(origin, timeout):
    """Is the public side of our own relay up? If not, the silence says nothing about the VM."""
    try:
        return json.loads(fetch(origin, "health", timeout) or b"")["instance"]
    except (ValueError, KeyError, TypeError):
        return None


def valid_resolver(url):
    # Explicit opt-in. No userinfo, query string or arbitrary curl options in channel.json.
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]{1,5})?/[a-zA-Z0-9._/-]+", url))


def look_from_outside(origin, resolver, timeout=30):
    """Match the public HTTPS path, even if the system resolver returns a private address."""
    if not valid_resolver(resolver) or not origin.startswith("https://"):
        return None
    # --noproxy alone does not cover curl's DoH request.
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    try:
        r = sp.run(["curl", "-q", "--silent", "--proto", "=https", "--max-time", str(timeout),
                    "--user-agent", "fleet-availability/1", "--doh-url", resolver, "--write-out", "\n%{http_code} %{remote_ip}",
                    f"{origin}/availability/health"], capture_output=True, text=True, timeout=timeout + 1,
                   check=False, env=env)
        if r.returncode:
            return None
        body, tail = r.stdout.rsplit("\n", 1)
        status, ip = tail.split()
        address = ipaddress.ip_address(ip)
        if status != "200" or not address.is_global or address.is_multicast:
            return None
        instance = json.loads(body)["instance"]
        return instance if isinstance(instance, str) and instance else None
    except (OSError, sp.SubprocessError, ValueError, KeyError, TypeError):
        return None


def usage(folder, turns):
    """One entry per reserved launch, answered or not. An unknown value stays unknown."""
    entries = []
    for file in sorted((folder / "launches").glob("*/launch.json")):
        said = file.parent / "usage.json"
        known = json.loads(said.read_bytes()) if said.exists() else {}
        entries.append({"id": f"launch-{file.parent.name}", "turns": turns,
                        "tokens": known.get("tokens"), "costCents": known.get("costCents")})  # fmt: skip
    return entries


def observe(c, folder, q):
    end = time.monotonic() + q["deadline"]
    body = json.dumps({**{k: q[k] for k in ("trial", "index", "challenge", "workers", "lookup")},
                       "deadline": max(0.1, q["deadline"] * 0.85)}).encode()  # fmt: skip
    answers, fronts, children = {}, {}, []
    changed = threading.Condition()

    def ask(origin, argv):
        out = None
        try:
            p = sp.Popen([*argv, "ask"], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, start_new_session=True)
            children.append(p)
            raw, _ = p.communicate(body)
            out = json.loads(raw) if p.returncode == 0 else None
        except (OSError, ValueError):
            pass
        with changed:
            answers[origin] = out
            changed.notify()

    def front(origin):
        timeout = q["deadline"] * 0.85
        if "resolver" in c:
            found = look_from_outside(origin, c["resolver"], timeout)
        elif origin.endswith(".ts.net"):
            found = None  # Split DNS can reach a private service even after the public entry disappears.
        else:
            found = healthy(origin, timeout)
        with changed:
            fronts[origin] = found
            changed.notify()

    relays = c["relays"]
    for origin, argv in relays.items():
        threading.Thread(target=ask, args=(origin, argv), daemon=True).start()
        threading.Thread(target=front, args=(origin,), daemon=True).start()

    def settled():
        if any(a and a["complete"] and a["receipts"] for a in answers.values()):
            return True  # the other relays can only repeat it
        return len(answers) == len(fronts) == len(relays)

    with changed:
        while not settled() and (left := end - time.monotonic()) > 0:
            changed.wait(left)
        got, up = {o: a for o, a in answers.items() if a}, dict(fronts)
    for p in children:
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    receipts = {json.dumps(r, sort_keys=True): r for a in got.values() for r in a["receipts"]}
    current = any(r.get("index") == q["index"] for r in receipts.values())
    polled = {}
    for a in got.values():
        for name, generation, age in a["polled"]:
            polled[(name, generation)] = min(age, polled.get((name, generation), age))
    # A relay counts as reachable by the VM only if its public name leads to the relay we asked.
    usable = [o for o, a in got.items() if up.get(o) and up[o] == a["instance"]]
    return {
        "version": 1,
        "transport": "ok" if current else "unknown" if usable else "channel_down",
        "http": None,
        "receipts": list(receipts.values()),
        "notes": sorted({n for a in got.values() for n in a["notes"]}),
        "lifecycle": [
            {"name": n, "generation": g, "state": "running" if age < RECENT else "unknown"}
            for (n, g), age in sorted(polled.items())
        ],
        "usage": usage(folder, c["turnsPerLaunch"]),
    }


def main(folder, digest):
    os.umask(0o077)
    folder = Path(folder)
    raw = (folder / "channel.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise SystemExit("channel_changed")
    c, q = json.loads(raw), json.load(sys.stdin)
    if q["action"] == "describe":
        committed = len(usage(folder, 0)) * c["turnsPerLaunch"]
        effects = {"createsSessions": False, "schedules": False, "turnsPerSlot": 0, "turnsCommitted": committed}
        # A name that is not public HTTPS can never carry a real measurement, whatever the file says.
        laboratory = c["laboratory"] or not all(o.startswith("https://") for o in c["relays"])
        return {"version": 1, "provider": c["provider"], "laboratory": laboratory, "effects": effects}
    return observe(c, folder, q)


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:])), flush=True)
    os._exit(0)  # a call to a dead relay may still be waiting
