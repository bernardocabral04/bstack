"""Private end-to-end CLI exercise. A real local process, synthetic T3 and host adoption."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
CLI = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "bin/fleet"
COMPUTE = ROOT / "adapters/compute/fleet-compute"
THREAD = ROOT / "adapters/thread/fleet-thread"
FIXTURE = THREAD.parent / "tests/fake_t3.py"
sys.path.insert(0, str(FIXTURE.parent))
import fake_t3  # noqa: E402


def exercise(home):
    env = {"HOME": str(home), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
           "PYTHONDONTWRITEBYTECODE": "1"}
    cfg = home / ".config/fleet"
    (cfg / "thread").mkdir(parents=True)
    work, base = home / "work", home / "t3"
    work.mkdir()

    def cli(*args, expected=(0,), prompt=""):
        p = subprocess.run([CLI, args[0], "--json", *args[1:]], cwd=home, env=env,
                           text=True, capture_output=True, input=prompt, timeout=30)
        r = json.loads(p.stdout)
        if p.returncode not in expected:
            raise RuntimeError((args[0], p.returncode, r["status"], r["reasons"]))
        return r["data"]

    def driver(path):
        return dict(path=str(path), sha256=cli("adapter", "digest", path),
                    mode="automatic", limit=1, costCents=0, supports=["tool:git", "t3"])

    def save(name, value):
        (cfg / name).write_text(json.dumps(value))

    # No shell and no changes outside this HOME. The marker detects repeated execution.
    command = [sys.executable, "-IB", "-c",
               "import pathlib,time\nwith open('calls','a') as f: f.write('x')\n"
               "print('local-ok')\nfor _ in range(400):\n"
               " if pathlib.Path('release').exists(): break\n time.sleep(.05)"]
    entry = dict(provider="local", target="local", hostname=socket.gethostname().split(".")[0].lower(),
                 workdir=str(work), environmentId="env-a", slots=1, argv="allowlist", commands=[command])
    save("compute.json", dict(version=1, targets={"trial": entry}))
    facts = json.loads(subprocess.check_output([COMPUTE, "check", "trial"], env=env, cwd=home))
    assert facts["status"] == "ok"
    boot = facts["bootId"]
    entry["externalId"] = facts["externalId"]
    save("compute.json", dict(version=1, targets={"trial": entry}))
    ident = dict(name="trial", generation=1, environmentId="env-a", externalId=entry["externalId"])
    fake_t3.init(base, work)
    (base / "fake-mode").write_text("hold")
    save("thread/environments.json", dict(version=1, environments=[
        dict(identity=ident, t3=dict(argv=[sys.executable, "-IB", str(FIXTURE)], baseDir=str(base)),
             machine="host")]))
    save("thread/policy.json", dict(version=1, grants=[
        dict(id="sample", environment=ident, issuedAt="2026-01-01T00:00:00Z",
             expiresAt="2099-01-01T00:00:00Z", project=str(work), provider="claudeAgent", model="test")]))
    host = home / "synthetic-host"
    host.write_text("""#!/usr/bin/env python3
import json,sys
r=json.load(sys.stdin)
assert r["name"]=="trial" and r["action"] in ("adopt","bootstrap","verify","remove")
print(json.dumps(dict(version=1,status="ok",verified=True,externalId=r["externalId"],
 environmentId=r["environmentId"],bootId=%r)))
""" % boot)
    host.chmod(0o700)
    profiles = ROOT / "examples/pilot.yaml"
    digest = cli("profile", "show", "pilot", "--file", profiles)["digest"]
    target = dict(ident, bootId=boot, modes=["compute", "thread"])
    del target["name"]
    save("policy.json", dict(version=1, profiles={"pilot": digest}, providers={"local": driver(host)},
        hosts={"trial": dict(environmentId="env-a", externalId=entry["externalId"], port=18871)},
        workloads=dict(compute=driver(COMPUTE), thread=driver(THREAD), targets={"trial": target})))
    cli("add", "local", "--name", "trial", "--profile", "pilot", "--file", profiles, "--request-id", "adopt")
    compute = ["run", "--on", "pilot", "--request-id", "compute", "--", *command]
    thread = ["thread", "--on", "pilot", "--request-id", "thread", "--stdin"]

    def settle(name):
        for _ in range(50):
            r = cli("job", "status", name, expected=(0, 3))
            if r["status"] == "succeeded":
                return r
            assert r["status"] == "running"
            time.sleep(.1)
        raise TimeoutError(name)

    try:
        try:
            assert cli(*compute, expected=(3,))["status"] == "running"
            assert cli(*thread, expected=(3,), prompt="sample") is None
        finally:
            (work / "release").touch()
        settle("compute")
        assert "local-ok" in cli("job", "logs", "compute")["logs"]
        cli(*compute)
        assert (work / "calls").read_text() == "x"
        assert cli(*thread, expected=(3,), prompt="sample")["status"] == "running"
        assert cli(*thread, expected=(3,), prompt="sample")["status"] == "running"
        assert cli("run", "--on", "pilot", "--request-id", "busy", "--", *command, expected=(3,)) is None
    finally:
        (base / "release").touch()
    tid = settle("thread")["threadId"]
    logs = cli("job", "logs", "thread")
    assert tid == logs["threadId"] and "[assistant] reply:sample" in logs["logs"]
    assert len((base / "calls.jsonl").read_text().splitlines()) == 1
    cli("remove", "trial", "--generation", "1", "--request-id", "remove")
    assert not cli("status")["machines"]
    print("PASS local command x1, synthetic T3 x1, mutual exclusion, logs, receipts, removal")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as root:
        exercise(Path(root).resolve())
