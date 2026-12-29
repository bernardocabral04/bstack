"""Offline failure, concurrency and lifecycle proofs. No browser, account or network."""

import asyncio
import json
import threading
import unittest

from support import load, make_home, request

from fake_claude import CLOUD, FLEET, FakeClaude
from fleet_anthropic import journal
from fleet_anthropic.actions import Adapter
from fleet_anthropic.protocol import parse_request
from test_actions import LIMITS, Clock

IMAGE = {"default": {"operatorAccount": "Bernardo", "environment": "Fleet Test", "model": "Haiku 5.5",
                     "image": FLEET}}


class Base(unittest.TestCase):
    extra = None

    def setUp(self):
        self.home = make_home(self.extra)
        self.cfg = load(self.home)
        self.web = FakeClaude()
        self.clock = None

    def run_action(self, action, limits=None, **fields):
        self.clock = Clock()
        adapter = Adapter(self.cfg, browser=self.web.factory, ready=lambda cfg: None,
                          sleep=self.clock.sleep, clock=self.clock, limits={**LIMITS, **(limits or {})})
        return asyncio.run(adapter.run(parse_request(request(action, **fields))))

    def machine(self, name, **fields):
        """create, bootstrap and verify one machine. Returns its identifiers."""
        ids = {"name": name}
        c = self.run_action("create", requestId=name + "-c", **ids, **fields)
        self.assertEqual((c["status"], c["reason"]), ("ok", "created"), c)
        ids["externalId"] = c["externalId"]
        b = self.run_action("bootstrap", requestId=name + "-b", port=4100, **ids, **fields)
        self.assertEqual((b["status"], b["reason"]), ("ok", "bootstrapped"), b)
        ids["environmentId"] = b["environmentId"]
        v = self.run_action("verify", requestId=name + "-v", port=4100, **ids, **fields)
        self.assertTrue(v.get("verified"), v)
        self.assertTrue(v["bootId"])
        return ids

    def session(self, external):
        found = [s for s in self.web.sessions.values() if "ant-" + s.vm.sid[:32] == external]
        self.assertEqual(len(found), 1)
        return found[0]

    def gen(self, name="lab-1"):
        with journal.machine(self.cfg.stateDir, name) as m:
            return m.generation(1)


class ImageTests(Base):
    extra = {"targets": IMAGE}

    def test_preinstalled_cli_is_checked_before_t3_starts(self):
        ids = self.machine("lab-1")
        vm = self.session(ids["externalId"]).vm
        self.assertTrue(vm.serving)
        sent = [t for s in self.web.sessions.values() for t in s.transcript]
        self.assertTrue(all("http" not in t for t in sent))

    def test_wrong_or_missing_cli_blocks_without_serving(self):
        for i, (change, reason) in enumerate(((None, "fleet_missing"),
                                              ({"fleetSha256": "00" * 32}, "fleet_mismatch"),
                                              ({"profileDigest": "sha256:" + "00" * 32},
                                               "fleet_profile_mismatch"))):
            name = f"img-{i}"
            ext = self.run_action("create", requestId=name + "c", name=name)["externalId"]
            vm = self.session(ext).vm
            vm.fleet = None if change is None else dict(FLEET, **change)
            r = self.run_action("bootstrap", requestId=name + "b", name=name, externalId=ext, port=4100)
            self.assertEqual((r["status"], r["reason"]), ("blocked", reason))
            self.assertFalse(vm.serving)
            self.assertNotIn("verified", r)

    def test_verify_rechecks_the_image(self):
        ids = self.machine("lab-1")
        self.session(ids["externalId"]).vm.fleet = dict(FLEET, fleetSha256="11" * 32)
        r = self.run_action("verify", requestId="v-again", port=4100, **ids)
        self.assertEqual((r["status"], r["reason"]), ("blocked", "fleet_mismatch"))
        self.assertNotIn("verified", r)

    def test_image_config_is_closed(self):
        from fleet_anthropic.protocol import Stop
        for image in ({"fleetPath": "fleet", "fleetSha256": "7b" * 32, "profileDigest": FLEET["profileDigest"]},
                      {"fleetPath": "/usr/../bin/sh", "fleetSha256": "7b" * 32, "profileDigest": FLEET["profileDigest"]},
                      dict(FLEET, fleetSha256="7B" * 32), dict(FLEET, profileDigest="7b" * 32),
                      dict(FLEET, command="x"), {"fleetPath": "/usr/local/bin/fleet"}):
            target = dict(IMAGE["default"], image=image)
            with self.assertRaises(Stop) as e:
                load(make_home({"targets": {"default": target}}))
            self.assertEqual(e.exception.reason, "config_invalid", image)


