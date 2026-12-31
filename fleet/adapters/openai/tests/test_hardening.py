"""Offline hardening: pinned image CLI, explicit guest refusals, cleanup reconciliation,
concurrency and failure. No network, browser or real session."""
import copy
import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_adapter import AdapterCase, CONFIG, PROFILE, UUID, ENV_ID, BOOT, FakeChrome, request
from fleet_openai import codex, config, profile as profiles, protocol, recovery
from test_adapter import Adapter, main
from fleet_openai.protocol import Outcome
from fleet_openai.state import Journal

SHA = "7b118578537b0c050d412a42c747258c8a7cfb8285595e9d0cd5b206f2c2a02e"
DIGEST = "sha256:551048dbecdc4435de065a54bc255395a53c40c43fa7e4d9700ddff31e3a3e40"
CLI = {"fleetPath": "/workspace/.lab-tools/bin/fleet", "fleetSha256": SHA, "fleetProfile": DIGEST}
NEWBOOT = "cd" * 32


def bash_ok(src):
    for k, v in (("LT", "<"), ("GT", ">"), ("AMP", "&")):
        src = src.replace("FLEET_" + k, v)
    subprocess.run(["bash", "-n"], input=src, text=True, check=True)


def block(message):
    return message.split("```bash\n", 1)[1].rsplit("```", 1)[0]


class CliConfigTests(unittest.TestCase):
    def target(self, **extra):
        cfg = copy.deepcopy(CONFIG)
        cfg["targets"]["dev"].update(extra)
        return config.validate(cfg)["targets"]["dev"]

    def test_pinned_cli_is_all_or_nothing(self):
        self.assertIsNone(self.target()["cli"])
        self.assertEqual(self.target(**CLI)["cli"],
                         {"path": CLI["fleetPath"], "sha256": SHA, "profile": DIGEST})
        for bad in [{"fleetPath": CLI["fleetPath"]}, dict(CLI, fleetSha256="ab"),
                    dict(CLI, fleetProfile=SHA), dict(CLI, fleetPath="relative/fleet"),
                    dict(CLI, fleetPath="/workspace/../etc/fleet"), dict(CLI, fleetPath="/a b"),
                    dict(CLI, fleetSha256=SHA.upper())]:
            with self.assertRaises(Outcome) as ctx:
                self.target(**bad)
            self.assertEqual(ctx.exception.reason, "config_invalid")

    def test_earlier_lab_tooling_stays_refused(self):
        for path in ("/workspace/t3-mesh/fleet", "/workspace/p02/fleet"):
            with self.assertRaises(Outcome) as ctx:
                self.target(**dict(CLI, fleetPath=path))
            self.assertEqual(ctx.exception.reason, "lab_environment")


class CliPreparationTests(unittest.TestCase):
    kw = dict(nonce="a" * 32, name="worker-1", generation=1, port=18900, t3_path="/usr/local/bin/t3",
              t3_version="0.1.16", profile=profiles.normalize(PROFILE))
    cli = {"path": CLI["fleetPath"], "sha256": SHA, "profile": DIGEST}

    def test_script_checks_executable_then_envelope(self):
        body = profiles.script(**self.kw, cli=self.cli)
        bash_ok(body)
        self.assertIn(f"echo '{SHA}  {CLI['fleetPath']}' | sha256sum --check --status -", body)
        self.assertIn(f"{CLI['fleetPath']} profile show default --json", body)
        self.assertIn(DIGEST, body)
        # The executable runs only after its digest matched.
        self.assertLess(body.index("sha256sum --check"), body.index("profile show default"))
        self.assertIn("pinned SHA-256", profiles.prompt(body))
        self.assertNotIn("profile show", profiles.script(**self.kw))

    def test_receipt_must_report_cli(self):
        prof = self.kw["profile"]
        line = f"FLEET_PREP {'a' * 32} {BOOT} 1000 t3=1 env={ENV_ID} tools=claude:1,codex:0,git:1"
        self.assertIsNotNone(profiles.result(line, "a" * 32, prof))
        with self.assertRaises(Outcome):
            profiles.result(line, "a" * 32, prof, cli=True)
        prep = profiles.result(line.replace("tools=", "tools=fleet:0,"), "a" * 32, prof, cli=True)
        with self.assertRaises(Outcome) as ctx:
            profiles.evaluate(prep, prof, cli=True)
        self.assertEqual(ctx.exception.reason, "fleet_cli_missing")
        prep = profiles.result(line.replace("tools=", "tools=fleet:1,"), "a" * 32, prof, cli=True)
        profiles.evaluate(prep, prof, cli=True)


