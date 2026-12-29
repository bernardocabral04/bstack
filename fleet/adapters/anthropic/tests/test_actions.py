import asyncio
import json
import stat
import unittest

from support import load, make_home, request

from fake_claude import FakeClaude
from fleet_anthropic import journal
from fleet_anthropic.actions import Adapter
from fleet_anthropic.protocol import EXTERNAL_ID, blocked, parse_request

LIMITS = {"load": 3, "session": 3, "confirm": 3, "turn": 6, "boot": 6, "step": 0.5}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += max(seconds, 0.25)


class Harness(unittest.TestCase):
    def setUp(self):
        self.home = make_home()
        self.cfg = load(self.home)
        self.web = FakeClaude()
        self.ready_calls = 0

    def ready(self, cfg):
        self.ready_calls += 1

    def run_action(self, action, ready=None, **fields):
        clock = Clock()
        adapter = Adapter(self.cfg, browser=self.web.factory, ready=ready or self.ready,
                          sleep=clock.sleep, clock=clock, limits=LIMITS)
        return asyncio.run(adapter.run(parse_request(request(action, **fields))))

    def created(self):
        r = self.run_action("create")
        self.assertEqual(r["status"], "ok", r)
        return r

    def ids(self, r, **extra):
        return {"externalId": r["externalId"], **extra}


class CreateTests(Harness):
    def test_create_records_opaque_identity_and_restores_selectors(self):
        r = self.created()
        self.assertEqual(r["reason"], "created")
        self.assertTrue(EXTERNAL_ID.fullmatch(r["externalId"]))
        self.assertIn("bootId", r)
        blob = json.dumps(r)
        self.assertNotIn("http", blob)
        self.assertNotIn("session_", blob)
        self.assertEqual(self.web.sends, 1)
        self.assertEqual((self.web.env, self.web.model), ("Default", "Sonnet 5.5"))
        session, = self.web.sessions.values()
        self.assertEqual((session.env, session.model), ("Fleet Test", "Haiku 5.5"))
        self.assertTrue(self.web.tab_closed and self.web.detached)
        state = self.cfg.stateDir / "machines/lab-1.json"
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.cfg.stateDir.stat().st_mode), 0o700)

    def test_replay_and_conflicts_never_resend(self):
        first = self.created()
        self.assertEqual(self.run_action("create"), first)
        self.assertEqual(self.web.sends, 1)
        self.assertEqual(self.run_action("create", profile={"tools": {"node": "required"}}),
                         {"version": 1, "status": "failed", "reason": "request_mismatch"})
        self.assertEqual(self.run_action("create", requestId="other")["reason"], "generation_exists")
        self.assertEqual(self.web.sends, 1)

    def test_operator_mismatch_blocks_before_sending(self):
        self.web.account = "Someone"
        self.assertEqual(self.run_action("create")["reason"], "operator_mismatch")
        self.assertEqual(self.web.sends, 0)
        self.web.account = "Bernardo"
        self.assertEqual(self.run_action("create", requestId="retry")["status"], "ok")

    def test_lost_session_url_is_uncertain_and_blocks_resend(self):
        self.web.no_session_url = True
        r = self.run_action("create")
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "create_unconfirmed"))
        self.assertEqual(self.run_action("create")["status"], "uncertain")
        self.assertEqual(self.run_action("create", requestId="again")["status"], "uncertain")
        self.assertEqual(self.run_action("lookup")["reason"], "create_unconfirmed")
        self.assertEqual(self.web.sends, 1)

    def test_unsupported_profile_blocks_without_browser(self):
        cases = {"cpa_unsupported": {"cpa": "work"},
                 "transport_unsupported": {"transport": "tailscale"},
                 "mesh_unsupported": {"peers": "approved-executors", "scope": "full-access"},
                 "desktop_unsupported": {"desktop": "required"}, "unsupported_os": {"os": "darwin"},
                 "unsupported_tool": {"tools": {"xcode": "required"}}}
        for i, (expected, profile) in enumerate(cases.items()):
            r = self.run_action("create", requestId=f"p{i}", profile=profile)
            self.assertEqual((r["status"], r["reason"]), ("blocked", expected))
        self.assertEqual(self.web.calls, [])

    def test_chrome_unavailable_blocks(self):
        r = self.run_action("create", ready=lambda cfg: blocked("chrome_unavailable"))
        self.assertEqual((r["status"], r["reason"]), ("blocked", "chrome_unavailable"))
        self.assertEqual(self.web.calls, [])

    def test_identity_pending_when_session_does_not_answer(self):
        self.web.respond = False
        r = self.run_action("create")
        self.assertEqual((r["status"], r["reason"]), ("ok", "identity_pending"))
        self.assertNotIn("bootId", r)

    def test_machine_lock_blocks(self):
        with journal.machine(self.cfg.stateDir, "lab-1"):
            self.assertEqual(self.run_action("lookup")["reason"], "machine_busy")