class PersistenceTests(Base):
    def test_recover_after_reboot_proves_the_same_state(self):
        ids = self.machine("lab-1")
        seal = self.gen()["seal"]
        session = self.session(ids["externalId"])
        self.assertEqual(session.vm.seal, seal)
        session.vm.boot = "11111111-2222-3333-4444-555555555555"
        session.vm.serving = False
        w = self.run_action("wake", requestId="w", **ids)
        self.assertEqual((w["reason"], w["bootId"]), ("rebooted", session.vm.boot))
        r = self.run_action("recover", requestId="r", port=4100, **ids)
        self.assertEqual((r["status"], r["reason"], r["environmentId"], r["bootId"]),
                         ("ok", "recovered", ids["environmentId"], session.vm.boot))
        v = self.run_action("verify", requestId="v2", port=4100, **ids)
        self.assertTrue(v["verified"])
        self.assertEqual(self.gen()["seal"], seal)

    def test_lost_or_foreign_state_is_never_recovered(self):
        ids = self.machine("lab-1")
        vm = self.session(ids["externalId"]).vm
        vm.serving = vm.state = False
        r = self.run_action("recover", requestId="r1", port=4100, **ids)
        self.assertEqual((r["status"], r["reason"]), ("failed", "state_lost"))
        self.assertFalse(vm.serving)
        vm.state, vm.seal = True, "f" * 32
        r = self.run_action("recover", requestId="r2", port=4100, **ids)
        self.assertEqual((r["status"], r["reason"]), ("failed", "state_conflict"))
        self.assertFalse(vm.serving)

    def test_rebootstrap_keeps_the_generation_seal(self):
        ids = self.machine("lab-1")
        seal = self.gen()["seal"]
        b = self.run_action("bootstrap", requestId="b2", port=4100, name="lab-1", externalId=ids["externalId"])
        self.assertEqual((b["reason"], b["environmentId"]), ("bootstrapped", ids["environmentId"]))
        self.assertEqual(self.gen()["seal"], seal)


class ResendTests(Base):
    def test_lost_click_is_never_resent_and_blocks_later_messages(self):
        ext = self.run_action("create")["externalId"]
        self.web.drop_send = True
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "send_unconfirmed"))
        self.web.drop_send = False
        sends = self.web.sends
        self.assertEqual(self.run_action("bootstrap", externalId=ext, port=4100)["reason"], "send_unconfirmed")
        for action, rid in (("wake", "w1"), ("destroy", "d1")):
            r = self.run_action(action, requestId=rid, externalId=ext)
            self.assertEqual((r["status"], r["reason"]), ("blocked", "previous_unconfirmed"), action)
        self.assertEqual(self.web.sends, sends)
        self.assertEqual(self.web.archive_clicks, 0)
        self.assertFalse(self.session(ext).archived)

    def test_late_proof_settles_the_earlier_turn_without_resending(self):
        ext = self.run_action("create")["externalId"]
        session = self.session(ext)
        self.web.respond = False
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "result_pending"))
        self.web.respond = True
        sends = self.web.sends
        session.busy = True
        self.assertEqual(self.run_action("wake", requestId="w1", externalId=ext)["reason"], "session_busy")
        session.busy = False
        self.assertEqual(self.run_action("wake", requestId="w1", externalId=ext)["reason"], "previous_unconfirmed")
        self.assertEqual(self.web.sends, sends)
        self.web.complete(session)
        w = self.run_action("wake", requestId="w1", externalId=ext)
        self.assertEqual((w["status"], w["reason"]), ("ok", "awake"))
        self.assertEqual(self.web.sends, sends + 1)
        b = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((b["status"], b["reason"]), ("ok", "bootstrapped"))
        self.assertEqual(self.web.sends, sends + 1)
        self.assertEqual(session.vm.runs.count("boot"), 1)

    def test_deadline_turns_a_long_turn_into_a_resumable_pending_result(self):
        ext = self.run_action("create")["externalId"]
        self.web.respond = False
        r = self.run_action("bootstrap", limits={"boot": 1000, "budget": 20}, externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "result_pending"))
        self.assertLess(self.clock.now, 60)
        self.web.complete(self.session(ext))
        sends = self.web.sends
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("ok", "bootstrapped"))
        self.assertEqual(self.web.sends, sends)

    def test_permission_prompt_on_earlier_turn_blocks_without_approving(self):
        ext = self.run_action("create")["externalId"]
        self.web.permission_next = True
        self.assertEqual(self.run_action("bootstrap", externalId=ext, port=4100)["reason"], "permission_required")
        self.web.permission_next = False
        r = self.run_action("wake", requestId="w1", externalId=ext)
        self.assertEqual((r["status"], r["reason"]), ("blocked", "permission_required"))
        self.assertFalse(any(c == "browser_click" and a.get("target", "").startswith("allow")
                             for c, a in self.web.calls))


