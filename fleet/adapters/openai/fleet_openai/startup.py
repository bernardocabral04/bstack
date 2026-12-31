"""Embedded in the unprivileged ephemeral probe. No model or adapter dependencies."""
import http.client
import os
from pathlib import Path
import re
import subprocess
import sys
import time


def stamp():
    return time.monotonic_ns() // 1_000_000


def health(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/")
        with conn.getresponse() as response:
            return response.status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        conn.close()


def identity(path):
    try:
        with path.open("rb") as stream:
            value = stream.read(130).strip()
    except OSError:
        return ""
    return value.decode("ascii") if re.fullmatch(rb"[A-Za-z0-9_-]{8,128}", value) else ""


def ready(server, path, port):
    start = stamp()
    first, status, env = -1, 0, ""
    while True:
        elapsed = stamp() - start
        code = server.poll()
        if code is not None:
            return f"early_exit startup={first},{elapsed},{status},{code}"
        if elapsed >= 60000:
            reason = "timeout_identity" if first < 0 else "timeout_http"
            return f"{reason} startup={first},{elapsed},{status},-"
        if status == 200:
            if identity(path) != env:
                return "identity"
            return f"ready {env} {first},{elapsed}"
        if not env:
            env = identity(path)
            if env:
                first = stamp() - start
                if first >= 60000:
                    first, env = -1, ""
                    continue
        if env:
            status = health(port)
            if status == 200:
                continue  # Recheck both the deadline and the child after the HTTP read.
        time.sleep(.2)


def probe(t3, port, sample):
    data = Path(os.environ["T3CODE_HOME"])
    path = data / "userdata/environment-id"
    server = subprocess.Popen([t3, "serve", "--base-dir", data, "--host", "127.0.0.1",
                               "--port", str(port), "--no-browser"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        result = ready(server, path, port)
        if sample and result.startswith("ready "):
            env = result.split()[1]
            start = time.time_ns() // 1_000_000
            for _ in range(10):
                time.sleep(1)
                if server.poll() is not None:
                    return "exited"
                if health(port) != 200:
                    return "http"
                if identity(path) != env:
                    return "identity"
            result += f" {start} {time.time_ns() // 1_000_000}"
        if result.startswith("ready ") and server.poll() is not None:
            return "exited"
        return result
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


if __name__ == "__main__":
    print(probe(sys.argv[1], int(sys.argv[2]), sys.argv[3] == "1"))
