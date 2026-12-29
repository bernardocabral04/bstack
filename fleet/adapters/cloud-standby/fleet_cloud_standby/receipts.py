"""Durable receipts, one file per plan. Each intent is on disk before its first external effect."""

import contextlib
import fcntl
import os
import time

from .common import Stop, atomic_write, canonical, private_dir, sha256_text, strict_json


class Journal:
    def __init__(self, folder, scope):
        self.folder = private_dir(folder)
        self.scope = dict(scope)
        name = sha256_text(canonical(self.scope))[:32]
        self.path = self.folder / (name + ".json")
        self.lock_path = self.folder / (name + ".lock")

    @contextlib.contextmanager
    def locked(self, exclusive=True, wait=30.0):
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            mode = (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB
            deadline = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, mode)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise Stop("blocked", "journal_busy")
                    time.sleep(0.05)
            yield
        finally:
            os.close(fd)

    def load(self):
        if not self.path.exists():
            return {"version": 1, "scope": self.scope, "stages": {}}
        st = os.lstat(self.path)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise Stop("blocked", "state_insecure")
        try:
            rec = strict_json(self.path.read_bytes())
        except ValueError:
            raise Stop("uncertain", "journal_corrupt")
        if not isinstance(rec, dict) or rec.get("version") != 1 or rec.get("scope") != self.scope:
            raise Stop("uncertain", "journal_corrupt")
        return rec

    def save(self, rec):
        rec["updatedAt"] = int(time.time())
        atomic_write(self.path, (canonical(rec) + "\n").encode())

    def note(self, rec, stage, reason):
        """Diagnostics for the operator. Fleet discards stderr and only reads the reply."""
        entry = rec["stages"].get(stage)
        if entry is not None:
            entry["lastError"] = reason
            self.save(rec)
