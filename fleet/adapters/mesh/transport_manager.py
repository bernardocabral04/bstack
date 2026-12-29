"""Restartable transport coordinator. Never imports the inference client or its key."""

import fcntl
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from work_channel import Channel


def check(ok):
    if not ok:
        raise RuntimeError("unconfirmed transport state")


def private(folder):
    meta = folder.lstat()
    check(
        folder.is_absolute()
        and folder.resolve() == folder
        and folder.is_dir()
        and meta.st_uid == os.geteuid()
        and meta.st_mode & 0o077 == 0
    )


def publish(path, value):
    """Atomic no-clobber publication, including after a crash before acknowledgement."""
    raw = json.dumps(value, sort_keys=True).encode()
    if not path.exists():
        temp = path.with_suffix(".tmp")
        with temp.open("wb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        os.link(temp, path)
        temp.unlink()
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    check(path.read_bytes() == raw)


def claim(work, identity):
    """Durably reserve a single attempt. A partial claim is never a retry permit."""
    private(work)
    if json.loads((work / "request.json").read_bytes()) != identity:
        raise RuntimeError("request mismatch")
    (work / "claimed").mkdir(mode=0o700)
    publish(work / "claimed" / "identity", identity)
    fd = os.open(work, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def recover_client(channel, root, events):
    """Record lost streams after the supervisor has reaped the original child.

    Never create a submission or an ACP acknowledgement here. Unknown outcomes
    require reconciliation by the operator. A dead socket is not a completion.
    """
    private(root)
    death = json.loads((root / "death.json").read_bytes())
    check(death == [channel.trial, channel.ops, "reaped", -9])
    check(set(events) == {"a", "b"})
    interrupted = {}
    for dst, history in events.items():
        work = root / dst
        private(work)
        check(tuple(history) == ("requested", "active"))
        token = history["requested"]["token"]
        identity = [channel.trial, channel.ops[dst], dst, token]
        check(json.loads((work / "request.json").read_bytes()) == identity)
        check(json.loads((work / "claimed" / "identity").read_bytes()) == identity)
        check((work / (token + ".stream")).is_file())
        check(
            not any(
                (work / (token + ext)).exists()
                for ext in (".response", ".closed", ".cancelled")
            )
        )
        interrupted[dst] = identity
    publish(root / "interrupted.json", interrupted)
    return interrupted


def reconcile(channel, root, events, pause=False):
    """Reconstruct progress solely from the confirmed queue and executor receipts."""
    finished = True
    for dst, history in events.items():
        finished &= "done" in history
        if "active" not in history:
            continue
        token = history["requested"]["token"]
        work = root / dst
        marker = work / (token + ".stream")
        closed = work / (token + ".closed")
        cancel = work / (token + ".cancelled")
        intent = work / "request.json"
        identity = [channel.trial, channel.ops[dst], dst, token]
        if "revoked" in history and not intent.exists():
            raise RuntimeError("revoked before dispatch")
        if "streaming" in history:
            check(intent.exists() and marker.is_file())
        publish(intent, identity)
        if "cancelled" in history:
            check("revoked" in history)
            publish(cancel, identity)
            if closed.exists() and "closed" not in history:
                channel.send(dst, "closed")
        elif (
            marker.exists()
            and "streaming" not in history
            and "revoked" not in history
            and not pause
        ):
            channel.send(dst, "stream")
        if "closed" in history:
            check(closed.is_file())
    return finished


def manage(channel, root, deadline):
    private(root)
    with (root / "coordinator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        channel.verify()
        while time.monotonic() < deadline:
            events = channel.read()
            if reconcile(channel, root, events, (root / "hold").exists()):
                check(all(tuple(e) == channel.phases for e in events.values()))
                return
            time.sleep(0.10 if all("active" in v for v in events.values()) else 0.4)
        raise TimeoutError("transport deadline")


def connect(folder, offline=False):
    private(folder)
    channel = Channel(
        json.loads((folder / "public.json").read_bytes()),
        "work",
        (folder / "work").read_text(),
    )
    if not channel.reserve:
        raise ValueError("two endpoints required")
    if offline:
        port = int((folder / "loopback").read_text())
        check(1024 < port < 65536)
        channel.url = f"http://127.0.0.1:{port}/primary/v1/"
        channel.reserve = f"http://127.0.0.1:{port}/reserve/v1/"
    return channel


if __name__ == "__main__":
    os.umask(0o077)
    check("CPA_POOL_KEY" not in os.environ)
    folder = Path(sys.argv[1])
    manage(
        connect(folder, sys.argv[3] == "offline"), folder / "live", float(sys.argv[2])
    )
