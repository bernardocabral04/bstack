"""Death, complete receipts and exact queue identities are all mandatory."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import transport_manager as manager


class ClientLoss(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.channel = SimpleNamespace(
            trial="d" * 32, ops={"a": "1" * 32, "b": "2" * 32}
        )
        self.events = {}
        self.jobs = {}
        for dst in ("a", "b"):
            token = dst * 16
            job = [self.channel.trial, self.channel.ops[dst], dst, token]
            self.jobs[dst] = job
            self.events[dst] = {"requested": {"token": token}, "active": {}}
            work = self.root / dst
            work.mkdir(mode=0o700)
            manager.publish(work / "request.json", job)
            manager.claim(work, job)
            (work / (token + ".stream")).touch()
        manager.publish(
            self.root / "death.json",
            [self.channel.trial, self.channel.ops, "reaped", -9],
        )

    def restore(self):
        return manager.recover_client(self.channel, self.root, self.events)

    def test_idempotent_recovery_never_starts_an_attempt(self):
        for _ in range(2):
            self.assertEqual(self.restore(), self.jobs)
        for dst, job in self.jobs.items():
            with self.assertRaises(FileExistsError):
                manager.claim(self.root / dst, job)
            self.assertFalse(any((self.root / dst).glob("*.closed")))

    def test_wrong_operation(self):
        (self.root / "b/claimed/identity").write_text(json.dumps(self.jobs["a"]))
        with self.assertRaises(RuntimeError):
            self.restore()
        self.assertFalse((self.root / "interrupted.json").exists())

    def test_uncertain_or_already_completed(self):
        for suffix in ("closed", "cancelled", "response"):
            path = self.root / "a" / ("a" * 16 + "." + suffix)
            path.touch()
            with self.assertRaises(RuntimeError):
                self.restore()
            path.unlink()
        (self.root / "a" / ("a" * 16 + ".stream")).unlink()
        with self.assertRaises(RuntimeError):
            self.restore()
        self.assertFalse((self.root / "interrupted.json").exists())

    def test_unconfirmed_death(self):
        (self.root / "death.json").write_text("[]")
        with self.assertRaises(RuntimeError):
            self.restore()

    def test_revocation_or_partial_history(self):
        self.events["a"]["revoked"] = {}
        with self.assertRaises(RuntimeError):
            self.restore()
        del self.events["a"]
        with self.assertRaises(RuntimeError):
            self.restore()