class CliLifecycleTests(AdapterCase):
    def setUp(self):
        super().setUp()
        self.cfg = copy.deepcopy(CONFIG)
        self.cfg["targets"]["dev"].update(CLI)
        self.adapter.load_config = lambda: config.validate(self.cfg)

    def test_create_bootstrap_verify_with_cli(self):
        self.created()
        self.assertIn("profile show default --json", self.chrome.typed)
        self.assertEqual(self.journal.get("op-1")["cli"]["sha256"], SHA)
        self.chrome.result = self.line(tools="claude:1,codex:0,fleet:1,git:1")
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["reason"], "prepared")
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertTrue(out["verified"])

    def test_missing_cli_is_not_ready(self):
        self.created()
        self.chrome.result = self.line(tools="claude:1,codex:0,fleet:0,git:1")
        self.run_req("bootstrap", externalId=UUID)
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "fleet_cli_missing"))

    def test_changed_pin_is_refused(self):
        self.chrome.navigate = False
        self.assertEqual(self.run_req("create")["status"], "uncertain")
        self.cfg["targets"]["dev"]["fleetSha256"] = "0" * 64
        out = self.run_req("create", externalId=UUID)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "target_changed"))
        self.assertEqual(self.chrome.sent, 1)

    def test_changed_pin_blocks_verify(self):
        self.created()
        self.chrome.result = self.line(tools="claude:1,codex:0,fleet:1,git:1")
        self.run_req("bootstrap", externalId=UUID)
        del self.cfg["targets"]["dev"]["fleetPath"], self.cfg["targets"]["dev"]["fleetSha256"]
        del self.cfg["targets"]["dev"]["fleetProfile"]
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("failed", "target_changed"))


