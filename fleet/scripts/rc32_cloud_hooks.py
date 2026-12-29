"""RC32 pinned private hooks and clients. Fixed verbs, one JSON line, never retried here.

Contracts (exit 0 with exactly one JSON line, 3 refused, 5 or timeout uncertain, other failed):

tailnet hook
  issue NAME GENERATION EXTERNALID
      {"version":1,"keyId":ID,"key":"tskey-auth-…","expiresAt":"…Z","tags":[TAG],
       "ephemeral":true,"reusable":false,"preauthorized":true}
      Same arguments return the same key while it is valid and unused, otherwise exit 3.
  revoke KEYID         {"version":1,"keyId":ID,"revoked":true}      also when already gone
  nodes NAME           {"version":1,"nodes":[{"id":ID,"name":NAME,"nodeKey":"nodekey:…",
                                              "tags":[…],"ephemeral":true}]}   read-only
  remove NODEID        {"version":1,"nodeId":ID,"removed":true}      also when already gone

cpa hook (the integrations verifier calls `issue` itself, see adapters/integrations)
  issue NAME GENERATION ENVIRONMENTID POOL     verifier contract
  catalog POOL GRANTSHA256  {"version":1,"http":200|401|403,"models":[…]}  read-only
  infer POOL GRANTSHA256 CHALLENGE    optional, one real inference in the life of the lab
      {"version":1,"http":200,"model":MODEL,"answer":inference_token(CHALLENGE)} only for the exact answer
      {"version":1,"http":401,"model":"","answer":""}   grant absent, expired or revoked: nothing sent
      3 not enabled, already used or nothing sent; 4 sent and rejected; 5 sent and unknown, never repeated
  revoke NAME GENERATION ENVIRONMENTID POOL    {"version":1,"revoked":true} also when absent
"""

import base64
import datetime as dt
import hashlib
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess as sp
import tempfile
from pathlib import Path

SHA = re.compile(r"[0-9a-f]{64}")
CHALLENGE = re.compile(r"[0-9a-f]{16}")
AUTH_KEY = re.compile(r"tskey-auth-[A-Za-z0-9-]{8,160}")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}")
TAG = re.compile(r"tag:[a-z0-9][a-z0-9-]{0,62}")
NODE_KEY = re.compile(r"nodekey:[0-9a-f]{64}")
CGNAT = ipaddress.ip_network("100.64.0.0/10")


class Halt(Exception):
    """Ends a step with a status and a short reason. Never carries subprocess output."""

    def __init__(self, status, reason):
        assert status in ("blocked", "failed", "uncertain")
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason), reason
        super().__init__(f"{status}/{reason}")
        self.status, self.reason = status, reason


def check(ok, status, reason):
    if not ok:
        raise Halt(status, reason)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def private_file(path, *, executable=False):
    """An absolute, regular, owned file nobody else can change. Returns the path."""
    path = Path(path)
    check(path.is_absolute() and path.resolve() == path, "blocked", "path_not_canonical")
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022,
          "blocked", "path_insecure")
    check(not executable or os.access(path, os.X_OK), "blocked", "path_not_executable")
    return path


def pinned(spec):
    """{"argv": [absolute executable, fixed args…], "sha256": hex} checked before every call."""
    check(isinstance(spec, dict) and set(spec) == {"argv", "sha256"}, "blocked", "hook_invalid")
    argv = spec["argv"]
    check(isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv), "blocked",
          "hook_invalid")
    path = Path(argv[0])
    check(path.is_absolute() and path.resolve() == path and path.is_file(), "blocked", "hook_missing")
    check(isinstance(spec["sha256"], str) and SHA.fullmatch(spec["sha256"]), "blocked", "hook_invalid")
    check(sha(path) == spec["sha256"], "blocked", "hook_mismatch")
    return argv


def tool_path(spec, reason):
    """A system tool pinned by SHA-256 of the file it resolves to: {"path": absolute, "sha256": hex}."""
    check(isinstance(spec, dict) and set(spec) == {"path", "sha256"} and isinstance(spec["path"], str),
          "blocked", reason)
    path = Path(spec["path"])
    check(path.is_absolute() and path.is_file() and sha(path) == spec["sha256"], "blocked", reason)
    return path


