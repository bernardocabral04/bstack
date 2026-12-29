"""RC21 mesh proof on macOS: Fleet CLI and fleet-mesh against real, disposable T3 servers.

Never touches the operator's T3, Desktop, MCP, sessions or Fleet policy. The host phase
verifies the release bundle, prepares a private lab under /private/tmp and re-runs this
file inside sandbox-exec: loopback network only, writes only to the lab and to the system
temporary area, no reads under the operator's home except the T3 runtime. Each T3 gets its
own HOME and base directory. The only model is a fake ACP agent. No account or credential
is used.

    python3 -I scripts/rc21_mesh.py --mode explore|full|cancel|offline
"""

import argparse
import base64
import datetime as dt
import errno
import hashlib
import http.client
import json
import os
import pwd
import secrets
import shutil
import signal
import socket
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

REPO = Path(__file__).resolve().parents[1]
HOME_REAL = Path(pwd.getpwuid(os.getuid()).pw_dir)  # HOME is the lab inside
T3_DEFAULT = HOME_REAL / ".t3/runtime/versions/0.1.16/t3"
BUNDLE = REPO / "bin/rc21/fleet-0.2.0-rc21-darwin-arm64.tar.gz"
CANCEL_BUNDLE = REPO / "bin/rc22/fleet-0.2.0-rc22.1-darwin-arm64.tar.gz"
FULL = "full-access"
PROTO = "2025-06-18"
DISABLED = ("codex", "claudeAgent", "cursor", "grok", "fx", "kiro", "muse", "pi",
            "opencode", "antigravity")

# Fake ACP agent. A prompt "RC21-HOLD <token>" holds the turn until <token>.release
# exists in the agent directory, then answers sha256(token + local nonce)[:24].
AGENT = r'''
import json, os, select, sys, secrets, hashlib, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
NONCE = (HERE / "nonce").read_text().strip()
def emit(**v):
    sys.stdout.write(json.dumps(dict(jsonrpc="2.0", **v)) + "\n"); sys.stdout.flush()
def handle(q, hold):
    method = q.get("method"); data = q.get("params", {})
    if "id" not in q:
        if method == "session/cancel" and hold:
            (HERE / (hold + ".cancelled")).write_text(str(time.time()))
        return None
    if method == "initialize":
        return dict(protocolVersion=1, agentCapabilities={"loadSession": True},
                    agentInfo=dict(name="RC21", version="1"))
    if method in ("session/new", "session/load", "session/resume"):
        return dict(sessionId=data.get("sessionId", secrets.token_hex(16)),
                    models=dict(currentModelId="default",
                                availableModels=[dict(modelId="default", name="RC21 fake")]))
    if method in ("session/set_model", "session/set_mode"):
        return {}
    if method == "session/prompt":
        return "prompt"
    emit(id=q["id"], error=dict(code=-32601, message="Unsupported")); return None
pending = []
def read_line(timeout):
    r, _, _ = select.select([sys.stdin], [], [], timeout)
    if not r: return ""
    line = sys.stdin.readline()
    if not line: raise SystemExit(0)
    return line
while True:
    line = pending.pop(0) if pending else read_line(None)
    if not line.strip(): continue
    q = json.loads(line)
    out = handle(q, None)
    if out is None: continue
    if out != "prompt":
        emit(id=q["id"], result=out); continue
    data = q["params"]
    text = " ".join(p.get("text", "") for p in data["prompt"])
    words = text.split()
    token = words[words.index("RC21-HOLD") + 1] if "RC21-HOLD" in words else ""
    if not token.isalnum():
        emit(id=q["id"], error=dict(code=-32602, message="unrecognized turn")); continue
    (HERE / (token + ".started")).write_text(str(os.getpid()))
    deadline = time.time() + 600
    while not (HERE / (token + ".release")).exists() and time.time() < deadline:
        line = read_line(0.2)
        if line.strip():
            inner = json.loads(line)
            if "id" in inner: pending.append(line)
            else: handle(inner, token)
    answer = hashlib.sha256((token + NONCE).encode()).hexdigest()[:24]
    (HERE / (token + ".done")).write_text(answer)
    emit(method="session/update", params=dict(sessionId=data["sessionId"], update=dict(
        sessionUpdate="agent_message_chunk", content=dict(type="text", text=answer))))
    emit(id=q["id"], result=dict(stopReason="end_turn"))
'''


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def log(*msg):
    print(dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds"), *msg, flush=True)


def short(value):
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- host phase

PROFILE = """(version 1)
(allow default)
(deny network-outbound)
(allow network-outbound (remote ip "localhost:*"))
(allow network-outbound (remote unix-socket))
(deny network-outbound (remote unix-socket (path-literal "/private/var/run/mDNSResponder")))
(deny network-bind)
(allow network-bind (local ip "localhost:*"))
(deny file-write*)
(allow file-write* (subpath "{lab}") (subpath "/dev") (subpath "/private/var/folders"))
(deny file-read-data (subpath "{home}"))
(allow file-read-data (subpath "{runtime}"))
"""


def lab_processes(lab):
    """A path mentioned in an unrelated shell command is never sufficient."""
    out = sp.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True,
                 check=True).stdout
    candidates = {int(line.split(None, 1)[0]) for line in out.splitlines()
                  if str(lab) + "/" in line and int(line.split(None, 1)[0]) != os.getpid()}
    if not candidates:
        return []
    files = sp.run(["/usr/sbin/lsof", "-nP", "-a", "-p", ",".join(map(str, candidates)),
                    "-d", "cwd", "-Fpn"], capture_output=True, text=True, check=False)
    if files.returncode not in (0, 1):
        raise RuntimeError("could not check lab process ownership")
    owned = []
    pid = None
    for line in files.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        if line.startswith("n/") and pid in candidates and Path(line[1:]).resolve().is_relative_to(lab):
            owned.append(pid)
    return owned


