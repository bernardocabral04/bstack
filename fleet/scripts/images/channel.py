#!/usr/bin/env -S python3 -IB
"""Fleet channel executor. Installed in private images by with_channel.py.

The image carries this file, the public policy and the protocol. It carries no secret.
Each generation brings its own short, signed configuration. See docs/image-channel.md.
"""

import base64
import errno
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# with_channel.py replaces both lines. PROTOCOL holds two verbatim slices of scripts/receipt/guest42.py.
POLICY = None
PROTOCOL = None

PATH = "/usr/bin:/bin"
TMP = Path("/tmp")
WINDOW = 900_000  # longest authorization, in milliseconds
SKEW = 60_000
GRACE = 50  # acknowledgements after a stop, as in the protocol
LIMIT = 8192
ORIGIN = re.compile(r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
HEX = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._+-]{0,63}")
FLAGS = {"authorityReceipt", "recoverStop", "cancelReserved"}
FIELDS = {"version", "kind", "provider", "executor", "issued", "expires", "key", "session",
          "seal", "port", "url", "cipher", "job"}
JOB = {"version", "name", "generation", "requestId", "externalId", "environmentId", "bootId"}
# DER header of an Ed25519 SubjectPublicKeyInfo. The raw key follows.
ED25519 = bytes.fromhex("302a300506032b6570032100")
DOMAIN = b"fleet-channel-v1\0"
KEEP = re.compile(r"HOME|CLAUDE_CODE_REMOTE(?:_SESSION_ID)?|(?:https?|no)_proxy|SSL_CERT_(?:FILE|DIR)|CURL_CA_BUNDLE",
                  re.I)


class Refused(Exception):
    pass


def need(ok, code):
    if not ok:
        raise Refused(code)


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def number(value, low, high):
    return type(value) is int and low <= value <= high


def strict(raw):
    def unique(pairs):
        doc = dict(pairs)
        need(len(doc) == len(pairs), "config_invalid")
        return doc

    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Refused("config_invalid") from None


def check_policy(policy):
    need(isinstance(policy, dict)
         and set(policy) == {"version", "image", "provider", "authority", "destinations"}
         and policy["version"] == 1 and match(VERSION, policy["image"])
         and policy["provider"] in ("anthropic", "openai") and match(HEX, policy["authority"]),
         "policy_invalid")
    hosts = policy["destinations"]
    need(isinstance(hosts, list) and 2 <= len(hosts) <= 4
         and all(match(ORIGIN, h) and len(h) <= 261 for h in hosts)
         and len(set(hosts)) == len(hosts)
         # Quick tunnels get a new name on every run, so they cannot be approved once.
         and not any(h.endswith(".trycloudflare.com") for h in hosts), "policy_invalid")


def check_job(job):
    need(isinstance(job, dict) and set(job) == JOB and type(job["version"]) is int and job["version"] == 1
         and match(NAME, job["name"]) and number(job["generation"], 1, 1_000_000)
         and all(match(TEXT, job[k]) for k in ("requestId", "externalId", "environmentId", "bootId")),
         "generation_invalid")


def check(doc, policy, executor, now):
    """Everything that can be decided without the VM. The signer runs the same checks."""
    check_policy(policy)
    need(isinstance(doc, dict) and FIELDS <= set(doc) <= FIELDS | FLAGS | {"standby"}
         and type(doc["version"]) is int and doc["version"] == 1 and doc["kind"] == "fleet-channel"
         and all(type(doc.get(f, False)) is bool for f in FLAGS), "config_invalid")
    need(doc["provider"] == policy["provider"], "provider_mismatch")
    need(doc["executor"] == executor, "executor_mismatch")
    need(doc["url"] in policy["destinations"], "destination_denied")
    if "standby" in doc:
        need(doc["standby"] in policy["destinations"] and doc["standby"] != doc["url"], "destination_denied")
    issued, expires = doc["issued"], doc["expires"]
    need(number(issued, 1, 1 << 53) and number(expires, 1, 1 << 53) and 0 < expires - issued <= WINDOW,
         "authorization_invalid")
    need(issued - SKEW <= now, "authorization_early")
    need(now < expires, "authorization_expired")
    job = doc["job"]
    check_job(job)
    if policy["provider"] == "anthropic":
        need(match(HEX, doc["session"]) and job["externalId"] == "ant-" + doc["session"][:32], "session_invalid")
    else:
        # Codex Cloud gives the VM no task identity that this file could compare.
        need(doc["session"] == "", "session_invalid")
    need(match(HEX, doc["key"]) and match(re.compile("[0-9a-f]{32,64}"), doc["seal"])
         and number(doc["port"], 1024, 65535) and match(re.compile("[A-Za-z0-9+/]{512}"), doc["cipher"]),
         "config_invalid")
    flags = {f for f in FLAGS if doc.get(f)}
    need((not flags or "standby" in doc)
         and ("recoverStop" not in flags or "authorityReceipt" in flags)
         and ("cancelReserved" not in flags or "recoverStop" in flags), "config_invalid")


