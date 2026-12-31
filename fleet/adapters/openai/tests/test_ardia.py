"""No browser. A new adapter process can inspect a sent terminal, never resend it."""
import copy
import hashlib
import shutil
import subprocess
import unittest

from test_adapter import AdapterCase, CONFIG, UUID, ENV_ID, request
from fleet_openai import ardia, ardia_scripts, config, protocol, tasks


class ArdiaTests(AdapterCase):
    def setUp(self):
        super().setUp()
        cfg = copy.deepcopy(CONFIG)
        self.chrome.location = "Fleet RC97 T3 Lab"
        cfg["targets"]["dev"].update(environment=self.chrome.location, archiveTask=True,
                                      sampleHTTP=True, firstTask="git-roundtrip-v1")
        self.adapter.load_config = self.config = lambda: config.validate(cfg)
        # Bind to a normal single turn with a synthetic Git challenge.
        self.created()
        self.rec = rec = self.journal.get("op-1")
        self.nonce = rec["nonce"]
        tgt = self.config()["targets"]["dev"]
        body = ardia.profile.script(nonce=self.nonce, name=rec["name"], generation=1,
                                    port=rec["args"]["port"], t3_path=tgt["t3Path"], t3_version=tgt["t3Version"],
                                    profile=rec["profile"], sample=True, first_task=rec["firstTask"]).encode()
        self.binding = dict(nonce=self.nonce, environment=self.chrome.location, profile=cfg["operator"] + "\nPro",
                            message=self.nonce+" Script SHA256 "+hashlib.sha256(body).hexdigest(),
                            model="GPT-6 Luna Light", maxTurns=1, maxExtraCents=0,
                            task=ardia.codex.task_url(UUID))
        self.observed = dict(self.binding, finished=True, control=False)
        self.seed = hashlib.sha256(ardia.canonical(self.binding)+body).digest()
        blob = tasks.blob(rec["nonce"], rec["name"], 1)
        self.raw = (self.line()+" window=1800000000000-1800000010000 task=git-roundtrip-v1:"+blob).encode()
        self.dispatches = []
        self.req = protocol.parse(request("bootstrap", externalId=UUID))
        self.restart()
        self.adapter.arm(self.req, self.binding, self.observed)

    def evaluate(self, source):
        if source.endswith(ardia_scripts.EMPTY):
            return True
        self.assertTrue(source.endswith(ardia_scripts.VIDEO))
        data = (len(self.raw).to_bytes(2, "big")+self.raw+hashlib.sha256(self.seed+self.raw).digest()).ljust(432, b"\0")
        return format(int.from_bytes(data, "big"), "03456b")

    def restart(self):
        self.adapter = ardia.ArdiaAdapter(load_config=self.config, journal=self.journal, log=lambda *_: None,
                                          evaluate=self.evaluate, close_terminal=lambda *_: None,
                                          submit=lambda b, body, seed: self.dispatches.append(seed))

    def test_receipt_twice(self):
        self.restart()
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        self.restart()
        self.assertTrue(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["verified"])
        self.assertEqual(self.dispatches, [self.seed])
        self.assertEqual(self.adapter.desktop.get("op-1")["phase"], "closed")

    def test_lost_sender_acknowledgement(self):
        def dropped(b, body, seed):
            self.dispatches.append(seed)
            raise TimeoutError
        self.adapter.submit = dropped
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "uncertain")
        self.restart()
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        self.assertEqual(self.dispatches, [self.seed])

    def test_compressed_frame_can_be_read_again_without_submission(self):
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        self.restart()
        samples = iter([None, self.evaluate(ardia_scripts.VIDEO)])
        self.adapter.evaluate = lambda _: next(samples)
        self.assertTrue(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["verified"])
        self.assertEqual(self.dispatches, [self.seed])

    def test_missing_frame_does_not_close_or_submit_again(self):
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        self.restart()
        calls = []
        self.adapter.evaluate = lambda source: calls.append(source)
        self.adapter.close_terminal = lambda *_: self.fail("closed without a second receipt")
        self.assertEqual(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["reason"], "result_not_visible")
        self.assertEqual(len(calls), 4)
        self.assertEqual(self.adapter.desktop.get("op-1")["phase"], "observed")
        self.assertEqual(self.dispatches, [self.seed])

    def test_corrupt_second_receipt_is_not_retried(self):
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        self.restart()
        samples = iter(["0" * 3456, self.evaluate(ardia_scripts.VIDEO)])
        self.adapter.evaluate = lambda _: next(samples)
        self.assertEqual(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["reason"], "result_mismatch")
        self.assertEqual(len(list(samples)), 1)
        self.assertEqual(self.dispatches, [self.seed])

    def test_wrong_operation(self):
        self.assertEqual(self.run_req("bootstrap", externalId=UUID, requestId="different")["reason"], "request_conflict")
        self.assertEqual(self.run_req("observe", externalId=UUID)["status"], "blocked")
        self.assertFalse(self.dispatches)

    def test_occupied_prompt(self):
        self.adapter.evaluate = lambda _: False
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["reason"], "terminal_unconfirmed")
        self.assertFalse(self.dispatches)

    def test_corruption(self):
        self.seed = b"wrong seed"
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["reason"], "result_mismatch")
        self.restart()
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["reason"], "result_mismatch")
        self.assertEqual(len(self.dispatches), 1)

    def test_binding_changes(self):
        cfg = self.config()
        for k in ("nonce", "task", "profile", "environment", "model", "message", "maxTurns"):
            with self.assertRaises(protocol.Outcome):
                self.adapter.validate(cfg, cfg["targets"]["dev"], self.rec, dict(self.binding, **{k:"changed"}), self.observed)

    def test_incomplete_reset(self):
        observed = [dict(expected="location", acknowledged=False), dict(expected="base", acknowledged=True),
                    dict(expected="chat", acknowledged=True)]
        for i, step in enumerate(("model", "location", "base", "chat")):
            ardia.validate_reset(dict(start=step, trace=observed[i:]))
        for report in (None, {}, dict(start="model", trace=observed[2:]),
                       dict(start="location", trace=observed), dict(start="chat", trace=[], extra=True),
                       dict(start="base", trace=[dict(expected="chat", acknowledged=1)]),
                       dict(start="base", trace=[dict(expected="chat", acknowledged=False, extra=True)])):
            with self.subTest(report=report), self.assertRaises(protocol.Outcome):
                ardia.validate_reset(report)

    def test_only_a_proven_close_can_authorise_archive(self):
        req = protocol.parse(request("destroy", externalId=UUID, environmentId=ENV_ID, requestId="cleanup"))
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        with self.assertRaises(protocol.Outcome):
            self.adapter.closed_terminal(req)
        self.assertTrue(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["verified"])
        rec, row = self.adapter.closed_terminal(req)
        self.assertEqual(row["closeProof"], ardia.close_proof(row))
        self.assertNotIn("archive", rec)
        for change in (dict(phase="closing"), dict(first="1"*864), dict(closeProof="0"*64),
                       dict(bootstrap=dict(row["bootstrap"], requestId="different"))):
            self.adapter.desktop.put(dict(row, **change))
            with self.subTest(fields=sorted(change)), self.assertRaises(protocol.Outcome):
                self.adapter.closed_terminal(req)
        self.assertEqual(self.dispatches, [self.seed])

    @unittest.skipUnless(shutil.which("node"), "node unavailable")
    def test_scripts_parse(self):
        for js in (ardia_scripts.LIVE+ardia_scripts.EMPTY, ardia_scripts.LIVE+ardia_scripts.VIDEO, ardia_scripts.RESTORE):
            subprocess.run(["node", "-e", "new (Object.getPrototypeOf(async()=>{}).constructor)(require('fs').readFileSync(0,'utf-8'))"],
                           input=js.encode(), check=True, timeout=4)