def call(spec, verb, *args, data=b"", timeout=30):
    argv = pinned(spec)
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(Path.home()), "LANG": "C.UTF-8"}
    try:
        p = sp.run([*argv, verb, *args], input=data, capture_output=True, timeout=timeout, env=env,
                   check=False)
    except sp.TimeoutExpired:
        raise Halt("uncertain", verb + "_unconfirmed") from None
    check(p.returncode != 3, "blocked", verb + "_refused")
    check(p.returncode != 5 and p.returncode >= 0, "uncertain", verb + "_unconfirmed")
    check(p.returncode == 0, "failed", verb + "_failed")
    lines = p.stdout.decode(errors="replace").splitlines()
    check(len(lines) == 1 and len(lines[0]) < 65536, "failed", verb + "_invalid")
    try:
        doc = json.loads(lines[0])
    except ValueError:
        raise Halt("failed", verb + "_invalid") from None
    check(isinstance(doc, dict) and doc.get("version") == 1, "failed", verb + "_invalid")
    return doc


def inference_token(challenge):
    """The hook, the controller and the VM derive it alike. The VM's challenge itself is never prompted."""
    return hashlib.sha256(b"fleet-inference-v1:" + challenge.encode()).hexdigest()[:16]


def stamp(value):
    try:
        return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)
    except (TypeError, ValueError):
        raise Halt("failed", "issue_invalid") from None


class Tailnet:
    """One-use, ephemeral, pre-authorised and tagged keys from the operator's control-plane hook."""

    def __init__(self, spec, tag, max_ttl, now=lambda: dt.datetime.now(dt.UTC)):
        check(TAG.fullmatch(tag or "") and 300 <= max_ttl <= 3600, "blocked", "policy_invalid")
        self.spec, self.tag, self.max_ttl, self.now = spec, tag, max_ttl, now

    def issue(self, name, generation, external):
        try:
            doc = call(self.spec, "issue", name, str(generation), external)
        except Halt as h:
            if h.reason == "issue_invalid":
                raise Halt("uncertain", "issue_unconfirmed") from None
            raise
        keys = {"version", "keyId", "key", "expiresAt", "tags", "ephemeral", "reusable", "preauthorized"}
        check(isinstance(doc.get("keyId"), str) and ID.fullmatch(doc["keyId"]), "uncertain", "issue_unconfirmed")
        try:
            check(set(doc) == keys, "failed", "issue_invalid")
            check(isinstance(doc["key"], str) and AUTH_KEY.fullmatch(doc["key"]), "failed", "issue_invalid")
            # Only the narrowest key is accepted: one use, gone at logout, no approval, one fixed tag.
            check(doc["ephemeral"] is True and doc["reusable"] is False and doc["preauthorized"] is True,
                  "blocked", "issue_too_broad")
            check(doc["tags"] == [self.tag], "blocked", "issue_too_broad")
            left = (stamp(doc["expiresAt"]) - self.now()).total_seconds()
            check(left <= self.max_ttl, "blocked", "issue_too_broad")
            check(left >= 300, "blocked", "issue_expiring")
        except Halt as h:
            h.keyId = doc["keyId"]  # issued but refused here: close revokes it
            raise
        return doc

    def revoke(self, key_id):
        doc = call(self.spec, "revoke", key_id)
        check(doc == {"version": 1, "keyId": key_id, "revoked": True}, "failed", "revoke_invalid")

    def nodes(self, name):
        doc = call(self.spec, "nodes", name)
        check(set(doc) == {"version", "nodes"} and isinstance(doc["nodes"], list), "failed", "nodes_invalid")
        out = []
        for n in doc["nodes"]:
            check(isinstance(n, dict) and set(n) == {"id", "name", "nodeKey", "tags", "ephemeral"},
                  "failed", "nodes_invalid")
            check(isinstance(n["id"], str) and ID.fullmatch(n["id"]) and n["name"] == name
                  and isinstance(n["nodeKey"], str) and NODE_KEY.fullmatch(n["nodeKey"])
                  and isinstance(n["tags"], list), "failed", "nodes_invalid")
            out.append(n)
        return out

    def remove(self, node_id):
        doc = call(self.spec, "remove", node_id)
        check(doc == {"version": 1, "nodeId": node_id, "removed": True}, "failed", "remove_invalid")


