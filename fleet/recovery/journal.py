"""Single-host recovery journal. Only an authenticated adapter can attest a loss."""

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar


class Blocked(RuntimeError):
    pass


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Journal:
    # Each edge is a single external action. A lost reply must be reconciled by
    # observing that exact operation, never by granting another attempt.
    transitions: ClassVar = {
        "empty": "capture",
        "saved": "retire",
        "lost": "restore",
        "stopped": "restart",
    }

    def __init__(self, directory, request, profile):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        stat = self.directory.lstat()
        require(
            not self.directory.is_symlink()
            and stat.st_uid == os.geteuid()
            and stat.st_mode & 0o077 == 0,
            "private directory required",
        )
        self.path = self.directory / "recovery.sqlite"
        require(not self.path.is_symlink(), "invalid database path")
        require(re.fullmatch("[a-z0-9-]{1,80}", request), "request ID")
        self.key = request
        self.profile = digest(profile)
        with self.writer() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operations (
                request TEXT PRIMARY KEY, profile TEXT NOT NULL, phase TEXT NOT NULL,
                generation INTEGER NOT NULL, pending TEXT, owner TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS checkpoints (
                request TEXT, generation INTEGER, checksum TEXT NOT NULL,
                snapshot BLOB NOT NULL, PRIMARY KEY(request,generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                request TEXT, at_ns INTEGER, event TEXT, generation INTEGER)""")
            db.execute(
                "INSERT OR IGNORE INTO operations VALUES(?,?,'empty',0,NULL,NULL)",
                (self.key, self.profile),
            )
            self._state(db)

    @contextmanager
    def writer(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def _state(self, db):
        s = dict(
            db.execute(
                "SELECT * FROM operations WHERE request=?", (self.key,)
            ).fetchone()
        )
        require(
            s["profile"] == self.profile, "request ID reused with different profile"
        )
        return s

    def state(self):
        with self.writer() as db:
            return self._state(db)

    def event(self, db, name, generation):
        db.execute(
            "INSERT INTO events VALUES(?,?,?,?)",
            (self.key, time.time_ns(), name, generation),
        )

    def _load(self, db, generation):
        row = db.execute(
            "SELECT * FROM checkpoints WHERE request=? AND generation=?",
            (self.key, generation),
        ).fetchone()
        require(
            row and row["checksum"] == self._checksum(generation, row["snapshot"]),
            "missing or corrupt checkpoint",
        )
        return row["snapshot"]

    def _checksum(self, generation, snapshot):
        binding = json.dumps([self.key, self.profile, generation]).encode()
        return digest(binding + snapshot)

    def load(self, generation):
        with self.writer() as db:
            return self._load(db, generation)

    def claim(self, action):
        with self.writer() as db:
            s = self._state(db)
            require(
                s["pending"] is None, "uncertain effect, reconcile before continuing"
            )
            require(
                action and self.transitions.get(s["phase"]) == action,
                "invalid transition",
            )
            if s["generation"]:
                self._load(db, s["generation"])
            db.execute(
                "UPDATE operations SET pending=? WHERE request=?", (action, self.key)
            )
            self.event(db, action, s["generation"])
            return s["generation"]

    def complete(self, action, generation, owner, snapshot):
        require(
            action in ("capture", "restore", "restart")
            and isinstance(snapshot, bytes)
            and 0 < len(snapshot) <= 1048576
            and re.fullmatch("[a-f0-9]{64}", owner),
            "proof",
        )
        with self.writer() as db:
            s = self._state(db)
            require(
                s["pending"] == action and s["generation"] == generation, "stale effect"
            )
            require(
                (s["owner"] == owner) == (action == "restart"), "unexpected identity"
            )
            phase = "saved" if action == "capture" else "finished"
            n = generation + 1
            db.execute(
                "INSERT INTO checkpoints VALUES(?,?,?,?)",
                (self.key, n, self._checksum(n, snapshot), snapshot),
            )
            db.execute(
                "UPDATE operations SET phase=?,generation=?,pending=NULL,owner=? WHERE request=?",
                (phase, n, owner, self.key),
            )
            self.event(db, phase, n)

    def confirm_loss(self, generation, owner, *, stopped, disk_absent):
        with self.writer() as db:
            s = self._state(db)
            require(
                s["pending"] == "retire"
                and s["generation"] == generation
                and s["owner"] == owner,
                "unverified source",
            )
            require(stopped is True and disk_absent is True, "loss unconfirmed")
            self._load(db, generation)
            db.execute(
                "UPDATE operations SET phase='lost',pending=NULL WHERE request=?",
                (self.key,),
            )
            self.event(db, "lost", generation)

    def observe_exit(self, generation, owner, disk):
        with self.writer() as db:
            s = self._state(db)
            require(
                s["phase"] == "saved"
                and s["pending"] is None
                and (s["generation"], s["owner"]) == (generation, owner),
                "stale observation",
            )
            require(disk in ("intact", "absent"), "unknown disk state")
            self._load(db, generation)
            phase = "lost" if disk == "absent" else "stopped"
            db.execute(
                "UPDATE operations SET phase=? WHERE request=?", (phase, self.key)
            )
            self.event(db, phase, generation)