def openssl(*args, data=b""):
    try:
        return subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=60, check=False,
                              env={"PATH": PATH})
    except FileNotFoundError:
        raise Refused("openssl_missing") from None


def verified(raw, authority):
    """The signature covers the exact bytes. Parse only after it passes."""
    m = re.fullmatch(rb"([A-Za-z0-9_-]{4,8000})\.([A-Za-z0-9_-]{86})\s?", raw)
    need(m, "config_invalid")
    try:
        body, sig = (base64.urlsafe_b64decode(v + b"=" * (-len(v) % 4)) for v in m.groups())
    except ValueError:
        raise Refused("config_invalid") from None
    with tempfile.TemporaryDirectory() as d:
        for name, data in (("key", ED25519 + bytes.fromhex(authority)), ("body", DOMAIN + body), ("sig", sig)):
            Path(d, name).write_bytes(data)
        r = openssl("pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", d + "/key", "-rawin",
                    "-in", d + "/body", "-sigfile", d + "/sig")
    need(r.returncode == 0, "authorization_invalid")
    return strict(body)


def private(path, code):
    try:
        st = path.lstat()
    except OSError:
        raise Refused(code) from None
    need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077
         and path.resolve() == path, code)


def read_config(name):
    if name == "-":
        return sys.stdin.buffer.read(LIMIT + 1)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Refused("config_unreadable") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
             and not st.st_mode & 0o077, "config_insecure")
        return f.read(LIMIT + 1)


def folder(name, generation):
    return Path.home() / ".local/share/fleet" / f"{name}-g{generation}"


def facts(home):
    """What the VM knows about itself. The generation must already be prepared."""
    need(home.exists(), "generation_missing")
    private(home, "generation_insecure")
    boot = Path("/proc/sys/kernel/random/boot_id").read_bytes()
    if POLICY["provider"] == "anthropic":
        need(os.environ.get("CLAUDE_CODE_REMOTE") == "true", "not_remote")
        session = hashlib.sha256(os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID", "").encode()).hexdigest()
        boot = boot.decode().strip()
    else:
        session, boot = "", hashlib.sha256(boot).hexdigest()
    try:
        return {"session": session, "boot": boot, "seal": (home / "seal").read_text().strip(),
                "environment": (home / "t3/userdata/environment-id").read_text().strip()}
    except OSError:
        raise Refused("generation_missing") from None


def listening(port):
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) != errno.ECONNREFUSED


def ready(port):
    """T3 may publish its ID and bind the port while still returning HTTP 503."""
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        client.request("GET", "/")
        with client.getresponse() as response:
            return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        client.close()


