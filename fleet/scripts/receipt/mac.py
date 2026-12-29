"""One local, non-persistent launchd job for the supervised authority."""

import json
import os
import plistlib
import re
import shutil
import socket
import subprocess as sp
import sys
import time
from pathlib import Path

from rc32_cloud_hooks import check, private_file

MAC = "macbook"
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class MacAuthority:
    def __init__(self, name):
        check(
            re.fullmatch(r"\.fleet-rc49-[0-9a-f]{10}", name), "blocked", "run_invalid"
        )
        self.root = Path.home() / name
        self.domain = f"gui/{os.getuid()}"
        self.label = "local." + name[1:]
        self.target = self.domain + "/" + self.label
        self.plist = self.root / "authority.plist"

    def address(self):
        check(
            sys.platform == "darwin" and os.uname().machine == "arm64",
            "blocked",
            "mac_required",
        )
        route = json.loads(
            sp.check_output(
                [Path.home() / ".agents/bin/agent-home", "fleet", "route", "normal"],
                timeout=15,
                stderr=sp.DEVNULL,
            )
        )
        check(
            route.get("action") == "local" and route.get("machine") == MAC,
            "blocked",
            "mac_identity",
        )
        sp.run(
            ["/bin/launchctl", "print", self.domain],
            check=True,
            capture_output=True,
            timeout=10,
        )
        ip = (
            sp.check_output(["tailscale", "ip", "-4"], timeout=10, stderr=sp.DEVNULL)
            .decode()
            .strip()
        )
        with socket.socket() as test:
            test.bind((ip, 0))
        return ip

    def directory(self):
        root = self.root
        check(
            root.resolve() == root
            and root.is_dir()
            and root.stat().st_uid == os.getuid()
            and root.stat().st_mode & 0o777 == 0o700,
            "blocked",
            "mac_directory",
        )

    def file(self, name):
        path = private_file(self.root / name)
        info = path.stat()
        check(info.st_nlink == 1 and not info.st_mode & 0o077, "blocked", "mac_file")
        return path

    def state(self):
        p = sp.run(
            ["/bin/launchctl", "print", self.target],
            check=False,
            capture_output=True,
            timeout=10,
        )
        if p.returncode == 113:
            return None
        lines = {line.strip() for line in p.stdout.decode().splitlines()}
        check(
            p.returncode == 0 and f"path = {self.plist}" in lines,
            "uncertain",
            "mac_unit_mismatch",
        )
        if "state = running" in lines:
            return "running"
        if "state = not running" in lines and "last exit code = 0" in lines:
            return "finished"
        return "unknown"

    def start(self, files):
        check(self.state() is None, "uncertain", "mac_unit_exists")
        self.root.mkdir(mode=0o700)
        self.directory()
        for name, body in files.items():
            with (self.root / name).open("x") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(body)
        with self.plist.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            plistlib.dump(
                {
                    "Label": self.label,
                    "RunAtLoad": True,
                    "KeepAlive": False,
                    "WorkingDirectory": str(self.root),
                    "Umask": 0o077,
                    "StandardErrorPath": str(self.root / "error.log"),
                    "ProgramArguments": [
                        "/usr/bin/env",
                        "-i",
                        f"HOME={self.root}",
                        f"PATH={PATH}",
                        sys.executable,
                        "-EsSB",
                        "node.py",
                    ],
                },
                f,
            )
        sp.run(
            ["/bin/launchctl", "bootstrap", self.domain, self.plist],
            check=True,
            capture_output=True,
            timeout=20,
        )

    def binding(self):
        self.directory()
        check(
            self.state() == "running"
            and not any(
                (self.root / key).exists() for key in ("audit", "settled", "aborted")
            ),
            "uncertain",
            "unit_unconfirmed",
        )
        return self.file("binding").read_bytes()

    def read(self, name, seconds):
        self.directory()
        for i in range(seconds):
            if (self.root / name).exists():
                return json.loads(self.file(name).read_bytes())
            if i + 1 == seconds or self.state() in (None, "finished"):
                break
            time.sleep(1)
        return None

    def cleanup(self):
        state = self.state()
        if not os.path.lexists(self.root) and state is None:
            return
        self.directory()
        self.file("audit")
        self.file("settled")
        check(
            state in (None, "finished")
            and not os.path.lexists(self.root / "tickets.sqlite")
            and self.file("events").read_text().split()[-1:] == ["exited"],
            "uncertain",
            "mac_cleanup_unconfirmed",
        )
        if state == "finished":
            sp.run(
                ["/bin/launchctl", "bootout", self.target],
                check=True,
                capture_output=True,
                timeout=15,
            )
            check(self.state() is None, "uncertain", "mac_cleanup_unconfirmed")
        shutil.rmtree(self.root)
