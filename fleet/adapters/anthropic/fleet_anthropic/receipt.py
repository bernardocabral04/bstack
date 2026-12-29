"""One private channel, one pre-authorized Git job. No execution or log API."""
import hashlib
import hmac
import json
import os
import re
import stat
import sys
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def proof(q):
    blob = f'fleet-v1:{q["receiptId"]}:{q["environmentId"]}:{q["bootId"]}'
    return "git_" + hashlib.sha256(blob.encode()).hexdigest()


def exact(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def validate(q, result):
    if not exact(result, dict(q, status="succeeded", exitCode=0, proof=proof(q))):
        raise ValueError("unconfirmed")
    return dict(q, status="succeeded", exitCode=0, reason="verified")


class Service:
    def __init__(self, cfg, home, boot, session):
        self.cfg, self.boot, self.session = cfg, boot, session
        self.gen = home / ".local/share/fleet" / (cfg["job"]["name"] + "-g1")
        self.bound = None
        self.closed = False

    def identity(self):
        job = self.cfg["job"]
        if (hashlib.sha256(self.session.encode()).hexdigest() != self.cfg["session"]
                or job["externalId"] != "ant-" + self.cfg["session"][:32]
                or self.boot.read_text().strip() != job["bootId"]
                or self.gen.resolve() != self.gen or self.gen.stat().st_uid != os.getuid()
                or (self.gen / "seal").read_text().strip() != self.cfg["seal"]
                or (self.gen / "t3/userdata/environment-id").read_text().strip() != job["environmentId"]):
            raise ValueError("identity")

    def query(self, path, auth, q):
        if self.closed or path not in ("/bind", "/receipt", "/close", "/ready"):
            return 403, {}
        key = self.cfg["read" if path == "/receipt" else "admin"]
        if not hmac.compare_digest(auth, "Bearer " + key):
            return 403, {}
        self.identity()
        if path == "/close" and q == {}:
            self.closed = True
            return 200, {"closed": True}
        if path == "/ready" and q == {}:
            return 200, self.cfg["job"]
        if path == "/bind" and self.bound is None and isinstance(q, dict):
            rid = q.get("receiptId")
            if isinstance(rid, str) and re.fullmatch("[a-f0-9]{64}", rid) and exact(
                    q, dict(self.cfg["job"], receiptId=rid)):
                self.bound = q
                return 200, {"bound": True}
        if path != "/receipt" or not self.bound or not exact(q, dict(self.bound, action="status")):
            return 403, {}
        file = self.gen / ("work-" + self.bound["receiptId"])
        with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1
                    or st.st_mode & 0o077 or not 0 < st.st_size <= 4096):
                raise ValueError("receipt")
            result = json.loads(f.read(4097))
        validate(self.bound, result)
        return 200, result


def main():
    os.umask(0o077)
    with zipfile.ZipFile(sys.argv[0]) as package:
        cfg = json.loads(package.read("config"))
    svc = Service(cfg, Path.home(), Path("/proc/sys/kernel/random/boot_id"),
                  os.environ["CLAUDE_CODE_REMOTE_SESSION_ID"])
    svc.identity()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.connection.settimeout(4)
            try:
                n = int(self.headers["Content-Length"])
                if not 0 < n <= 2048:
                    raise ValueError("length")
                code, doc = svc.query(self.path, self.headers.get("Authorization", ""),
                                      json.loads(self.rfile.read(n)))
            except (TypeError, ValueError, OSError):
                code, doc = 409, {}
            body = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    end = time.monotonic() + 900
    with HTTPServer(("127.0.0.1", cfg["rpc"]), Handler) as server:
        server.timeout = 1
        while not svc.closed and time.monotonic() < end:
            server.handle_request()
    Path("closed").touch(exist_ok=False)


if __name__ == "__main__":
    main()
