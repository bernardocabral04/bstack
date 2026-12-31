"""Offline guard checks for the installed Fleet CLI, followed by two synthetic lifecycles.

Use python3 -IB scripts/smoke_clients.py /path/to/fleet [release-directory].
All provider programs and the two guests are fixtures. No credentials or MCP.
"""
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts/install"), str(ROOT / "adapters/anthropic/tests")]

from fake_cli import FakeClient  # noqa: E402
from fleet_install import adapter_digest  # noqa: E402
from launcher_anthropic import install as install_anthropic  # noqa: E402


def install_openai(home, release):
    source = ROOT / "adapters/openai/tests/launcher.py"
    program = home / "test-openai"
    src = source.read_text().replace('"@REPO@"', repr(str(ROOT)))
    assert src.count("RELEASE = None") == 1
    with program.open("x", encoding="utf-8") as file:
        file.write(src.replace("RELEASE = None", f"RELEASE = {str(release)!r}"))
    program.chmod(0o700)
    return program


def check(fleet, release, home):
    clients = FakeClient(home)
    config = home / ".config/fleet"
    config.mkdir(parents=True)
    codex = home / "bin/codex"
    codex.parent.mkdir(mode=0o700, exist_ok=True)
    codex.write_text(f"#!{sys.executable} -I\n" + (ROOT / "adapters/openai/tests/fake_codex.py").read_text())
    codex.chmod(0o700)
    (codex.parent / "scenario.json").write_text("{}")
    profiles = ROOT / "examples/pilot.yaml"
    os_env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
    workspace = "11111111-1111-4111-8111-111111111111"
    targets = {
        "anthropic": {"version": 1, "targets": {"default": clients.target()}},
        "openai": {"version": 1, "codex": {"path": str(codex), "version": "0.177.4"},
                   "defaultTarget": "cloud", "targets": {"cloud": {
                       "client": "codex-cli", "envId": "cloudenv0001", "workspace": workspace,
                       "t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16", "firstTask": "git-roundtrip-v1"}}},
    }

    def run(*args, code=0):
        command = list(args)
        command.insert(command.index("--") if "--" in command else len(command), "--json")
        with subprocess.Popen([fleet, *command], cwd=home, env=os_env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            deadline = time.monotonic() + 40
            try:
                while True:
                    try:
                        out, err = proc.communicate(timeout=0.1)
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(args[0]) from None
                        try:
                            clients.deliver()
                        except json.JSONDecodeError:
                            pass  # The stand-in is still appending the last line.
            finally:
                if proc.poll() is None:
                    proc.kill()
        doc = json.loads(out)
        assert not err and proc.returncode == code, (args[0], proc.returncode, doc.get("reasons"))
        assert all(v.encode() not in out for v in (workspace, "fleet@example.invalid", "cloudenv0001"))
        return doc["data"]

    policy = {"version": 1, "budgetCents": 2, "providers": {}, "profiles": {}}
    pairs = {"anthropic": "pilot", "openai": "openai-task"}
    for provider, profile in pairs.items():
        policy["profiles"][profile] = run("profile", "show", profile, "--file", profiles)["digest"]
        policy["providers"][provider] = {
            "mode": "automatic", "limit": 1,
            "costCents": 1, "supports": ["tool:git", "t3"],
        }
    policy["providers"]["openai"]["supports"].append("git-roundtrip-v1")
    policy["cloudPool"] = {"profile": "openai-task", "file": str(profiles), "provision": "openai",
                           "commands": [["git-roundtrip-v1"]]}
    def select(provider, program):
        digest = run("adapter", "digest", program)
        assert digest == adapter_digest(program)
        policy["providers"][provider].update(path=str(program), sha256=digest)

    for provider in pairs:
        select(provider, release / "adapters" / provider / ("fleet-" + provider + "-cli"))
        (config / (provider + ".json")).write_text(json.dumps(targets[provider]))
    (config / "policy.json").write_text(json.dumps(policy))
    node = {"host": platform.node().split(".")[0].lower(), "ssh": "local.invalid", "environment": "test-env",
            "limits": {"jobs": 1, "reserve_gib": 0, "free_disk_gib": 0, "load_per_cpu": 1}}
    definition = home / "station.json"
    definition.write_text(json.dumps({"machines": {"station": node}, "roles": {}, "devices": {}}))
    (home / ".t3/userdata").mkdir(parents=True)
    (home / ".t3/userdata/environment-id").write_text("test-env")
    run("inventory", "init", definition)
    run("inventory", "activate")
    (home / ".local/state/fleet/inventory/machine-pools.json").write_text(
        json.dumps({"pools": {"cloud": {"members": [], "strategy": "capacity"}}}))

    # First exercise the real policy and package names. A permissive preview
    # fails the test before the actual creation request can be issued.
    for provider, profile in pairs.items():
        for suffix in ("-cli", ""):
            program = release / "adapters" / provider / ("fleet-" + provider + suffix)
            select(provider, program)
            (config / "policy.json").write_text(json.dumps(policy))
            name = "deny-" + provider + suffix
            create = ["create", provider, "--name", name, "--file", profiles, "--profile", profile,
                      "--request-id", name]
            preview = run(*create, "--dry-run")
            assert "provider_turn_unconfirmed" in preview["obstacles"], preview.get("obstacles")
            refusal = run(*create, code=3)
            assert refusal["reason"] == "provider_turn_unconfirmed", refusal.get("reason")
            assert name not in run("list", "--managed")
            assert not clients.calls() and not (codex.parent / "calls.jsonl").exists()
            print("guard", program.name, refusal["reason"], flush=True)

    # Only the test launchers can emit. Preserve delivery and reconciliation
    # coverage without putting an override in a single production entry point.
    select("anthropic", install_anthropic(home, release))
    select("openai", install_openai(home, release))
    (config / "policy.json").write_text(json.dumps(policy))
    for provider, profile in pairs.items():
        path = config / (provider + ".json")
        flags = ["--file", profiles, "--profile", profile]
        # Even with a valid CLI target, adding a browser target invalidates this route.
        mixed = json.loads(json.dumps(targets[provider]))
        mixed["targets"]["web"] = ({"environment": "Web", "operatorAccount": "Test"}
                                    if provider == "anthropic" else {"environment": "Web"})
        path.write_text(json.dumps(mixed))
        create = ["create", provider, "--name", provider, *flags, "--request-id"]
        refused_name = "refuse-" + provider
        refusal = run("create", provider, "--name", refused_name, *flags, "--request-id", refused_name, code=3)
        assert refusal["reason"] == "cli_target_required", refusal.get("reason")
        assert refused_name not in run("list", "--managed")
        path.write_text(json.dumps(targets[provider]))
        if provider == "anthropic":
            operation = run(*create, provider)
            assert operation["status"] == "completed" and run(*create, provider) == operation
            machine = run("inspect", provider, "--managed")
            phase = machine["phase"]
            assert phase == "ready"
            cleanup = run("destroy", provider, "--generation", str(machine["generation"]),
                          "--request-id", "close-" + provider, code=3)
        else:
            args = ["run", "--pool", "cloud", "--request-id", "turn-1", "--", "git-roundtrip-v1"]
            result = run(*args, code=3)
            phase = result["job"]["reason"]
            assert result["job"]["status"] == "succeeded" and phase == "task_verified"
            assert run(*args, code=3)["job"] == result["job"]
            cleanup = result["cleanup"]
        assert cleanup["stage"] == "cleanup_pending" and cleanup["reason"] == "archive_manual"
        report = run("doctor", "cloud", *flags, code=3)
        entry = next(row for row in report["providers"] if row["provider"] == provider)
        assert entry["cleanupPending"] == 1 and entry["used"] == 1 and "capacity" in entry["obstacles"]
        print("synthetic", provider, phase, cleanup["stage"], flush=True)
    assert report["reservedCents"] == 2
    assert len(clients.posts()) == 4  # create, bootstrap, verify, stop
    assert len((codex.parent / "calls.jsonl").read_text().splitlines()) == 1
    print("ok · four manager refusals · one simulated creation per provider · both test reservations retained")


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="fleet-clients-") as directory:
        check(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() if len(sys.argv) == 3 else ROOT,
              Path(directory).resolve())
