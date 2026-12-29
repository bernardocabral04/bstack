"""RC11. Destroy only the disposable source after its first replicated receipt."""

import argparse
import hashlib
import json
import os
import signal
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# This channel injects a lost acknowledgement. In a deployment, use a dedicated
# authenticated transport between independent machines instead.
TRANSPORT = """#!/usr/bin/env python3
import json,os,subprocess,sys,time
from pathlib import Path
base=Path.cwd()
raw=sys.stdin.buffer.read()
req=json.loads(raw)
reply=subprocess.check_output([base/"fleet","replica-io"],input=raw,env={**os.environ,"HOME":str(base/"reserve")})
op=req.get("data",{}).get("operations",{}).get("one",{})
if op.get("receipt",{}).get("action")=="create":
    parent=os.getppid()
    (base/"committed").touch(exist_ok=False)
    for _ in range(600):
        if os.getppid()!=parent:
            (base/"disconnected").touch(exist_ok=False)
            sys.exit(5)
        time.sleep(0.05)
    sys.exit(4)
sys.stdout.buffer.write(reply)
"""
ADAPTER = """#!/usr/bin/env python3
import json,sys,os
from pathlib import Path
q=json.load(sys.stdin)
n,a=q["name"],q["action"]
if a=="preflight":
    print(json.dumps({"version":1,"status":"ok","reason":"preflight_ready"}))
    sys.exit(0)
assert n in ("one","two") and a in ("create","bootstrap","verify")
assert q["generation"]==1
p=Path("resources")/n
with open("calls","a") as out:
    print(n,a,q["requestId"],Path.home().name,file=out,flush=True)
    os.fsync(out.fileno())
if a=="create":p.mkdir()
elif a=="bootstrap":
    with (p/"config").open("x") as f:json.dump(q["profile"],f)
else:assert json.loads((p/"config").read_text())==q["profile"]
print(json.dumps({"version":1,"status":"ok","verified":True,"externalId":"res-"+n,"environmentId":"env-"+n,"bootId":"boot-"+n}))
"""


def drill(binary):
    if not __debug__:
        raise RuntimeError("assertions required")
    os.umask(0o077)
    disposable = tempfile.TemporaryDirectory()
    with tempfile.TemporaryDirectory() as tmp, disposable as origin:
        root = Path(tmp).resolve()
        source = Path(origin).resolve()
        reserve = root / "reserve"
        (root / "fleet").symlink_to(binary)
        (root / "resources").mkdir()

        def executable(name, text):
            path = root / name
            path.write_text(text)
            path.chmod(0o700)
            return {
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }

        driver = executable("adapter", ADAPTER)
        channel = executable("transport", TRANSPORT)

        def env(home):
            return {
                "HOME": str(home),
                "PATH": os.environ["PATH"],
                "GOMAXPROCS": "1",
                "GORACE": "atexit_sleep_ms=0",
            }

        def cli(home, *args, code=0):
            p = sp.run(
                [binary, *args, "--json"],
                env=env(home),
                capture_output=True,
                check=False,
                timeout=35,
            )
            doc = json.loads(p.stdout)
            if p.returncode != code:
                raise RuntimeError((args[0], p.returncode, doc["reasons"]))
            return doc["data"]

        profile = ROOT / "examples/pilot.yaml"
        digest = cli(source, "profile", "show", "pilot", "--file", profile)["digest"]
        # Each copy starts a fresh CLI and system Python. Allow for slow
        # process startup on macOS while still testing a real election.
        failover = 12 if sys.platform == "darwin" else 4
        for home, site in [(source, "source"), (reserve, "reserve")]:
            policy = {
                "version": 1,
                "manager": {"id": "rc11", "failoverSeconds": failover},
                "replica": {
                    "id": "rc11-pair",
                    "site": site,
                    **(channel if site == "source" else {}),
                },
                "profiles": {"pilot": digest},
                "budgetCents": 2,
                "providers": {
                    "anthropic": {
                        **driver,
                        "limit": 2,
                        "mode": "automatic",
                        "costCents": 1,
                        "supports": ["tool:git", "t3"],
                    }
                },
            }
            cfg = home / ".config/fleet"
            cfg.mkdir(parents=True)
            (cfg / "policy.json").write_text(json.dumps(policy))
        assert cli(source, "replica", "seed")["revision"] == 1
        for name in ("one", "two"):
            op = cli(
                source,
                "create",
                "anthropic",
                "--name",
                name,
                "--file",
                profile,
                "--request-id",
                name,
                code=3,
            )
            assert op["status"] == "queued"
        assert cli(reserve, "replica", "status")["revision"] == 3

        def wait_for(marker, child):
            deadline = time.monotonic() + 35
            while not (root / marker).exists():
                if child.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError((marker, child.poll()))
                time.sleep(0.025)

        with sp.Popen(
            [binary, "daemon", "watch", "--once", "--json"],
            env=env(reserve),
            stdout=sp.PIPE,
        ) as watcher:
            try:
                with sp.Popen(
                    [binary, "daemon", "start", "--json"],
                    env=env(source),
                    stdout=sp.PIPE,
                ) as leader:
                    try:
                        wait_for("committed", leader)
                        assert (
                            source / ".local/state/fleet/live/fleet.sqlite"
                        ).is_file()
                        cut = time.monotonic()
                        leader.kill()
                        assert (
                            leader.wait(5) == -signal.SIGKILL
                            and not leader.stdout.read()
                        )
                    finally:
                        if leader.poll() is None:
                            leader.kill()
                # Only this newly allocated TemporaryDirectory is discarded.
                disposable.cleanup()
                assert not source.exists()
                wait_for("disconnected", watcher)
                out, _ = watcher.communicate(timeout=50)
                elapsed = time.monotonic() - cut
                assert watcher.returncode == 0 and json.loads(out)["status"] == "ok"
            finally:
                if watcher.poll() is None:
                    watcher.kill()
        status = cli(reserve, "replica", "status")
        assert status["promoted"] and status["epoch"] == 2
        data = cli(reserve, "status")
        assert not data["operations"] and set(data["machines"]) == {"one", "two"}
        assert {m["port"] for m in data["machines"].values()} == {19000, 19001}
        for name, m in data["machines"].items():
            assert (
                m["generation"] == 1 and m["phase"] == "ready" and m["costCents"] == 1
            )
            assert (
                m["environmentId"] == "env-" + name and m["externalId"] == "res-" + name
            )
            assert m["profile"]["digest"] == digest
            op = cli(reserve, "operation", "get", name)
            assert (
                op["status"] == "completed"
                and not op.get("pending")
                and not op.get("receipt")
            )
        calls = [line.split() for line in (root / "calls").read_text().splitlines()]
        assert [(n, a) for n, a, _, _ in calls] == [
            (n, a) for n in ("one", "two") for a in ("create", "bootstrap", "verify")
        ]
        assert len({key for _, _, key, _ in calls}) == 6
        assert calls[0][3] == source.name and all(
            row[3] == "reserve" for row in calls[1:]
        )
        assert not source.exists()
        proof = {
            "recovered": 2,
            "uniqueCalls": 6,
            "seconds": round(elapsed, 3),
            "revisionAtPromotion": status["revision"],
            "epoch": status["epoch"],
        }
    assert not root.exists() and not source.exists()
    return proof


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, default=ROOT / "bin/fleet")
    print(json.dumps(drill(parser.parse_args().binary.resolve())))
