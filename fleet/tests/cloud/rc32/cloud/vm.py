"""RC32 verifier peer for one Anthropic generation. Started only by the channel daemon.

Adapted from RC31: the CPA grant is issued by the operator's pinned hook through the verifier, so
the peer learns it from the single install the verifier sends. Only its SHA-256 leaves the VM, when
the catalog relay asks the controller. Only the pinned probe runs here, with closed arguments.

`infer` starts one inference proof: this VM uses its installed grant on its own catalog port and the
controller's relay does the rest. The VM sends a random challenge, never a prompt, model or destination.
"""

import base64
import hashlib
import hmac
import http.client
import json
import os
import queue
import re
import secrets
import shutil
import subprocess as sp
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if not __debug__:
    raise SystemExit(2)
BOOT_FILE = "/proc/sys/kernel/random/boot_id"
TMP = "/tmp"
os.umask(0o077)
ROOT = Path.cwd()
with zipfile.ZipFile(sys.argv[0]) as package:
    CFG = json.loads(package.read("config"))
    SCRIPT = package.read("probe")
    bundle = package.read("runtime.bundle")
NAME = CFG["name"]
assert (
    ROOT == Path(TMP) / NAME
    and ROOT.resolve() == ROOT
    and ROOT.stat().st_mode & 0o077 == 0
    and ROOT.stat().st_uid == os.getuid()
)
HOME = Path.home()
GEN = HOME / ".local/share/fleet" / (NAME + "-g1")
BASE = GEN / "t3"
AH = HOME / ".agents"
KEY = GEN / "cpa/work.key"
URL = f"http://127.0.0.1:{CFG['catalog']}"
assert not AH.exists() and not AH.is_symlink() and not KEY.exists()
assert (BASE / "userdata/environment-id").read_text().strip() == CFG["eid"]
assert (
    hashlib.sha256(os.environ["CLAUDE_CODE_REMOTE_SESSION_ID"].encode()).hexdigest()
    == CFG["session"]
)
assert Path(BOOT_FILE).read_text().strip() == CFG["boot"]
T3 = shutil.which("t3") or "/opt/t3-mesh/t3"
ENV = {
    "PATH": "/opt/node22/bin:/usr/bin:/bin:/usr/local/bin",
    "HOME": str(HOME),
    "CLAUDE_CODE_REMOTE_SESSION_ID": os.environ["CLAUDE_CODE_REMOTE_SESSION_ID"],
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}
SECRET = re.compile(rb"FLEET_SECRET='([A-Za-z0-9._~+/=-]{16,512})'\n")
PENDING = queue.Queue(1)
REPLIES = queue.Queue(1)
STOP = threading.Event()
LOCK = threading.Lock()
GRANT = {}
PROOF = {}


def out(*cmd):
    return sp.check_output(
        cmd, env=ENV, stdin=sp.DEVNULL, stderr=sp.DEVNULL, timeout=18
    ).strip()


def t3(*args):
    return out(T3, *args, "--base-dir", BASE)


