"""Private reserve on the selected Linux host. Only the passive replica and read endpoints cross SSH."""

import base64
import hashlib
import json
import os
import select
import socket
import sqlite3
import subprocess as sp
import sys
import tempfile
import time
import zlib
from pathlib import Path

CLIENT = """#!/usr/bin/env python3
import json,socket,sys
q=json.load(sys.stdin)
assert q['action'] in ALLOWED and 'argv' not in q
with socket.socket(socket.AF_UNIX) as s:
    s.settimeout(20)
    s.connect('read.sock')
    s.sendall(json.dumps(q).encode())
    s.shutdown(socket.SHUT_WR)
    data=json.load(s.makefile('rb'))
if q['action']=='status':
    from receipt import validate
    del q['action']
    data=validate(q,data)
print(json.dumps(data))
"""


def receive():
    assert select.select([sys.stdin], [], [], 1200)[0]
    return json.loads(sys.stdin.buffer.readline(32 << 20))


def emit(obj):
    print(json.dumps(obj), flush=True)


def run(root, receive=receive, emit=emit, linux_sha=None, host="linux-box-2"):
    os.chdir(root)
    assert host in ("linux-box-1", "linux-box-2") and socket.gethostname() == host
    emit("ready")
    plan = receive()
    binary = root / "fleet"
    binary.write_bytes(zlib.decompress(base64.b64decode(plan["binary"], validate=True)))
    assert hashlib.sha256(binary.read_bytes()).hexdigest() == (
        linux_sha or "75d882c7d6ec37adcaf9521f126bd18c0ea30c26ec3a8322b1195d60c882891e"
    )
    binary.chmod(0o700)
    reader = root / "receipt.py"
    reader.write_text(plan["reader"])

    def client(name, allowed):
        f = root / name
        f.write_text(CLIENT.replace("ALLOWED", repr(allowed)))
        f.chmod(0o700)
        return {"path": str(f), "sha256": hashlib.sha256(f.read_bytes()).hexdigest()}

    policy = plan["policy"]
    recovery = policy["workloads"]["receiptRecovery"]
    recovery.update(
        authority=client("gate", ["inspect", "complete"]),
        reader=client("lookup", ["status"]),
    )
    cfg = root / ".config/fleet/policy.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps(policy))
    env = {"HOME": str(root), "PATH": "/usr/bin:/bin"}
    db = root / ".local/state/fleet/live/fleet.sqlite"

    def state():
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
            doc, digest = conn.execute("SELECT doc,sha256 FROM state").fetchone()
        assert (
            hashlib.sha256(doc).hexdigest() == digest and b"git-roundtrip-v1" not in doc
        )
        return json.loads(doc)

    emit("installed")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("read.sock")
        listener.listen(2)
        watcher = None
        try:
            while True:
                q = receive()
                if q == "cancelled":
                    # The gate cancelled the original ticket before dispatch.
                    # The owner of receive() validates that proof, then closes the VM.
                    return
                if q == "watch":
                    assert watcher is None
                    watcher = sp.Popen(
                        [
                            binary,
                            "daemon",
                            "watch",
                            "--once",
                            "--notify-ready",
                            "--json",
                        ],
                        stdin=sp.DEVNULL,
                        stderr=sp.PIPE,
                        stdout=sp.PIPE,
                        env=env,
                    )
                    assert (
                        select.select([watcher.stderr], [], [], 8)[0]
                        and watcher.stderr.readline().strip() == b"fleet-watch-ready"
                    )
                    emit("watching")
                elif q == "cut":
                    break
                else:
                    response = sp.check_output(
                        [binary, "replica-io"], input=q.encode(), env=env, timeout=10
                    )
                    emit(json.loads(response))
            before = state()
            j = before["jobs"][plan["job"]]
            assert (
                j["status"] == "uncertain"
                and j.get("receiptId")
                and j["reason"]
                in ("submission_pending", "authority_unconfirmed", "unconfirmed_job")
                and before["version"] == 8
            )
            start = time.monotonic()
            while watcher.poll() is None:
                assert time.monotonic() - start < 80
                if select.select([listener], [], [], 0.15)[0]:
                    with listener.accept()[0] as client:
                        client.settimeout(10)
                        req = json.load(client.makefile("rb"))
                        assert state()["mirror"]["promoted"] and req["action"] in [
                            "inspect",
                            "status",
                            "complete",
                        ]
                        emit({"request": req})
                        client.sendall(json.dumps(receive()).encode())
            after = state()
            result = after["jobs"][plan["job"]]
            assert (
                watcher.returncode == 0
                and not after.get("owner")
                and after["leadership"]["epoch"] == 2
                and after["mirror"]["promoted"]
                and result["checkedEpoch"] == 2
            )
            for k in (
                "name",
                "requestId",
                "generation",
                "externalId",
                "environmentId",
                "bootId",
                "receiptId",
                "intent",
                "adapter",
                "authority",
            ):
                assert result[k] == j[k]
            emit(
                {
                    "status": result["status"],
                    "exitCode": result.get("exitCode"),
                    "epoch": 2,
                    "receiptId": j["receiptId"],
                    "elapsed": round(time.monotonic() - start, 2),
                }
            )
        finally:
            if watcher and watcher.poll() is None:
                watcher.terminate()
                watcher.wait(timeout=10)


if __name__ == "__main__":
    os.umask(0o077)
    assert __debug__
    with tempfile.TemporaryDirectory(prefix=".fleet-rc41-", dir=Path.home()) as tmp:
        run(Path(tmp))
    assert not Path(tmp).exists()
    emit("removed")
