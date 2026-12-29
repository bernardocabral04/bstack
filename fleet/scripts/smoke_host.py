"""Run a disposable T3 on loopback. Never uses the operator's Fleet policy or T3."""

import json
import os
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]


def smoke(home, t3, fleet, exercise=None):
    env = {
        "HOME": str(home),
        "TMPDIR": str(home),
        "PATH": os.environ["PATH"],
        "LANG": "C.UTF-8",
        "XDG_CONFIG_HOME": str(home / ".config"),
    }

    def run(*args):
        result = sp.run(
            [fleet, *args, "--json"],
            env=env,
            cwd=home,
            capture_output=True,
            timeout=30,
            check=False,
        )
        doc = json.loads(result.stdout)
        if result.returncode:
            raise RuntimeError((doc["command"], doc["status"], doc["reasons"]))
        return doc["data"]

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = home / ".t3"
    process = sp.Popen(
        [
            t3,
            "serve",
            "--base-dir",
            base,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-browser",
        ],
        env=env,
        cwd=home,
        stdin=sp.DEVNULL,
        stdout=sp.DEVNULL,
        stderr=sp.DEVNULL,
        start_new_session=True,
    )
    try:
        http = build_opener(ProxyHandler({}))
        for _ in range(150):
            if process.poll() is not None:
                raise RuntimeError("T3 exited")
            try:
                with http.open(f"http://127.0.0.1:{port}/", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("T3 startup timeout")
        config = home / ".config/fleet"
        config.mkdir(parents=True, exist_ok=True)
        driver = ROOT / "adapters/host/fleet-host"
        pilot = ROOT / "examples/pilot.yaml"
        policy = {
            "version": 1,
            "budgetCents": 0,
            "providers": {
                "local": {
                    "path": str(driver),
                    "sha256": run("adapter", "digest", driver),
                    "costCents": 0,
                    "limit": 1,
                    "mode": "automatic",
                    "supports": ["tool:git", "t3"],
                }
            },
            "profiles": {
                "pilot": run("profile", "show", "pilot", "--file", pilot)["digest"]
            },
        }
        path = config / "policy.json"
        path.write_text(json.dumps(policy))
        entry = {
            "provider": "local",
            "target": "local",
            "hostname": socket.gethostname().split(".")[0].lower(),
        }
        (config / "hosts.json").write_text(
            json.dumps({"version": 1, "hosts": {"trial": entry}})
        )
        found = run("discover", "local", "--name", "trial")
        eid = (base / "userdata/environment-id").read_text().strip()
        assert eid and eid == found.get("environmentId")
        policy["hosts"] = {
            "trial": {
                "externalId": found["externalId"],
                "environmentId": eid,
                "port": port,
            }
        }
        path.write_text(json.dumps(policy))
        request = [
            "add",
            "local",
            "--name",
            "trial",
            "--file",
            pilot,
            "--request-id",
            "adoption",
        ]
        first = run(*request)
        assert first["status"] == "completed" and run(*request) == first
        assert run("inspect", "trial", "--managed")["phase"] == "ready"
        run("health", "trial", "--request-id", "check")
        assert (
            "bootstrap"
            not in run("apply", "trial", "--file", pilot, "--request-id", "recheck")[
                "steps"
            ]
        )
        if exercise:
            process = exercise(process, env, policy, path)
        run("remove", "trial", "--generation", "1", "--request-id", "retire")
        assert (
            not run("list", "--managed")
            and not (home / ".local/state/fleet/host-marker").exists()
        )
        assert process.poll() is None
        print("PASS discover, adopt, bootstrap, verify, replay, health, apply, remove")
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=8)
            except sp.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", port)) != 0
        print("T3 stopped, loopback closed")


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        smoke(
            Path(tmp).resolve(),
            Path(sys.argv[1]).resolve(),
            Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else ROOT / "bin/fleet",
        )
