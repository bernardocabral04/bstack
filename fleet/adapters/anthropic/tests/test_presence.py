"""Fresh proof on the ordinary adapter path, without Claude or an external server."""
import asyncio
from datetime import datetime
import json
import shutil
import time
import unittest
from unittest.mock import patch

from support import make_home, load, request
from fleet_anthropic import claude, guest, journal, presence, protocol, work
from fleet_anthropic.actions import Adapter


class Presence(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = make_home()
        self.addCleanup(shutil.rmtree, self.home)
        self.settings = dict(path="~/client", version="1.2.3", configDir="~/dedicated",
                             account="lab@example.invalid", organization="a"*8 + "-1111-2222-3333-" + "0"*12,
                             replies="~/replies", delivery=dict(url="https://lab.invalid", port=23456, presence=True))
        self.configure()
        sid = "session_" + "A" * 24
        digest = claude.session_hash(sid)
        self.who = dict(externalId="ant-" + digest[:32], environmentId="lab-environment", port=18888)
        self.gen = dict(self.who, session=sid, sessionHash=digest, bootId="11111111-2222-3333-4444-555555555555",
                        seal="0"*32, ops={}, target="default")
        probe, self.guest = presence.enroll(self.cli, self.gen, "lab-1", 1, "b"*16)
        self.gen["serviceProbe"] = dict(probe, verified=True)
        self.save()
        self.ticket = presence.ticket(self.cfg.stateDir, "lab-1")

    def save(self):
        with journal.machine(self.cfg.stateDir, "lab-1") as m:
            m.generation(1, create=True).update(self.gen)
            m.save()

    def configure(self):
        (self.home / ".config/fleet/anthropic.json").write_text(json.dumps(
            dict(version=1, targets=dict(default=dict(cli=self.settings,
                 image=dict(fleetPath="/opt/fleet", fleetSha256="a"*64, profileDigest="sha256:" + "c"*64),
                 firstTask=work.GIT)))))
        self.cfg = load(self.home)
        self.cli = self.cfg.target("").cli

    def observe(self, **kw):
        req = protocol.parse_request(request("observe", **{**self.who, **kw}))
        return Adapter(self.cfg).run(req)

    def signed(self, nonce="", change=None, secret=None):
        values = presence.fields(self.gen, "lab-1", 1, nonce)
        if change:
            values[change[0]] = change[1]
        mac = presence.signature(secret or bytes.fromhex(self.guest["key"]), values)
        return json.dumps([values, mac]).encode()

    def deliver(self, message):
        return presence.accept(self.cli, self.cfg.stateDir, message)

    async def open_ticket(self):
        task = asyncio.create_task(self.observe())
        await asyncio.sleep(.01)
        nonce = self.deliver(self.signed())
        self.assertRegex(nonce, "^[a-f0-9]{64}$")
        return task, nonce

    async def test_same_id_requires_new_probe_and_late_answers_cannot_win(self):
        self.assertEqual(self.deliver(self.signed()), "")
        task, first = await self.open_ticket()
        self.deliver(self.signed(first))
        yes = await task
        self.assertTrue(yes["verified"])
        self.assertEqual(yes["probeId"], "req-observe")
        self.assertEqual(yes["bootId"], self.gen["bootId"])
        ttl = datetime.fromisoformat(yes["expiresAt"]).timestamp() - time.time()
        self.assertTrue(0 < ttl <= 55)
        self.assertFalse(self.ticket.exists())
        task, second = await self.open_ticket()
        self.assertNotEqual(first, second)
        self.deliver(self.signed(first))
        self.assertEqual(self.deliver(self.signed()), second)
        self.deliver(self.signed(second))
        self.assertTrue((await task)["verified"])

    async def test_bad_signature_or_swapped_identity_does_not_close_challenge(self):
        task, nonce = await self.open_ticket()
        for change in [(0, "../else"), (1, True), (1, 2), (2, "c"*16), (3, "d"*64), (4, "foreign"), (5, "old-env")]:
            with self.assertRaises(ValueError):
                self.deliver(self.signed(nonce, change))
        with self.assertRaises(ValueError):
            self.deliver(self.signed(nonce, secret=b"x"*32))
        self.assertEqual(self.deliver(self.signed()), nonce)
        self.deliver(self.signed(nonce))
        self.assertTrue((await task)["verified"])

    async def test_timed_out_poll_never_proves_stoppage(self):
        with patch.object(presence, "WAIT", .1):
            task, nonce = await self.open_ticket()
            result = await task
        self.assertEqual(result["reason"], "observe_unavailable")
        self.assertFalse(self.ticket.exists())
        self.assertEqual(self.deliver(self.signed(nonce)), "")

    async def test_pending_superseded_expired_or_retired(self):
        self.assertEqual((await self.observe(port=19999))["reason"], "identity_mismatch")
        self.assertEqual((await self.observe(environmentId="another-env"))["reason"], "identity_mismatch")
        probe = self.gen["serviceProbe"]
        for change in (dict(verified=False), dict(until=0), dict(binding="changed")):
            self.gen["serviceProbe"] = dict(probe, **change)
            self.save()
            self.assertEqual((await self.observe())["reason"], "observe_unavailable")
        self.gen["serviceProbe"] = probe
        self.gen["ops"]["retirement"] = dict(action="destroy")
        self.save()
        self.assertEqual((await self.observe())["reason"], "observe_unavailable")

    async def test_only_one_check_per_machine(self):
        task, nonce = await self.open_ticket()
        self.assertEqual((await self.observe(requestId="second"))["reason"], "machine_busy")
        self.deliver(self.signed(nonce))
        self.assertTrue((await task)["verified"])

    async def test_submit_fenced_during_and_after_failed_observation(self):
        job = dict(action="submit", version=1, generation=1, name="lab-1", requestId="job", argv=[work.GIT],
                   externalId=self.who["externalId"], environmentId=self.who["environmentId"],
                   bootId=self.gen["bootId"], receiptId="e"*64)
        with patch.object(presence, "WAIT", .1):
            task, _ = await self.open_ticket()
            busy = await work.compute(Adapter(self.cfg), job)
            self.assertEqual((busy["status"], busy["reason"]), ("blocked", "machine_busy"))
            self.assertEqual((await task)["reason"], "observe_unavailable")
            expired = await work.compute(Adapter(self.cfg), job)
        self.assertEqual((expired["status"], expired["reason"]), ("blocked", "observe_unavailable"))
        self.assertEqual(journal.peek(self.cfg.stateDir, "lab-1", 1)["ops"], {})

    def test_explicit_config_and_distinct_messages(self):
        params = dict(mode="verify", presence=self.guest, deliver=dict(url="https://lab.invalid/v1/result", key="f"*64))
        text = guest.prompt("VERIFY", "b"*16, params)
        self.assertEqual(text.count("python3 -I - "), 2)
        self.assertEqual(text.count(self.guest["key"]), 1)
        self.assertEqual(text.count("f"*64), 1)
        self.assertNotIn("It sends nothing else.", text)
        self.settings["delivery"]["presence"] = 1
        with self.assertRaises(protocol.Stop):
            self.configure()
        self.settings["delivery"].pop("presence")
        self.configure()
        self.assertFalse(self.cli.delivery.presence)
        self.assertNotIn("run_in_background", guest.prompt("VERIFY", "b"*16, dict(mode="verify")))
