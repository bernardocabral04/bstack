"""Verify operator-built packages in an isolated HOME, including upgrade and rollback.

smoke_distribution.py BUNDLE [--from PREVIOUS_BUNDLE]
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

INSTALLER = Path(__file__).resolve().parent / "install/fleet_install.py"
POOLS = {
    "pools": {"boxes": {"members": ["station"], "strategy": "capacity"}, "cloud": {"members": [], "strategy": "capacity"}},
    "routes": {"build": ["boxes"]},
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def setup(bundle, root):
    env = {"HOME": str(root), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
           "PYTHONDONTWRITEBYTECODE": "1"}
    digest = sha(bundle)
    side = Path(str(bundle) + ".sha256")
    # Older releases were stored without the side file. The digest is then only informative.
    assert not side.exists() or side.read_text().split()[0] == digest

    def execute(*args, expected=0, as_json=True):
        command = list(args)
        if as_json:
            command.insert(command.index("--") if "--" in command else len(command), "--json")
        p = subprocess.run(command, env=env, cwd=root, text=True, timeout=60, capture_output=True)
        if p.returncode != expected:
            raise RuntimeError(([str(a) for a in args[:5]], p.returncode, p.stderr, p.stdout))
        return json.loads(p.stdout) if as_json else p.stdout

    return digest, execute


def exercise(bundle, root):
    digest, execute = setup(bundle, root)
    tool = [sys.executable, "-IB", INSTALLER]
    launcher = root / ".local/bin/fleet"
    plan = [*tool, "install", bundle, "--sha256", digest, "--launcher", "--service", "--agent-home"]
    execute(*plan)
    assert not launcher.exists()
    execute(*plan, "--apply")
    assert launcher.exists()
    try:
        # Use the packaged CLI and both synthetic providers in the same simulated fleet.
        def fleet(*args, expected=0):
            return execute(launcher, *args, "--simulate", expected=expected)["data"]

        for provider, name in (("anthropic", "a"), ("openai", "b")):
            fleet("create", provider, "--name", name, "--request-id", "create-" + name)
        fleet("add", "local", "--name", "c", "--request-id", "add-c")
        fleet("add", "ssh", "test@host.invalid", "--name", "d", "--request-id", "add-d")
        fleet("mesh", "verify", "--request-id", "proof")
        mesh = fleet("mesh", "status")
        assert mesh["expected"] == len(mesh["links"]) == 12 and not mesh["missing"]
        fleet("remove", "d", "--generation", "1", "--request-id", "retire")
        mesh = fleet("mesh", "status")
        assert mesh["expected"] == len(mesh["links"]) == 6 and not mesh["missing"]
        pending = execute(launcher, "run", "--on", "default", "--simulate", "--provision",
                          "auto", "--name", "worker", "--request-id", "work", "--", "echo", "ok",
                          expected=3)
        assert pending["status"] == "running" and pending["data"]["name"] == "worker"
        assert fleet("job", "status", "work")["status"] == "succeeded"
        print("PASS install, 12 directed links, 6 retained, dedicated job (simulation)")
    finally:
        execute(*tool, "rollback", "--apply")
    assert not launcher.exists() and not launcher.is_symlink()
    assert not (root / ".config/fleet/agent-home.env").exists()
    print("PASS rollback")


def private(root):
    """Operator state that no installation may change: inventory, pools, policies and accounts."""
    out = {}
    for base in (root / ".local/state/fleet/inventory", root / ".config/fleet", root / ".t3"):
        for f in sorted(base.rglob("*")):
            if f.is_file() and f.name != ".lock":
                out[str(f.relative_to(root))] = (sha(f), f.stat().st_mode & 0o777)
    return out


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(value if isinstance(value, str) else json.dumps(value, indent=2) + "\n")
    path.chmod(0o600)


def upgrade(previous, bundle, root):
    """Previous release with real settings -> new release -> back, with the packaged tools."""
    old_digest, execute = setup(previous, root)
    digest, _ = setup(bundle, root)
    tool = [sys.executable, "-IB", INSTALLER]
    launcher = root / ".local/bin/fleet"
    current = root / ".local/opt/fleet/current"
    execute(*tool, "install", previous, "--sha256", old_digest, "--launcher", "--apply")
    before_version = os.readlink(current)

    host = platform.node().split(".")[0].lower()
    limits = {"jobs": 1, "reserve_gib": 0, "free_disk_gib": 0, "load_per_cpu": 1000}
    write(root / ".t3/userdata/environment-id", "test-env")
    write(root / "definition.json", {
        "machines": {"station": {"host": host, "ssh": "station.invalid", "environment": "test-env", "limits": limits}},
        "devices": {}, "roles": {}})
    for args in (("init", str(root / "definition.json")), ("verify",), ("activate",)):
        execute(launcher, "inventory", *args)
    write(root / ".local/state/fleet/inventory/machine-pools.json", POOLS)
    pins = execute(*tool, "status")["pins"]
    outside = {"path": "/opt/other/fleet-host", "sha256": "f" * 64}
    policy = {"version": 1, "budgetCents": 0, "mesh": pins["mesh"], "providers": {"local": pins["host"], "ssh": outside}}
    write(root / ".config/fleet/policy.json", policy)
    write(root / ".config/fleet/hosts.json", {"private": True})
    inventory = execute(launcher, "list")["data"]
    before = private(root)

    execute(*tool, "install", bundle, "--sha256", digest, "--pin-policy", "--apply")
    try:
        # The tools inside the package must work on their own.
        packaged = [sys.executable, "-IB", current / "libexec/fleet_install.py"]
        state = execute(*packaged, "verify")
        assert state["bundleSha256"] == digest and not state["warnings"], state
        assert os.readlink(launcher) == str(current / "bin/fleet")
        after = private(root)
        changed = {n for n in before.keys() | after.keys() if before.get(n) != after.get(n)}
        assert changed == {".config/fleet/policy.json"}, changed
        updated = json.loads((root / ".config/fleet/policy.json").read_text())
        fresh = execute(*packaged, "status")["pins"]
        assert updated == dict(policy, mesh=fresh["mesh"], providers={"local": fresh["host"], "ssh": outside})
        print("PASS upgrade keeps inventory, pools and policy, moves only managed pins")

        assert execute(launcher, "list")["data"] == inventory
        pools = execute(launcher, "pool", "list")["data"]
        assert {n: p["members"] for n, p in pools["pools"].items()} == {"boxes": ["station"], "cloud": []}
        chosen = execute(launcher, "route", "build")
        assert chosen["data"]["target"] == "station", chosen
        assert execute(launcher, "run", "--pool", "boxes", "--home", "--", "/bin/echo", "ok", as_json=False) == "ok\n"
        assert private(root) == after
        print("PASS inventory and machine pools with the new binary")
    finally:
        execute(sys.executable, "-IB", current / "libexec/fleet_install.py", "rollback", "--apply")
    assert os.readlink(current) == before_version and private(root) == before
    assert not list((root / ".local/opt/fleet/versions").glob(".stage-*"))
    state = execute(sys.executable, "-IB", current / "libexec/fleet_install.py", "verify")
    assert state["bundleSha256"] == old_digest and not state["problems"]
    assert execute(launcher, "list")["data"] == inventory
    print("PASS rollback restores the previous release and every private file")


if __name__ == "__main__":
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--from", dest="previous", type=Path, help="bundle of the release now in use")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        exercise(options.bundle.resolve(), Path(tmp).resolve())
    if options.previous:
        with tempfile.TemporaryDirectory() as tmp:
            upgrade(options.previous.resolve(), options.bundle.resolve(), Path(tmp).resolve())