class Pool:
    """Catalog reads for the VM relay. The grant never reaches the controller, only its SHA-256."""

    def __init__(self, spec, pool, model, limit):
        check(re.fullmatch(r"[a-z][a-z0-9-]{0,31}", pool or "") and isinstance(model, str)
              and 1 <= limit <= 10, "blocked", "policy_invalid")
        self.spec, self.pool, self.model, self.limit = spec, pool, model, limit
        self.calls = 0
        self.inferred = False

    def catalog(self, grant_sha):
        check(isinstance(grant_sha, str) and SHA.fullmatch(grant_sha), "failed", "catalog_invalid")
        check(self.calls < self.limit, "blocked", "catalog_limit")
        self.calls += 1
        doc = call(self.spec, "catalog", self.pool, grant_sha)
        check(set(doc) == {"version", "http", "models"} and doc["http"] in (200, 401, 403)
              and isinstance(doc["models"], list), "failed", "catalog_invalid")
        rows = [{"id": m} for m in doc["models"] if m == self.model]
        return doc["http"], {"data": rows}

    def infer(self, grant_sha, challenge):
        """At most one attempt per process here and one per lab in the hook. Returns the exact answer."""
        check(isinstance(grant_sha, str) and SHA.fullmatch(grant_sha) and isinstance(challenge, str)
              and CHALLENGE.fullmatch(challenge), "failed", "inference_invalid")
        check(not self.inferred, "blocked", "inference_repeated")
        self.inferred = True
        doc = call(self.spec, "infer", self.pool, grant_sha, challenge, timeout=45)
        check(doc != {"version": 1, "http": 401, "model": "", "answer": ""}, "blocked", "inference_unauthorized")
        token = inference_token(challenge)
        check(doc == {"version": 1, "http": 200, "model": self.model, "answer": token}, "failed",
              "inference_invalid")
        return token

    def revoke(self, name, generation, environment):
        doc = call(self.spec, "revoke", name, str(generation), environment, self.pool)
        check(doc == {"version": 1, "revoked": True}, "failed", "revoke_invalid")


def encrypt(openssl, public_key, payload):
    """RSA-OAEP-SHA256 to the VM's one-use key. Returns the base64 cipher the guest accepts."""
    path = tool_path(openssl, "openssl_mismatch")
    der = base64.b64decode(public_key, validate=True)
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "pub.der"
        key.write_bytes(der)
        p = sp.run([str(path), "pkeyutl", "-encrypt", "-pubin", "-keyform", "DER", "-inkey", str(key),
                    "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                   input=json.dumps(payload, separators=(",", ":")).encode(), capture_output=True,
                   timeout=30, check=False, env={"PATH": "/usr/bin:/bin"})
    check(p.returncode == 0 and len(p.stdout) == 384, "failed", "encrypt_failed")
    return base64.b64encode(p.stdout).decode()


class Net:
    """The controller's own Tailscale, pinned by SHA-256, and name resolution."""

    def __init__(self, spec):
        self.spec = spec

    def path(self):
        """The CLI on macOS is a small `sh` wrapper, whose own SHA-256 says nothing about the program it
        runs. `target` pins that program too."""
        spec = dict(self.spec)
        if (target := spec.pop("target", None)) is not None:
            tool_path(target, "tailscale_mismatch")
        return tool_path(spec, "tailscale_mismatch")

    def tool(self, *args):
        path = self.path()
        try:
            out = sp.check_output([str(path), *args], timeout=10, stderr=sp.DEVNULL)
        except (sp.SubprocessError, OSError):
            raise Halt("blocked", "tailscale_unavailable") from None
        return json.loads(out)

    def status(self):
        return self.tool("status", "--json")

    def whois(self, ip):
        return self.tool("whois", "--json", ip)

    def resolve(self, dns, port):
        try:
            return {i[4][0] for i in socket.getaddrinfo(dns, port, type=socket.SOCK_STREAM)}
        except OSError:
            return set()

    def host(self, ip):
        """Where to connect for a verified tailnet address. Tests map it to loopback."""
        return ip