class LifecycleTests(Harness):
    def test_check_archive_never_clicks_or_sends(self):
        ext = self.created()["externalId"]
        eid = self.run_action("bootstrap", externalId=ext, port=4100)["environmentId"]
        fields = dict(requestId="retire", externalId=ext, environmentId=eid, port=4100)
        self.run_action("destroy", **fields)
        with journal.machine(self.cfg.stateDir, "lab-1") as machine:
            gen = machine.generation(1)
            gen["archived"] = False
            op = gen["ops"]["retire"]
            op["archive"]["phase"] = journal.SENDING
            op["phase"] = journal.CLAIMED
            machine.save()
        self.web.calls.clear()
        self.assertEqual(self.run_action("check_archive", **dict(fields, port=4101))["status"], "uncertain")
        self.assertEqual(self.run_action("check_archive", **fields)["reason"], "archived")
        self.assertFalse(any(c in ("browser_click", "browser_type") for c, _ in self.web.calls))
        self.assertEqual(self.web.archive_clicks, 1)

    def test_full_lifecycle(self):
        c = self.created()
        ext = c["externalId"]
        self.assertEqual(self.run_action("lookup"), {"version": 1, "status": "ok", "reason": "known",
                                                     "externalId": ext, "bootId": c["bootId"]})
        calls = len(self.web.calls)
        self.run_action("lookup")
        self.assertEqual(len(self.web.calls), calls, "lookup must not touch the browser")

        b = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((b["status"], b["reason"]), ("ok", "bootstrapped"), b)
        eid = b["environmentId"]
        self.assertNotIn("verified", b)

        v = self.run_action("verify", externalId=ext, port=4100, environmentId=eid)
        self.assertEqual(v, {"version": 1, "status": "ok", "reason": "verified", "externalId": ext,
                             "environmentId": eid, "bootId": c["bootId"], "verified": True})

        sends = self.web.sends
        o = self.run_action("observe", externalId=ext)
        self.assertEqual((o["reason"], o["environmentId"], o["bootId"]), ("idle", eid, c["bootId"]))
        self.assertEqual(self.web.sends, sends, "observe must not send")

        session, = self.web.sessions.values()
        session.vm.boot = "11111111-2222-3333-4444-555555555555"
        session.vm.serving = False
        w = self.run_action("wake", externalId=ext)
        self.assertEqual((w["reason"], w["bootId"]), ("rebooted", session.vm.boot))
        self.assertEqual(self.run_action("verify", requestId="v2", externalId=ext, port=4100)["reason"],
                         "server_unavailable")
        rc = self.run_action("recover", externalId=ext, port=4100)
        self.assertEqual((rc["status"], rc["reason"], rc["environmentId"]), ("ok", "recovered", eid))
        self.assertTrue(self.run_action("verify", requestId="v3", externalId=ext, port=4100)["verified"])

        d = self.run_action("destroy", externalId=ext)
        self.assertEqual(d, {"version": 1, "status": "ok", "reason": "archived", "externalId": ext})
        self.assertFalse(session.vm.serving)
        self.assertTrue(session.archived)
        self.assertEqual(self.run_action("destroy", requestId="d2", externalId=ext)["reason"], "archived")
        self.assertEqual(self.web.archive_clicks, 1)
        self.assertEqual(self.run_action("lookup")["reason"], "archived")
        self.assertEqual(self.run_action("bootstrap", requestId="b2", externalId=ext, port=4100)["reason"],
                         "archived")

    def test_verify_refuses_wrong_identity_without_sending(self):
        ext = self.created()["externalId"]
        eid = self.run_action("bootstrap", externalId=ext, port=4100)["environmentId"]
        sends = self.web.sends
        for fields, expected in (({"environmentId": "env-other-0001"}, "environment_mismatch"),
                                 ({"port": 4200}, "port_mismatch"),
                                 ({"externalId": "ant-" + "f" * 32}, "external_id_mismatch"),
                                 ({"generation": 2}, "not_found")):
            r = self.run_action("verify", requestId="x" + expected, **{"externalId": ext, "port": 4100,
                                                                       "environmentId": eid, **fields})
            self.assertEqual((r["status"], r["reason"]), ("failed", expected))
        self.assertEqual(self.web.sends, sends)

    def test_identity_mismatch_from_vm_fails(self):
        ext = self.created()["externalId"]
        self.web.wrong_sid = True
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("failed", "identity_mismatch"))
        self.assertEqual(self.run_action("bootstrap", externalId=ext, port=4100)["reason"], "identity_mismatch")

    def test_missing_required_tool_blocks(self):
        ext = self.created()["externalId"]
        r = self.run_action("bootstrap", externalId=ext, port=4100, profile={"tools": {"docker": "required"}})
        self.assertEqual((r["status"], r["reason"]), ("blocked", "missing_docker"))
        self.assertNotIn("verified", r)

    def test_permission_prompt_blocks_and_resumes_without_resend(self):
        ext = self.created()["externalId"]
        self.web.permission_next = True
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("blocked", "permission_required"))
        sends = self.web.sends
        session, = self.web.sessions.values()
        session.permission = False
        self.web.permission_next = False
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"]), ("ok", "bootstrapped"))
        self.assertEqual(self.web.sends, sends)

    def test_unanswered_turn_is_uncertain_and_never_resent(self):
        ext = self.created()["externalId"]
        self.web.respond = False
        r = self.run_action("bootstrap", externalId=ext, port=4100)
        self.assertEqual((r["status"], r["reason"], r["externalId"]), ("uncertain", "result_pending", ext))
        sends = self.web.sends
        self.assertEqual(self.run_action("bootstrap", externalId=ext, port=4100)["status"], "uncertain")
        self.assertEqual(self.web.sends, sends)

    def test_destroy_blocks_when_session_not_listed(self):
        ext = self.created()["externalId"]
        session, = self.web.sessions.values()
        session.archived = True  # archived elsewhere: the adapter cannot prove it was ours
        r = self.run_action("destroy", externalId=ext)
        self.assertEqual((r["status"], r["reason"]), ("blocked", "session_not_listed"))


if __name__ == "__main__":
    unittest.main()
