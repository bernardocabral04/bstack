"""Contract checks without a VM, network or credentials."""

import unittest
from unittest.mock import Mock

from standby import Slot


class SlotTest(unittest.TestCase):
    def setUp(self):
        self.vm = Mock(identity="a" * 64)
        self.vm.proc.poll.return_value = None
        self.launch = Mock(return_value=self.vm)
        self.slot = Slot("lab", "manager", "pair", 8, self.launch)

    def request(self, stage, **changes):
        q = {
            "version": 1,
            "manager": "manager",
            "pair": "pair",
            "target": "lab",
            "failoverSeconds": 8,
            "epoch": 2,
            "action": stage,
            "stage": stage,
            "requestId": "b" * 24,
        }
        if stage != "create":
            q["bootId"] = self.vm.identity
        if stage == "activate":
            q["digest"] = "c" * 64
        q.update(changes)
        return self.slot.handle(q)

    def test_only_one_launch(self):
        ack = self.request("create")
        with self.assertRaises(ValueError):
            self.request("create")
        self.assertEqual(self.request("create", action="lookup"), ack)
        self.launch.assert_called_once_with()
        self.vm.proc.poll.return_value = -9
        with self.assertRaises(ValueError):
            self.request("create", action="lookup")

    def test_validate_scope(self):
        for bad in (
            {"target": "other"},
            {"epoch": 0},
            {"pair": "wrong"},
            {"path": "x"},
            {"failoverSeconds": 3},
            {"manager": "other"},
        ):
            with self.assertRaises(ValueError):
                self.request("create", **bad)
        self.launch.assert_not_called()

    def test_must_match_boot_and_order(self):
        self.request("create")
        with self.assertRaises(ValueError):
            self.request("configure", bootId="d" * 64)
        with self.assertRaises(ValueError):
            self.request("activate")
        self.vm.send.assert_not_called()

    def test_live_observer_required(self):
        self.request("create")
        self.vm.recv.side_effect = [
            {"kind": "configure", "ready": True},
            {"kind": "activate", "ready": True},
            {"kind": "watching", "ready": False},
        ]
        self.request("configure")
        self.assertTrue(self.request("activate")["watching"])
        with self.assertRaises(ValueError):
            self.request("activate", action="lookup")

    def test_mismatched_response(self):
        self.request("create")
        self.vm.recv.return_value = {"kind": "activate", "ready": True}
        with self.assertRaises(ValueError):
            self.request("configure")
        self.assertNotIn("configure", self.slot.receipts)
