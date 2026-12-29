"""Executed as an isolated background task with the pinned identity and encrypted one-use keys."""

import errno
import hashlib
import hmac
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
import time
from base64 import b64decode
from pathlib import Path

os.umask(0o077)
p = json.loads(sys.argv[1])
job = p["job"]
name = job["name"]
assert __debug__ and re.fullmatch("rc32-[0-9a-f]{10}", name)
home = Path.home() / ".local/share/fleet" / (name + "-g1")
base = home / "t3"
temp = Path("/tmp") / name
assert temp.resolve() == temp and temp.stat().st_uid == os.getuid()
assert not temp.stat().st_mode & 0o077
assert set(os.listdir(temp)) == {"key.pem", "pub"}


def identity():
    assert home.resolve() == home and home.stat().st_uid == os.getuid()
    assert job["generation"] == 1
    assert (
        hashlib.sha256(os.environ["CLAUDE_CODE_REMOTE_SESSION_ID"].encode()).hexdigest()
        == p["session"]
    )
    assert job["externalId"] == "ant-" + p["session"][:32]
    assert (home / "seal").read_text().strip() == p["seal"]
    assert (base / "userdata/environment-id").read_text().strip() == job[
        "environmentId"
    ]
    assert Path("/proc/sys/kernel/random/boot_id").read_text().strip() == job["bootId"]


def stop():
    identity()
    boot, pid, ticks = (home / "t3.start").read_text().split()
    assert boot == job["bootId"] and int(pid) > 1
    proc = Path("/proc") / pid

    def alive():
        try:
            fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            return False
        return fields[0] != "Z" and fields[19] == ticks

    assert alive()
    args = (proc / "cmdline").read_bytes().split(b"\0")
    assert b"serve" in args and str(base).encode() in args
    os.kill(int(pid), signal.SIGTERM)
    # A process can lose its command line before the socket closes.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not alive():
            with socket.socket() as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", p["port"])) == errno.ECONNREFUSED:
                    break
        time.sleep(0.1)
    else:
        raise TimeoutError()
    shutil.rmtree(home)
    assert not home.exists() and not temp.exists()


