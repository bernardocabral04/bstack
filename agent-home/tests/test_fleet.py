"""Machine exclusions must follow Fleet without consulting a second inventory."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import plugins


class FleetInventory(unittest.TestCase):
    def reply(self, data):
        return json.dumps(dict(version=1, source="fleet-inventory", status="ok", data=data))

    def test_reads_native_only(self):
        status = self.reply(dict(active=True, effective="fleet-inventory"))
        current = dict(machines={"test": {"host": "test"}}, devices={})
        with patch.object(plugins.subprocess, "check_output", side_effect=[status, self.reply(current)]) as run:
            self.assertEqual(plugins.fleet_inventory(), current)
            self.assertEqual([call.args[0][1:] for call in run.call_args_list],
                             [["inventory", "status", "--json"], ["inventory", "export", "--json"]])

    def test_inactive_or_overridden_fails_before_export(self):
        for state in [dict(active=False), dict(active=True, override=True), dict(active=True, effective="other")]:
            status = dict(effective="fleet-inventory")
            status.update(state)
            with patch.object(plugins.subprocess, "check_output", return_value=self.reply(status)) as run:
                with self.assertRaises(ValueError):
                    plugins.fleet_inventory()
                run.assert_called_once()

    def test_missing_devices_or_unversioned_response_fails_closed(self):
        status = self.reply(dict(active=True, effective="fleet-inventory"))
        for invalid in [self.reply(dict(machines={})), "{}"]:
            with patch.object(plugins.subprocess, "check_output", side_effect=[status, invalid]):
                with self.assertRaises(ValueError):
                    plugins.fleet_inventory()
