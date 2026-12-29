"""Directed revocation with read-only projections and loopback MCP."""
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import quote

from test_fleet_mesh import ADAPTER, Lab


class Cancel(Lab):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.pair()
        self.world.edit(lambda d: d.update(linkDays=1))
        self.assertTrue(self.call("link", self.a, self.b)["verified"])
        self.sid = self.sessions("B")[0]["sessionId"]
        self.root = Path(self.envs["B"]["t3"]["baseDir"]) / "userdata"
        self.path = self.root / "statev2.sqlite"

    def run_row(self, thread, origin, sender=None, status="running", ordinal=1):
        message = thread if sender is None else "message:mcp:" + quote("client:" + sender, safe="") + ":thread-send:id"
        db = sqlite3.connect(self.path)
        with db:
            db.execute("INSERT OR IGNORE INTO orchestration_v2_projection_threads VALUES (?,?)",
                       (thread, json.dumps({"linkOrigin": {"sessionId": origin}})))
            db.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?)",
                       (thread, thread + "-" + str(ordinal), status, ordinal, json.dumps({"userMessageId": message})))
        db.close()

    def resume_row(self, thread, ordinal, of, status="running"):
        """T3 0.1.17 starts this run by itself after a restart, with a message of its own."""
        db = sqlite3.connect(self.path)
        with db:
            db.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?)",
                       (thread, thread + "-" + str(ordinal), status, ordinal,
                        json.dumps({"userMessageId": "message:restart-continuation:" + of,
                                    "restartContinuationOfRunId": of})))
        db.close()

    def revoke(self):
        return self.call("revoke", self.a, self.b)

    def stops(self):
        return self.world.load()["envs"]["B"].get("stops", [])

    def test_exact_run_origin_and_offline_source(self):
        self.run_row("launch", self.sid)
        self.run_row("done", self.sid, status="completed")
        self.run_row("other", self.sid + "-longer")
        self.run_row("local", self.sid, "local", ordinal=2)
        self.run_row("reply", "different", self.sid, ordinal=2)
        self.set_online("A", False)
        self.assertEqual(self.revoke()["reason"], "revoked_source_offline")
        self.assertCountEqual(self.stops(), [["t3_thread_interrupt", "launch", "launch-1"],
                                             ["t3_thread_interrupt", "reply", "reply-2"]])
        self.assertNotIn("launch", json.dumps(self.state()))

    def test_interrupt_without_terminal_evidence_blocks_then_resumes(self):
        self.run_row("work", self.sid)
        self.world.edit(lambda d: d["envs"]["B"].update(ignore=True))
        result = self.revoke()
        self.assertEqual((result["status"], result["reason"], result["verified"]),
                         ("blocked", "cancellation_unconfirmed", False))
        self.assertEqual(self.sessions("B"), [])
        self.assertFalse(self.world.load()["envs"]["A"]["links"])
        self.assertEqual(self.stops(), [["t3_thread_interrupt", "work", "work-1"]])
        self.grant(self.a, self.b, issued=0, gid="new")
        self.assertEqual(self.call("link", self.a, self.b)["reason"], "cancellation_unconfirmed")
        self.envs["B"]["forceStopOnRevoke"] = True
        self.assertTrue(self.revoke()["verified"])
        self.assertEqual(self.stops()[-1], ["t3_thread_force_stop", "work", "work-1"])
        self.assertFalse(self.state()["links"])

    def test_completed_during_stop_is_distinct(self):
        self.run_row("race", self.sid)
        self.world.edit(lambda d: d["envs"]["B"].update(outcome="completed"))
        self.assertEqual(self.revoke()["reason"], "revoked_work_finished")

    def test_unattributed_later_turn_is_not_interrupted(self):
        self.run_row("other", self.sid, ordinal=2)
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.assertFalse(self.stops())

    def test_turn_resumed_after_restart_keeps_its_author(self):
        # Launched by the peer, then cut short by two restarts.
        self.run_row("launch", self.sid, status="cancelled")
        self.resume_row("launch", 2, "launch-1", status="cancelled")
        self.resume_row("launch", 3, "launch-2")
        # Sent by the peer to a thread that another one created. This must never pass as idle.
        self.run_row("reply", "different", self.sid, status="cancelled", ordinal=2)
        self.resume_row("reply", 3, "reply-2")
        # Sent by another client to a thread that the peer created.
        self.run_row("local", self.sid, "local", status="cancelled", ordinal=2)
        self.resume_row("local", 3, "local-2")
        self.assertEqual(self.revoke()["reason"], "revoked")
        self.assertCountEqual(self.stops(), [["t3_thread_interrupt", "launch", "launch-3"],
                                             ["t3_thread_interrupt", "reply", "reply-3"]])

    def test_resumed_turn_without_its_origin_blocks(self):
        for name, of in (("lost", "gone"), ("loop", "loop-2")):
            with self.subTest(name):
                self.run_row(name, "different", "local", status="cancelled")
                self.resume_row(name, 2, of)
                self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
                self.assertFalse(self.stops())
                db = sqlite3.connect(self.path)
                with db:
                    db.execute("DELETE FROM orchestration_v2_projection_runs")
                db.close()

    def pending_row(self, run, thread, status):
        db = sqlite3.connect(self.path)
        with db:
            db.execute("INSERT OR REPLACE INTO orchestration_v2_effect_outbox VALUES (?,?,?)",
                       ("effect:restart-continuation:" + run, thread, status))
        db.close()

    def test_turn_about_to_resume_is_not_confirmed(self):
        # T3 queues the continuation first. In between no run is active.
        self.run_row("reply", "different", self.sid, status="cancelled", ordinal=2)
        self.pending_row("reply-2", "reply", "pending")
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.pending_row("reply-2", "reply", "running")
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.assertFalse(self.stops())
        self.pending_row("reply-2", "reply", "succeeded")
        self.resume_row("reply", 3, "reply-2")
        self.assertTrue(self.revoke()["verified"])
        self.assertEqual(self.stops(), [["t3_thread_interrupt", "reply", "reply-3"]])

    def test_another_peer_about_to_resume_does_not_hold_the_cut(self):
        self.run_row("other", "different", status="cancelled")
        self.pending_row("other-1", "other", "pending")
        self.assertTrue(self.revoke()["verified"])
        self.assertFalse(self.stops())

    def test_unknown_run_about_to_resume_blocks(self):
        self.pending_row("gone-1", "gone", "pending")
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")

    def test_missing_database_does_not_restore_access_or_create_database(self):
        self.path.unlink()
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.sessions("B"), [])

    def test_destination_mcp_mismatch(self):
        self.run_row("work", self.sid)
        self.servers["B"].claims["B"] = "alien"
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.assertFalse(self.stops())

    def test_destination_database_mismatch(self):
        self.envs["B"].pop("environmentIdFile")
        (self.root / "environment-id").write_text("different")
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.assertFalse(self.stops())

    def test_force_requires_boolean(self):
        self.envs["B"]["forceStopOnRevoke"] = "false"
        self.assertEqual(self.revoke()["reason"], "environments_invalid")

    def test_destination_reader_requires_no_coordinator_copy(self):
        self.run_row("indexed", self.sid)
        self.envs["B"]["runIndexCommand"] = [sys.executable, "-I", str(ADAPTER), "--run-index",
                                               str(self.root.parent)]
        self.assertTrue(self.revoke()["verified"])
        self.assertEqual(self.stops(), [["t3_thread_interrupt", "indexed", "indexed-1"]])

    def test_wrong_reader_identity_or_stale_response_blocks(self):
        self.run_row("indexed", self.sid)
        self.envs["B"]["runIndexCommand"] = [sys.executable, "-I", str(ADAPTER), "--run-index",
                                               self.envs["A"]["t3"]["baseDir"]]
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.envs["B"]["runIndexCommand"] = [sys.executable, "-I", "-c",
            """print('{"version":1,"nonce":"old","active":{},"ended":{},"ambiguous":false}')"""]
        self.assertEqual(self.revoke()["reason"], "cancellation_unconfirmed")
        self.assertFalse(self.stops())

    def test_pre_rotation_work_remains_attributable(self):
        self.run_row("early", self.sid)
        self.world.edit(lambda d: d.update(linkDays=5))
        self.assertEqual(self.call("renew", self.a, self.b)["reason"], "renewed")
        self.world.edit(lambda d: d.update(linkDays=7))
        self.assertEqual(self.call("renew", self.a, self.b)["reason"], "renewed")
        self.assertFalse(self.stops())
        self.assertTrue(self.revoke()["verified"])
        self.assertEqual(self.stops(), [["t3_thread_interrupt", "early", "early-1"]])
