"""Read-only executor listing. No live inventory, process table or SSH."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

jobs = runpy.run_path(str(Path(__file__).with_name("fleet-jobs")))
module = jobs["running"].__globals__


class TestJobs(unittest.TestCase):
    def test_inherited_slots_are_not_another_job(self):
        table = {10: (1, "02:00", "fleet"), 11: (10, "02:00", "sh"),
                 12: (11, "00:02", "fleet"), 13: (12, "00:02", "ssh")}
        self.assertEqual(list(jobs["slot_owners"](table, {"slot-0": {10, 12}})), [10])
        self.assertEqual(set(jobs["slot_owners"](table, {"slot-0": {10, 12}, "slot-1": {12}})), {10, 12})

    def test_one_root_per_fleet_command(self):
        table = {2: (1, "00:04", "fleet"), 3: (2, "00:03", "sh"),
                 4: (3, "00:01", "make"), 5: (1, "00:01", "other")}
        with patch.dict(module, processes=lambda: table, slot_parents=lambda _: {2},
                        scopes=lambda _: [], directory=lambda _: None):
            result = jobs["running"]()
        self.assertEqual(len(result), 1)
        self.assertEqual((result[0]["pid"], result[0]["program"], result[0]["step"]), (3, "sh", "make"))

    def test_identity_mismatch_fails_closed(self):
        inv = {"local": "local", "machines": {"local": {"host": "local", "environment": "A"}}}
        with patch.dict(module, local=lambda _: dict(version=1, machine="local", environment="B")):
            with self.assertRaises(ValueError):
                jobs["query"](inv, "local")

    def test_private_values_and_invalid_ssh_destinations(self):
        for value in ("sk-private", "user@example.com", "/full/path", "echo --flags", "a\nb"):
            self.assertIsNone(jobs["safe"](value))
        for dest in ("-oOption", "host command"):
            with self.assertRaises(ValueError):
                jobs["query"]({"local": "local", "machines": {"other": {"ssh": dest}}}, "other")


if __name__ == "__main__":
    unittest.main()
