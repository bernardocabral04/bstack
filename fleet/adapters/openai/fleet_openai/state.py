"""Durable journal of create requests. One JSON file per request, written atomically.

Phases: `intent` (nothing sent yet), `sending` (the Send click may have happened) and `created`
(the task UUID was observed). An interrupted `sending` is never retried automatically.
"""
import contextlib
import fcntl
import json
import os
import time
from pathlib import Path

from .protocol import blocked, failed

# The coordinator stops an adapter after six minutes. A waiting request gives up
# well before that, without any effect, so the caller can retry.
LOCK_WAIT = 90


class Journal:
    def __init__(self, root, wait=LOCK_WAIT):
        self.root = Path(root)
        self.requests = self.root / "requests"
        self.wait = wait

    def ensure(self):
        self.requests.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)

    @contextlib.contextmanager
    def lock(self):
        self.ensure()
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + self.wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise blocked("journal_busy") from None
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def path(self, request_id):
        return self.requests / (request_id.replace(":", "_") + ".json")

    def get(self, request_id):
        try:
            return json.loads(self.path(request_id).read_text())
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise failed("state_corrupt") from None

    def put(self, record):
        self.ensure()
        path = self.path(record["requestId"])
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", opener=lambda p, f: os.open(p, f, 0o600)) as out:
            json.dump(record, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        dirfd = os.open(self.requests, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)

    def all(self):
        if not self.requests.is_dir():
            return []
        out = []
        for path in sorted(self.requests.glob("*.json")):
            try:
                out.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                raise failed("state_corrupt") from None
        return out

    def by_external(self, external_id):
        hits = [r for r in self.all() if r.get("externalId") == external_id]
        if len(hits) > 1:
            raise failed("state_corrupt")
        return hits[0] if hits else None

    def by_generation(self, name, generation):
        return [r for r in self.all() if r["name"] == name and r["generation"] == generation]
