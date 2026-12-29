"""Client-side enforcement, independent of the Worker fixtures."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from work_channel import Channel, NoRedirect


class Transport(unittest.TestCase):
    def setUp(self):
        self.public = {
            "host": "fleet-rc23-dddddddddddd.example.workers.dev",
            "trial": "d" * 32,
            "ops": {"a": "a" * 32, "b": "b" * 32},
        }
        self.channel = Channel(self.public, "a")
        self.channel.call = Mock()

    def feed(self, *events):
        self.channel.call.return_value = [
            {
                "seq": i,
                "dst": "a",
                "id": "a" * 32,
                "phase": phase,
                "token": "e" * 16 if phase == "requested" else None,
            }
            for i, phase in enumerate(events, 1)
        ]

    def test_identity(self):
        self.channel.call.return_value = {"role": "a", "trial": "f" * 32}
        with self.assertRaises(RuntimeError):
            self.channel.verify()
        self.channel.call.return_value = {"role": "b", "trial": "d" * 32}
        with self.assertRaises(RuntimeError):
            self.channel.verify()
        for host in (
            "another.example.com",
            self.public["host"] + "/",
            "fleet-rc23-aaaaaaaaaaaa.example.workers.dev",
        ):
            with self.assertRaises(ValueError):
                Channel({**self.public, "host": host}, "a")
        with self.assertRaises(ValueError):
            Channel(self.public, "b")
        self.assertIsNone(NoRedirect().redirect_request(None))

    def test_order_and_duplicates(self):
        self.feed(*self.channel.phases)
        self.assertEqual(tuple(self.channel.read()["a"]), self.channel.phases)
        for phases in (
            ("active",),
            ("requested", "requested"),
            ("revoked", "active"),
            ("requested", "revoked", "streaming"),
            ("active", "cancelled"),
        ):
            self.feed(*phases)
            with self.assertRaises(RuntimeError):
                self.channel.read()

    def test_early_revocation(self):
        for prefix in ((), ("requested",), ("requested", "active")):
            self.feed(*prefix, "revoked")
            with self.assertRaises(PermissionError):
                self.channel.wait("a", "requested", 1)
            self.feed(*prefix, "revoked", "cancelled", "closed", "done")
            self.assertIn("done", self.channel.read()["a"])

    def test_wrong_operation_and_payload(self):
        for k, v in (
            ("id", "b" * 32),
            ("seq", 3),
            ("token", "hello world"),
            ("dst", "b"),
        ):
            self.feed("requested")
            self.channel.call.return_value[0][k] = v
            with self.assertRaises(RuntimeError):
                self.channel.read()
        self.feed("requested", "active")
        self.channel.call.return_value[-1]["token"] = "a" * 16
        with self.assertRaises(RuntimeError):
            self.channel.read()

    def test_no_retry_after_lost_reply(self):
        self.channel.call.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.channel.send("b", "request", token="a" * 16)
        self.channel.call.assert_called_once()

    def test_reject_unrelated_ack(self):
        self.feed("requested")
        self.channel.call.return_value = self.channel.call.return_value[0]
        with self.assertRaises(RuntimeError):
            self.channel.send("b", "request", token="e" * 16)