def cleanup_processes(lab):
    left = lab_processes(lab)
    for pid in left:
        try:
            if pid in lab_processes(lab):
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    return left


def host(args, *, prepare=None, expected_t3="t3 v0.1.16"):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    t3 = Path(args.t3).resolve()
    require(sp.check_output([t3, "--version"], text=True, timeout=10).strip() == expected_t3,
            "T3 version")
    archive = CANCEL_BUNDLE if args.mode in ("cancel", "offline") else BUNDLE
    want = Path(str(archive) + ".sha256").read_text().split()[0]
    got = hashlib.sha256(archive.read_bytes()).hexdigest()
    require(want == got, "bundle sha256")
    lab = Path(tempfile.mkdtemp(prefix="rc21-mesh-", dir="/private/tmp")).resolve()
    log("lab", lab.name, "bundle", got[:16])
    code = 1
    try:
        bundle = lab / "bundle"
        with tarfile.open(archive) as tar:
            tar.extractall(bundle, filter="data")
        manifest = json.loads((bundle / "manifest.json").read_text())
        for rel in ("bin/fleet", "adapters/mesh/fleet-mesh"):
            data = (bundle / rel).read_bytes()
            require(hashlib.sha256(data).hexdigest() == manifest["files"][rel]["sha256"],
                    "manifest " + rel)
            (bundle / rel).chmod(0o700)
        shutil.copy(REPO / "examples/pilot.yaml", lab / "pilot.yaml")
        shutil.copy(__file__, lab / "rc21_mesh.py")
        entry = prepare(lab) if prepare else "rc21_mesh.py"
        profile = lab / "profile.sb"
        profile.write_text(PROFILE.format(lab=lab, home=HOME_REAL, runtime=t3.parent))
        env = {"HOME": str(lab), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "TMPDIR": str(lab), "PYTHONDONTWRITEBYTECODE": "1"}
        code = sp.call(["/usr/bin/sandbox-exec", "-f", profile, sys.executable, "-IB",
                        lab / entry, "--inner", lab, "--mode", args.mode,
                        "--t3", t3], env=env, cwd=lab, timeout=args.timeout)
    finally:
        left = cleanup_processes(lab)
        ports = []
        if (lab / "ports.json").exists():
            ports = json.loads((lab / "ports.json").read_text())
        time.sleep(0.5)
        open_ports = []
        for port in ports:
            with socket.socket() as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", port)) != errno.ECONNREFUSED:
                    open_ports.append(port)
        shutil.rmtree(lab, ignore_errors=True)
        log("host cleanup", "stray processes", len(left), "ports checked", len(ports),
            "open", len(open_ports), "lab removed", not lab.exists())
        if left or open_ports or lab.exists():
            code = code or 3
    log("exit", code)
    return code


# ---------------------------------------------------------------- inner phase