class GuestFaultTests(AdapterCase):
    """Follow-up receipts beyond restored/closed. All are explicit and pre-effect in the guest."""

    def setUp(self):
        super().setUp()
        cfg = copy.deepcopy(CONFIG)
        cfg["targets"]["dev"].update(preserveState=True, archiveTask=True)
        self.cfg = cfg
        self.adapter.load_config = lambda: config.validate(cfg)
        self.created()
        rec = self.journal.get("op-1")
        self.key = "a" * 64
        self.chrome.result = (f'FLEET_STATE {rec["nonce"]} {BOOT} 1000 {ENV_ID} {self.key} '
                              '93 199 claude:1,codex:0,git:1')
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
        self.reply = None

        async def handler(tool, args):
            if tool == "browser_click" and args["target"] == "submit":
                self.chrome.sent += 1
                self.chrome.typed = ""
                step = self.journal.get("op-1")["steps"][-1]
                if self.lose:
                    raise codex.BrowserError()
                self.chrome.result += "\n" + self.reply(step)
            return await call(tool, args)
        self.chrome.call = handler

    def restored(self, step):
        return f'FLEET_RESTORED {step["token"]} {BOOT} {ENV_ID} {self.key} 94 300 restarted'

    def closed(self, step):
        return f'FLEET_CLOSED {step["token"]} {self.key}'

    def recover(self, **kw):
        out = self.run_req("recover", **dict(self.fields, **kw))
        return out["status"], out.get("reason")

    def test_lost_workspace_with_free_port(self):
        self.reply = lambda s: f'FLEET_GONE {s["token"]} {BOOT} closed'
        self.assertEqual(self.recover(), ("failed", "state_lost"))
        self.assertEqual(self.recover(), ("failed", "state_lost"))  # replay, no resend
        self.assertEqual(self.chrome.sent, 2)
        # The free port proves nothing listens. Destroy goes straight to the archive.
        self.assertEqual(self.recover(requestId="r2"), ("blocked", "task_closed"))
        out = self.run_req("verify", **self.fields)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "task_closed"))
        with patch.object(codex, "archive_task", side_effect=codex.BrowserError()):
            out = self.run_req("destroy", **dict(self.fields, requestId="d1"))
        self.assertEqual(out["reason"], "archive_not_ready")
        self.assertEqual(self.chrome.sent, 2)

    def test_lost_workspace_with_busy_port(self):
        self.reply = lambda s: f'FLEET_GONE {s["token"]} {BOOT} open'
        self.assertEqual(self.recover(), ("failed", "state_lost"))
        # A later recovery cannot change a lost directory and sends nothing.
        self.assertEqual(self.recover(requestId="r2"), ("failed", "state_lost"))
        self.assertEqual(self.chrome.sent, 2)
        with patch.object(codex, "archive_task", side_effect=lambda page, rec, parse, mark: mark()) as archive:
            out = self.run_req("destroy", **dict(self.fields, requestId="d1"))
            self.assertEqual((out["status"], out["reason"]), ("blocked", "port_in_use"))
            archive.assert_not_called()
        self.assertEqual(self.chrome.sent, 3)

    def test_reboot_blocks_recovery_but_allows_cleanup(self):
        self.reply = lambda s: f'FLEET_REBOOTED {s["token"]} {self.key} {NEWBOOT}'
        self.assertEqual(self.recover(), ("blocked", "boot_changed"))
        out = self.run_req("verify", **self.fields)
        self.assertEqual((out["status"], out["reason"], out["bootId"]), ("blocked", "boot_changed", BOOT))
        self.assertEqual(self.recover(requestId="r2"), ("blocked", "boot_changed"))
        self.assertEqual(self.chrome.sent, 2)
        self.reply = self.closed
        with patch.object(codex, "archive_task", side_effect=lambda page, rec, parse, mark: mark()) as archive:
            out = self.run_req("destroy", **dict(self.fields, requestId="d1"))
        self.assertEqual(out["reason"], "archived")
        self.assertTrue(archive.call_args.args[1]["prep"]["closed"])
        self.assertFalse(out.get("verified", False))  # physical release is never claimed

    def test_reboot_receipt_must_match_identity(self):
        self.run_req("recover", **self.fields)
        rec = self.journal.get("op-1")
        step = dict(rec["steps"][-1], before=rec["steps"][-1]["before"])
        for bad in [f'FLEET_REBOOTED {step["token"]} {"f" * 64} {NEWBOOT}',
                    f'FLEET_REBOOTED {step["token"]} {self.key} {BOOT}']:
            with self.assertRaises(Outcome):
                recovery.result(rec, bad, step)

    def test_transient_refusal_allows_retry(self):
        self.reply = lambda s: f'FLEET_REFUSED {s["token"]} port'
        self.assertEqual(self.recover(), ("blocked", "port_in_use"))
        self.reply = lambda s: f'FLEET_REFUSED {s["token"]} workspace'
        self.assertEqual(self.recover(requestId="r2"), ("blocked", "workspace_unreadable"))
        # An earlier transient fault does not hide the next receipt.
        self.reply = lambda s: f'FLEET_PENDING {s["token"]} {self.key}'
        self.assertEqual(self.recover(requestId="r3"), ("blocked", "interrupted_run"))
        self.reply = self.restored
        self.assertEqual(self.recover(requestId="r4"), ("ok", "restarted"))
        self.assertTrue(self.run_req("verify", **self.fields)["verified"])
        self.assertEqual(self.chrome.sent, 5)

    def test_identity_refusal_is_final(self):
        self.reply = lambda s: f'FLEET_REFUSED {s["token"]} identity'
        self.assertEqual(self.recover(), ("failed", "identity_mismatch"))
        self.assertEqual(self.recover(requestId="r2"), ("failed", "identity_mismatch"))
        self.assertEqual(self.chrome.sent, 2)

    def test_conflicting_receipts_stay_uncertain(self):
        self.reply = lambda s: self.restored(s) + f'\nFLEET_GONE {s["token"]} {BOOT} closed'
        self.assertEqual(self.recover(), ("uncertain", "followup_unconfirmed"))
        self.assertNotIn("after", self.journal.get("op-1")["steps"][-1])

    def test_lost_cleanup_reply_is_reconciled_read_only(self):
        self.reply = self.closed
        self.lose = True
        destroy = dict(self.fields, requestId="d1")
        with patch.object(codex, "archive_task", side_effect=lambda page, rec, parse, mark: mark()) as archive:
            self.assertEqual(self.run_req("destroy", **destroy)["status"], "uncertain")
            archive.assert_not_called()
        # The coordinator retries a pending destroy as check_archive with the same ID.
        out = self.run_req("check_archive", **destroy)
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "archive_unconfirmed"))
        self.assertEqual(self.chrome.sent, 2)
        self.chrome.result += "\n" + self.closed(self.journal.get("op-1")["steps"][-1])
        out = self.run_req("check_archive", **destroy)
        self.assertEqual(out["reason"], "archive_unconfirmed")
        self.assertTrue(self.journal.get("op-1")["prep"]["closed"])
        with patch.object(codex, "archive_task", side_effect=lambda page, rec, parse, mark: mark()) as archive:
            self.assertEqual(self.run_req("destroy", **dict(destroy, requestId="d2"))["reason"], "archived")
        self.assertEqual(self.chrome.sent, 2)

    def test_follow_shell_detects_missing_workspace(self):
        rec = self.journal.get("op-1")
        for action in ("recover", "clean"):
            src = block(recovery.follow(rec, "f" * 32, action))
            bash_ok(src)
            self.assertIn('echo "FLEET_GONE ' + "f" * 32 + ' $boot $port"', src.replace("FLEET_GT", ">"))
            self.assertLess(src.index("FLEET_GONE"), src.index('cd "$base"'))
        # The prompt itself never satisfies a receipt.
        step = {"token": "f" * 32, "before": rec["prep"], "action": "recover", "id": "x"}
        self.assertIsNone(recovery.result(rec, recovery.follow(rec, "f" * 32, "recover"), step))

    def test_guest_compiles(self):
        compile(recovery.GUEST, "guest.py", "exec")
        for line in ('"FLEET_REFUSED", token, "identity"', '"FLEET_REBOOTED", token, key, boot',
                     '"FLEET_REFUSED", token, "port"', '"FLEET_REFUSED", token, "workspace"'):
            self.assertIn(line, recovery.GUEST)


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(__import__("tempfile").TemporaryDirectory()))
        self.root = self.tmp / "state"

    def adapter(self, chrome, wait=30):
        return Adapter(load_config=lambda: config.validate(CONFIG), journal=Journal(self.root, wait=wait),
                       browser=chrome.browser, log=lambda *a: None)

    def slow(self, chrome, delay=0.2):
        call = chrome.call

        async def handler(tool, args):
            if tool == "browser_click":
                time.sleep(delay)  # hold the lock while "sending"
            return await call(tool, args)
        chrome.call = handler

    def race(self, payloads):
        chromes = [FakeChrome() for _ in payloads]
        for c in chromes:
            self.slow(c)
        out = [None] * len(payloads)

        def run(i):
            out[i] = json.loads(main(payloads[i], self.adapter(chromes[i])))
        threads = [threading.Thread(target=run, args=(i,)) for i in range(len(payloads))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return out, sum(c.sent for c in chromes)

    def test_one_generation_one_send(self):
        out, sent = self.race([request("create", requestId=f"op-{i}") for i in range(4)])
        self.assertEqual(sent, 1)
        self.assertEqual(sorted(o["status"] for o in out), ["failed"] * 3 + ["ok"])
        self.assertEqual({o.get("reason") for o in out if o["status"] == "failed"}, {"generation_exists"})

    def test_same_request_converges(self):
        out, sent = self.race([request("create")] * 3)
        self.assertEqual(sent, 1)
        self.assertEqual(out, [{"version": 1, "status": "ok", "externalId": UUID}] * 3)

    def test_busy_journal_blocks_before_any_effect(self):
        chrome = FakeChrome()
        holder = Journal(self.root)
        with holder.lock():
            out = json.loads(main(request("create"), self.adapter(chrome, wait=0.1)))
        self.assertEqual((out["status"], out["reason"]), ("blocked", "journal_busy"))
        self.assertEqual(chrome.calls, [])
        self.assertIsNone(holder.get("op-1"))
        out = json.loads(main(request("create"), self.adapter(chrome)))
        self.assertEqual(out["status"], "ok")

    def test_crash_after_send_never_resends(self):
        chrome = FakeChrome()
        adapter = self.adapter(chrome)
        put = adapter.journal.put

        def flaky(rec):
            if rec.get("phase") == "created":
                raise OSError("disk full")
            put(rec)
        with patch.object(adapter.journal, "put", side_effect=flaky):
            out = json.loads(main(request("create"), adapter))
        self.assertEqual((out["status"], out["reason"], out["externalId"]), ("uncertain", "create_unrecorded", UUID))
        out = json.loads(main(request("create"), adapter))
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "create_unconfirmed"))
        self.assertEqual(json.loads(main(request("lookup"), adapter))["status"], "uncertain")
        # Reconciliation with the observed UUID requires the nonce on the page.
        chrome.typed = adapter.journal.get("op-1")["nonce"]
        out = json.loads(main(request("create", externalId=UUID), adapter))
        self.assertEqual(out, {"version": 1, "status": "ok", "externalId": UUID})
        self.assertEqual(chrome.sent, 1)


