import concurrent.futures
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scoped_work import Denied, Work

OP = "b" * 32
TOKEN = "0123456789abcdef"
IDS = ("thread:one", "run:one")


class ScopedWork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.job = Work(self.root, "dest", 2, OP)
        self.launch = Mock(return_value=IDS)
        self.policy = ("peer-1", "model", TOKEN, int(time.time()) + 60)
        self.job.grant(*self.policy)

    def send(self):
        return self.job.admit("peer-1", TOKEN, self.launch)

    def test_strict_data_and_binding(self):
        for bad in (
            TOKEN + "\n",
            TOKEN.upper(),
            "a" * 16,
            None,
            {"source": "peer-1"},
            TOKEN + ";ls",
        ):
            with self.assertRaises(Denied):
                self.job.admit("peer-1", bad, self.launch)
        with self.assertRaises(Denied):
            self.job.admit("peer-2", TOKEN, self.launch)
        for env, generation, op in (
            ("else", 2, OP),
            ("dest", 1, OP),
            ("dest", 2, "0" * 32),
        ):
            with self.assertRaises(Denied):
                Work(self.root, env, generation, op).admit("peer-1", TOKEN, self.launch)
        self.launch.assert_not_called()
        self.assertEqual(self.send(), IDS)
        self.launch.assert_called_once_with("model", TOKEN)
        self.assertNotIn(TOKEN, self.job.path.read_text())

    def test_clock_and_expired_effect(self):
        for now in (self.policy[-1], self.policy[-1] - 120):
            with (
                patch("scoped_work.time.time", return_value=now),
                self.assertRaises(Denied),
            ):
                self.send()
        self.send()
        with (
            patch("scoped_work.time.time", return_value=self.policy[-1]),
            self.assertRaises(Denied),
        ):
            self.job.commit(*IDS, self.fail)

    def test_revocation_is_durable_before_interrupt(self):
        self.send()
        fresh = Work(self.root, "dest", 2, OP)

        def interrupt(*ids):
            self.assertEqual(ids, IDS)
            with self.assertRaises(Denied):
                fresh.commit(*ids, self.fail)
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            self.job.revoke(lambda *_: "running", interrupt)
        for callback in (self.send, lambda: fresh.grant(*self.policy)):
            with self.assertRaises(Denied):
                callback()
        for state, result in (
            ("running", "uncertain"),
            ("unknown", "uncertain"),
            ("completed", "finished"),
            ("interrupted", "cancelled"),
        ):
            self.assertEqual(fresh.revoke(Mock(return_value=state), lambda *_: None), result)

    def test_t3_revocation_follows_only_the_bound_restart_chain(self):
        self.send()
        folder = self.root / "userdata"
        folder.mkdir()
        (folder / "environment-id").write_text("dest")
        db = sqlite3.connect(folder / "statev2.sqlite")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE orchestration_v2_projection_runs(thread_id,run_id,status,payload_json)")
        db.execute("CREATE TABLE orchestration_v2_effect_outbox(thread_id,effect_id,status)")

        def add(run, state, parent=None):
            db.execute("INSERT INTO orchestration_v2_projection_runs VALUES(?,?,?,?)",
                       (IDS[0], run, state, json.dumps({"restartContinuationOfRunId": parent})))
            db.commit()

        add(IDS[1], "interrupted")
        add("other", "running")
        add("retry", "interrupted", IDS[1])
        db.execute("INSERT INTO orchestration_v2_effect_outbox VALUES(?, 'effect:restart-continuation:retry', 'pending')", (IDS[0],))
        db.commit()
        self.assertEqual(self.job.revoke_t3(self.root, self.fail), "uncertain")
        db.execute("DELETE FROM orchestration_v2_effect_outbox")
        add("latest", "running", "retry")
        self.assertEqual(self.job.revoke_t3(self.root, lambda *_: None), "uncertain")

        def stop(thread, run):
            self.assertEqual((thread, run), (IDS[0], "latest"))
            with self.assertRaises(Denied):
                self.job.commit(*IDS, self.fail)
            db.execute("UPDATE orchestration_v2_projection_runs SET status='interrupted' WHERE run_id=?", (run,))
            db.commit()

        self.assertEqual(self.job.revoke_t3(self.root, stop), "cancelled")
        add("ambiguous", "running", "retry")
        self.assertEqual(self.job.revoke_t3(self.root, self.fail), "uncertain")
        (folder / "environment-id").write_text("other")
        self.assertEqual(self.job.revoke_t3(self.root, self.fail), "uncertain")

    def test_revoke_before_admission(self):
        self.assertEqual(self.job.revoke(self.fail, self.fail), "idle")
        with self.assertRaises(Denied):
            self.send()

    def test_lost_launch(self):
        self.launch.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.send()
        with self.assertRaises(Denied):
            self.send()
        self.assertEqual(self.job.revoke(self.fail, self.fail), "uncertain")
        self.launch.assert_called_once()

    def test_simultaneous_submission(self):
        barrier = threading.Barrier(6)

        def one(_):
            barrier.wait(timeout=5)
            try:
                return self.send()
            except Denied:
                return None

        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            self.assertEqual(list(pool.map(one, range(6))).count(IDS), 1)
        self.launch.assert_called_once()

    def test_effect_identity_once_and_no_rollback(self):
        self.send()
        write = Mock()
        with self.assertRaises(Denied):
            self.job.commit(IDS[0], "another", write)
        self.job.commit(*IDS, write)
        with self.assertRaises(Denied):
            self.job.commit(*IDS, write)
        write.assert_called_once()
        self.assertEqual(
            self.job.revoke(lambda *_: "completed", self.fail), "committed"
        )

    def test_lost_effect(self):
        self.send()
        with self.assertRaises(TimeoutError):
            self.job.commit(*IDS, Mock(side_effect=TimeoutError))
        with self.assertRaises(Denied):
            self.job.commit(*IDS, self.fail)
        self.assertEqual(self.job.revoke(self.fail, self.fail), "uncertain")

    def test_invalid_directory_or_operation(self):
        with self.assertRaises(Denied):
            Work(self.root, "dest", 2, "../x")
        with self.assertRaises(Denied):
            Work(self.root, "dest", True, OP)
        self.root.chmod(0o750)
        with self.assertRaises(Denied):
            Work(self.root, "dest", 2, OP)