class Box:
    def __init__(self, lab, t3, label):
        self.lab, self.t3, self.label = lab, t3, label
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.home = lab / label
        self.base = self.home / "state"
        self.agent = self.home / "agent"
        (self.base / "userdata").mkdir(parents=True)
        self.agent.mkdir()
        (self.agent / "agent.py").write_text(AGENT)
        self.nonce = secrets.token_hex(16)
        (self.agent / "nonce").write_text(self.nonce)
        self.env = {
            "HOME": str(self.home), "T3CODE_HOME": str(self.base), "TMPDIR": str(self.home),
            "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "DISABLE_TELEMETRY": "1",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "Fleet test",
            "GIT_COMMITTER_NAME": "Fleet test", "GIT_AUTHOR_EMAIL": "lab@example.invalid",
            "GIT_COMMITTER_EMAIL": "lab@example.invalid",
        }
        providers = {n: {"driver": n, "enabled": False, "config": {}} for n in DISABLED}
        providers["fake"] = {
            "driver": "acpRegistry", "displayName": "RC21 fake", "enabled": True,
            "config": {"source": "local", "commandPath": sys.executable,
                       "commandArgs": ["-IB", str(self.agent / "agent.py")]},
        }
        (self.base / "userdata/settings.json").write_text(
            json.dumps({"providerInstances": providers}))
        self.proc = None
        self.eid = None
        self.token = None

    def cli(self, *args, data=""):
        p = sp.run([self.t3, *args, "--base-dir", str(self.base)], input=data, text=True,
                   cwd=self.home, env=self.env, capture_output=True, timeout=30, check=False)
        require(p.returncode == 0, f"{self.label} CLI {' '.join(args[:2])} failed")
        return p.stdout

    def sessions(self):
        return {s["sessionId"] for s in json.loads(self.cli("auth", "session", "list", "--json"))}

    def links(self):
        return json.loads(self.cli("environment", "list", "--json"))

    def start(self):
        self.proc = sp.Popen(
            [self.t3, "serve", "--base-dir", str(self.base), "--host", "127.0.0.1",
             "--port", str(self.port), "--no-browser"],
            env=self.env, cwd=self.home, start_new_session=True, stdin=sp.DEVNULL,
            stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        for _ in range(300):
            require(self.proc.poll() is None, self.label + " server exited")
            try:
                if self.http("/", None)[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("startup timeout")
        self.eid = (self.base / "userdata/environment-id").read_text().strip()
        log(self.label, "ready", "port", self.port, "env", short(self.eid))

    def listeners(self):
        out = sp.run(["/usr/sbin/lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN",
                      "-g", str(self.proc.pid)], capture_output=True, text=True).stdout
        return [l.split()[-2] for l in out.splitlines()[1:] if l.endswith("(LISTEN)")]

    def stop(self):
        if self.proc is None:
            return
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(8)
            except sp.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait(4)
        try:  # fake agents share the process group
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.proc = None
        for _ in range(100):
            with socket.socket() as s:
                s.settimeout(0.3)
                if s.connect_ex(("127.0.0.1", self.port)) == errno.ECONNREFUSED:
                    break
            time.sleep(0.05)
        else:
            raise RuntimeError("listener active")
        log(self.label, "stopped, port closed")

    def http(self, path, payload, headers=None, form=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            if payload is None:
                conn.request("GET", path)
            else:
                h = {"Content-Type": "application/x-www-form-urlencoded" if form
                     else "application/json"}
                h.update(headers or {})
                conn.request("POST", path, urlencode(payload) if form else json.dumps(payload), h)
            res = conn.getresponse()
            return res.status, res.headers, res.read()
        finally:
            conn.close()

    def oauth(self, route, body):
        status, _, raw = self.http("/oauth/mcp/" + route, body, form=route in ("token", "revoke"))
        require(status in (200, 201), f"{route} HTTP {status}")
        return json.loads(raw) if raw else {}

    def sign_in(self):
        uri = "http://127.0.0.1:49101/callback"
        client = self.oauth("register", {"client_name": "RC21 " + self.label,
                                         "redirect_uris": [uri]})
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        state = secrets.token_urlsafe(20)
        params = {"client_id": client["client_id"], "redirect_uri": uri,
                  "resource": self.url + "/mcp"}
        auth = dict(**params, response_type="code", code_challenge=challenge,
                    code_challenge_method="S256", state=state)
        code = json.loads(self.cli("auth", "pairing", "create", "--ttl", "2m", "--json"))
        decision = {"_tag": "pairing-code", "access": FULL, "code": code["credential"]}
        redirect = urlsplit(self.oauth("decision", {"authorization": auth,
                                                    "decision": decision})["redirectTo"])
        q = parse_qs(redirect.query)
        require(q["state"] == [state] and q["iss"] == [self.url], "oauth callback")
        self.token = self.oauth("token", dict(**params, grant_type="authorization_code",
                                              code=q["code"][0], code_verifier=verifier))["access_token"]
        self.control = self.sessions()

    def rpc(self, method, params):
        headers = {"Authorization": "Bearer " + self.token,
                   "Accept": "application/json, text/event-stream"}
        init = {"protocolVersion": PROTO, "capabilities": {},
                "clientInfo": {"name": "rc21-test", "version": "1"}}
        status, h, _ = self.http("/mcp", {"jsonrpc": "2.0", "method": "initialize",
                                          "params": init, "id": 1}, headers)
        require(status == 200 and h.get("mcp-session-id"), f"initialize HTTP {status}")
        headers.update({"mcp-session-id": h["mcp-session-id"], "mcp-protocol-version": PROTO})
        status, _, _ = self.http("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                 headers)
        require(status in (200, 202), "notification")
        status, _, body = self.http("/mcp", {"jsonrpc": "2.0", "id": 2, "method": method,
                                             "params": params}, headers)
        require(status == 200, f"{method} HTTP {status}")
        if b"data:" in body and not body.lstrip().startswith(b"{"):
            body = next(x[5:] for x in body.splitlines() if x.startswith(b"data:"))
        response = json.loads(body)
        require("result" in response, "MCP protocol error")
        return response["result"]

    def tool(self, name, args):
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        if result.get("isError"):
            text = json.dumps(result)
            low = text.lower()
            for code in ("capability_denied", "not linked", "no longer accepts", "revoked",
                         "unknown environment", "not available", "expired", "not found"):
                if code in low:
                    return None, code, text
            return None, "unclassified", text
        data = result.get("structuredContent")
        if data is None:
            texts = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
            try:
                data = json.loads(texts[0]) if texts else {}
            except ValueError:
                data = {"text": texts[0]}
        return data, None, ""

    def call(self, name, **args):
        data, error, text = self.tool(name, args)
        require(not error, f"{self.label} {name} {error} {text[:300]}")
        return data


class Lab:
    def __init__(self, lab, t3, mode):
        self.lab, self.t3, self.mode = lab, t3, mode
        self.fleet_home = lab / "fleet-home"
        self.fleet_home.mkdir()
        self.fleet = lab / "bundle/bin/fleet"
        self.mesh_adapter = lab / "bundle/adapters/mesh/fleet-mesh"
        self.config = self.fleet_home / ".config/fleet"
        self.mesh = self.config / "mesh"
        self.mesh.mkdir(parents=True)
        self.boxes = {}
        self.grants = []
        self.results = {}

    # Fleet CLI. Enrollment is a fixture; mesh adapter and T3 are real.
    def run(self, *args, timeout=600):
        start = time.monotonic()
        p = sp.run([self.fleet, *args, "--json"], capture_output=True, text=True,
                   cwd=self.fleet_home, timeout=timeout, check=False,
                   env={"HOME": str(self.fleet_home), "PATH": "/usr/bin:/bin",
                        "LANG": "C.UTF-8"})
        try:
            doc = json.loads(p.stdout)
        except ValueError:
            raise RuntimeError(f"fleet {args[0]} non-JSON rc={p.returncode}") from None
        if p.returncode:
            raise RuntimeError(f"fleet {' '.join(args[:2])} {doc.get('status')} {doc.get('reasons')}")
        return doc["data"], round(time.monotonic() - start, 2)

    def identity(self, box):
        return {"name": box.label, "generation": 1, "provider": "local",
                "externalId": "box-" + box.label, "environmentId": box.eid, "port": box.port}

    def write_grants(self):
        (self.mesh / "policy.json").write_text(json.dumps({"version": 1, "grants": self.grants}))

    def grant_all(self, tag, lifetime):
        now = dt.datetime.now(dt.UTC)
        for x in self.boxes.values():
            for y in self.boxes.values():
                if x is not y:
                    self.grants.append({
                        "id": f"{tag}-{x.label}-{y.label}", "scope": FULL,
                        "source": self.identity(x), "destination": self.identity(y),
                        "issuedAt": now.isoformat(), "expiresAt": (now + lifetime).isoformat()})
        self.write_grants()
        return now + lifetime

    def setup(self, labels):
        stub = self.lab / "enroll"
        stub.write_text(f"""#!{sys.executable} -I
import json,sys
v=json.load(sys.stdin)
print(json.dumps(dict(version=1,status='ok',externalId=v.get('externalId'),
                      environmentId=v.get('environmentId'),verified=True)))
""")
        stub.chmod(0o700)
        profile, _ = self.run("profile", "show", "private-pair", "--file", self.lab / "pilot.yaml")
        self.policy = {
            "version": 1, "budgetCents": 0, "profiles": {"private-pair": profile["digest"]},
            "trusted": {}, "hosts": {},
            "providers": {"local": {"path": str(stub), "sha256": self.run("adapter", "digest", stub)[0],
                                    "mode": "automatic", "limit": len(labels), "costCents": 0,
                                    "supports": ["tool:git", "t3"]}},
            "mesh": {"path": str(self.mesh_adapter),
                     "sha256": self.run("adapter", "digest", self.mesh_adapter)[0],
                     "supports": ["renew"]},
        }
        envs = []
        for label in labels:
            box = Box(self.lab, self.t3, label)
            self.boxes[label] = box
            (self.lab / "ports.json").write_text(json.dumps([b.port for b in self.boxes.values()]))
            box.start()
            listen = box.listeners()
            require(listen and all(a.startswith("127.0.0.1:") for a in listen), "listener scope")
            require(not box.links(), "initial links")
            box.sign_in()
            require(box.call("t3_environment_read")["environmentId"] == box.eid, "wrong caller")
            token = self.lab / ("client-" + label)
            token.write_text(box.token)
            wrapper = self.lab / ("t3-" + label)
            env = " ".join(f"{k}={v}" for k, v in box.env.items() if " " not in v)
            wrapper.write_text(f'#!/bin/sh\ncd {box.home} || exit 1\nexec /usr/bin/env -i {env} '
                               f'GIT_AUTHOR_NAME=Fleet GIT_COMMITTER_NAME=Fleet {self.t3} "$@"\n')
            wrapper.chmod(0o700)
            ident = self.identity(box)
            self.policy["hosts"][label] = {k: ident[k] for k in ("externalId", "environmentId", "port")}
            self.policy["trusted"][label] = "1:" + box.eid
            envs.append({"identity": ident, "t3": {"argv": [str(wrapper)], "baseDir": str(box.base)},
                         "linkUrl": box.url,
                         "mcp": {"url": box.url + "/mcp", "tokenCommand": ["/bin/cat", str(token)]}})
            if self.mode in ("cancel", "offline"):
                envs[-1]["forceStopOnRevoke"] = True
            if self.mode == "offline":
                envs[-1]["runIndexCommand"] = [str(self.mesh_adapter), "--run-index", str(box.base)]
            log(label, "listening on", ",".join(listen), "control client ready")
        (self.mesh / "environments.json").write_text(json.dumps({"version": 1, "environments": envs}))
        (self.config / "policy.json").write_text(json.dumps(self.policy))

    def add_all(self):
        for label in self.boxes:
            _, took = self.run("add", "local", "--name", label, "--file", self.lab / "pilot.yaml",
                               "--profile", "private-pair", "--request-id", "add-" + label)
            log("fleet add", label, took, "s")

    def directions(self, names=None):
        names = names or list(self.boxes)
        return [(a, b) for a in names for b in names if a != b]

    def edge(self, a, b):
        return f"{a}.1>{b}.1"

    def adapter_state(self):
        return json.loads((self.mesh / "state.json").read_text())

    def tracked(self):
        """Session per direction recorded by fleet-mesh, keyed 'a>b'."""
        out = {}
        by_eid = {b.eid: n for n, b in self.boxes.items()}
        for key, rec in self.adapter_state()["links"].items():
            src, dst = key.split(" -> ")
            out[by_eid[src.split("|")[4]] + ">" + by_eid[dst.split("|")[4]]] = rec["sessionId"]
        return out

    def t3_matrix(self, names):
        """T3-level view: one reachable full-access link per direction and the tracked session at the destination."""
        tracked = self.tracked()
        view = {}
        sessions = {n: self.boxes[n].sessions() for n in names}
        for a in names:
            links = {l["environmentId"]: l for l in self.boxes[a].links()}
            for b in names:
                if a == b:
                    continue
                l = links.get(self.boxes[b].eid)
                require(l and l["status"] == "reachable" and l["access"] == FULL,
                        f"T3 link {a}>{b}")
                sid = tracked[f"{a}>{b}"]
                require(sid in sessions[b], f"session {a}>{b} missing at destination")
                view[f"{a}>{b}"] = {"session": sid, "expiresAt": l["expiresAt"]}
            require(len(links) == len(names) - 1, f"{a} link count")
        return view

    # Active work through the fake model.
    def launch(self, src, dst, label):
        s, d = self.boxes[src], self.boxes[dst]
        token = secrets.token_hex(8)
        title = "rc21-work-" + token
        project = s.call("t3_project_create", title=title, environmentId=d.eid)
        args = {"title": title, "environmentId": d.eid, "projectId": project["id"],
                "message": f"RC21-HOLD {token}",
                "modelSelection": {"instanceId": "fake", "model": "default"},
                "runtimeMode": FULL}
        start = time.monotonic()
        data, error, text = s.tool("t3_thread_launch", args)
        require(not error, f"launch {src}>{dst} {error} {text[:400]}")
        thread = data.get("threadId") or data.get("id") or (data.get("thread") or {}).get("id")
        require(isinstance(thread, str), "launch reply keys " + ",".join(sorted(data)))
        marker = d.agent / (token + ".started")
        for _ in range(300):
            if marker.exists():
                break
            time.sleep(0.1)
        else:
            raise RuntimeError(f"fake agent did not start {src}>{dst}")
        pid = int(marker.read_text())
        log("work", label, f"{src}>{dst}", "running", "agent pid alive", alive(pid),
            round(time.monotonic() - start, 2), "s")
        return {"src": src, "dst": dst, "token": token, "thread": thread, "pid": pid,
                "expect": hashlib.sha256((token + d.nonce).encode()).hexdigest()[:24],
                "project": project["id"], "label": label}

    def read_thread(self, box, work, remote=True):
        args = {"threadId": work["thread"]}
        if remote:
            args["environmentId"] = self.boxes[work["dst"]].eid
        return box.tool("t3_thread_read", args)

    def finish(self, work, reader, remote=True, timeout=60):
        d = self.boxes[work["dst"]]
        (d.agent / (work["token"] + ".release")).write_text("go")
        done = d.agent / (work["token"] + ".done")
        deadline = time.monotonic() + timeout
        while not done.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        require(done.exists() and done.read_text() == work["expect"], "agent answer")
        while time.monotonic() < deadline:
            data, error, _ = self.read_thread(reader, work, remote)
            if error:
                return error
            if work["expect"] in json.dumps(data):
                return "answer"
            time.sleep(0.25)
        return "no_answer"


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def check_sandbox(lab, t3):
    require(Path.cwd() == lab and os.environ.get("HOME") == str(lab), "unexpected root")
    with socket.socket() as s:
        s.settimeout(2)
        try:
            s.connect(("1.1.1.1", 443))
            raise RuntimeError("external network visible")
        except PermissionError:
            pass
    try:
        (HOME_REAL / ".t3/userdata/environment-id").read_text()
        raise RuntimeError("operator T3 readable")
    except PermissionError:
        pass
    require(sp.check_output([t3, "--version"], timeout=10).strip() == b"t3 v0.1.16", "version")
    os.umask(0o077)
    log("sandbox: loopback only, operator home unreadable, t3 v0.1.16")


def explore(L):
    L.setup(["a", "b"])
    tools = L.boxes["a"].rpc("tools/list", {})
    schema = next(t for t in tools["tools"] if t["name"] == "t3_thread_launch")["inputSchema"]
    log("t3_thread_launch required", schema.get("required"), "props", sorted(schema["properties"]))
    L.grant_all("g1", dt.timedelta(minutes=30))
    L.add_all()
    proof, took = L.run("mesh", "verify", "--request-id", "verify-1")
    log("mesh verify", len(proof["checked"]), "directions", took, "s")
    work = L.launch("b", "a", "explore")
    data, error, text = L.read_thread(L.boxes["b"], work)
    log("remote read while running", error or "ok", "keys", sorted(data or {}))
    _, took = L.run("remove", "a", "--generation", "1", "--request-id", "retire-a")
    log("fleet remove a", took, "s")
    data, error, text = L.read_thread(L.boxes["b"], work)
    log("remote read after cut", error or "ALLOWED", text[:160] if error == "unclassified" else "")
    log("agent alive after cut", alive(work["pid"]))
    log("local completion at a", L.finish(work, L.boxes["a"], remote=False))
    L.run("remove", "b", "--generation", "1", "--request-id", "retire-b")


def full(L):
    names = ["a", "b", "c", "d"]
    L.setup(names)
    g1_end = L.grant_all("g1", dt.timedelta(minutes=10))
    L.add_all()
    status, _ = L.run("mesh", "status")
    require(len(status["links"]) == 12 and status["expected"] == 12 and not status["missing"],
            "12 links after add")
    proof, took = L.run("mesh", "verify", "--request-id", "verify-1")
    require(len(proof["checked"]) == 12, "12 verified")
    before = L.t3_matrix(names)
    log("12 directions linked and written through MCP", took, "s")

    # Renewal of real links. Fleet schedules it near the grant cutoff; the operator
    # issues the later grant only then, so the rotation itself is what extends access.
    deadline = g1_end - dt.timedelta(seconds=70)
    while True:
        status, _ = L.run("mesh", "status")
        if len(status["renew"]) == 12:
            break
        require(dt.datetime.now(dt.UTC) < deadline, f"renewal window not reached ({len(status['renew'])})")
        time.sleep(10)
    log("renewal due for", len(status["renew"]), "directions, minutes before cutoff",
        round((g1_end - dt.datetime.now(dt.UTC)).total_seconds() / 60, 2))
    L.grant_all("g2", dt.timedelta(days=40))
    reconcile, took = L.run("mesh", "reconcile", "--request-id", "renew-1")
    status, _ = L.run("mesh", "status")
    require(not status["renew"] and not status["missing"] and len(status["links"]) == 12,
            "status after renewal")
    after = L.t3_matrix(names)
    rotated = 0
    for key, old in before.items():
        new = after[key]
        dst = L.boxes[key.split(">")[1]]
        require(new["session"] != old["session"] and old["session"] not in dst.sessions(),
                f"rotation {key}")
        require(new["expiresAt"] > old["expiresAt"], f"T3 expiry {key}")
        rotated += 1
    floor = min(l["expiresAt"] for l in status["links"].values())
    require(all(l["verified"] for l in status["links"].values()), "unverified link after renewal")
    log("renewed", rotated, "directions", took, "s; old sessions gone, new T3 links,"
        " fleet expiry floor", str(floor)[:16])

    # Active work through the fake model, then cut d with the work in flight.
    survivor = L.launch("b", "c", "survivor")
    inbound = L.launch("b", "d", "to-cut")
    outbound = L.launch("d", "a", "from-cut")
    tracked = L.tracked()
    cut = {k: v for k, v in tracked.items() if "d" in k.split(">")}
    require(len(cut) == 6, "six directions touch d")
    _, took = L.run("remove", "d", "--generation", "1", "--request-id", "retire-d")
    log("fleet remove d", took, "s")
    status, _ = L.run("mesh", "status")
    require(len(status["links"]) == 6 and status["expected"] == 6 and not status["missing"],
            "six links remain")
    require(not L.boxes["d"].links(), "d still links")
    require(L.boxes["d"].sessions() == L.boxes["d"].control, "foreign sessions at d")
    for key, sid in cut.items():
        a, b = key.split(">")
        require(sid not in L.boxes[b].sessions(), f"session {key} survived")
        if b == "d":
            require(all(l["environmentId"] != L.boxes["d"].eid for l in L.boxes[a].links()),
                    f"{a} still links d")
    log("cut d: 6 directions gone at T3, d holds only its control session")
    for src, dst in (("a", "d"), ("d", "b")):
        _, error, _ = L.boxes[src].tool("t3_project_create", {
            "title": "rc21-denied-" + secrets.token_hex(4), "environmentId": L.boxes[dst].eid})
        require(error is not None, f"{src}>{dst} write after cut")
        log("write", f"{src}>{dst}", "refused:", error)
    proof, took = L.run("mesh", "verify", "--request-id", "verify-2")
    require(len(proof["checked"]) == 6, "six verified after cut")
    L.t3_matrix(["a", "b", "c"])
    log("remaining 6 directions written and verified after cut", took, "s")

    # In-flight work after the cut.
    for w in (survivor, inbound, outbound):
        log("work", w["label"], "agent alive after cut", alive(w["pid"]))
    _, error, _ = L.read_thread(L.boxes["b"], inbound)
    log("b reads its thread on d after cut:", error or "ALLOWED")
    _, error, _ = L.read_thread(L.boxes["d"], outbound)
    log("d reads its thread on a after cut:", error or "ALLOWED")
    result = L.finish(survivor, L.boxes["b"])
    require(result == "answer", "survivor work " + result)
    log("survivor b>c finished during the cut and b read the answer remotely")
    for w, reader in ((inbound, L.boxes["d"]), (outbound, L.boxes["a"])):
        log("work", w["label"], "local completion at destination", L.finish(w, reader, remote=False))
    for w in (inbound, outbound):
        cancelled = (L.boxes[w["dst"]].agent / (w["token"] + ".cancelled")).exists()
        log("work", w["label"], "cancel received by agent", cancelled)

    for n in ("a", "b", "c"):
        L.run("remove", n, "--generation", "1", "--request-id", "retire-" + n)
    status, _ = L.run("mesh", "status")
    require(not status["links"], "links remain in fleet")


def cancel(L):
    """RC22: stubborn agents, two affected directions and a shared destination."""
    names = ["a", "b", "c", "d"]
    L.setup(names)
    L.grant_all("g1", dt.timedelta(minutes=30))
    L.add_all()
    before = L.t3_matrix(names)
    require(len(before) == 12, "initial matrix")
    log("12 reachable full-access directions")
    inbound = L.launch("b", "d", "launch")
    outbound = L.launch("d", "a", "before-followup")
    require(L.finish(outbound, L.boxes["d"]) == "answer", "first turn")
    dst = L.boxes["a"]
    token = secrets.token_hex(8)
    L.boxes["d"].call("t3_thread_send", environmentId=dst.eid, threadId=outbound["thread"],
                      message="RC21-HOLD " + token)
    marker = dst.agent / (token + ".started")
    for _ in range(120):
        if marker.exists():
            break
        time.sleep(0.1)
    require(marker.exists(), "follow-up not started")
    outbound.update(token=token, pid=int(marker.read_text()), label="followup")
    survivor = L.launch("b", "a", "control")
    for work in (inbound, outbound, survivor):
        target = L.boxes[work["dst"]]
        data = target.call("t3_thread_read", threadId=work["thread"])
        work["run"] = data["thread"]["activeRunId"]
        require(work["run"] and alive(work["pid"]), "expected active run")
    log("launch b>d, followup d>a and control b>a all active")
    op, took = L.run("remove", "d", "--generation", "1", "--request-id", "retire-d")
    require(not op.get("warnings"), "unexpected removal warning")
    log("fleet remove d", took, "s")
    for work in (inbound, outbound):
        target = L.boxes[work["dst"]]
        data = target.call("t3_thread_read", threadId=work["thread"])
        run = next(r for r in data["recentRuns"] if r["runId"] == work["run"])
        require(run["status"] in ("interrupted", "cancelled"), "terminal status")
        require((target.agent / (work["token"] + ".cancelled")).exists(), "no session/cancel")
        require(not alive(work["pid"]), "agent still alive")
        (target.agent / (work["token"] + ".release")).touch()
        log(work["label"], run["status"], "session/cancel received, process stopped")
    for key, link in before.items():
        src, dest = key.split(">")
        if "d" in (src, dest):
            require(link["session"] not in L.boxes[dest].sessions(), "session survived")
            require(all(x["environmentId"] != L.boxes[dest].eid for x in L.boxes[src].links()),
                    "link survived")
    require(L.boxes["d"].sessions() == L.boxes["d"].control, "unexpected access at d")
    require(not (dst.agent / (survivor["token"] + ".cancelled")).exists(), "control interrupted")
    require(L.finish(survivor, L.boxes["b"]) == "answer", "control failed")
    log("six sessions and links gone, control b>a completed with verified remote answer")
    proof, _ = L.run("mesh", "verify", "--request-id", "verify-remain")
    require(len(proof["checked"]) == 6 and len(L.t3_matrix(names[:3])) == 6, "remaining links")
    for work in (inbound, outbound):
        require(not (L.boxes[work["dst"]].agent / (work["token"] + ".done")).exists(),
                "late effect")
    log("six remaining writes verified, no late effects after releasing both agents")
    for name in names[:3]:
        L.run("remove", name, "--generation", "1", "--request-id", "retire-" + name)
    require(not L.run("mesh", "status")[0]["links"], "fleet links remain")


def offline(L):
    """Prove the directed adapter works independently of the source server."""
    L.setup(["a", "b"])
    L.grant_all("g1", dt.timedelta(minutes=30))
    src, dst = L.boxes["a"], L.boxes["b"]

    def adapter(action):
        req = {"version": 1, "action": action, "source": L.identity(src), "destination": L.identity(dst),
               "scope": FULL, "requestId": "offline-" + action}
        p = sp.run([L.mesh_adapter], input=json.dumps(req), capture_output=True, text=True,
                   cwd=L.fleet_home, timeout=100, check=True,
                   env={"HOME": str(L.fleet_home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        return json.loads(p.stdout)

    require(adapter("link")["verified"], "initial link")
    work = L.launch("a", "b", "offline")
    run = dst.call("t3_thread_read", threadId=work["thread"])["thread"]["activeRunId"]
    previous = src.eid
    src.stop()
    require(alive(work["pid"]), "work already stopped")
    result = adapter("revoke")
    require(result["verified"] and result["reason"] == "revoked_source_offline", "offline cut")
    require(dst.sessions() == dst.control, "session at destination")
    data = dst.call("t3_thread_read", threadId=work["thread"])
    require(any(r["runId"] == run and r["status"] == "interrupted" for r in data["recentRuns"]),
            "offline interruption")
    require((dst.agent / (work["token"] + ".cancelled")).exists() and not alive(work["pid"]),
            "offline agent survived")
    (dst.agent / (work["token"] + ".release")).touch()
    log("source stopped, destination confirmed interrupted, process gone, control session preserved")
    src.start()
    require(src.eid == previous, "source identity changed")
    require(src.call("t3_environment_read")["environmentId"] == previous, "control client failed")
    _, error, _ = L.read_thread(src, work)
    require(error and not (dst.agent / (work["token"] + ".done")).exists(), "old access or late effect")
    log("same source restarted, old access denied", error, "no late effect")
    if any(link["environmentId"] == dst.eid for link in src.links()):
        src.cli("environment", "unlink", dst.eid)


def inner(args, exercise=None):
    lab = Path(args.inner)
    t3 = Path(args.t3)
    check_sandbox(lab, t3)
    L = Lab(lab, t3, args.mode)
    try:
        if exercise:
            exercise(L)
        else:
            {"explore": explore, "full": full, "cancel": cancel, "offline": offline}[args.mode](L)
        for box in L.boxes.values():
            require(not box.links(), box.label + " links remain")
            box.oauth("revoke", {"token": box.token})
            require(not box.sessions(), box.label + " sessions remain")
            status, _, _ = box.http("/mcp", {"jsonrpc": "2.0", "method": "initialize", "id": 3},
                                    {"Authorization": "Bearer " + box.token,
                                     "Accept": "application/json, text/event-stream"})
            require(status == 401, f"revoked client HTTP {status}")
        log("all links and sessions removed, revoked clients get 401")
    finally:
        for box in reversed(list(L.boxes.values())):
            try:
                box.stop()
            except Exception as exc:  # noqa: BLE001
                log(box.label, "stop failed", type(exc).__name__)
    log("PASS", args.mode)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=("explore", "full", "cancel", "offline"), default="full")
    p.add_argument("--t3", default=str(T3_DEFAULT))
    p.add_argument("--inner")
    p.add_argument("--timeout", type=int, default=1500)
    args = p.parse_args()
    if not args.inner:
        return host(args)
    try:
        inner(args)
        return 0
    except Exception as exc:  # noqa: BLE001 - never print tokens
        frames = []
        tb = exc.__traceback__
        while tb:
            frames.append(tb.tb_lineno)
            tb = tb.tb_next
        log("FAIL", type(exc).__name__, frames, str(exc) if type(exc) is RuntimeError else "")
        return 1


if __name__ == "__main__":
    sys.exit(main())
