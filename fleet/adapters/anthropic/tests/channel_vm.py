"""Runs the real channel guest locally: real openssl, a stand-in Tailscale pair, no network.

Only two constants of the guest text are rewritten, and each exactly once: the Linux boot id file
and the /tmp parent of the channel folder. Everything else is the text the VM would receive.
"""

import http.server
import json
import secrets
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import support  # noqa: F401  (path setup)
from fleet_anthropic import guest

BOOT_FILE = '"/proc/sys/kernel/random/boot_id"'
TMP = 'TMP = "/tmp"'

TAILSCALED = """#!/bin/sh
for a in "$@"; do case "$a" in --socket=*) sock="${a#--socket=}";; esac; done
: > "$sock"
trap 'rm -f "$sock"; exit 0' TERM INT
while :; do sleep 0.2; done
"""

TAILSCALE = """#!/bin/sh
NET='{net}'
sock=""
case "$1" in --socket=*) sock="${{1#--socket=}}"; shift;; esac
[ -e "$sock" ] || exit 1
cmd=$1; shift
echo "$cmd" >> "$NET/log"
case "$cmd" in
  up)
    for a in "$@"; do case "$a" in --auth-key=file:*) kf="${{a#--auth-key=file:}}";; --hostname=*) host="${{a#--hostname=}}";; esac; done
    key=$(cat "$kf")
    grep -qxF "$key" "$NET/keys" || exit 1
    grep -vxF "$key" "$NET/keys" > "$NET/keys.new"; mv "$NET/keys.new" "$NET/keys"
    printf '%s' "$host" > "$NET/node-host";;
  status)
    host=$(cat "$NET/node-host")
    printf '{{"BackendState":"Running","MagicDNSSuffix":"%s","Self":{{"HostName":"%s","DNSName":"%s.%s.","Online":true,"PublicKey":"nodekey:%s","TailscaleIPs":["%s","fd7a:115c:a1e0::20"]}}}}' \\
      "$(cat "$NET/suffix")" "$host" "$host" "$(cat "$NET/suffix")" "$(cat "$NET/nodekey")" "$(cat "$NET/ip")";;
  logout)
    rm -f "$NET/node-host";;
esac
"""


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Net:
    """The stand-in tailnet: one-use keys accepted by `up`, the node it registers, a call log."""

    def __init__(self, root):
        self.dir = Path(root) / "net"
        self.dir.mkdir(mode=0o700)
        (self.dir / "keys").write_text("")
        (self.dir / "nodekey").write_text(secrets.token_hex(32))
        (self.dir / "ip").write_text("100.64.0.20")
        (self.dir / "suffix").write_text("tail0.ts.net")
        (self.dir / "log").write_text("")

    def allow(self, key):
        with (self.dir / "keys").open("a") as f:
            f.write(key + "\n")

    @property
    def node(self):
        return "nodekey:" + (self.dir / "nodekey").read_text()

    @property
    def host(self):
        f = self.dir / "node-host"
        return f.read_text() if f.exists() else ""

    def calls(self):
        return (self.dir / "log").read_text().split()


class T3(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()


class LocalVM:
    """One synthetic VM: HOME, boot id, T3 state and a loopback T3 answering on `port`."""

    def __init__(self, root, *, session_id, boot, eid, name, generation=1, port=None):
        self.root = Path(root)
        self.home = self.root / "home"
        self.tmp = self.root / "tmp"
        self.bin = self.root / "bin"
        for d in (self.home, self.tmp, self.bin):
            d.mkdir(mode=0o700, parents=True)
        self.net = Net(self.root)
        self.boot_file = self.root / "boot_id"
        self.boot_file.write_text(boot + "\n")
        self.session_id = session_id
        self.name = name
        self.dir = f"{name}-g{generation}"
        state = self.home / ".local/share/fleet" / self.dir / "t3/userdata"
        state.mkdir(parents=True)
        (state / "environment-id").write_text(eid)
        (self.bin / "python3").symlink_to(sys.executable)
        self.tailscale = self.write("tailscale", TAILSCALE.format(net=self.net.dir))
        self.tailscaled = self.write("tailscaled", TAILSCALED)
        self.port = port or free_port()
        self.server = None
        self.background = []

    def write(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o700)
        return path

    def serve_t3(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), T3)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop_t3(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def channel(self):
        return self.tmp / self.name

    def text(self, params):
        text = guest.command(params)
        for old, new in ((BOOT_FILE, f'"{self.boot_file}"'), (TMP, f'TMP = "{self.tmp}"')):
            assert text.count(old) == 1 or (old == TMP and not params["mode"].startswith("channel-")), old
            text = text.replace(old, new)
        return text

    def env(self):
        path = ":".join([str(self.bin), str(Path(shutil.which("openssl")).parent), "/usr/bin", "/bin"])
        return {"HOME": str(self.home), "PATH": path, "CLAUDE_CODE_REMOTE": "true",
                "CLAUDE_CODE_REMOTE_SESSION_ID": self.session_id, "LANG": "C.UTF-8"}

    def run(self, params):
        """What one foreground Bash command prints, as the session would show it."""
        done = subprocess.run(["/bin/bash", "-c", self.text(params)], capture_output=True, env=self.env(),
                              timeout=240, check=False)
        return done.stdout.decode().strip()

    def start(self, params):
        """The background task of a serve prompt."""
        proc = subprocess.Popen(["/bin/bash", "-c", self.text(params)], env=self.env(), start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.background.append(proc)
        return proc

    def close(self):
        """Stop each background task like the platform would: SIGTERM to its whole group, then wait."""
        import os
        import signal
        import time
        def alive(pgid):
            try:
                os.killpg(pgid, 0)
                return True
            except (ProcessLookupError, PermissionError):  # macOS: a group of zombies only
                return False
        for proc in self.background:
            proc.poll()
            if alive(proc.pid):
                os.killpg(proc.pid, signal.SIGTERM)
            end = time.monotonic() + 30
            while time.monotonic() < end and (proc.poll() is None or alive(proc.pid)):
                time.sleep(0.1)
            if alive(proc.pid):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        self.background = []
        self.stop_t3()


def bins(vm):
    import hashlib
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    return {"tailscale": {"path": str(vm.tailscale), "sha256": sha(vm.tailscale)},
            "tailscaled": {"path": str(vm.tailscaled), "sha256": sha(vm.tailscaled)}}


def encrypt(public_key_b64, payload):
    """The controller side of the exchange, with the same openssl options."""
    import base64
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "pub.der"
        key.write_bytes(base64.b64decode(public_key_b64))
        out = subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-keyform", "DER", "-inkey", str(key),
                              "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                             input=json.dumps(payload).encode(), capture_output=True, check=True).stdout
    return base64.b64encode(out).decode()
