"""Private, verified backup of the live coordinator. Never restore over a running manager."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
INSTALL = HERE.parent / "libexec" if (HERE.parent / "manifest.json").is_file() else HERE / "install"
sys.path.insert(0, str(INSTALL))
import fleet_install as install

REL = Path(".local/state/fleet/live/fleet.sqlite")


def require(ok):
    if not ok:
        raise ValueError("private Fleet database or destination required")


def private(path, kind):
    st = path.lstat()
    require(path.is_absolute() and path.resolve() == path and stat.S_IFMT(st.st_mode) == kind
            and st.st_uid == os.getuid() and st.st_mode & 0o077 == 0
            and (kind == stat.S_IFDIR or st.st_nlink == 1))


def copy(source, target):
    private(source.parent, stat.S_IFDIR)
    private(source, stat.S_IFREG)
    private(target.parent, stat.S_IFDIR)
    target.touch(mode=0o600, exist_ok=False)
    end = time.monotonic() + 10

    def progress(status, remaining, total):
        if time.monotonic() > end:
            raise TimeoutError("busy")

    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=.25)) as src, \
            closing(sqlite3.connect(target)) as dst:
        src.execute("PRAGMA trusted_schema = OFF")
        src.backup(dst, pages=64, sleep=.05, progress=progress)
        dst.execute("PRAGMA trusted_schema = OFF")
        # A WAL source also copies its journal mode. Ship one self-contained file.
        require(dst.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",))
        require(dst.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
    private(target, stat.S_IFREG)


def verify(source):
    private(source.parent, stat.S_IFDIR)
    private(source, stat.S_IFREG)
    require(not any(os.path.lexists(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")))
    with tempfile.TemporaryDirectory(dir=source.parent) as tmp:
        restored = Path(tmp) / REL
        restored.parent.mkdir(parents=True, mode=0o700)
        copy(source, restored)
        # Read the restored data through the exact storage protocol used by the CLI.
        helper = HERE.parent / "internal/store/helper.py"
        proc = subprocess.run([sys.executable, "-IB", str(helper), "read", str(restored), "1", "1"],
                              env={"HOME": tmp, "PATH": "/usr/bin:/bin"}, timeout=10,
                              stdin=subprocess.DEVNULL, capture_output=True, check=True)
        require(proc.stdout[:1] == b"D" and int.from_bytes(proc.stdout[1:9], "big") == len(proc.stdout)-9)
        state = install.engine_state(restored)
        require(state and state == install.engine_state(source) and type(state["schema"]) is int
                and 1 <= state["schema"] <= install.STATE_SCHEMA)
    return dict(restored=True, schema=state["schema"], bytes=source.stat().st_size,
                sha256=hashlib.sha256(source.read_bytes()).hexdigest())


def create(home, directory):
    private(directory.parent, stat.S_IFDIR)
    require(not directory.is_relative_to(home / REL.parent)
            and not any((p / ".git").exists() for p in directory.parents))
    directory.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        staged = Path(tmp) / "copy.sqlite"
        copy(home / REL, staged)
        proof = verify(staged)
        with staged.open("rb") as f:
            os.fsync(f.fileno())
        os.link(staged, directory / "fleet.sqlite")
    return proof


if __name__ == "__main__":
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "verify"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "create":
            result = create(Path.home(), args.directory)
        else:
            result = verify(args.directory / "fleet.sqlite")
        print(json.dumps(result))
    except (OSError, sqlite3.Error, ValueError, install.Refused, subprocess.SubprocessError) as error:
        sys.exit("backup_unconfirmed: " + type(error).__name__)
