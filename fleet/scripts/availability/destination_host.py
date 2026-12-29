"""Runs on the computer of one relay, sent by destinations.py over stdin. Nothing stays installed.

`look` only reads. `up` creates one private folder and one service that is gone after a restart
of the computer. `down` takes both away. It never touches DNS, network rules, Tailscale or a
listener that it did not create. Standard library only, Python 3.9 or later.
"""

import contextlib
import hashlib
import ipaddress
import json
import os
import plistlib
import shutil
import socket
import sqlite3
import subprocess as sp
import sys
import time
import urllib.request
from pathlib import Path

LIVE = ("expected", "enrolled", "open", "closing")
CODE = ("guest.py", "relay.py", "destination_host.py")  # the relay answers `place` with the last one
STATE = ("relay.sqlite", "relay.sqlite-journal")
LINUX = sys.platform.startswith("linux")
TOOLS = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class Refused(Exception):
    pass


def need(ok, reason):
    if not ok:
        raise Refused(reason)


def run(*argv, timeout=20):
    env = {**os.environ, "PATH": os.environ.get("PATH", "") + ":" + TOOLS}
    try:
        return sp.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=env)
    except (OSError, sp.SubprocessError):
        return sp.CompletedProcess(argv, 127, "", "")


class Service:
    """A transient unit on Linux, a job loaded from the private folder on macOS."""

    def __init__(self, folder, ident):
        self.folder, self.name = folder, f"fleet-availability-{ident}"
        if not LINUX:
            gui = f"gui/{os.getuid()}"
            self.domain = gui if run("launchctl", "print", gui).returncode == 0 else f"user/{os.getuid()}"

    def supported(self):
        if LINUX:
            return run("systemctl", "--user", "show", "--property=Version").returncode == 0
        return sys.platform == "darwin"

    def active(self):
        if LINUX:
            r = run("systemctl", "--user", "show", self.name, "--property=ActiveState", "--value")
            return r.stdout.strip() not in ("inactive", "failed")  # an unknown answer counts as active
        return run("launchctl", "print", f"{self.domain}/{self.name}").returncode == 0

    def start(self, argv):
        if LINUX:
            r = run("systemd-run", "--user", "--collect", "--quiet", f"--unit={self.name}",
                    *(f"--property={p}" for p in ("Restart=always", "RestartSec=3", "UMask=0077", "MemoryMax=256M",
                                                  "TasksMax=128", "NoNewPrivileges=yes")),
                    "--", *argv)  # fmt: skip
        else:
            file = self.folder / "relay.plist"
            file.write_bytes(plistlib.dumps({
                "Label": self.name, "ProgramArguments": argv, "RunAtLoad": True, "KeepAlive": True,
                "ThrottleInterval": 3, "Umask": 0o077}))  # fmt: skip
            r = run("launchctl", "bootstrap", self.domain, str(file))
        need(r.returncode == 0, "service_not_started")

    def stop(self):
        if LINUX:
            run("systemctl", "--user", "stop", self.name, timeout=60)
        else:
            run("launchctl", "bootout", f"{self.domain}/{self.name}", timeout=60)
        end = time.monotonic() + 30
        while self.active():
            need(time.monotonic() < end, "service_still_active")
            time.sleep(0.2)