def prepare(name, generation, seal, port, binary):
    """Start one T3 server and leave the folder that `key` and `run` read. Never touches an existing generation."""
    need(match(NAME, name) and re.fullmatch("[1-9][0-9]{0,5}", generation) and re.fullmatch("[0-9a-f]{32,64}", seal)
         and re.fullmatch("[1-9][0-9]{3,4}", port) and 1024 <= int(port) <= 65535, "arguments")
    need(os.path.isabs(binary) and os.path.isfile(binary) and os.access(binary, os.X_OK), "service_missing")
    need(POLICY["provider"] != "anthropic" or os.environ.get("CLAUDE_CODE_REMOTE") == "true", "not_remote")
    need(not listening(int(port)), "port_busy")
    home = folder(name, int(generation))
    home.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        home.mkdir(mode=0o700)
    except FileExistsError:
        raise Refused("generation_exists") from None
    base, service = home / "t3", None
    try:
        private(home, "generation_insecure")
        (home / "seal").write_text(seal)
        # Same command and environment as the Anthropic adapter. Nothing personal is inherited.
        service = subprocess.Popen(
            [binary, "serve", "--base-dir", str(base), "--host", "127.0.0.1", "--port", port, "--no-browser"],
            env={"HOME": str(home), "PATH": PATH, "T3CODE_HOME": str(base), "LANG": "C.UTF-8", "DISABLE_TELEMETRY": "1"},
            cwd=home, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        ticks = Path(f"/proc/{service.pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        identity, end = base / "userdata/environment-id", time.monotonic() + 30
        while not (identity.is_file() and identity.read_text().strip() and ready(int(port))):
            need(service.poll() is None and time.monotonic() < end, "service_failed")
            time.sleep(0.1)
        need(service.poll() is None, "service_failed")
        (home / "t3.start").write_text(f"{facts(home)['boot']} {service.pid} {ticks}")
    except BaseException:
        if service:
            service.kill()
            service.wait()
        shutil.rmtree(home, ignore_errors=True)
        raise
    print("FLEET_CHANNELPREPARED", name, generation)


def new_key(name, generation, marker):
    """One-use RSA key. A repeated request returns the same public half."""
    need(match(NAME, name) and generation.isdigit() and 1 <= int(generation) <= 1_000_000
         and re.fullmatch("[0-9a-f]{16}", marker), "arguments")
    seen = facts(folder(name, int(generation)))
    temp = TMP / name
    try:
        temp.mkdir(mode=0o700)
    except FileExistsError:
        pass
    private(temp, "key_insecure")
    if not os.listdir(temp):
        r = openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(temp / "key.pem"))
        need(r.returncode == 0, "key_failed")
        r = openssl("pkey", "-in", str(temp / "key.pem"), "-pubout", "-outform", "DER")
        need(r.returncode == 0, "key_failed")
        (temp / "pub").write_bytes(r.stdout)
    need(set(os.listdir(temp)) == {"key.pem", "pub"}, "key_used")
    der = (temp / "pub").read_bytes()
    print("FLEET_CHANNELKEY", marker, hashlib.sha256(der).hexdigest(), base64.b64encode(der).decode())
    print("FLEET_CHANNEL", marker, seen["session"] or "-", seen["boot"], seen["environment"] or "-", "ok")


def claim(temp, doc):
    """Spend the one-use key. A second launch finds nothing to spend."""
    private(temp, "key_missing")
    need(set(os.listdir(temp)) == {"key.pem", "pub"}, "key_used")
    need(hashlib.sha256((temp / "pub").read_bytes()).hexdigest() == doc["key"], "key_mismatch")
    try:
        r = openssl("pkeyutl", "-decrypt", "-inkey", str(temp / "key.pem"), "-pkeyopt", "rsa_padding_mode:oaep",
                    "-pkeyopt", "rsa_oaep_md:sha256", data=base64.b64decode(doc["cipher"], validate=True))
    finally:
        for name in ("key.pem", "pub"):
            (temp / name).unlink()
        temp.rmdir()
    need(r.returncode == 0, "cipher_invalid")
    keys = strict(r.stdout)
    names = ({"read", "close", "ack", "standby"},) if "standby" in doc else ({"read", "close"}, {"read", "close", "ack"})
    need(isinstance(keys, dict) and set(keys) in names and all(match(HEX, v) for v in keys.values())
         and len(set(keys.values())) == len(keys), "keys_invalid")
    return keys


def stop_service(home, boot, port):
    """Stop only the server recorded for this generation, then remove its state."""
    saved, pid, ticks = (home / "t3.start").read_text().split()
    proc = Path("/proc") / pid

    def alive():
        try:
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return fields[0] != "Z" and fields[19] == ticks

    need(saved == boot and int(pid) > 1 and alive(), "service_mismatch")
    args = (proc / "cmdline").read_bytes().split(b"\0")
    need(b"serve" in args and str(home / "t3").encode() in args, "service_mismatch")
    os.kill(int(pid), signal.SIGTERM)
    # An exiting process loses its command line before it releases the port. Wait for both.
    end = time.monotonic() + 15
    while alive() or listening(port):
        need(time.monotonic() < end, "stop_unconfirmed")
        time.sleep(0.1)
    shutil.rmtree(home)
    need(not home.exists(), "stop_unconfirmed")


def run(raw, detach):
    os.umask(0o077)
    policy, executor = POLICY, hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    check_policy(policy)
    need(len(raw) <= LIMIT, "config_invalid")
    doc = verified(raw, policy["authority"])
    check(doc, policy, executor, time.time_ns() // 1_000_000)
    job = doc["job"]
    home, temp = folder(job["name"], job["generation"]), TMP / job["name"]

    def identity():
        seen = facts(home)
        need(hmac.compare_digest(seen["seal"], doc["seal"]), "generation_mismatch")
        need(seen["session"] == doc["session"], "session_mismatch")
        need(seen["boot"] == job["bootId"], "boot_mismatch")
        need(seen["environment"] == job["environmentId"], "environment_mismatch")

    identity()
    lock = os.open(home / "channel.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Refused("already_running") from None
    keys = claim(temp, doc)
    print("FLEET_CHANNELRUN", job["name"], job["generation"], "started", flush=True)
    if detach:
        if os.fork():
            os._exit(0)
        os.setsid()
        null = os.open(os.devnull, os.O_RDWR)
        for fd in range(3):
            os.dup2(null, fd)

    def expire(*_):
        raise Refused("authorization_expired")

    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, max(0.001, doc["expires"] / 1000 - time.time()))
    # Only what identity() and curl need, including the provider's own proxy and CA settings.
    kept = {k: v for k, v in os.environ.items() if KEEP.fullmatch(k)}
    os.environ.clear()
    os.environ.update(kept, PATH=PATH, LANG="C.UTF-8")

    def stop():
        identity()
        # Never cut a stop in half. Acknowledgements keep the protocol's own short deadline.
        signal.setitimer(signal.ITIMER_REAL, 0)
        stop_service(home, job["bootId"], doc["port"])
        signal.setitimer(signal.ITIMER_REAL, GRACE)

    scope = {m.__name__: m for m in (hashlib, hmac, json, os, re, secrets, stat, subprocess, time)}
    scope.update(p=doc, job=job, home=home, keys=keys, secondary=False, identity=identity, stop=stop)
    exec(compile(PROTOCOL[0], "guest42-functions", "exec"), scope)
    exec(compile(PROTOCOL[1], "guest42-loop", "exec"), scope)
    signal.setitimer(signal.ITIMER_REAL, 0)
    need(scope["phase"] == "closed" and time.monotonic() < scope["deadline"], "unconfirmed")
    return "FLEET_CHANNELRUN {} {} closed".format(job["name"], job["generation"])


def main(args):
    try:
        need(__debug__ and POLICY and PROTOCOL, "not_built")
        if args == ["version"]:
            print(json.dumps(dict(POLICY, executor=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()), sort_keys=True))
        elif len(args) == 6 and args[0] == "prepare":
            os.umask(0o077)
            prepare(*args[1:])
        elif len(args) == 4 and args[0] == "key":
            os.umask(0o077)
            new_key(*args[1:])
        elif args and args[0] == "run" and len(args) <= 3 and set(args[2:]) <= {"--detach"}:
            print(run(read_config(args[1] if len(args) > 1 else "-"), len(args) == 3))
        else:
            raise Refused("arguments")
        return 0
    except Refused as e:
        code = str(e)
    except Exception:  # never print a traceback: it can hold request data
        code = "failed"
    print("FLEET_CHANNELDENIED", code)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