def result(rid):
    identity()
    assert re.fullmatch("[a-f0-9]{64}", rid)
    try:
        fd = os.open(
            home / ("work-" + rid), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        assert stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
        assert st.st_nlink == 1 and not st.st_mode & 0o077 and st.st_size <= 4096
        if not st.st_size:
            return ""
        doc = json.loads(f.read(4097))
    assert doc["status"] == "succeeded" and doc["receiptId"] == rid
    assert all(doc[k] == v for k, v in job.items())
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def tag(key, *parts):
    if key == "close" and phase == "closed" and "ack" in keys:
        key = "standby" if secondary else "ack"
    return hmac.digest(keys[key].encode(), json.dumps(parts).encode(), "sha256").hex()


identity()
assert re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", p["url"])
keys = json.loads(
    subprocess.run(
        [
            "openssl",
            "pkeyutl",
            "-decrypt",
            "-inkey",
            str(temp / "key.pem"),
            "-pkeyopt",
            "rsa_padding_mode:oaep",
            "-pkeyopt",
            "rsa_oaep_md:sha256",
        ],
        input=b64decode(p["cipher"], validate=True),
        capture_output=True,
        check=True,
    ).stdout
)
assert ("standby" in p) == ("standby" in keys)
if "standby" in p:
    assert p["standby"] != p["url"] and re.fullmatch(
        r"https://[a-z0-9-]+\.trycloudflare\.com", p["standby"]
    )
    assert len(set(keys.values())) == 4 and len(keys) == 4
secondary = False
(temp / "key.pem").unlink()
(temp / "pub").unlink()
temp.rmdir()
phase, value, bound = "ready", "", ""
deadline = time.monotonic() + 750
recovering = False
while time.monotonic() < deadline:
    nonce = secrets.token_hex(16)
    if recovering:
        assert phase == "result" and bound and value
        request = [nonce, "recover", bound + value]
        mac = tag("standby", "vm", *request)
    else:
        request = [nonce, phase, value]
        mac = tag("close" if phase == "closed" else "read", "vm", *request)
    call = subprocess.run(
        [
            "curl",
            "-q",
            "-fsS",
            "--max-time",
            "5",
            "--max-filesize",
            "1024",
            "--data-binary",
            "@-",
            "-H",
            "Content-Type: application/json",
            p["standby" if secondary or recovering else "url"] + "/poll",
        ],
        input=json.dumps([*request, mac]).encode(),
        check=False,
        capture_output=True,
    )
    if phase == "closed" and "standby" in p:
        # After the stop, never go back to a read or a decision lookup.
        expected = ["done", bound, tag("close", "box", nonce, "done", bound)]
        try:
            if (
                not call.returncode
                and json.loads(call.stdout) == expected
                and (secondary or not p.get("authorityReceipt"))
            ):
                break
        except ValueError:
            pass
        # In authority mode the primary acknowledgement only releases the
        # reserve. The independent authority must witness the VM's own ACK.
        secondary = True if p.get("authorityReceipt") else not secondary
        time.sleep(0.5)
        continue
    try:
        reply = json.loads(call.stdout) if not call.returncode else None
    except ValueError:
        reply = None
    if reply is None:
        if p.get("recoverStop") and phase == "result":
            recovering = not recovering
        time.sleep(1)
        continue
    action, rid, sig, *extra = reply
    assert not recovering or action == "close"
    assert len(extra) == int(
        bool(p.get("recoverStop") and action in ("close", "cancel"))
    )
    assert hmac.compare_digest(
        sig,
        tag(
            "standby"
            if recovering
            else "close"
            if action in ("close", "done", "cancel")
            else "read",
            "box",
            nonce,
            action,
            rid,
            *extra,
        ),
    )
    if action == "read":
        assert not bound or rid == bound
        bound = rid
        value = result(rid)
        if value:
            phase = "result"
    elif action in ("close", "cancel"):
        if action == "cancel":
            assert (
                p.get("cancelReserved")
                and p.get("recoverStop")
                and phase == "ready"
                and not bound
            )
            assert re.fullmatch("[a-f0-9]{64}", rid)
            identity()
            assert not list(home.glob("work-*"))
            bound = rid
            ident = hashlib.sha256(
                json.dumps(dict(job, receiptId=rid), sort_keys=True).encode()
            ).hexdigest()
            value = hashlib.sha256(
                json.dumps(["cancel-v1", ident]).encode()
            ).hexdigest()
        else:
            assert phase == "result" and rid == bound and value == result(rid)
        if p.get("recoverStop"):
            proof, issued, expiry, decision = extra[0]
            assert (
                type(issued) is int
                and type(expiry) is int
                and expiry == issued + 50_000
            )
            assert hmac.compare_digest(
                decision,
                tag(
                    "standby",
                    "cancel-v1" if action == "cancel" else "stop-v1",
                    job["requestId"],
                    rid,
                    value,
                    proof,
                    issued,
                    expiry,
                ),
            )
            assert issued <= time.time_ns() // 1_000_000 < expiry
        if p.get("cutOnDelivery") and not recovering:
            # Only the test supervisor consumes this notice. No response
            # to the notice can issue work, repeat the stop or confirm it.
            notice = ["received", tag("ack", "received", nonce, rid, sig)]
            subprocess.run(
                call.args,
                input=json.dumps(notice).encode(),
                capture_output=True,
                check=False,
            )
        if p.get("recoverStop"):
            assert issued <= time.time_ns() // 1_000_000 < expiry
            value += decision + ("secondary" if recovering else "primary")
            secondary = recovering
            recovering = False
        stop()
        phase = "closed"
        if p.get("recoverStop"):
            # Do not extend the authority's original deadline after a slow stop.
            remaining = (expiry - time.time_ns() // 1_000_000) / 1000
            deadline = min(deadline, time.monotonic() + remaining)
        elif "standby" in p:
            deadline = min(deadline, time.monotonic() + 50)
    elif action == "done":
        assert phase == "closed"
        break
    else:
        assert action == "wait" and not bound
    time.sleep(0.45)