class GoWireTests(AdapterCase):
    """Requests shaped like internal/control/driver.go wire()."""

    def go(self, action, **kw):
        prof = dict(PROFILE, scope="", peers="", cpa="", transport="")
        base = {"version": 1, "action": action, "requestId": "step-1", "name": "worker-1", "generation": 1,
                "provider": "openai", "externalId": kw.pop("externalId", ""), "environmentId": kw.pop("environmentId", ""),
                "port": 18900, "target": "dev", "profile": prof}
        base.update(kw)
        return json.loads(main(json.dumps(base), self.adapter))

    def test_go_shaped_lifecycle(self):
        out = self.go("create")
        self.assertEqual(out["status"], "ok")
        rec = self.journal.get("step-1")
        self.chrome.result = (f"FLEET_PREP {rec['nonce']} {BOOT} 1000 t3=1 env={ENV_ID} "
                              "tools=claude:1,codex:0,git:1 startup=120,260")
        self.assertEqual(self.go("bootstrap", externalId=UUID)["bootId"], BOOT)
        out = self.go("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["verified"], out["environmentId"]), (True, ENV_ID))
        self.assertEqual(self.go("lookup")["externalId"], UUID)
        # Go sends agentHomeSync and revision. This adapter neither syncs nor claims them.
        out = self.go("verify", externalId=UUID, environmentId=ENV_ID,
                      profile=dict(PROFILE, agentHomeSync=True, scope="", peers="", cpa="", transport=""))
        self.assertEqual(out["status"], "failed")  # profile changed against the record

    def test_reasons_fit_both_contracts(self):
        reasons = set(recovery.FAULTS) | set(recovery.REFUSALS.values()) | {
            "journal_busy", "fleet_cli_missing", "cleanup_unconfirmed", "target_changed"}
        for r in reasons:
            self.assertRegex(r, protocol.REASON.pattern)
            self.assertLessEqual(len(r), 48)


if __name__ == "__main__":
    unittest.main()
