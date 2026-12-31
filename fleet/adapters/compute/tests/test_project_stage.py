"""Admission and cleanup when a process cannot be identified. No command starts."""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from test_projects import Projects, RECEIPT, EXTERNAL, ag, base, fc


class StageAdmission(Projects):
    def request_body(self, rid):
        req = fc.parse_request(self.request("submit", rid, self.approve("pass"), receiptId=RECEIPT))
        entry = fc.prepare(req, self.policy)
        op = fc.agent_op("submit", req, entry)
        op["project"], payload = fc.project_op(entry, req["argv"])
        return op, payload

    def rejected(self, rid, starts):
        op, payload = self.request_body(rid)
        identity = dict(externalId=EXTERNAL, bootId=base.BOOT_ID)
        with mock.patch.dict(os.environ, HOME=str(self.home)), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(payload))), \
                mock.patch.object(ag, "identify", return_value=identity), \
                mock.patch.object(ag, "proc_start", side_effect=starts), \
                mock.patch.object(ag, "launch") as launch:
            with self.assertRaises(ag.Stop) as exc:
                ag.op_submit(op)
            self.assertEqual((exc.exception.status, exc.exception.reason),
                             ("blocked", "process_identity_unavailable"))
            launch.assert_not_called()
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(list((self.state / "jobs").iterdir()), [])
        for name in ("active.json", "fence.json", "project-receipts.json"):
            self.assertFalse((self.state / name).exists())

    def test_missing_start_prevents_staging(self):
        with mock.patch.object(ag, "stage_source", wraps=ag.stage_source) as prepare:
            self.rejected("missing-start", [None] * 4)
            prepare.assert_not_called()

    def test_incomplete_process_record_refuses_only_new_projects(self):
        self.rejected("truncated-start", [IndexError()])

    def test_illegible_process_record_during_recheck(self):
        self.rejected("unreadable-start", ["first", UnicodeError()])

    def test_lost_start_blocks_admission_and_cleans_owned_stage(self):
        self.rejected("lost-start", ["first", None, None])

    def test_changed_start_never_reserves_the_job(self):
        self.rejected("changed-start", ["first", "different", "different"])

    def test_receipt_and_capacity_precede_staging(self):
        rid = "existing-project"
        op, payload = self.request_body(rid)
        identity = dict(externalId=EXTERNAL, bootId=base.BOOT_ID)
        with mock.patch.dict(os.environ, HOME=str(self.home)), \
                mock.patch.object(ag, "identify", return_value=identity), \
                mock.patch.object(ag, "proc_start", return_value=None) as start, \
                mock.patch.object(ag, "stage_source") as stage, \
                mock.patch.object(ag, "launch") as launch:
            root = ag.state_root()
            os.mkdir(ag.job_dir(root, rid), 0o700)
            record = dict(requestId=rid, receiptId=RECEIPT, fingerprint=ag.fingerprint(op),
                          state="exited", reason="succeeded", exitCode=0)
            ag.save_record(root, record)
            ag.set_index(root, "active.json", ["other"] * op["slots"])
            for args, expected in ((op, ("succeeded", "exited")),
                                   (dict(op, receiptId="d" * 64), ("blocked", "request_conflict")),
                                   (dict(op, requestId="new-project"), ("blocked", "no_capacity"))):
                with mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(payload))):
                    response = ag.op_submit(args)
                self.assertEqual((response["status"], response["reason"]), expected)
            self.assertEqual(ag.load_record(root, rid), record)
            self.assertEqual(self.leftovers(), [])
            start.assert_not_called()
            stage.assert_not_called()
            launch.assert_not_called()


class StageCleanup(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir(mode=0o700)

    def test_inconclusive_process_check_preserves_other_stages(self):
        for pid in (111, 222, 333, 444):
            (self.work / f"stage-{pid}-0000000000000000").mkdir(mode=0o700)

        def probe(pid, sig):
            self.assertEqual(sig, 0)
            if pid == 222:
                raise PermissionError()
            if pid == 333:
                raise OSError()
            if pid == 444:
                raise ProcessLookupError()

        with mock.patch.object(os, "getpid", return_value=555), mock.patch.object(os, "kill", probe):
            ag.sweep(self.root)
        self.assertEqual(sorted(p.name for p in self.work.iterdir()),
                         [f"stage-{pid}-0000000000000000" for pid in (111, 222, 333)])

    def test_collision_does_not_remove_existing_stage(self):
        mark = hashlib.sha256(b"owner").hexdigest()[:16]
        stage = self.work / f"stage-{os.getpid()}-{mark}"
        stage.mkdir(mode=0o700)
        marker = stage / "other"
        marker.write_bytes(b"untouched")
        with self.assertRaises(ag.Stop) as exc:
            ag.stage_source(self.root, {}, "owner")
        self.assertEqual(exc.exception.reason, "workspace_unavailable")
        self.assertEqual(marker.read_bytes(), b"untouched")

    def test_orphan_shaped_symlink_is_preserved(self):
        target = self.root / "unrelated"
        target.mkdir(mode=0o700)
        target.chmod(0o500)
        link = self.work / "stage-444-0000000000000000"
        link.symlink_to(target)
        with mock.patch.object(os, "getpid", return_value=555), \
                mock.patch.object(os, "kill", side_effect=ProcessLookupError):
            ag.sweep(self.root)
        self.assertEqual(target.stat().st_mode & 0o777, 0o500)
        self.assertTrue(link.is_symlink())
