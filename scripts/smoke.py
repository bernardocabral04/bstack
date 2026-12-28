"""Exercise the CLI release as a new client without a server or any agent tools."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def smoke():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary).resolve()
        tools = home / "tools"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        ssh = tools / "ssh"
        ssh.write_text("""#!/bin/sh
echo '{"machine":"sample","pools":{"alpha":{},"beta":{}},"incomplete":[]}'
""")
        ssh.chmod(0o700)
        env = dict(PATH=str(tools), HOME=str(home), LC_ALL="C", PYTHONUTF8="1")

        def run(*command):
            subprocess.run(command, cwd=home, env=env, check=True, timeout=60, stdout=subprocess.DEVNULL)

        def installer(*args):
            run("python3", "-B", root / "install.py", *args, "--yes")

        config = home / ".config/cpa-management/config.json"
        current = home / ".local/opt/cpa-management/current"
        commands = [home / ".local/bin" / name for name in ("cpa-status", "cpa-inventory", "cpa-reauth")]
        installer("--client", "sample", "--dry-run")
        if config.exists() or current.is_symlink():
            raise SystemExit("Dry run changed this client")
        installer("--client", "sample")
        saved = config.read_bytes()
        if json.loads(saved) != dict(server="sample", ssh="sample", pools=["alpha", "beta"]) \
                or config.stat().st_mode & 0o077:
            raise SystemExit("Unexpected configuration or permissions")
        installer("update")
        for command in commands:
            run(command, "--help")
        installer("uninstall")
        if config.read_bytes() != saved or any(p.exists() or p.is_symlink() for p in [current, *commands]):
            raise SystemExit("Uninstall failed to preserve configuration or remove links")
        print("Isolated client check passed")


if __name__ == "__main__":
    smoke()
