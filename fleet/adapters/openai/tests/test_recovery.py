"""Offline recovery, including lost responses and hostile/stale receipts."""
import copy
import subprocess
from unittest.mock import patch

from test_adapter import AdapterCase, CONFIG, UUID, ENV_ID, BOOT
from fleet_openai import codex, config, recovery
from fleet_openai.protocol import Outcome


class RecoveryTests(AdapterCase):
    def setUp(self):
        super().setUp()
        cfg = copy.deepcopy(CONFIG)
        cfg["targets"]["dev"].update(preserveState=True, archiveTask=True)
        self.cfg = cfg
        self.adapter.load_config = lambda: config.validate(cfg)
        self.created()
        self.rec = self.journal.get("op-1")
        self.key = "a" * 64
        self.line1 = (f'FLEET_STATE {self.rec["nonce"]} {BOOT} 1000 {ENV_ID} {self.key} '
                      '93 199 claude:1,codex:0,git:1')
        self.chrome.result = self.line1
        self.chrome.typed = ""
        self.fields = dict(externalId=UUID, environmentId=ENV_ID, requestId="r1")
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        render = self.chrome.render

        def page():
            box = '\n- textbox "Ask for follow-up changes" [ref=box]\n- button "Send" '
            return render() + box + ('[ref=submit]' if self.chrome.typed else '[disabled]')
        self.chrome.render = page
        call = self.chrome.call
        self.lose = False

        async def handler(tool, args):
            if tool == "browser_click" and args["target"] == "submit":
                self.chrome.sent += 1
                self.chrome.typed = ""
                if self.lose:
                    raise codex.BrowserError()
                self.chrome.result += "\n" + self.receipt()
            return await call(tool, args)
        self.chrome.call = handler

    def receipt(self):
        x = self.journal.get("op-1")["steps"][-1]
        if x["action"] == "clean":
            return f'FLEET_CLOSED {x["token"]} {self.key}'
        return f'FLEET_RESTORED {x["token"]} {BOOT} {ENV_ID} {self.key} 94 300 restarted'

    def test_require_new_receipt_and_dedupe(self):
        out = self.run_req("recover", **self.fields)
        self.assertEqual(out["reason"], "restarted")
        self.assertEqual(self.run_req("recover", **self.fields), out)
        self.assertTrue(self.run_req("verify", **self.fields)["verified"])
        self.chrome.result = self.line1
        self.assertEqual(self.run_req("verify", **self.fields)["status"], "blocked")
        self.assertEqual(self.chrome.sent, 2)

    def test_read_only_reconciliation(self):
        self.assertEqual(self.run_req("check_recovery", **self.fields)["status"], "uncertain")
        self.lose = True
        self.assertEqual(self.run_req("recover", **self.fields)["status"], "uncertain")
        self.assertEqual(self.run_req("recover", **dict(self.fields, requestId="r2"))["status"], "uncertain")
        self.assertEqual(self.run_req("recover", **self.fields)["status"], "uncertain")
        self.chrome.result += "\n" + self.receipt()
        self.assertEqual(self.run_req("check_recovery", **self.fields)["status"], "ok")
        self.assertEqual(self.chrome.sent, 2)

    def test_identity_checks(self):
        for field in [dict(environmentId="anotherEnv"), dict(port=19002), dict(target="other"),
                      dict(generation=2), dict(profile={})]:
            self.assertEqual(self.run_req("recover", **dict(self.fields, **field))["status"], "failed")
        self.chrome.running = True
        self.assertEqual(self.run_req("recover", **self.fields)["status"], "blocked")
        self.assertEqual(self.chrome.sent, 1)

    def test_reject_drift_and_conflicts(self):
        self.run_req("recover", **self.fields)
        step = self.journal.get("op-1")["steps"][0]
        record = self.receipt()
        for bad in [record.replace(BOOT, "e"*64), record.replace(ENV_ID, "anotherEnv"),
                    record.replace(self.key, "f"*64), record.replace("restarted", "alive"),
                    record + "\n" + record.replace("94 300", "95 300")]:
            with self.assertRaises(Outcome):
                recovery.result(self.rec, bad, step)
        alive = record.replace("restarted", "alive").replace("94 300", "93 199")
        self.assertEqual(recovery.result(self.rec, alive, step)["mode"], "alive")

    def test_stop_before_archive(self):
        with patch.object(codex, "archive_task", side_effect=codex.BrowserError()) as archive:
            for _ in range(2):
                out = self.run_req("destroy", **self.fields)
                self.assertEqual(out["reason"], "archive_not_ready")
                self.assertTrue(archive.call_args.args[1]["prep"]["closed"])
        self.assertEqual(self.chrome.sent, 2)
        self.assertEqual(self.run_req("recover", **dict(self.fields, requestId="r3"))["status"], "blocked")

    def test_shell_syntax(self):
        rec = self.journal.get("op-1")
        cfg = config.validate(self.cfg)
        for msg in [recovery.prepare(rec, cfg["targets"]["dev"]),
                    recovery.follow(rec, "f"*32, "recover"), recovery.follow(rec, "e"*32, "clean")]:
            src = msg.split("```bash\n")[1].split("```")[0]
            for k, v in (("LT", "<"), ("GT", ">"), ("AMP", "&")):
                src = src.replace("FLEET_" + k, v)
            subprocess.run(["bash", "-n"], input=src, text=True, check=True)

    def test_incompatible_config(self):
        for bad in [dict(sampleHTTP=True), dict(archiveTask=False), dict(preserveState=1)]:
            cfg = copy.deepcopy(self.cfg)
            cfg["targets"]["dev"].update(bad)
            with self.assertRaises(Outcome):
                config.validate(cfg)

    def test_virtualized_history_requires_previous_proof(self):
        original = self.chrome.render
        self.chrome.result = None

        def page():
            return (original() + '\n- region "Conversation"\n- button "Worked for 1m 9s" [ref=old]'
                    + ("\n- generic: Couldn't load messages" if not self.chrome.result else ""))
        self.chrome.render = page
        call = self.chrome.call

        async def handler(tool, args):
            if tool == "browser_press_key" and args["key"] == "PageUp":
                self.chrome.result = self.line1
            return await call(tool, args)
        self.chrome.call = handler
        self.assertEqual(self.run_req("recover", **self.fields)["reason"], "restarted")
        self.assertEqual(self.chrome.sent, 2)
        self.assertEqual(self.chrome.tools().count("browser_press_key"), 1)

    def test_interrupted_run_needs_explicit_opt_in(self):
        def pending():
            x = self.journal.get("op-1")["steps"][-1]
            return f'FLEET_PENDING {x["token"]} {self.key}'
        receipt = self.receipt
        self.receipt = pending
        for action in ("recover", "recover", "verify"):
            self.assertEqual(self.run_req(action, **self.fields)["reason"], "interrupted_run")
        self.assertEqual(self.chrome.sent, 2)
        self.receipt = receipt
        self.cfg["targets"]["dev"]["resumeInterrupted"] = True
        self.assertEqual(self.run_req("recover", **dict(self.fields, requestId="r2"))["reason"], "restarted")
        self.assertIn("recover-interrupted", [a["text"] for k, a in self.chrome.calls if k == "browser_type"][-1])
        self.assertTrue(self.run_req("verify", **self.fields)["verified"])