class TwoSessionTests(Base):
    def test_two_live_sessions_never_share_identity_or_state(self):
        a = self.machine("lab-a")
        b = self.machine("lab-b")
        for key in ("externalId", "environmentId"):
            self.assertNotEqual(a[key], b[key])
        sa, sb = self.session(a["externalId"]), self.session(b["externalId"])
        self.assertNotEqual(sa.vm.seal, sb.vm.seal)
        d = self.run_action("destroy", requestId="a-d", **a)
        self.assertEqual((d["status"], d["reason"]), ("ok", "archived"))
        self.assertNotIn("verified", d)
        self.assertTrue(sa.archived and not sa.vm.serving and not sa.vm.state)
        self.assertTrue(sb.vm.serving and not sb.archived)
        self.assertTrue(self.run_action("verify", requestId="b-v2", port=4100, **b)["verified"])
        claims = sorted(p.name.split("-")[0] for p in (self.cfg.stateDir / "claims").iterdir())
        self.assertEqual(claims, ["environment"] * 2 + ["session"] * 2)

    def test_concurrent_processes_take_turns_on_chrome(self):
        results, errors = {}, []

        def worker(name):
            clock = Clock()

            async def sleep(seconds):
                clock.now += max(seconds, 0.25)
                await asyncio.sleep(0.002)

            def act(action, **fields):
                adapter = Adapter(self.cfg, browser=self.web.factory, ready=lambda cfg: None, sleep=sleep,
                                  clock=clock, limits={**LIMITS, "queue": 10_000, "budget": 100_000})
                return asyncio.run(adapter.run(parse_request(request(action, name=name, **fields))))
            try:
                ext = act("create", requestId=name + "c")["externalId"]
                eid = act("bootstrap", requestId=name + "b", externalId=ext, port=4100)["environmentId"]
                results[name] = act("verify", requestId=name + "v", externalId=ext, port=4100,
                                    environmentId=eid)
            except Exception as exc:  # reported below
                errors.append(exc)
        threads = [threading.Thread(target=worker, args=(n,)) for n in ("lab-a", "lab-b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        self.assertEqual(self.web.overlaps, 0, "two processes drove Chrome at once")
        self.assertTrue(all(r.get("verified") for r in results.values()), results)
        self.assertNotEqual(results["lab-a"]["externalId"], results["lab-b"]["externalId"])
        self.assertEqual(self.web.sends, 6)

    def test_busy_chrome_blocks_before_any_effect_and_retries_cleanly(self):
        fd = journal.try_browser(self.cfg.stateDir) if self.cfg.stateDir.exists() else None
        if fd is None:
            self.cfg.stateDir.mkdir(parents=True, mode=0o700)
            fd = journal.try_browser(self.cfg.stateDir)
        try:
            r = self.run_action("create")
            self.assertEqual((r["status"], r["reason"]), ("blocked", "browser_busy"))
            self.assertEqual(self.web.calls, [])
        finally:
            import os
            os.close(fd)
        self.assertEqual(self.run_action("create")["reason"], "created")
        self.assertEqual(self.web.sends, 1)

    def test_message_landing_in_another_machines_session_is_never_bound(self):
        a = self.machine("lab-a")
        other = self.session(a["externalId"]).id
        self.web.cross_into = other
        r = self.run_action("create", requestId="b-c", name="lab-b")
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "session_crossed"))
        self.assertNotIn("externalId", r)
        self.web.cross_into = None
        self.assertEqual(self.run_action("create", requestId="b-c", name="lab-b")["reason"], "create_unconfirmed")
        self.assertEqual(self.run_action("lookup", requestId="b-l", name="lab-b")["reason"], "create_unconfirmed")
        self.assertEqual(self.run_action("create", requestId="b-c2", name="lab-b")["reason"], "create_unconfirmed")
        self.assertEqual(self.run_action("lookup", requestId="a-l", name="lab-a")["externalId"], a["externalId"])

    def test_stray_navigation_without_our_marker_is_never_bound(self):
        a = self.machine("lab-a")
        self.web.cross_url = self.session(a["externalId"]).id
        r = self.run_action("create", requestId="b-c", name="lab-b")
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "create_unconfirmed"))
        self.assertNotIn("externalId", r)

    def test_shared_environment_is_refused(self):
        a = self.machine("lab-a")
        ext = self.run_action("create", requestId="b-c", name="lab-b")["externalId"]
        self.session(ext).vm.eid = a["environmentId"]
        r = self.run_action("bootstrap", requestId="b-b", name="lab-b", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("failed", "environment_reused"))
        self.assertEqual(self.run_action("bootstrap", requestId="b-b", name="lab-b", externalId=ext,
                                         port=4100)["reason"], "environment_reused")
        self.assertNotIn("environmentId", self.gen("lab-b"))


class WireTests(Base):
    def test_go_wire_profile_is_accepted(self):
        # Shape written by internal/control/driver.go wire(): every key present, mesh fields blanked.
        profile = {"tools": {"git": "required"}, "agents": {"claude": "optional"}, "revision": "a" * 40,
                   "agentHomeSync": True, "server": "required", "desktop": "", "scope": "", "peers": "",
                   "cpa": "", "transport": "", "os": "linux"}
        ids = self.machine("lab-1", profile=profile)
        self.assertTrue(ids["environmentId"])

    def test_responses_stay_closed(self):
        ids = self.machine("lab-1")
        for r in (self.run_action("lookup"), self.run_action("observe", externalId=ids["externalId"])):
            blob = json.dumps(r)
            self.assertNotIn(CLOUD, blob)
            self.assertNotIn("session_", blob)
            self.assertLessEqual(set(r), {"version", "status", "reason", "externalId", "environmentId",
                                          "bootId", "verified"})


if __name__ == "__main__":
    unittest.main()
