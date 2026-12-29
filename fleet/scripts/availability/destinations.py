#!/usr/bin/env -S python3 -IB
"""Prepare, prove and take away the independent HTTPS destinations of relay.py.

  destinations.py FOLDER new ORIGIN=HOST:PORT ...    HOST is `local` or a name of ssh, PORT is on its loopback
                             ORIGIN=external:PATH    not a computer of ours. PATH is the folder of external/external.py
  destinations.py FOLDER plan                        read-only: what is in the way on each computer
  destinations.py FOLDER up | stop                   start the relays, or pause them and keep the state
  destinations.py FOLDER channel PROVIDER --max-turns N [--resolver URL]   pin the channel in FOLDER/PROVIDER
  destinations.py FOLDER gate ORIGIN                 what the observer may do there, as one restricted SSH key
  destinations.py FOLDER verify PROVIDER             the whole public path, without a turn
  destinations.py FOLDER down [--abandon]            remove every relay and check that nothing is left

It never opens the public entry. That is a decision of the owner of the name, and `plan`
shows the commands. Every operation can be repeated. Code 5 means that something is not
proven yet, 3 a refusal without effects. See docs/availability.md.
"""

import argparse
import datetime
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess as sp
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # also under python3 -I
sys.dont_write_bytecode = True
from guest import STABLE, Stay, private, write_new  # noqa: E402
from relay import OPERATIONS, Refused, need  # noqa: E402
from relay_operator import Lost, Operator  # noqa: E402
from relay_probe import look_from_outside, valid_resolver  # noqa: E402

HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
EXTERNAL = [sys.executable, "-IB", str(HERE / "external/external.py")]
CLIENT = {"User-Agent": "fleet-availability/1"}  # some public entries refuse the default name of urllib
DAYS = 3  # a certificate must outlive the day, its launch and its end


def ssh(host, sockets):
    """One connection for all the commands. A computer may refuse a burst of new ones, and `check` alone
    makes five. It closes after three idle minutes, or 15 s after the network is gone."""
    return ["ssh", "-oBatchMode=yes", "-oConnectTimeout=15", "-oServerAliveInterval=5", "-oServerAliveCountMax=3",
            "-oControlMaster=auto", "-oControlPersist=180", f"-oControlPath={sockets}/{host}", host]  # fmt: skip


def there(argv, q, timeout=180):
    """Send destination_host.py and one request over stdin. Nothing is installed to run it."""
    program = (HERE / "destination_host.py").read_text()
    return answer(argv, program + f"\nprint(json.dumps(main(json.loads({json.dumps(q)!r}))))\n", timeout)


def answer(argv, text, timeout=180):
    try:
        r = sp.run(argv, input=text.encode(), capture_output=True, timeout=timeout, check=False)
        doc = json.loads(r.stdout)
        if r.returncode or not isinstance(doc, dict):
            raise Lost
        return doc
    except (OSError, ValueError, sp.SubprocessError):
        raise Lost from None


def proxied(name):
    """The proxy that this computer would use, as urllib reads it from the environment."""
    found = urllib.request.getproxies().get("https")
    return urlsplit(found) if found and not urllib.request.proxy_bypass(name) else None


def look_from_here(origin):
    """What a client sees under this name: address, certificate and nothing besides the relay."""
    name, proxy = origin[8:], proxied(origin[8:])
    seen = {"view": "proxy" if proxy else None, "certificateDays": None, "rootStatus": None}
    try:
        if not proxy:
            ips = {ipaddress.ip_address(a[4][0]) for a in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)}
            seen["view"] = "public" if all(i.is_global for i in ips) else "private"
        c = http.client.HTTPSConnection(*((proxy.hostname, proxy.port) if proxy else (name, 443)), timeout=20,
                                        context=ssl.create_default_context())  # fmt: skip
        if proxy:
            c.set_tunnel(name, 443)
        c.connect()
        until = ssl.cert_time_to_seconds(c.sock.getpeercert()["notAfter"])
        seen["certificateDays"] = round((until - datetime.datetime.now().timestamp()) / 86400, 1)
        c.request("GET", "/", headers=CLIENT)
        seen["rootStatus"] = c.getresponse().status
        c.close()
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        pass
    return seen


