"""Parent of one detached Codex fixture. Standalone, used only in offline tests.

    supervise.py BASE LIMIT GRACE -- COMMAND...

stdin, stdout and stderr belong to the client. BASE.run receives this process's own facts, one JSON
object per line, and stays locked while it lives. Creating BASE.cancel asks for an interruption.

Only the parent may signal the client: the PID cannot be reused before the parent reaps it, so no
other process is ever hit. If this process dies the client goes on, without a limit or a way to be
cancelled.
"""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

TICK = 0.1


def main(base, limit, grace, command):
    root = Path.home().resolve()
    client = root / "bin/codex"
    if (not command or command[0] != str(client) or client.resolve() != client
            or client.stat().st_nlink != 1 or (root / ".codex").exists()):
        raise SystemExit(65)
    shebang, _, body = client.read_bytes().partition(b"\n")
    if (not shebang.startswith(b"#!") or not Path(shebang[2:].decode().removesuffix(" -I")).samefile(sys.executable)
            or body != Path(__file__).with_name("fake_codex.py").read_bytes()):
        raise SystemExit(65)
    log = open(base + ".run", "a", opener=lambda p, f: os.open(p, f, 0o600))
    fcntl.flock(log, fcntl.LOCK_EX)

    def note(event, **fields):
        # A fact that cannot be written is missing, and missing facts prove nothing.
        try:
            log.write(json.dumps({"event": event, "at": int(time.time()), **fields}) + "\n")
            log.flush()
            os.fsync(log.fileno())
        except (OSError, ValueError):
            pass

    if os.path.exists(base + ".cancel"):
        return note("skipped")
    try:
        client = subprocess.Popen(command, start_new_session=True)
    except OSError:
        return note("unstarted")
    # The lock on stdout must end with the client, so drop every copy held here.
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    note("client", pid=client.pid)
    deadline, by = time.monotonic() + limit, ""
    while client.poll() is None:
        now = time.monotonic()
        if not by:
            by = "cancel" if os.path.exists(base + ".cancel") else "limit" if now >= deadline else ""
            if by:
                note("interrupt", by=by)
                client.send_signal(signal.SIGINT)
                deadline = now + grace
        elif now >= deadline:
            # It ignored the interruption. The Cloud turn is then unknown, not stopped.
            note("kill")
            deadline = float("inf")
            try:
                os.killpg(client.pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(TICK)
    note("exit", code=client.returncode)


if __name__ == "__main__":
    assert sys.argv[4] == "--"
    main(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), sys.argv[5:])