class Destination:
    def __init__(self, q):
        self.q, self.origin, self.port = q, q["origin"], q["port"]
        self.folder = Path.home() / f".fleet-availability-{q['id']}"
        self.state = self.folder / "state"
        self.service = Service(self.folder, q["id"])

    def private(self):
        info = self.folder.lstat()
        need(self.folder.is_dir() and not self.folder.is_symlink() and info.st_uid == os.getuid()
             and not info.st_mode & 0o077, "folder_not_private")  # fmt: skip

    def read(self, sql):
        file = (self.state / "relay.sqlite").as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(file, uri=True, timeout=10)) as db:
            return db.execute(sql).fetchall()

    def instance(self):
        if not (self.state / "relay.sqlite").exists():
            return None
        [(origin, instance)] = self.read("SELECT origin, instance FROM destination")
        need(origin == self.origin, "folder_of_another_name")
        return instance

    def live(self):
        rows = self.read("SELECT name, generation, state, until FROM generations")
        return [f"{n}-g{g}" for n, g, state, until in rows if state in LIVE and time.time() < until]

    def answers(self):
        """The instance on this port, asked directly and never through a proxy."""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{self.port}/availability/health", timeout=5) as r:
                return json.loads(r.read(4096))["instance"]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def busy(self):
        with socket.socket() as s:
            s.settimeout(3)
            if s.connect_ex(("127.0.0.1", self.port)) == 0:
                return True
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", self.port))
            except OSError:
                return True
        return False

    def relay(self):
        """absent, stopped, running, silent or orphan. Only this folder and this service are ours."""
        if not self.folder.exists():
            return "orphan" if self.service.active() else "absent"  # someone erased the folder first
        self.private()
        mine = self.instance()
        if not self.service.active():
            return "stopped"
        return "running" if mine and self.answers() == mine else "silent"

    # What each command does

    def look(self):
        relay, system = self.relay(), sys.platform
        problems, warnings = [], []
        if sys.version_info < (3, 9):
            problems.append("python_too_old")
        if not self.service.supported():
            problems.append("no_user_services")
        if relay in ("absent", "stopped") and self.busy():
            problems.append("port_in_use")
        if relay in ("silent", "orphan"):
            problems.append(f"relay_{relay}")
        if os.getloadavg()[0] / (os.cpu_count() or 1) > 2:
            warnings.append("load_high")
        if LINUX:
            if run("loginctl", "show-user", str(os.getuid()), "--property=Linger", "--value").stdout.strip() != "yes":
                warnings.append("stops_at_logout")
        elif "Battery Power" in run("pmset", "-g", "batt").stdout:
            warnings.append("on_battery")
        if system == "darwin" and "InternalBattery" in run("pmset", "-g", "batt").stdout:
            warnings.append("laptop_can_sleep")
        entry, internet = self.entry(problems)
        return {
            "computer": computer(), "system": system, "relay": relay, "port": self.port,
            "instance": self.instance(), "live": self.live() if self.instance() else [],
            "entry": entry, "internet": internet, "problems": problems, "warnings": warnings,
        }  # fmt: skip

    def entry(self, problems):
        """What Tailscale already serves at 443 under this name. Read-only."""
        try:
            me = json.loads(run("tailscale", "status", "--json").stdout)["Self"]
            serve = json.loads(run("tailscale", "serve", "status", "--json").stdout or "{}")
        except (ValueError, KeyError, TypeError):
            return None, None
        internet = addresses(me)
        name = str(me.get("DNSName", "")).rstrip(".")
        if self.origin != f"https://{name}":
            return None, internet
        parts = [serve, *(serve.get("Foreground") or {}).values()]
        served = [(path, h) for p in parts for path, h in
                  ((p.get("Web") or {}).get(f"{name}:443") or {}).get("Handlers", {}).items()]  # fmt: skip
        ours = [(path, h.get("Proxy")) for path, h in served] == [("/", f"http://127.0.0.1:{self.port}")]
        taken = any("443" in (p.get("TCP") or {}) for p in parts) and not ours
        if taken:
            problems.append("name_already_serves_other_content")
        return {"kind": "tailscale", "allowed": "funnel" in (me.get("CapMap") or {}),
                "public": any((p.get("AllowFunnel") or {}).get(f"{name}:443") for p in parts),
                "leadsHere": ours, "alsoServes": [] if ours else sorted(path for path, _ in served)}, internet  # fmt: skip

    def up(self):
        need(sys.version_info >= (3, 9), "python_too_old")
        need(self.service.supported(), "no_user_services")
        need(self.relay() != "orphan", "relay_orphan")
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.private()
        for name in CODE:
            file, data = self.folder / name, self.q["files"][name].encode()
            if file.exists():
                need(file.read_bytes() == data, "code_differs")
                continue
            part = self.folder / f"{name}.part"
            part.write_bytes(data)
            part.replace(file)
        relay = [sys.executable, "-IB", str(self.folder / "relay.py")]
        if not self.state.exists():
            fresh = self.folder / "state.part"
            shutil.rmtree(fresh, ignore_errors=True)
            need(run(*relay, str(fresh), "init", self.origin, timeout=60).returncode == 0, "origin_invalid")
            fresh.replace(self.state)
        mine = self.instance()
        if not self.service.active():
            need(not self.busy(), "port_in_use")
            self.service.start([*relay, str(self.state), "serve", "--port", str(self.port)])
        end = time.monotonic() + 60
        while self.answers() != mine:
            if time.monotonic() > end:
                self.service.stop()
                raise Refused("relay_silent")
            time.sleep(0.2)
        return {"relay": "running", "instance": mine, "port": self.port, "computer": computer()}

    def stop(self):
        """Keeps the folder, so `up` returns with the same instance and the same generations."""
        if (relay := self.relay()) in ("absent", "orphan"):
            return {"relay": relay} if relay == "absent" else self.down()
        self.service.stop()
        need(not self.busy(), "port_in_use")
        return {"relay": "stopped", "instance": self.instance()}

    def down(self):
        if (relay := self.relay()) in ("absent", "orphan"):
            if relay == "orphan":
                self.service.stop()
            return {"relay": "absent"}
        live = self.live() if self.instance() else []
        need(not live or self.q.get("abandon"), "generation_live " + " ".join(live))
        known = {*CODE, *(f"{n}.part" for n in CODE), "relay.plist", "state", "state.part"}
        inside = [p for d in ("state", "state.part") if (self.folder / d).exists() for p in (self.folder / d).iterdir()]
        need({p.name for p in self.folder.iterdir()} <= known and {p.name for p in inside} <= set(STATE), "unknown_file")
        self.service.stop()
        for p in inside:
            p.unlink(missing_ok=True)
        for p in self.folder.iterdir():
            p.rmdir() if p.is_dir() else p.unlink()
        self.folder.rmdir()
        need(not self.busy(), "port_in_use")
        return {"relay": "absent", "abandoned": live}


def addresses(me):
    """One digest per public IPv4 address, because two computers may share only one of several.
    It keeps the address out of the reports. Whoever tries every address can still find it."""
    seen = set()
    for a in me.get("Addrs") or []:
        with contextlib.suppress(ValueError):
            ip = ipaddress.ip_address(a.rsplit(":", 1)[0].strip("[]"))
            if ip.version == 4 and ip.is_global:
                seen.add(hashlib.sha256(str(ip).encode()).hexdigest()[:16])
    return " ".join(sorted(seen)) or None


def internet():
    try:
        return addresses(json.loads(run("tailscale", "status", "--json").stdout)["Self"])
    except (ValueError, KeyError, TypeError):
        return None


def computer():
    """Tells two computers apart without naming them. Without an answer it is unknown, never different."""
    file = Path("/proc/sys/kernel/random/boot_id")
    raw = file.read_text() if file.exists() else run("sysctl", "-n", "kern.bootsessionuuid").stdout
    return hashlib.sha256(raw.strip().encode()).hexdigest()[:16] if raw.strip() else None


def main(q):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    try:
        need(q["action"] in ("look", "up", "stop", "down"), "request_invalid")
        return getattr(Destination(q), q["action"])()
    except Refused as e:
        return {"refused": str(e)}
