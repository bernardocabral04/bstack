"""Fixture de perda. Não cria processos de trabalho nem contacta fornecedores."""
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_fleet_compute import BOOT_ID, EXTERNAL, ENV, ag, fc


class ProjectLoss(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask,os.umask(0o077))
        self.root = str(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.enterContext(patch.object(ag,"state_root",return_value=self.root))
        self.identity = dict(externalId=EXTERNAL,bootId=BOOT_ID)
        self.enterContext(patch.object(ag,"identify",return_value=self.identity))
        self.live = set()
        self.enterContext(patch.object(ag,"alive",side_effect=lambda pid,_: pid in self.live))
        self.op = dict(self.identity,name="worker-03",generation=2,environmentId=ENV,requestId="p",
                       receiptId="c"*64,workdir=self.root,op="resolve")
        self.record = dict(self.op,state="running",project=dict(sha256="a"*64),keepLogs=2,
                           observerPid=71,observerStart="701",supervisorPid=72,supervisorStart="702",
                           jobPid=73,jobStart="703",fingerprint="d"*64,startedAt=3)
        self.record.pop("op")
        self.job = Path(ag.job_dir(self.root,"p"))
        self.job.mkdir(parents=True)
        self.work = Path(ag.work_dir(self.root,"p"))
        self.work.mkdir(parents=True)
        self.partial = self.work/"progress"
        self.partial.write_text("partial")
        self.results = Path(self.root)/"results"/self.job.name
        self.results.mkdir(parents=True)
        (self.results/"content").write_text("unfinished")
        ag.set_index(self.root,"active.json",["p"])
        ag.set_index(self.root,"fence.json",{"worker-03":2})
        ag.save_record(self.root,self.record)

    def observe(self):
        ag.record_loss(self.root,self.record,72,int(signal.SIGKILL))
        row = ag.load_record(self.root,"p")
        self.assertRegex(row["terminalLoss"],r"^[a-f0-9]{64}$")
        return row["terminalLoss"]

    def unresolved(self):
        self.assertEqual(ag.load_record(self.root,"p")["state"],"running")
        self.assertEqual(ag.index(self.root,"active.json",[]),["p"])
        self.assertEqual(self.partial.read_text(),"partial")
        self.assertTrue(self.results.exists())

    def refuse(self,func,op):
        try:
            doc = func(op)
        except ag.Stop as exc:
            self.assertIn(exc.status,("blocked","uncertain"))
        else:
            self.assertIn(doc["status"],("blocked","uncertain","running"))
            self.assertNotIn("result",doc)

    def test_no_terminal_evidence_or_live_observer_keeps_slot(self):
        self.refuse(ag.op_resolve,self.op)
        self.unresolved()
        self.observe()
        for pid in (71,72,73):
            self.live = {pid}
            self.refuse(ag.op_resolve,self.op)
            self.unresolved()

    def test_evidence_from_another_process_or_identity_cannot_close(self):
        for change in (dict(generation=3),dict(receiptId="d"*64),dict(observerStart="999"),
                       dict(environmentId="other"),dict(supervisorPid=18),dict(fingerprint="e"*64)):
            ag.record_loss(self.root,dict(self.record,**change),72,int(signal.SIGKILL))
            self.refuse(ag.op_resolve,self.op)
            self.unresolved()

    def test_identity_fence_and_receipt_are_required(self):
        self.observe()
        for change in (dict(receiptId=None),dict(receiptId="b"*64),dict(bootId="other"),
                       dict(externalId="other"),dict(generation=1),dict(workdir="/tmp")):
            self.refuse(ag.op_resolve,dict(self.op,**change))
            self.unresolved()
        ag.set_index(self.root,"fence.json",{"worker-03":3})
        self.refuse(ag.op_resolve,self.op)
        self.unresolved()

    def test_moved_files_invalidated_before_and_after_resolution(self):
        digest = self.observe()
        self.assertEqual(ag.op_resolve(self.op)["reason"],"operator_resolved")
        replacement = self.work/"new"
        replacement.write_text("partial")
        replacement.replace(self.partial)
        self.refuse(ag.op_collect,dict(self.op,op="collect"))
        self.refuse(ag.op_discard,dict(self.op,op="discard",lossSha256=digest))
        ag.sweep(self.root)
        self.assertTrue(self.partial.exists())
        self.assertTrue(self.results.exists())

    def test_tampered_proof_keeps_partial_data(self):
        self.observe()
        proof = self.job/"loss.json"
        data = json.loads(proof.read_bytes())
        proof.write_bytes(ag.canonical(dict(data,reason="other")))
        self.refuse(ag.op_resolve,self.op)
        self.unresolved()

    def test_interrupted_discard_needs_same_evidence_and_explicit_reapproval(self):
        digest = self.observe()
        ag.op_resolve(self.op)
        discard = dict(self.op,op="discard",lossSha256=digest)
        remove = shutil.rmtree

        def partial(path):
            if Path(path)==self.results:
                raise OSError("cut")
            remove(path)

        with patch.object(shutil,"rmtree",side_effect=partial) as failing:
            failing.avoids_symlink_attacks = True
            self.refuse(ag.op_discard,discard)
        self.assertFalse(self.work.exists())
        self.assertTrue(self.results.exists())
        self.assertEqual(ag.load_record(self.root,"p")["lossDiscarding"],digest)
        self.assertEqual(ag.op_collect(dict(self.op,op="collect"))["result"]["sha256"],digest)
        self.refuse(ag.op_discard,dict(self.op,op="discard"))
        self.assertTrue(self.results.exists())
        self.assertEqual(ag.op_discard(discard)["result"],dict(status="discarded",sha256=digest))
        self.assertFalse(self.results.exists())

    def test_swapping_folder_for_link_cannot_remove_another_project(self):
        digest = self.observe()
        ag.op_resolve(self.op)
        original = self.work.with_name("original")
        self.work.rename(original)
        self.work.symlink_to(self.results,target_is_directory=True)
        self.refuse(ag.op_discard,dict(self.op,op="discard",lossSha256=digest))
        self.assertEqual((self.results/"content").read_text(),"unfinished")
        self.assertTrue((original/"progress").is_file())

    def test_approval_is_rechecked_after_generation_change(self):
        digest = self.observe()
        ag.op_resolve(self.op)
        ag.set_index(self.root,"fence.json",{"worker-03":3})
        self.refuse(ag.op_discard,dict(self.op,op="discard",lossSha256=digest))
        self.assertTrue(self.results.exists())
        self.assertTrue(self.partial.exists())

    def test_loss_cannot_hide_a_normal_archive(self):
        for field in ("result","exitCode"):
            ag.save_record(self.root,dict(self.record,**{field:0}))
            ag.record_loss(self.root,self.record,72,int(signal.SIGKILL))
            self.assertNotIn("terminalLoss",ag.load_record(self.root,"p"))
            self.refuse(ag.op_resolve,self.op)
            self.unresolved()
        normal = dict(self.record,state="exited",result={"sha256":"e"*64},reason="succeeded",exitCode=0)
        ag.save_record(self.root,normal)
        self.refuse(ag.op_discard,dict(self.op,op="discard",lossSha256="e"*64))
        self.assertTrue(self.results.exists())

    def test_unavailable_never_exports_and_only_matching_discard_cleans(self):
        digest = self.observe()
        self.assertEqual(ag.op_status(dict(self.op,op="status"))["reason"],"supervisor_lost")
        for _ in range(2):
            resolved = ag.op_resolve(self.op)
            self.assertEqual((resolved["status"],resolved["reason"],resolved["receiptId"]),
                             ("failed","operator_resolved",self.op["receiptId"]))
        self.assertEqual(ag.index(self.root,"active.json",[]),[])
        self.assertEqual(ag.index(self.root,"finished.json",[]),["p"])
        ag.sweep(self.root)
        collect = dict(self.op,op="collect")
        loss = dict(status="unavailable",reason="supervisor_lost",sha256=digest,sourceSha256="a"*64)
        doc = ag.op_collect(collect)
        self.assertEqual(doc["result"],loss)
        with patch.object(fc,"local_folder",side_effect=AssertionError("partial export")):
            self.assertEqual(fc.store_result({},collect,doc),loss)
        for bad in ({},dict(lossSha256="b"*64),dict(resultSha256=digest)):
            self.refuse(ag.op_discard,dict(self.op,op="discard",**bad))
            self.assertTrue(self.work.exists())
            self.assertTrue(self.results.exists())
        for _ in range(2):
            doc = ag.op_discard(dict(self.op,op="discard",lossSha256=digest))
            self.assertEqual(doc["result"],dict(status="discarded",sha256=digest))
            self.assertEqual(ag.op_collect(collect)["result"],loss)
        self.assertFalse(self.work.exists())
        self.assertFalse(self.results.exists())
        self.assertTrue((self.job/"loss.json").exists())
        self.assertEqual(ag.load_record(self.root,"p")["receiptId"],self.op["receiptId"])

    def test_loss_hash_only_for_explicit_discard_with_receipt(self):
        req = dict(self.op,action="discard",version=1,lossSha256="b"*64)
        del req["op"],req["workdir"]
        self.assertEqual(fc.parse_request(ag.canonical(req)),req)
        for change in (dict(action="status"),dict(action="collect"),dict(lossSha256=""),
                       dict(lossSha256="X"*64),dict(receiptId=None)):
            self.assertRaises(fc.Invalid,fc.parse_request,ag.canonical(dict(req,**change)))
        del req["receiptId"]
        self.assertRaises(fc.Invalid,fc.parse_request,ag.canonical(req))

    def test_missing_support_cannot_confirm_termination(self):
        with patch.object(sys,"platform","darwin"):
            self.assertFalse(ag.subreaper())
        self.refuse(ag.op_resolve,self.op)
        self.unresolved()