def probe(d):
    prefix = ["sh", "-s", "--", "anthropic-base", NAME + "-g1"]
    assert d["args"][:5] == prefix
    args = d["args"][5:]
    raw = base64.b64decode(d["body"], validate=True)
    if args == ["cpa-grant-install", "work", "-"]:
        m = SECRET.match(raw)
        assert m and raw[m.end() :] == SCRIPT and "key" not in GRANT
        GRANT["key"] = m[1].decode()
        GRANT["sha"] = hashlib.sha256(m[1]).hexdigest()
    else:
        assert raw == SCRIPT
        assert args in (
            ["probe"],
            ["probe", "agenthome", "tailscale"],
            ["agenthome-install", (ROOT / "repo").as_uri(), CFG["revision"], "file"],
            ["cpa-grant", URL, "work", "-"],
            ["cpa-grant", URL, "work", GRANT.get("sha", "-")],
        )
    done = sp.run(
        ["/bin/sh", "-s", "--", *d["args"][3:]],
        env=ENV,
        input=raw,
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert done.returncode == 0
    return done.stdout


def infer():
    """One proof in the life of this process, whatever its outcome. None unless the answer is exact."""
    with LOCK:
        if PROOF or KEY.is_symlink() or not KEY.is_file():
            return None
        PROOF.update(challenge=secrets.token_hex(8), nonce=secrets.token_hex(12), replies=queue.Queue(1))
    conn = http.client.HTTPConnection("127.0.0.1", CFG["catalog"], timeout=60)
    try:
        conn.request("POST", "/fleet/proof", headers={"Authorization": "Bearer " + KEY.read_text()})
        with conn.getresponse() as r:
            data = r.read(4096)
            if r.status != 200:
                return None
    finally:
        conn.close()
    challenge = PROOF["challenge"]
    token = hashlib.sha256(b"fleet-inference-v1:" + challenge.encode()).hexdigest()[:16]
    return {"challenge": challenge, "answer": token} if json.loads(data) == {"answer": token} else None


class Handler(BaseHTTPRequestHandler):
    timeout = 12

    def log_message(self, *_):
        pass

    def send(self, status, data=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self, key):
        return bool(key) and hmac.compare_digest(
            self.headers.get("Authorization", ""), "Bearer " + key
        )


class Catalog(Handler):
    def do_GET(self):
        if self.path != "/v1/models" or not self.allowed(GRANT.get("key", "")):
            return self.send(401)
        nonce = secrets.token_hex(12)
        PENDING.put_nowait({"nonce": nonce})
        reply = REPLIES.get(timeout=9)
        assert reply["nonce"] == nonce
        self.send(reply["http"], json.dumps(reply["body"]).encode())

    def do_POST(self):
        if self.path != "/fleet/proof" or not self.allowed(GRANT.get("key", "")):
            return self.send(401)
        with LOCK:
            if not PROOF or PROOF.get("asked"):
                return self.send(403)
            PROOF["asked"] = True
        PENDING.put({"nonce": PROOF["nonce"], "challenge": PROOF["challenge"]}, timeout=5)
        try:
            reply = PROOF["replies"].get(timeout=52)
        except queue.Empty:
            return self.send(504)
        self.send(reply["http"], json.dumps(reply["body"]).encode())


class Private(Handler):
    def do_POST(self):
        if not self.allowed(CFG["token"]):
            return self.send(403)
        n = int(self.headers["Content-Length"])
        assert 0 < n < 180000
        d = json.loads(self.rfile.read(n))
        if self.path == "/poll":
            try:
                ask = PENDING.get(timeout=1)
            except queue.Empty:
                return self.send(200)
            return self.send(200, json.dumps({**ask, "grant": GRANT["sha"]}).encode())
        if self.path == "/answer":
            (PROOF["replies"] if d["nonce"] == PROOF.get("nonce") else REPLIES).put_nowait(d)
            return self.send(200)
        if self.path == "/infer":
            done = infer()
            return self.send(200 if done else 409, json.dumps(done).encode() if done else b"")
        with LOCK:
            if self.path == "/probe":
                return self.send(200, probe(d))
            if self.path == "/status":
                return self.send(
                    200,
                    json.dumps(
                        {
                            "environment": CFG["eid"],
                            "boot": CFG["boot"],
                            "paired": (ROOT / "pair").exists(),
                            "installed": AH.is_dir(),
                            "grant": KEY.exists(),
                        }
                    ).encode(),
                )
            if self.path == "/pair":
                assert not json.loads(t3("auth", "session", "list", "--json"))
                (ROOT / "pair").touch(exist_ok=False)
                data = json.loads(
                    t3(
                        "auth",
                        "pairing",
                        "create",
                        "--scope",
                        "orchestration:read",
                        "--ttl",
                        "5m",
                        "--json",
                    )
                )
                return self.send(200, data["credential"].encode())
            if self.path == "/plan":
                doc = json.loads(out(AH / "bin/agent-home", "harness"))
                assert list(doc) == ["claude-work"] and doc["claude-work"]["url"] == URL
                return self.send(200, b"work")
            if self.path == "/close":
                STOP.set()
                return self.send(200, b"closing")
            self.send(404)


def main():
    with (ROOT / "runtime.bundle").open("xb") as f:
        f.write(bundle)
    out(
        "git", "clone", "-q", "--branch", "main", ROOT / "runtime.bundle", ROOT / "repo"
    )
    assert (
        out("git", "-C", ROOT / "repo", "rev-parse", "HEAD").decode() == CFG["revision"]
    )
    bin_dir = HOME / ".local/bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    wrapper = bin_dir / "tailscale"
    src = f'#!/bin/sh\nexec {ROOT}/tailscale --socket={ROOT}/ts.sock "$@"\n'
    with wrapper.open("x") as f:
        f.write(src)
    wrapper.chmod(0o700)
    try:
        with (
            ThreadingHTTPServer(("127.0.0.1", CFG["catalog"]), Catalog) as cat,
            ThreadingHTTPServer(("127.0.0.1", CFG["rpc"]), Private) as rpc,
        ):
            threading.Thread(target=cat.serve_forever, daemon=True).start()
            threading.Thread(target=rpc.serve_forever, daemon=True).start()
            (ROOT / "serving").touch(exist_ok=False)
            STOP.wait(CFG.get("lifetime", 780))
            rpc.shutdown()
            cat.shutdown()
    finally:
        if wrapper.is_file() and wrapper.read_text() == src:
            wrapper.unlink()
        for row in json.loads(t3("auth", "session", "list", "--json")):
            t3("auth", "session", "revoke", row["sessionId"])
        assert not json.loads(t3("auth", "session", "list", "--json"))
        if KEY.exists():
            assert not KEY.is_symlink() and KEY.read_text() == GRANT.get("key")
            KEY.unlink()
        if KEY.parent.is_dir() and not KEY.parent.is_symlink() and not any(KEY.parent.iterdir()):
            KEY.parent.rmdir()
        if AH.exists():
            assert (
                not AH.is_symlink()
                and out("git", "-C", AH, "rev-parse", "HEAD").decode()
                == CFG["revision"]
            )
            assert (
                out("git", "-C", AH, "remote", "get-url", "origin").decode()
                == (ROOT / "repo").as_uri()
            )
            assert not out("git", "-C", AH, "status", "--porcelain")
            shutil.rmtree(AH)
        (ROOT / "closed").touch(exist_ok=False)


if __name__ == "__main__":
    main()
