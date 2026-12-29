"""Verificação externa sem rede nem contas."""
import datetime as dt
import json
import subprocess
import unittest
from unittest import mock

import observe


class ObserverTest(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 25, 6, 38, tzinfo=dt.timezone.utc)
        common = dict(role="primary", epoch=2, active=True, lastTick="2026-12-25T06:37:40.395518995Z")
        self.info = dict(common, id="fleet-lab")
        self.watch = dict(checkedAt="2026-12-25T06:37:07Z", coverage="service", open=0, pending=0)
        self.health = dict(common, state="holding", idle=True, loaded=True, problems=[], monitor=self.watch)

    def check(self, reason, **options):
        raw = "  " + json.dumps(self.health, indent=2) + "\n" + json.dumps(
            dict(status="ok", command="daemon", data=self.info), indent=2) + "\n"
        self.assertEqual(observe.assess(raw, "fleet-lab", self.now, **options), reason)

    def test_requirements(self):
        self.check("ok", idle=True)
        self.check("coverage_missing", queue=True)
        self.watch["coverage"] = "service+cli"
        self.check("ok", queue=True)
        del self.health["idle"]
        self.check("idle_missing", idle=True)

    def test_signals(self):
        for stamp in ("2026-12-25T06:32:59Z", "2026-12-25T06:40:00Z", None, "invalid"):
            self.watch["checkedAt"] = stamp
            self.check("stale_monitor")
        self.info["lastTick"] = "2026-12-25T06:36:59Z"
        self.check("stale_manager")

    def test_identity_and_alerts(self):
        self.watch["pending"] = 1
        self.check("alerts")
        self.info["epoch"] = 3
        self.check("epoch_unconfirmed")
        self.health["active"] = False
        self.check("not_holding")
        self.info["id"] = "other"
        self.check("identity_mismatch")

    @mock.patch.object(subprocess, "run")
    def test_transport(self, run):
        self.assertEqual(observe.observe("-other", "fleet-lab"), "invalid_host")
        run.assert_not_called()
        for code, reason in ((0, "invalid_response"), (3, "remote_check_failed"), (255, "unreachable")):
            run.return_value = subprocess.CompletedProcess([], code, stdout=b"private", stderr=b"private")
            self.assertEqual(observe.observe("lab", "fleet-lab"), reason)
        run.side_effect = subprocess.TimeoutExpired("ssh", 25)
        self.assertEqual(observe.observe("lab", "fleet-lab"), "unreachable")