def entry_open(origin):
    """After `down`. Any HTTP answer means that the entry is still there, without a relay behind it."""
    try:
        with urllib.request.build_opener(Stay).open(
                urllib.request.Request(origin + "/availability/health", headers=CLIENT), timeout=20):  # fmt: skip
            return True
    except urllib.error.HTTPError as e:
        e.close()
        return True
    except (OSError, ValueError, http.client.HTTPException):
        return False


class Destinations:
    def __init__(self, folder, only=None, here=None):
        self.folder = private(Path(folder)).absolute()
        file = self.folder / "destinations.json"
        need(file.is_file(), "destinations_missing")
        c = json.loads(private(file).read_bytes())
        self.id, self.all, self.here = c["id"], c["destinations"], here
        need(all(o is None or o in self.all for o in (only, here)), "origin_unknown")
        # Short, because of the limit of a socket name, and in the home, because /tmp is shared and gets cleaned.
        self.sockets = Path.home() / f".fleet-availability-{self.id}.ssh"
        self.some = {o: d for o, d in self.all.items() if (only or here) in (None, o)}

    @staticmethod
    def new(folder, pairs):
        found = {}
        for pair in pairs:
            m = re.fullmatch(r"(https://[^=]+)=(?:external:(?P<path>/.+)|([^:=]+):([0-9]{4,5}))", pair)
            need(m and STABLE.fullmatch(m[1]) and not m[1].endswith(".trycloudflare.com"), "origin_invalid")
            if m["path"]:
                need(m[1] not in found and os.path.normpath(m["path"]) == m["path"], "destination_invalid")
                found[m[1]] = {"external": m["path"]}
                continue
            need(HOST.fullmatch(m[3]) and 1024 <= int(m[4]) <= 65535 and m[1] not in found, "destination_invalid")
            found[m[1]] = {"host": m[3], "port": int(m[4])}
        need(1 <= len(found) <= 4, "destination_invalid")
        folder = Path(folder)
        folder.mkdir(mode=0o700, exist_ok=True)
        try:
            write_new(private(folder) / "destinations.json",
                      {"version": 1, "id": os.urandom(6).hex(), "destinations": found})  # fmt: skip
        except FileExistsError:
            raise Refused("destinations_exist") from None
        return {"destinations": found, "next": "plan"}

    def reach(self, host):
        """The start of a command on that computer, or nothing for this one."""
        if host == "local":
            return []
        self.sockets.mkdir(mode=0o700, exist_ok=True)
        private(self.sockets)
        return ssh(host, self.sockets)

    def hang_up(self, forget=False):
        """Close our connections. True when none is left."""
        for host in {d["host"] for d in self.some.values() if "host" in d} - {"local"}:
            if (self.sockets / host).exists():
                sp.run([*ssh(host, self.sockets)[:-1], "-O", "exit", host], capture_output=True, timeout=20, check=False)
        if not self.sockets.exists():
            return True
        left = list(self.sockets.iterdir())
        if forget and not left:
            self.sockets.rmdir()
        return not left

    def each(self, action, **more):
        """One by one. A computer that does not answer does not prevent the others."""
        found = {}
        for origin, d in self.some.items():
            try:
                if "external" in d:
                    q = {"action": action, "origin": origin, "abandon": more.get("abandon", False)}
                    found[origin] = answer([*EXTERNAL, d["external"], "host"], json.dumps(q))
                    continue
                argv = self.reach("local" if origin == self.here else d["host"])
                argv = [*argv, "python3 -IB -"] if argv else [sys.executable, "-IB", "-"]
                found[origin] = there(argv, {"action": action, "id": self.id, "origin": origin, "port": d["port"], **more})
            except Lost:
                found[origin] = {"lost": True}
        return found

    @staticmethod
    def fine(found):
        return all("lost" not in r and "refused" not in r for r in found.values())

    @staticmethod
    def together(looks):
        """Two names help only as far as the things that they do not share."""
        shared = []
        for key, reason in (("computer", "same_computer"), ("internet", "same_internet")):
            values = [r.get(key) for r in looks.values()]
            if None in values:
                shared.append(reason + "_unknown")
            elif len(set().union(*(v.split() for v in values))) < sum(len(v.split()) for v in values):
                shared.append(reason)
        return shared if len(looks) > 1 else ["single_destination"]

    def plan(self):
        found = self.each("look")
        for origin, r in found.items():
            port, entry = self.all[origin].get("port"), r.get("entry")
            if entry and port:  # shown, never run
                # Both commands act on the whole port. Over other content one publishes it and the other erases it.
                mine = "name_already_serves_other_content" not in r["problems"]
                r["entry"] = {**entry, "open": f"tailscale funnel --bg --https=443 http://127.0.0.1:{port}" if mine else None,
                              "close": "tailscale funnel --https=443 off" if mine else None}  # fmt: skip
        return {"clear": self.fine(found) and not any(r["problems"] for r in found.values()),
                "shared": self.together(found), "destinations": found}  # fmt: skip

    def up(self):
        found = self.each("up", files={n: (HERE / n).read_text() for n in ("guest.py", "relay.py", "destination_host.py")})
        return {"up": self.fine(found), "destinations": found}

    def stop(self):
        found = self.each("stop")
        return {"stopped": self.fine(found), "connectionsClosed": self.hang_up(), "destinations": found}

    def down(self, abandon):
        found = self.each("down", abandon=abandon)
        for origin, r in found.items():
            if "external" not in self.all[origin]:
                r["entryOpen"] = entry_open(origin)
            else:  # it knows better: a name that was taken away may still answer. Without its word it is open.
                r["entryOpen"] = r.get("entryOpen") is not False
        gone = self.fine(found) and all(r["relay"] == "absent" for r in found.values())
        closed = self.hang_up(forget=gone and self.some == self.all)
        return {"gone": gone and closed and not any(r["entryOpen"] for r in found.values()),
                "connectionsClosed": closed, "destinations": found}  # fmt: skip

    def program(self, home="$HOME"):
        base = f"{home}/.fleet-availability-{self.id}"
        return f"{base}/relay.py", f"{base}/state"

    def channel(self, provider, turns, resolver=None):
        """The operator folder, ready for relay_operator.py. The limit is the one that was approved."""
        need(resolver is None or valid_resolver(resolver), "resolver_invalid")
        relays = {}
        for origin, d in self.all.items():
            if "external" in d:
                relays[origin] = [*EXTERNAL, d["external"]]
                continue
            far = self.reach(d["host"])
            relays[origin] = [*far, "python3 -IB " + " ".join(self.program())] if far else [
                sys.executable, "-IB", *self.program(Path.home())]  # fmt: skip
        folder = self.folder / provider
        folder.mkdir(mode=0o700, exist_ok=True)
        c = {"version": 1, "provider": provider, "laboratory": False, "turnsPerLaunch": 1, "maxTurns": turns,
             "relays": relays}  # fmt: skip
        if resolver is not None:
            c["resolver"] = resolver
        file = folder / "channel.json"
        if file.exists():
            need(json.loads(file.read_bytes()) == c, "channel_differs")
        else:
            write_new(file, c)
        return {"folder": str(folder), **Operator(folder).init()}

    def gate(self, origin):
        """For an observer without a shell there. The key can only reach the operations of this relay."""
        need(origin in self.all, "origin_unknown")
        need("external" not in self.all[origin], "external_has_no_gate")
        word, (code, state) = "${SSH_ORIGINAL_COMMAND##* }", self.program()
        command = f"case {word} in {'|'.join(OPERATIONS)}) exec python3 -IB {code} {state} {word};; esac; exit 2"
        return {"host": self.all[origin]["host"], "authorizedKeys": f'restrict,command="{command}"',
                "note": "put the public key after it, in one line. Remove the line after `down`. A connection "
                        "that is already open survives the removal, but finds no relay after `down`."}  # fmt: skip

    def verify(self, provider, resolver=None):
        """relay_operator check, plus what only matters once the name is public."""
        operator = Operator(self.folder / provider)
        need(set(operator.c["relays"]) == set(self.all), "channel_differs")
        pinned = operator.c.get("resolver")
        need(not pinned or resolver in (None, pinned), "resolver_mismatch")
        resolver = pinned or resolver
        need(resolver is None or valid_resolver(resolver), "resolver_invalid")
        checked = operator.check()
        # Through the relay and not with `look`, so that a key from `gate` is enough. No answer stays unknown.
        looks = {o: r or {} for o, r in operator.everywhere("place", {}).items()}
        found = {}
        for origin, r in checked["relays"].items():
            seen = look_from_here(origin)
            problems = [r["problem"]] if r["problem"] else []
            if seen["certificateDays"] is not None and seen["certificateDays"] < DAYS:
                problems.append("certificate_ends_soon")
            if seen["rootStatus"] not in (None, 404, 502):
                problems.append("name_serves_other_content")
            public = seen["view"] == "public" and r["ok"] and not origin.endswith(".ts.net")
            if resolver and r["ok"]:
                states = operator.everywhere("status", {})[origin]
                public = bool(states) and look_from_outside(origin, resolver) == states["instance"]
                problems += [] if public else ["not_reached_from_outside"]
            found[origin] = {"ok": r["ok"] and not problems, "problems": problems, "heldSeconds": r.get("heldSeconds"),
                             **seen, "publicPath": "proven" if public else "unproven"}  # fmt: skip
        ok = all(r["ok"] for r in found.values())
        public = all(r["publicPath"] == "proven" for r in found.values())
        return {"ready": ok and public, "channel": ok, "publicPath": "proven" if public else "unproven",
                "shared": self.together(looks), "providerNetwork": checked["providerNetwork"],
                "destinations": found}  # fmt: skip


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("new")
    p.add_argument("pairs", nargs="+", metavar="ORIGIN=HOST:PORT")
    for name in ("plan", "up", "stop", "down"):
        p = sub.add_parser(name)
        p.add_argument("--only", metavar="ORIGIN", help="leave the other destinations alone")
        p.add_argument("--here", metavar="ORIGIN", help="that destination is this computer, whatever HOST says")
        if name == "down":
            p.add_argument("--abandon", action="store_true", help="also with a generation that was not closed")
    for name in ("channel", "verify"):
        p = sub.add_parser(name)
        p.add_argument("provider", choices=("anthropic", "openai"))
        if name == "channel":
            p.add_argument("--max-turns", type=int, required=True)
        p.add_argument("--resolver", metavar="URL", help="public DNS over HTTPS. It learns the names")
    sub.add_parser("gate").add_argument("origin")
    o = ap.parse_args(argv)
    try:
        if o.action == "new":
            out = Destinations.new(o.folder, o.pairs)
        else:
            d = Destinations(o.folder, getattr(o, "only", None), getattr(o, "here", None))
            out = {
                "plan": d.plan,
                "up": d.up,
                "stop": d.stop,
                "down": lambda: d.down(o.abandon),
                "channel": lambda: d.channel(o.provider, o.max_turns, o.resolver),
                "gate": lambda: d.gate(o.origin),
                "verify": lambda: d.verify(o.provider, o.resolver),
            }[o.action]()
        print(json.dumps(out, indent=1))
        return 5 if False in (out.get(k) for k in ("clear", "up", "stopped", "gone", "ready")) else 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    except (OSError, ValueError, KeyError, TypeError, sp.SubprocessError):
        print(json.dumps({"failed": o.action}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
