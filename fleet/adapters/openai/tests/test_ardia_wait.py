"""Controller restarts during a revision turn. All page and terminal results are synthetic."""
import hashlib
import json
import unittest
from unittest.mock import patch

import test_ardia_controller as lab
from fleet_openai import ardia_access as access, ardia_local, protocol, revision
from fleet_openai.ardia import canonical
from fleet_openai.state import Journal

TASK = dict(operation=revision.OPERATION, project="lab", revision="1"*40)
TREE = "2"*40
WAITING = "uncertain", "turn_unfinished"


class Stop(BaseException):
    pass


class TurnWait(unittest.TestCase):
    def setUp(self):
        t = self.lab = lab.Installed()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.config["target"]["revisionCheck"] = dict(TASK, path="/workspace/lab")
        t.cfg.write_bytes(canonical(t.config))
        t.rule["cloudPool"]["revisionCheck"] = dict(TASK, profileSha256=access.PROFILE_DIGEST, tree=TREE)
        caps = t.rule["providers"]["openai"]["supports"]
        caps[:] = [v for v in caps if not v.startswith("ardia-config-sha256:")]
        caps.extend([revision.OPERATION, "ardia-config-sha256:" + access.sha(t.cfg.read_bytes())])
        t.enable_attachment()
        t.frame = self.frame
        self.call("create")
        self.rec = t.state()
        self.probe = json.loads(lab.wire("bootstrap"))["requestId"]
        self.claim = t.root / "ardia" / (self.rec["nonce"] + ".attach")
        self.terminal = Journal(t.root / "ardia").path(self.rec["requestId"])
        self.original = protocol.parse(lab.wire("bootstrap", task=TASK), task=True)

    def call(self, action, *args, **changes):
        return self.lab.act(action, *args, task=TASK, **changes)

    def frame(self):
        rec, row = self.rec, self.lab.state("ardia")
        program = ardia_local.body(rec, self.lab.config["target"]["revisionCheck"])
        seed = hashlib.sha256(canonical(row["binding"]) + program).digest()
        blob = revision.blob(TASK, "verified", TREE, nonce=rec["nonce"], name=rec["name"], generation=rec["generation"])
        raw = (f"FLEET_PREP {rec['nonce']} " + "a"*64 + " 1000 t3=1 env=test_12345 tools=git:1"
               f" startup=101,200 window=1800000000000-1800000010000 task={revision.OPERATION}:{blob}"
               f" state=verified exit=0 tree={TREE}").encode()
        bits = (len(raw).to_bytes(2, "big") + raw + hashlib.sha256(seed+raw).digest()).ljust(432, b"\0")
        return format(int.from_bytes(bits, "big"), "03456b")

    def pause(self):
        t = self.lab
        t.failure = "wait"
        self.call("bootstrap", *WAITING)
        t.failure = None
        self.assertEqual(t.events.count("wait"), 3)
        self.assertEqual(t.state("owner")["stage"], "waiting")
        self.assertEqual(t.state("owner")["waitFor"], access.sha(canonical(self.original)))
        self.assertFalse(self.claim.exists())
        self.assertFalse(self.terminal.exists())
        self.assertNotIn("attach", t.events)

    def finish(self):
        t = self.lab
        result = self.call("continue_wait", "ok", "prepared")
        self.assertEqual(result["probeId"], self.probe)
        self.assertEqual(self.claim.read_bytes(), canonical(self.original))
        self.assertNotIn("waitFor", t.state("owner"))
        self.assertEqual(self.call("check_bootstrap"), result)
        self.call("verify")
        self.call("destroy")
        t.audit()

    def test_long_turn_has_one_submission_and_read_only_checks(self):
        self.pause()
        t = self.lab
        start = t.events[:]
        for _ in range(2):
            self.assertEqual(self.call("check_bootstrap", *WAITING),
                             dict(version=1, status="uncertain", reason="turn_unfinished",
                                  probeId=self.probe, externalId=lab.UUID))
            self.call("bootstrap", "uncertain", "submission_unconfirmed")
        self.assertEqual(t.events, start)
        t.failure = "wait"
        self.call("continue_wait", *WAITING)
        t.failure = None
        self.finish()

    def test_cannot_infer_a_pause_from_missing_terminal(self):
        t = self.lab
        start = t.events[:]
        self.call("continue_wait", "uncertain", "terminal_unconfirmed")
        self.assertEqual(t.events, start)
        self.assertEqual(t.state("owner")["stage"], "selected")

    def test_wait_rechecks_the_request_and_approvals(self):
        self.pause()
        t = self.lab
        start = t.events[:]
        for action in ("check_bootstrap", "continue_wait"):
            self.call(action, "uncertain", "request_conflict", requestId="ardia-" + "0"*64)
            self.call(action, "failed", "request_conflict", port=self.original["port"]+1)
        t.policy.write_bytes(t.policy.read_bytes() + b"\n")
        self.call("continue_wait", "failed", "record_changed")
        self.assertEqual(t.events, start)

    def test_earlier_claim_or_terminal_blocks_wait_even_when_dangling(self):
        self.pause()
        t = self.lab
        start = t.events[:]
        for artifact in (self.claim, self.terminal):
            for link in (False, True):
                if link:
                    artifact.symlink_to(artifact.parent / "absent")
                else:
                    artifact.write_bytes(canonical(self.original))
                for action in ("check_bootstrap", "continue_wait"):
                    self.call(action, "uncertain", "terminal_unconfirmed")
                artifact.unlink()
        self.assertEqual(start, t.events)

    def test_mutated_owner_after_last_read_does_not_authorize_a_click(self):
        self.pause()
        t = self.lab
        original = t.event

        def replace(name, value=None):
            if name == "wait":
                t.update("owner", tab="other")
            return original(name, value)

        with patch.object(t, "event", replace):
            self.call("continue_wait", "uncertain", "record_changed")
        self.assertFalse(self.claim.exists())
        self.assertNotIn("attach", t.events)

    def test_second_reader_must_acquire_the_original_action_lock(self):
        self.pause()
        t = self.lab
        trace = t.events[:]
        lock = Journal.lock

        def immediate(journal):
            journal.wait = 0
            return lock(journal)

        for folder in ("owner", "ardia", ""):
            with Journal(t.root / folder).lock(), patch.object(Journal, "lock", immediate):
                self.call("check_bootstrap", "blocked", "journal_busy")
                self.call("continue_wait", "blocked", "journal_busy")
        self.assertEqual(t.events, trace)
        self.finish()

    def test_wait_may_not_consume_a_different_still_running_turn(self):
        self.pause()
        t = self.lab
        t.faults["wait"] = dict(task=lab.URL, nonce="b"*32, model=access.MODEL, environment=access.TARGET["environment"],
                                ready=False, finished=False, desktop=False, control=False, videos=0)
        self.call("continue_wait", "uncertain", "identity_mismatch")
        self.assertFalse(self.claim.exists())
        self.assertNotIn("attach", t.events)

    def test_seal_cannot_be_rebuilt_from_another_task(self):
        self.pause()
        t = self.lab
        owner = t.state("owner")
        row = dict(owner, waitFor=access.sha(canonical(dict(self.original, task=dict(TASK, revision="3"*40)))))
        del row["proof"]
        row["proof"] = access.sha(canonical(row))
        Journal(t.root / "owner").put(row)
        trace = t.events[:]
        self.call("continue_wait", "uncertain", "request_conflict")
        self.call("check_bootstrap", "uncertain", "request_conflict")
        self.assertEqual(t.events, trace)

    def test_process_interrupted_before_claim_can_finish(self):
        with patch.object(ardia_local.LocalOwner, "settle", side_effect=Stop):
            with self.assertRaises(Stop):
                self.call("bootstrap")
        self.assertFalse(self.claim.exists())
        self.call("check_bootstrap", *WAITING)
        self.finish()

    def test_interrupted_after_exclusive_claim_cannot_repeat(self):
        self.pause()
        with patch.object(ardia_local.LocalOwner, "call", side_effect=Stop):
            with self.assertRaises(Stop):
                self.call("continue_wait")
        self.assertEqual(self.claim.read_bytes(), canonical(self.original))
        self.call("continue_wait", "uncertain", "terminal_unconfirmed")
        self.assertNotIn("attach", self.lab.events)

    def test_lost_click_reply_cannot_repeat(self):
        self.pause()
        t = self.lab
        t.failure = "attach"
        self.call("continue_wait", "blocked", "browser_unavailable")
        self.assertEqual(t.state("owner")["stage"], "attaching")
        t.failure = None
        self.call("continue_wait", "uncertain", "terminal_unconfirmed")
        self.call("bootstrap", "uncertain", "submission_unconfirmed")
        self.assertEqual(t.events.count("attach"), 1)
        self.assertEqual(t.events.count("send"), 1)
        self.assertNotIn("loader", t.events)

    def reply(self, status, reason, *, probe=False):
        ids = dict(externalId=lab.UUID, **({"probeId": self.probe} if probe else {}))
        return dict(version=1, status=status, reason=reason, **ids)

    def lose(self, name, status, reason, *, times=(1,)):
        """Continue the wait, losing the chosen replies to one operation once the claim exists."""
        self.pause()
        t, original, seen = self.lab, self.lab.event, 0

        def event(op, value=None):
            nonlocal seen
            if op == name and self.claim.exists():
                seen += 1
                t.failure = op if seen in times else None
            try:
                return original(op, value)
            finally:
                t.failure = None

        with patch.object(t, "event", event):
            self.assertEqual(self.call("continue_wait", status, reason), self.reply(status, reason))
        self.assertGreaterEqual(seen, max(times))
        self.assertEqual(self.claim.read_bytes(), canonical(self.original))
        self.refused()

    def refused(self):
        """No second wait or preparation, no browser call and no change to any journal."""
        t = self.lab
        saved = t.events[:], [t.state(name) for name in ("", "owner", "ardia")], self.claim.read_bytes()
        for action, reason in (("continue_wait", "terminal_unconfirmed"), ("bootstrap", "submission_unconfirmed"),
                               ("continue_wait", "terminal_unconfirmed")):
            self.assertEqual(self.call(action, "uncertain", reason), self.reply("uncertain", reason))
        self.call("check_bootstrap", "failed", "request_conflict", requestId="ardia-" + "0"*64)
        self.assertEqual((t.events, [t.state(name) for name in ("", "owner", "ardia")], self.claim.read_bytes()), saved)

    def recovered(self, action):
        """The original request ends the cycle. The audit counts every effect exactly once."""
        result = self.call(action, "ok", "prepared")
        self.assertEqual((result["probeId"], result["externalId"], result["environmentId"]),
                         (self.probe, lab.UUID, lab.ENV))
        self.assertEqual(self.call("check_bootstrap"), result)
        self.refused()
        self.call("verify")
        self.call("destroy")
        self.lab.audit()

    def lost_prompt(self, nth, phase):
        self.lose("empty", "uncertain", "submission_unconfirmed", times=(nth,))
        t = self.lab
        self.assertEqual(t.state("owner")["stage"], "attached")
        self.assertEqual((t.state("ardia") or {}).get("phase"), phase)
        self.assertEqual(self.call("check_bootstrap", "uncertain", "attachment_unconfirmed"),
                         self.reply("uncertain", "attachment_unconfirmed", probe=True))
        self.call("continue_bootstrap", "uncertain", "terminal_unconfirmed")
        self.assertEqual(self.call("check_attachment", "ok", "terminal_armed"),
                         self.reply("ok", "terminal_armed", probe=True))
        self.refused()
        self.assertNotIn("loader", t.events)
        self.recovered("continue_bootstrap")

    def test_lost_first_prompt_reply_resumes_the_same_terminal(self):
        self.lost_prompt(1, None)

    def test_lost_second_prompt_reply_resumes_the_armed_terminal(self):
        self.lost_prompt(2, "armed")

    def test_lost_loader_reply_never_types_again(self):
        self.lose("loader", "uncertain", "submission_unconfirmed")
        t = self.lab
        self.assertEqual((t.state("owner")["stage"], t.state("ardia")["phase"]), ("submitting", "sending"))
        t.faults["video"] = None  # The program was never sent, so no frame can appear.
        for _ in range(2):
            self.assertEqual(self.call("check_bootstrap", "uncertain", "submission_unconfirmed"),
                             self.reply("uncertain", "submission_unconfirmed"))
        for action in ("check_attachment", "continue_bootstrap", "destroy"):
            self.call(action, "uncertain", "terminal_unconfirmed")
        self.call("verify", "uncertain", "submission_unconfirmed")
        self.refused()
        self.assertEqual([t.events.count(op) for op in ("send", "attach", "loader", "submit", "exit", "archive")],
                         [1, 1, 1, 0, 0, 0])

    def test_lost_submit_reply_only_reads_the_original_result(self):
        self.lose("submit", "uncertain", "submission_unconfirmed")
        t = self.lab
        self.assertEqual((t.state("owner")["stage"], t.state("ardia")["phase"]), ("submitting", "sending"))
        self.assertNotIn("video", t.events)
        t.faults["video"] = None
        self.call("check_bootstrap", "uncertain", "submission_unconfirmed")
        del t.faults["video"]
        self.recovered("check_bootstrap")

    def test_lost_video_replies_only_read_the_original_result(self):
        self.lose("video", "blocked", "browser_unavailable", times=(1, 2, 3, 4))
        t = self.lab
        self.assertEqual((t.state("owner")["stage"], t.state("ardia")["phase"]), ("submitting", "sending"))
        self.assertEqual(t.events.count("video"), 4)
        t.failure = "video"
        self.call("check_bootstrap", "uncertain", "submission_unconfirmed")
        t.failure = None
        self.recovered("check_bootstrap")

    def test_only_lost_reads_are_repeated_before_the_click(self):
        self.pause()
        t, original, lost = self.lab, self.lab.event, []

        def event(op, value=None):
            if self.claim.exists() and len(lost) < 2 and op == ("groups", "tabs")[len(lost)]:
                lost.append(op)
                t.failure = op
            try:
                return original(op, value)
            finally:
                t.failure = None

        with patch.object(t, "event", event):
            self.finish()
        self.assertEqual(lost, ["groups", "tabs"])
        self.assertEqual(t.events.count("attach"), 1)

    def test_lost_group_reads_after_the_claim_never_reach_the_click(self):
        self.lose("groups", "blocked", "browser_unavailable", times=(1, 2, 3))
        t = self.lab
        self.assertEqual(t.state("owner")["stage"], "attaching")
        self.assertIsNone(t.state("ardia"))
        trace = t.events[:]
        self.assertEqual(trace[-6:], ["owned", "groups"] * 3)
        self.assertEqual(self.call("check_bootstrap", "uncertain", "submission_unconfirmed"),
                         self.reply("uncertain", "submission_unconfirmed"))
        for action in ("check_attachment", "continue_bootstrap"):
            self.call(action, "uncertain", "terminal_unconfirmed")
        self.call("verify", "uncertain", "submission_unconfirmed")
        self.assertEqual(t.events, trace)
        self.assertNotIn("attach", trace)
        self.assertEqual(trace.count("send"), 1)

    def test_group_disagreement_is_not_a_lost_read(self):
        self.pause()
        t, original, changed = self.lab, self.lab.event, []

        def event(op, value=None):
            if self.claim.exists() and op == "groups":
                changed.append(op)
                value = []
            return original(op, value)

        with patch.object(t, "event", event):
            self.call("continue_wait", "blocked", "tab_unconfirmed")
        self.assertEqual(changed, ["groups"])
        self.assertNotIn("attach", t.events)
        self.assertEqual(t.state("owner")["stage"], "attaching")


if __name__ == "__main__":
    unittest.main()
