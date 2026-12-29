"""Fixed Linux guest. Copied into the private directory of one Codex task."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import select
import signal
import shutil
import socket
import sqlite3
import subprocess
import sys
import time

root = Path(__file__).absolute().parent
state = root / "state"
data = state / "userdata"
work = root / "work"
binary = root / "t3"
address = ("127.0.0.1", int(sys.argv[1]))
boot = hashlib.sha256(Path("/proc/sys/kernel/random/boot_id").read_bytes()).hexdigest()
uid = os.getuid()


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def free():
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(address)
        sock.listen()


def command():
    return [binary, "serve", "--base-dir", state, "--host", address[0],
            "--port", str(address[1]), "--no-browser"]


def alive(pid, ticks):
    proc = Path("/proc", str(pid))
    try:
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        # PID and start time identify a process within one boot. Another start time is another process.
        if fields[0] == "Z" or fields[19] != ticks:
            return False
        check(proc.stat().st_uid == uid, "process")
        check((proc / "cmdline").read_bytes().split(bytes([0])) ==
              [os.fsencode(f) for f in command()] + [b""], "arguments")
        try:
            check((proc / "exe").samefile(binary), "binary")
        except PermissionError:
            # Across Codex turns /proc/PID/exe may be private. Require the
            # original listener stamp as well as boot, UID, ticks and full argv.
            check(listener(pid, ticks) == (root / "listener").read_text(), "stamp")
        return True
    except FileNotFoundError:
        check(not proc.exists(), "process")
        return False


def listener(pid, ticks, initial=False):
    sockets = [row for table in ("tcp", "tcp6")
               for line in Path("/proc/net", table).read_text().splitlines()[1:]
               if (row := line.split())[3] == "0A"]
    matches = [row for row in sockets if row[1].endswith(":%04X" % address[1])]
    check(len(matches) == 1 and matches[0][1].startswith("0100007F:")
          and int(matches[0][7]) == uid, "listener")
    inode = matches[0][9]
    stamp = f"{boot} {pid} {ticks} {inode}"
    try:
        fds = set()
        for fd in Path("/proc", str(pid), "fd").iterdir():
            try:
                fds.add(os.readlink(fd))
            except FileNotFoundError:
                pass
        check([r[9] for r in sockets if "socket:[" + r[9] + "]" in fds] == [inode], "owner")
    except PermissionError:
        check(not initial and stamp == (root / "listener").read_text(), "owner")
    return stamp


def ready(pid, ticks, initial=False):
    check(alive(pid, ticks), "dead")
    stamp = listener(pid, ticks, initial)
    c = http.client.HTTPConnection(*address, timeout=2)
    try:
        c.request("GET", "/")
        check(c.getresponse().status == 200 and alive(pid, ticks), "http")
    finally:
        c.close()
    if initial:
        tmp = root / "listener.tmp"
        with tmp.open("x") as f:
            f.write(stamp)
        tmp.replace(root / "listener")


def start():
    free()
    p = subprocess.Popen(command(), cwd=root,
                         stdin=-3, stdout=-3, stderr=-3, start_new_session=True)
    try:
        ticks = Path("/proc", str(p.pid), "stat").read_text().rsplit(")", 1)[1].split()[19]
        for _ in range(150):
            check(p.poll() is None, "exit")
            try:
                ready(p.pid, ticks, initial=True)
                return p, ticks
            except (OSError, RuntimeError):
                time.sleep(.2)
        raise RuntimeError("timeout")
    except BaseException:
        if p.poll() is None:
            p.kill()
            p.wait()
        raise


def stop(pid, ticks, sig=signal.SIGTERM):
    fd = os.pidfd_open(pid)
    try:
        ready(pid, ticks)
        signal.pidfd_send_signal(fd, sig)
        # cmdline can be empty during exit, before /proc reports a zombie.
        # Wait on the same process handle that received the signal.
        check(select.select([fd], [], [], 10)[0], "stop")
    finally:
        os.close(fd)
    free()


def identity(at=boot):
    for path in (root, binary, state, data, data / "environment-id", data / "statev2.sqlite", work):
        check(path.resolve(strict=True) == path and path.stat().st_uid == uid, "path")
    env = (data / "environment-id").read_text().strip()
    db = sqlite3.connect((data / "statev2.sqlite").as_uri() + "?mode=ro", uri=True)
    try:
        [(project,)] = db.execute("select project_id from projection_projects where workspace_root=?",
                                  (str(work),))
        check(db.execute("pragma quick_check").fetchall() == [("ok",)], "database")
    finally:
        db.close()
    with binary.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    key = [root.name, uid, at, address, digest, env, project]
    return env, hashlib.sha256(json.dumps(key).encode()).hexdigest()


def main(action, token, *args):
    check(uid > 0 and root.resolve() == root and root.stat().st_mode & 0o777 == 0o700, "owner")
    if action == "init":
        work.mkdir()
        p, ticks = start()
        try:
            subprocess.run([binary, "project", "add", "--title", "Fleet", work, "--base-dir", state],
                       cwd=work, check=True, timeout=35, stdin=-3, stdout=-3, stderr=-3)
            env, key = identity()
            ready(p.pid, ticks)
        except BaseException:
            p.kill()
            p.wait()
            raise
        print("FLEET_STATE", token, boot, uid, env, key, p.pid, ticks, args[0])
        return
    key, pid, ticks = args
    pid = int(pid)
    # Refusals below happen before any effect and say so explicitly.
    try:
        env, current = identity()
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        print("FLEET_REFUSED", token, "workspace")
        return
    if key != current:
        try:
            first = (root / "listener").read_text().split()[0]
            same = first != boot and identity(first) == (env, key)
        except (OSError, RuntimeError, ValueError, IndexError, sqlite3.Error):
            same = False
        if not same:
            print("FLEET_REFUSED", token, "identity")
            return
        # Same workspace after a new Linux boot. No process of the earlier boot survives.
        if action != "clean":
            print("FLEET_REBOOTED", token, key, boot)
            return
        try:
            free()
        except OSError:
            print("FLEET_REFUSED", token, "port")
            return
        check(shutil.rmtree.avoids_symlink_attacks, "cleanup")
        os.chdir("/tmp")
        shutil.rmtree(root)
        check(not root.exists(), "directory")
        print("FLEET_CLOSED", token, key)
        return
    live = alive(pid, ticks)
    if action == "clean":
        if live:
            stop(pid, ticks)
        free()
        check(identity() == (env, key) and shutil.rmtree.avoids_symlink_attacks, "cleanup")
        os.chdir("/tmp")
        shutil.rmtree(root)
        check(not root.exists(), "directory")
        print("FLEET_CLOSED", token, key)
        return
    check(action in ("recover", "recover-interrupted"), "action")
    if not live and action == "recover":
        db = sqlite3.connect((data / "statev2.sqlite").as_uri() + "?mode=ro", uri=True)
        try:
            pending = db.execute("select 1 from orchestration_v2_projection_runs "
                                 "where status not in ('completed','cancelled','failed') limit 1").fetchone()
        finally:
            db.close()
        if pending:
            print("FLEET_PENDING", token, key)
            return
    if not live:
        p, ticks = start()
        pid = p.pid
    ready(pid, ticks)
    check(identity() == (env, key), "drift")
    print("FLEET_RESTORED", token, boot, env, key, pid, ticks, "alive" if live else "restarted")


if __name__ == "__main__":
    main(*sys.argv[2:])
