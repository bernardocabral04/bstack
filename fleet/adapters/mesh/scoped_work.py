"""One destination-owned grant per job. Only admit() handles peer data.

The authenticated coordinator supplies the principal separately. All callbacks
and the immutable local binding are owned by the destination, never the peer.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from pathlib import Path


class Denied(Exception):
    pass


def check(ok):
    if not ok:
        raise Denied("work not authorized")


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._:%-]{1,512}", value)


def digest(value):
    check(isinstance(value, str) and re.fullmatch("[0-9a-f]{16}", value))
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class Work:
    """Private, persistent job journal. A lost launch reply never permits replay."""

    def __init__(self, directory, environment, generation, operation):
        folder = Path(directory)
        meta = folder.lstat()
        check(
            folder.is_absolute()
            and folder.resolve() == folder
            and folder.is_dir()
            and meta.st_uid == os.geteuid()
            and meta.st_mode & 0o077 == 0
        )
        check(identifier(environment) and type(generation) is int and generation > 0)
        check(isinstance(operation, str) and re.fullmatch("[a-f0-9]{32}", operation))
        self.binding = [environment, generation, operation]
        self.path = folder / (operation + ".json")

    @contextlib.contextmanager
    def locked(self):
        fd = os.open(
            self.path.with_suffix(".lock"),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def save(self, data):
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
            f.write(json.dumps(data).encode())
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.path)
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def read(self):
        check(self.path.is_file() and not self.path.is_symlink())
        record = json.loads(self.path.read_bytes())
        check(record["binding"] == self.binding)
        return record

    def grant(self, principal, model, challenge, expires):
        """Local policy action. A grant cannot overwrite a tombstone."""
        with self.locked():
            now = int(time.time())
            check(
                not os.path.lexists(self.path)
                and identifier(principal)
                and identifier(model)
            )
            check(type(expires) is int and now < expires <= now + 3600)
            self.save(
                {
                    "binding": self.binding,
                    "principal": principal,
                    "model": model,
                    "issued": now,
                    "expires": expires,
                    "challenge": digest(challenge),
                    "phase": "granted",
                    "revoked": False,
                }
            )

    def active(self, record, phase):
        check(
            not record["revoked"]
            and record["phase"] == phase
            and record["issued"] <= time.time() < record["expires"]
        )

    def admit(self, principal, challenge, launch):
        """The wire payload is exactly 16 lowercase hex characters, no prompt."""
        with self.locked():
            record = self.read()
            self.active(record, "granted")
            check(
                principal == record["principal"]
                and digest(challenge) == record["challenge"]
            )
            record["phase"] = "sending"
            self.save(record)
            self.active(record, "sending")
            thread, run = launch(record["model"], challenge)
            check(identifier(thread) and identifier(run))
            record.update(phase="running", thread=thread, run=run)
            self.save(record)
            return thread, run

    def commit(self, thread, run, write):
        """Serialize one bounded local effect against revocation, with no retry."""
        with self.locked():
            record = self.read()
            self.active(record, "running")
            check((thread, run) == (record["thread"], record["run"]))
            record["phase"] = "committing"
            self.save(record)
            self.active(record, "committing")
            write()
            record["phase"] = "committed"
            self.save(record)

    def revoke(self, status, interrupt):
        """Deny first. Only the local client may inspect or stop the bound run."""
        with self.locked():
            record = self.read()
            if not record["revoked"]:
                record["revoked"] = True
                self.save(record)
            phase = record["phase"]
            if phase == "granted":
                return "idle"
            if phase in ("sending", "committing"):
                return "uncertain"
            ids = record["thread"], record["run"]
        # Never hold the effect lock while waiting for the agent to stop.
        state = status(*ids)
        if state == "running":
            interrupt(*ids)
            state = status(*ids)
        if phase == "committed":
            return "committed"
        if state in ("interrupted", "cancelled"):
            return "cancelled"
        return "finished" if state in ("completed", "failed") else "uncertain"

    def revoke_t3(self, base, interrupt):
        """Stop the bound run or its restart continuation, never an unrelated turn."""
        active = None

        def status(thread, original):
            nonlocal active
            active = None
            try:
                root = Path(base) / "userdata"
                path = root / "statev2.sqlite"
                if (path.is_symlink() or not path.is_file()
                        or (root / "environment-id").read_text().strip() != self.binding[0]):
                    return "unknown"
                with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                    db.execute("BEGIN")
                    rows = db.execute("""
                        SELECT run_id, status, json_extract(payload_json, '$.restartContinuationOfRunId')
                        FROM orchestration_v2_projection_runs WHERE thread_id=?
                    """, (thread,)).fetchall()
                    queued = db.execute("""
                        SELECT effect_id FROM orchestration_v2_effect_outbox
                        WHERE thread_id=? AND status IN ('pending','running')
                    """, (thread,)).fetchall()
            except (OSError, sqlite3.Error, ValueError):
                return "unknown"
            states, children = {}, {}
            for run, state, parent in rows:
                if run in states or not identifier(run) or parent is not None and not identifier(parent):
                    return "unknown"
                states[run] = state
                if parent is not None:
                    children.setdefault(parent, []).append(run)
            run, seen = original, set()
            while run in children:
                if (run in seen or len(children[run]) != 1
                        or states.get(run) not in ("interrupted", "cancelled", "failed")):
                    return "unknown"
                seen.add(run)
                run = children[run][0]
            seen.add(run)
            pending = {"effect:restart-continuation:" + rid for rid in seen}
            if any(effect in pending for effect, in queued):
                return "unknown"
            if states.get(run) == "running":
                active = run
            return states.get(run, "unknown")

        def stop(thread, _original):
            if active is not None:
                interrupt(thread, active)

        return self.revoke(status, stop)
