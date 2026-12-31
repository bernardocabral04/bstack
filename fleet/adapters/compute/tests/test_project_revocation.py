"""Só projetos sintéticos em diretórios temporários. Sem SSH, VMs nem credenciais."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from test_projects import Projects, RECEIPT, Refuse, Canned, ag, fc
from test_fleet_compute import BOOT_ID, EXTERNAL


class Refusals(Projects):
    def test_control_protocol_rejects_argv_wrong_operation_and_missing_identity(self):
        full = dict(receiptId=RECEIPT, projectSource="a"*64, projectRevocation="1"*64)
        self.assertEqual(fc.parse_request(self.request("revoke-project", "one", **full))["receiptId"], RECEIPT)
        for key in full:
            short = dict(full)
            short.pop(key)
            self.assertRaises(fc.Invalid, fc.parse_request, self.request("revoke-project", "one", **short))
        self.assertRaises(fc.Invalid, fc.parse_request, self.request("revoke-project", "one", ["true"], **full))
        self.assertRaises(fc.Invalid, fc.parse_request, self.request("status", "one", **full))
        self.assertRaises(fc.Invalid, fc.parse_request, self.request("revoke-project", "one", lossSha256="a"*64, **full))
        self.approve("pass")
        r, code = self.call("revoke-project", "one", runner=Refuse(), **full)
        self.assertEqual((r["reason"],code),("revocation_not_allowed",3))
        self.approve("pass", revokeProjects=True)
        for edit in (dict(revokeProjects="yes"),dict(provider="ssh"),dict(identity="anthropic"),dict(argv="operator")):
            cfg = json.loads(self.policy.read_text())["targets"]["worker-03"]
            self.assertIsNone(fc.parse_entry(dict(cfg,**edit)))

    def test_lost_reply_and_malformed_terminal_are_not_proof(self):
        self.approve("pass", revokeProjects=True)
        for transport in (Canned(255),Canned(0, raises=subprocess.TimeoutExpired("test",1)),Canned(0,"")):
            doc, code = self.call("revoke-project","job",runner=transport,receiptId=RECEIPT,
                                  projectSource=self.sha,projectRevocation="1"*64)
            self.assertEqual((doc["status"],code),("uncertain",5))
        for edit in (dict(exitCode=0),dict(status="succeeded"),dict(logs="private"),dict(result={"path":"/tmp"}),
                     dict(receiptId="d"*64),dict(bootId="b1-"+"0"*32)):
            body = dict(reason="revoked",receiptId=RECEIPT,bootId=BOOT_ID,externalId=EXTERNAL,status="failed")
            canned=Canned(0,ag.MARK+json.dumps(dict(body,**edit)))
            doc, code = self.call("revoke-project","job",runner=canned,receiptId=RECEIPT,
                                  projectSource=self.sha,projectRevocation="1"*64)
            self.assertEqual((doc["status"],code),("uncertain",5))
            self.assertNotIn("logs",doc)
            self.assertNotIn("result",doc)

    def test_signal_needs_the_same_child_on_both_sides_of_pidfd_open(self):
        with patch.object(ag,"child_start",side_effect=["1","2"]), \
                patch.object(os,"pidfd_open",create=True,return_value=91), patch.object(os,"close") as close, \
                patch.object(signal,"pidfd_send_signal",create=True) as send:
            self.assertFalse(ag.signal_project_child(17,"1",signal.SIGTERM))
            send.assert_not_called()
            close.assert_called_once_with(91)


@unittest.skipUnless(sys.platform.startswith("linux") and ag.revocation_supported(),"necessita de pidfd Linux")
class LocalRevocation(Projects):
    def control(self,rid,**changes):
        return self.call("revoke-project",rid,**dict(dict(receiptId=RECEIPT,projectSource=self.sha,
                                                          projectRevocation="1"*64),**changes))

    def stop(self,rid,reason):
        final=self.wait(rid,receiptId=RECEIPT)
        self.assertEqual((final["status"],final["reason"]),("failed",reason))
        self.assertNotIn("exitCode",final)
        self.assertEqual(self.record(rid)["state"],reason)
        self.assertEqual(ag.index(self.state,"active.json",[]),[])
        for _ in range(2):
            data,code=self.collect(rid)
            self.assertEqual(code,0)
            result=data["result"]
            self.assertEqual(result,dict(status="unavailable",reason=reason,
                    sha256=self.record(rid)["terminalLoss"],sourceSha256=self.sha))
            self.assertFalse(self.results.exists())
        self.assertFalse(self.call("logs",rid,receiptId=RECEIPT)[0].get("logs"))
        self.assertEqual(self.collect(rid,"discard")[1],3)
        self.assertNotEqual(self.collect(rid,"discard",lossSha256="0"*64)[1],0)
        self.assertEqual(len(self.leftovers()),1)
        out,code=self.collect(rid,"discard",lossSha256=result["sha256"])
        self.assertEqual((code,out["result"]),(0,dict(status="discarded",sha256=result["sha256"])))
        self.assertEqual(self.leftovers(),[])
        self.assertEqual(self.status(rid,receiptId=RECEIPT),final)

    def test_optional_gate_survives_revocation_of_the_normal_grant(self):
        argv=self.approve("import time;print('partial',flush=True);time.sleep(10)",revokeProjects=True)
        self.assertEqual(self.submit("run",argv,receiptId=RECEIPT)[0]["status"],"running")
        for change in (dict(receiptId="d"*64),dict(projectSource="e"*64),dict(generation=2),
                       dict(bootId="b1-"+"0"*32),dict(environmentId="other")):
            doc,code=self.control("run",**change)
            self.assertIn(code,(3,5))
            self.assertNotIn("projectRevocation",self.record("run"))
        before=self.record("run")
        doc,code=self.control("run")
        self.assertEqual((code,doc["status"],doc["reason"]),(0,"running","revocation_pending"))
        order=self.record("run")["projectRevocation"]
        self.assertEqual(order["identity"],ag.loss_identity(before))
        self.assertFalse(self.call("logs","run",receiptId=RECEIPT)[0].get("logs"))
        self.control("run")
        self.assertEqual(self.record("run")["projectRevocation"],order)
        self.stop("run","revoked")
        self.assertEqual(self.submit("run",argv,receiptId=RECEIPT)[0]["reason"],"revoked")
        self.assertEqual(self.record("run")["projectRevocation"],order)

    def test_grant_for_later_admissions_cannot_revoke_an_older_job(self):
        argv=self.approve("import time;time.sleep(.6)")
        self.assertEqual(self.submit("prior",argv,receiptId=RECEIPT)[0]["status"],"running")
        self.approve("pass",revokeProjects=True)
        self.assertNotEqual(self.control("prior")[1],0)
        self.assertEqual(self.wait("prior",receiptId=RECEIPT)["status"],"succeeded")
        self.assertNotIn("projectRevocation",self.record("prior"))

    def test_natural_completion_commits_before_late_order(self):
        argv=self.approve("print('done')",revokeProjects=True)
        job=self.run_project("natural",argv)
        self.assertEqual(job["status"],"succeeded")
        late,code=self.control("natural")
        self.assertEqual((late,code),(job,0))
        self.assertNotIn("projectRevocation",self.record("natural"))
        self.assertEqual(self.collect("natural")[0]["result"]["status"],"collected")

    def test_receipt_cannot_be_reused_for_another_project_request(self):
        argv=self.approve("pass",revokeProjects=True)
        self.assertEqual(self.run_project("prior",argv)["status"],"succeeded")
        other=self.approve("print('different')",revokeProjects=True)
        doc,code=self.submit("next",other,receiptId=RECEIPT)
        self.assertEqual((code,doc["reason"]),(3,"receipt_conflict"))
        self.assertIsNone(self.record("next"))

    def test_admitted_deadline_has_its_own_terminal_reason(self):
        argv=self.approve("import time;time.sleep(10)",maxSeconds=1,revokeProjects=True)
        self.assertEqual(self.submit("limit",argv,receiptId=RECEIPT)[0]["status"],"running")
        self.stop("limit","expired")

    def test_detached_orphan_and_unrelated_process(self):
        child=("import signal,time,pathlib;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
               "pathlib.Path('child').touch();time.sleep(12);pathlib.Path('late').touch()")
        program=("import subprocess,sys,time;subprocess.Popen([sys.executable,'-I','-c',"+repr(child)+"],"
                 "env={},start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(12)")
        argv=self.approve(program,revokeProjects=True)
        self.assertEqual(self.submit("orphan",argv,receiptId=RECEIPT)[0]["status"],"running")
        mark=Path(ag.work_dir(self.state,"orphan"))/"src/child"
        deadline=time.monotonic()+3
        while not mark.exists() and time.monotonic()<deadline:
            time.sleep(.02)
        self.assertTrue(mark.exists())
        with subprocess.Popen([sys.executable,"-I","-c","import sys;sys.stdin.buffer.read(1)"],
                              stdin=subprocess.PIPE) as outside:
            self.assertEqual(self.control("orphan")[0]["reason"],"revocation_pending")
            time.sleep(.6)
            self.assertEqual(self.status("orphan",receiptId=RECEIPT)["reason"],"revocation_pending")
            self.assertEqual(ag.index(self.state,"active.json",[]),["orphan"])
            self.stop("orphan","revoked")
            self.assertIsNone(outside.poll())
            outside.communicate(b"x",timeout=3)
            self.assertEqual(outside.returncode,0)
