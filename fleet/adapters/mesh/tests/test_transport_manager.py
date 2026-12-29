"""RC24 failover and crash boundaries. No accounts or external services."""

import concurrent.futures
import json
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, call

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import transport_manager as manager
from work_channel import Channel


class Recovery(unittest.TestCase):
    def setUp(self):
        host = "fleet-rc23-dddddddddddd.example.workers.dev"
        self.cfg = {
            "host": host,
            "reserve": host.replace(".", "-r.", 1),
            "trial": "d" * 32,
            "ops": {"a": "1" * 32, "b": "2" * 32},
        }
        self.ch = Channel(self.cfg, "work", "fake")
        self.hello = {"trial": self.ch.trial, "role": "work"}

    def test_scoped_failover(self):
        with self.assertRaises(ValueError):
            Channel(dict(self.cfg, reserve="unrelated.example.workers.dev"), "a")
        with self.assertRaises(PermissionError):
            Channel(self.cfg, "a").admin("loss")
        with self.assertRaises(PermissionError):
            self.ch.admin("loss", reserve=True)
        for err in (
            urllib.error.HTTPError("", 403, "", {}, None),
            urllib.error.URLError(ssl.SSLError()),
            ssl.SSLError(),
        ):
            if isinstance(err, urllib.error.HTTPError):
                self.addCleanup(err.close)
            self.ch._post = Mock(side_effect=err)
            with self.assertRaises(OSError):
                self.ch.read()
            self.ch._post.assert_called_once()
            self.assertFalse(self.ch.promoted)

    def test_mismatched_role_never_delivers(self):
        self.ch._post = Mock(side_effect=[TimeoutError(), dict(self.hello, role="b")])
        with self.assertRaises(RuntimeError):
            self.ch.send("a", "stream")
        self.assertEqual(self.ch._post.call_count, 2)
        self.assertFalse(self.ch.promoted)

    def test_concurrent_switch_and_single_promotion(self):
        barrier = threading.Barrier(2)

        def request(url, action, data):
            if url == self.ch.url:
                barrier.wait(timeout=5)
                raise TimeoutError()
            if action == "hello":
                return self.hello
            return []

        self.ch._post = Mock(side_effect=request)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(self.ch.read) for _ in range(2)]
            for j in jobs:
                self.assertEqual(j.result(), {"a": {}, "b": {}})
        self.ch.read()
        calls = self.ch._post.call_args_list
        self.assertEqual(calls.count(call(self.ch.url, "status", {})), 2)
        self.assertEqual(calls.count(call(self.ch.reserve, "hello", {})), 1)
        self.assertEqual(calls.count(call(self.ch.reserve, "status", {})), 4)

    def test_lost_reply_resends_same_event_only(self):
        data = {"dst": "a", "id": self.ch.ops["a"]}
        ack = dict(data, phase="streaming", token=None)
        self.ch._post = Mock(side_effect=[TimeoutError(), self.hello, [], ack])
        self.assertEqual(self.ch.send("a", "stream"), ack)
        calls = self.ch._post.call_args_list
        self.assertEqual(calls[0], call(self.ch.url, "stream", data))
        self.assertEqual(calls[-1], call(self.ch.reserve, "stream", data))

    def test_reconstruct_and_reject_conflicting_receipt(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            folder = root / "a"
            folder.mkdir()
            token = "a" * 16
            events = {"a": {"requested": {"token": token}, "active": {}}}
            self.ch.send = Mock()

            def step():
                manager.reconcile(self.ch, root, events)

            step()
            path = folder / "request.json"
            inode = path.stat().st_ino
            step()
            self.assertEqual(path.stat().st_ino, inode)
            self.assertEqual(
                json.loads(path.read_bytes()),
                [self.ch.trial, self.ch.ops["a"], "a", token],
            )
            (folder / (token + ".stream")).touch()
            step()
            self.ch.send.assert_called_once_with("a", "stream")
            events["a"].update(streaming={}, revoked={}, cancelled={})
            step()
            self.assertEqual(
                (folder / (token + ".cancelled")).read_bytes(), path.read_bytes()
            )
            (folder / (token + ".closed")).touch()
            step()
            self.ch.send.assert_called_with("a", "closed")
            events["a"]["closed"] = {}
            path.write_bytes(b"[]")
            with self.assertRaises(RuntimeError):
                step()
            self.assertEqual(path.read_bytes(), b"[]")
