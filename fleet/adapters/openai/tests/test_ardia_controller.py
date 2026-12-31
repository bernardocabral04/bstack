"""No browser, user profile or network. Exercise a fresh controller on every action."""
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_adapter import UUID
from fleet_openai import ardia_access as access, ardia_browser, ardia_controller as ctl, ardia_local as local
from fleet_openai import ardia_scripts as js, ardia_ui as ui, cloudcli, codex, eligibility_prices, protocol
from fleet_openai.adapter import Adapter
from fleet_openai.ardia import canonical
from fleet_openai.state import Journal

ENV = "test_12345"
URL = codex.task_url(UUID)
REVIEW = dict(profile="Test User\nPro", accountId="acct_synthetic123", projectId="asenvcfg_synthetic012")
RESET = dict(start="base", trace=[dict(expected="chat", acknowledged=False)])
PRICES = [[name, "2.5", "0.25", "12.5"] for name in local.CATALOGUE]
SCRIPTS = dict(review=ui.REVIEW, prices=ui.PRICES, select=ui.PREPARE, quota=ui.ALLOWANCE, draft=ui.DRAFT,
               send=ui.SEND, identify=ui.IDENTIFY, wait=ui.WAIT, attach=ui.ATTACH, empty=js.LIVE + js.EMPTY,
               loader=ui.LOADER, submit=ui.SUBMIT, video=js.LIVE + js.VIDEO, exit=ui.EXIT, returned=ui.CLOSE,
               archive=ui.ARCHIVE, history=ui.HISTORY, restore=js.RESTORE, reset=ui.RESET_UNUSED)


def wire(action, **changes):
    a = {"lookup": "create", "check_attachment": "bootstrap", "check_bootstrap": "bootstrap",
         "continue_bootstrap": "bootstrap", "continue_wait": "bootstrap",
         "check_archive": "destroy"}.get(action, action)
    token = access.ACTIONS[action] + "-" + access.sha(a.encode())
    req = dict(version=1, provider="openai", action=action, requestId=token,
               name="cloud-abcdef123456", generation=1, port=18999, profile=access.PROFILE,
               externalId=UUID if a not in ("preflight", "create") else "",
               environmentId=ENV if a in ("verify", "destroy") else "")
    return canonical(dict(req, **changes))


class Installed(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        home = self.home = Path(area.name).resolve()
        launcher = self.browser = home / access.BROWSER
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"fixture")
        launcher.chmod(0o700)
        self.root = home / ".local/state/fleet/openai"
        self.cfg = home / ".config/fleet/openai-ardia.json"
        self.cfg.parent.mkdir(parents=True)
        self.config = dict(version=1, profile="profile", groupId="g-abc", groupTitle="Fleet", anchorTabId="anchor",
                           modelLabel=access.MODEL, target=dict(access.TARGET), browserSha256=access.sha(b"fixture"),
                           accountRef=cloudcli.reference("acct", REVIEW["accountId"]),
                           projectRef=cloudcli.reference("proj", REVIEW["projectId"]))
        self.cfg.write_bytes(canonical(self.config))
        self.cfg.chmod(0o600)
        pilot = home / "pilot.yaml"
        pilot.write_text("test")
        pilot.chmod(0o600)
        self.policy = self.cfg.with_name("policy.json")
        caps = ["tool:git", "t3", access.TASK, "ardia-check-bootstrap-v1", "ardia-check-archive-v1",
                access.TRANSPORT, "ardia-config-sha256:" + access.sha(self.cfg.read_bytes()),
                "account:" + self.config["accountRef"], "project:" + self.config["projectRef"]]
        driver = dict(mode="automatic", limit=1, costCents=0, sha256=access.package_digest(),
                      path=str(access.LAUNCHER), supports=caps)
        self.rule = dict(version=1, budgetCents=0, providers=dict(openai=driver),
                         profiles={"openai-task": access.PROFILE_DIGEST},
                         cloudPool=dict(profile="openai-task", file=str(pilot), provision="openai", commands=[[access.TASK]]))
        self.policy.write_bytes(canonical(self.rule))
        self.policy.chmod(0o600)
        self.events = []
        self.failure = None
        self.faults = {}
        self.open = self.joined = False
        reader = patch.object(eligibility_prices, "read_table",
                              side_effect=lambda: self.event("quote", eligibility_prices.catalogue(PRICES)))
        self.quote = reader.start()
        self.addCleanup(reader.stop)
        for mock in (patch.dict(os.environ, {"HOME": str(home)}), patch.object(sys, "platform", "darwin"),
                     patch.object(ardia_browser.subprocess, "run", self.replay), patch.object(local.time, "sleep")):
            mock.start()
            self.addCleanup(mock.stop)

    def state(self, name=""):
        return Journal(self.root / name).get(json.loads(wire("create"))["requestId"])

    def update(self, name="", **fields):
        Journal(self.root / name).put(dict(self.state(name), **fields))

    def event(self, name, value=None):
        self.events.append(name)
        if name == self.failure:
            raise subprocess.TimeoutExpired(name, 1)
        return self.faults.get(name, value)

    def frame(self):
        row, rec = self.state("ardia"), self.state()
        self.assertIn(row["phase"], ("sending", "observed"))
        text = f"fleet git-roundtrip-v1 nonce={rec['nonce']} name={rec['name']} generation=1\n".encode()
        blob = hashlib.sha1(f"blob {len(text)}\0".encode()+text).hexdigest()
        raw = (f"FLEET_PREP {rec['nonce']} " + "a"*64 + " 1000 t3=1 env=test_12345 tools=git:1"
               " startup=101,200 window=1800000000000-1800000010000 task=git-roundtrip-v1:"+blob).encode()
        seed = hashlib.sha256(canonical(row["binding"]) + local.body(rec)).digest()
        data = (len(raw).to_bytes(2, "big")+raw+hashlib.sha256(seed+raw).digest()).ljust(432, b"\0")
        return format(int.from_bytes(data, "big"), "03456b")

    def script(self, raw):
        line, source = raw.decode().split("\n", 1)
        data = {}
        if source.startswith("const data="):
            arg, source = source.split("\n", 1)
            data = json.loads(arg[len("const data="):-1])
        name, = [name for name, script in SCRIPTS.items() if source == script]
        rec = self.state()
        if name in ("review", "prices"):
            self.assertEqual(line, "const bound={};")
            return self.event(name, REVIEW if name == "review" else PRICES)
        binding = local.bound(rec, "Test User")
        self.assertEqual(line, "const bound=" + canonical(binding).decode() + ";")
        seen = dict(task=URL, nonce=rec["nonce"], environment=access.TARGET["environment"], model=access.MODEL,
                    ready=True, finished=True, desktop=True, control=False, videos=0)
        expected = {"select": 62, "quota": 61, "send": seen, "identify": seen, "wait": seen,
                    "returned": seen, "restore": RESET, "reset": RESET}
        if name in ("send", "draft", "identify"):
            self.assertEqual(rec["phase"], "drafting" if name == "draft" else "sending")
        if name in ("send", "draft"):
            self.assertEqual(list(data), ["observedMs"])
            self.assertIs(type(data["observedMs"]), int)
            self.assertGreater(data["observedMs"], 0)
        if name == "identify":
            self.assertEqual(data, {})
        if name in ("loader", "submit"):
            self.assertEqual(self.state("ardia")["phase"], "sending")
            if name == "loader":
                self.assertIn("env -i /usr/bin/python3 -IB", data["command"])
            else:
                self.assertTrue(all(0 < len(line) <= 3600 and bytes.fromhex(line) for line in data["lines"]))
        if name == "video":
            expected["video"] = self.frame()
        if name in ("exit", "returned"):
            self.assertEqual(self.state("ardia")["phase"], "closing")
        if name == "archive":
            self.assertEqual(rec["archive"], "sending")
            self.assertRegex(rec["archiveProof"], r"^[a-f0-9]{64}$")
        if name == "restore":
            self.assertEqual(rec["archive"], "done")
            self.assertEqual(self.state("ardia")["phase"], "restoring")
        return self.event(name, expected.get(name, True))

    def replay(self, command, **kw):
        self.assertEqual(command[0], self.browser)
        self.assertEqual(kw["env"]["MAC_BROWSER_GROUPS"], "0")
        self.assertNotIn("CPA_POOL_KEY", kw["env"])
        self.assertTrue(0 < kw["timeout"] <= 325)
        args = command[1:]
        if args == ["--version"]:
            return subprocess.CompletedProcess(command, 0, self.event("version", b"Ardia 1.0"))
        if args == ["groups", "--json"]:
            obj = self.event("groups", [dict(id="g-abc", profile="profile", window="win", pinned=False,
                             name="Fleet", tabs=["anchor"] + (["tab"] if self.joined else []))])
        elif args == ["tabs", "--flat", "--json"]:
            anchor = dict(id="anchor", profile="profile", window="win", pinned=False, group="g-abc")
            obj = self.event("tabs", [anchor] + ([dict(anchor, id="tab", group="g-abc" if self.joined else "")]
                                                if self.open else []))
        elif args == ["tabs", "move", "tab", "--group", "g-abc", "--json"]:
            self.joined = True
            obj = self.event("join", {"ok": True})
        else:
            label = local.label(self.state())
            self.assertEqual(args[:3], ["--session", label, "browse"])
            if args[3:5] == ["tab", "list"]:
                owner = "agent-" + access.sha((socket.gethostname() + "\0\0" + label).encode())[:24]
                value = self.event("owned", dict(tabs=[dict(openedBySession=True, openedBy=owner, appTabId="tab")]))
            elif args[3] == "open":
                self.assertEqual(args[4:], ["https://chatgpt.com/", "--profile", "profile", "--no-changes", "--json"])
                self.assertEqual(self.state()["phase"], "intent")
                self.assertFalse(self.open)
                self.open = True
                value = self.event("open")
            elif args[3] == "close":
                self.assertTrue(self.open)
                self.open = self.joined = False
                value = self.event("close")
            else:
                self.assertEqual(args[3:6], ["script", "--json", "--timeout"])
                self.assertTrue(self.open and self.joined)
                value = dict(value=self.script(kw["input"]))
            obj = dict(success=True, data=value)
        return subprocess.CompletedProcess(command, 0, canonical(obj))

    def act(self, action, status="ok", reason=None, **changes):
        reply = json.loads(ctl.dispatch([], wire(action, **changes)))
        self.assertEqual(status, reply["status"], (action, reply, self.events[-6:]))
        if reason is not None:
            self.assertEqual(reason, reply.get("reason"), reply)
        self.assertEqual(bool(reply.get("verified")), status == "ok" and action == "verify")
        return reply

    def audit(self):
        for op in ("open", "join", "select", "draft", "send", "attach", "loader", "submit",
                   "exit", "returned", "archive", "restore", "close"):
            self.assertEqual(self.events.count(op), 1, (op, self.events))
        self.assertEqual(self.state("owner")["stage"], "closed")
        self.assertEqual(self.state("ardia")["phase"], "restored")
        self.assertEqual(self.state()["archive"], "done")
        self.assertFalse(self.open)

    def verified(self):
        self.act("create")
        self.act("bootstrap")
        self.act("verify")

    def test_complete_replay_and_closed_terminal(self):
        self.act("preflight", reason="preflight_ready")
        self.assertEqual(self.events, ["version", "groups", "tabs"])
        self.verified()
        trace = self.events[:]
        self.act("verify")
        self.assertEqual(trace, self.events)
        self.act("destroy", reason="archived")
        trace = self.events[:]
        self.act("check_archive", reason="archived")
        self.act("destroy", reason="archived")
        self.assertEqual(trace, self.events)
        self.audit()
        self.assertEqual(self.events.count("quote"), 1)
        self.assertLess(self.events.index("select"), self.events.index("quote"))
        self.assertLess(self.events.index("quote"), self.events.index("draft"))

    def test_expired_tariff_never_enters_draft(self):
        self.quote.side_effect = eligibility_prices.OldQuote()
        self.act("create", "failed", "not_created")
        self.assertEqual(self.state("owner")["refusal"], "price_stale")
        self.assertEqual(self.events.count("reset"), 1)
        self.assertNotIn("draft", self.events)
        self.assertNotIn("send", self.events)
        self.assertFalse(self.open)
        self.act("lookup", "failed", "not_created")
        self.assertEqual(self.quote.call_count, 1)

    def test_lost_price_connection_cannot_start_a_turn(self):
        self.quote.side_effect = TimeoutError()
        self.act("create", "failed", "not_created")
        self.assertEqual(self.state("owner")["refusal"], "price_unconfirmed")
        self.assertNotIn("draft", self.events)
        self.assertFalse(self.open)

    def test_changed_nonmin_price_stops_before_draft(self):
        current = eligibility_prices.catalogue(PRICES)
        current["gpt-6-astra"][2] = "13"
        self.faults["quote"] = current
        self.act("create", "failed", "not_created")
        self.assertEqual(self.state("owner")["refusal"], "price_unconfirmed")
        self.assertNotIn("draft", self.events)
        self.assertNotIn("send", self.events)

    def test_equivalent_prices_are_numeric_not_textual(self):
        current = eligibility_prices.catalogue(PRICES)
        current["gpt-6-astra"][2] = "12.5000"
        self.faults["quote"] = current
        self.act("create")
        self.assertEqual(self.events.count("send"), 1)

    def test_interrupted_send_uses_the_old_request_even_without_a_price(self):
        self.failure = "send"
        self.act("create", "uncertain", "create_unconfirmed")
        self.failure = None
        self.quote.side_effect = TimeoutError()
        self.act("lookup")
        self.act("create")
        self.assertEqual(self.quote.call_count, 1)
        self.assertEqual(self.events.count("send"), 1)
        self.assertEqual(self.events.count("identify"), 1)

    def creation_writes(self, hook):
        """Run the hook around each write of the creation journal, without touching the owner's."""
        put = Journal.put

        def wrapped(journal, row):
            if journal.root == self.root:
                hook(row, lambda: put(journal, row))
            else:
                put(journal, row)
        return patch.object(Journal, "put", wrapped)

    def test_decision_receipt_precedes_the_draft_and_survives_the_cycle(self):
        phases = []

        def write(row, put):
            phases.append((row["phase"], "decision" in row, "draft" in self.events, "send" in self.events))
            put()
        with self.creation_writes(write):
            self.act("create")
        self.assertEqual(phases, [("intent", False, False, False), ("drafting", True, False, False),
                                  ("sending", True, True, False), ("created", True, True, True)])
        rec = self.state()
        receipt = rec["decision"]
        self.assertEqual(set(receipt), {"version", "startedMs", "observedMs", "validMs", "quotaPercent", "tariff",
                                        "policySha256", "turnCost", "proof"})
        self.assertEqual((receipt["version"], receipt["validMs"], receipt["quotaPercent"], receipt["turnCost"]),
                         (1, 45000, [62, 61], "unknown"))
        self.assertLessEqual(receipt["startedMs"], receipt["observedMs"])
        table = {name: ["2.5", "0.25", "12.5"] for name in eligibility_prices.PUBLIC.values()}
        self.assertEqual(receipt["tariff"], dict(model="gpt-6-luna", unit="credits_per_million", input="2.5",
                         cachedInput="0.25", output="12.5", tableSha256=access.sha(canonical(table))))
        self.assertEqual(receipt["policySha256"], access.sha(self.policy.read_bytes()))
        # Repeat the published calculation here, so that a reader does not need the adapter.
        request = {k: rec[k] for k in ("requestId", "nonce", "name", "generation", "messageSha256",
                                       "ardiaConfigSha256", "accountRef", "projectRef")}
        body = {k: v for k, v in receipt.items() if k != "proof"}
        self.assertEqual(receipt["proof"], access.sha(canonical(["ardia-decision-v1", request, body])))
        text = canonical(receipt).decode()
        for private in ("Test User", *REVIEW.values(), UUID, rec["nonce"], rec["requestId"], "http", "<", "cents"):
            self.assertNotIn(private, text)
        self.assertNotIn("decision", self.state("owner"))
        self.act("bootstrap")
        self.act("verify")
        self.act("destroy")
        self.audit()
        self.assertEqual(self.state()["decision"], receipt)

    def test_decision_tariff_digest_ignores_spelling_only(self):
        table = eligibility_prices.catalogue(PRICES)
        same = {k: ["2.50", "0.2500", "12.5"] for k in table}
        self.assertEqual(local.tariff(local.rate_card(table)), local.tariff(local.rate_card(same)))
        other = dict(table, **{"gpt-6-astra": ["2.5", "0.25", "1000"]})
        self.assertNotEqual(local.tariff(local.rate_card(table))["tableSha256"],
                            local.tariff(local.rate_card(other))["tableSha256"])

    def test_decision_write_error_or_crash_never_sends(self):
        for phase, durable, error in ((p, d, e) for p in ("drafting", "sending") for d in (False, True)
                                      for e in (OSError, KeyboardInterrupt)):
            with self.subTest(phase=phase, durable=durable, error=error.__name__):
                self.setUp()

                def write(row, put):
                    if row["phase"] != phase:
                        return put()
                    if durable:
                        put()
                    raise error()
                with self.creation_writes(write):
                    if error is KeyboardInterrupt:
                        self.assertRaises(error, ctl.dispatch, [], wire("create"))
                    else:
                        self.act("create", "uncertain", "create_unconfirmed")
                self.assertEqual(self.events.count("draft"), phase == "sending")
                seen = "sending" if phase == "sending" and durable else "drafting" if durable or phase == "sending" else "intent"
                self.assertEqual(self.state()["phase"], seen)
                self.failure = "identify"  # Nothing was sent, so the page has no task to show.
                for action in ("lookup", "create", "lookup"):
                    self.act(action, "uncertain", "create_unconfirmed")
                self.assertNotIn("send", self.events)
                self.assertEqual(self.quote.call_count, 1)

    def test_decision_changed_on_disk_or_in_memory_never_enters_sending(self):
        def disk(**fields):
            self.update(**fields)

        def receipt(**fields):
            self.update(decision=dict(self.state()["decision"], **fields))
        changes = (lambda _: disk(decision=None), lambda _: disk(phase="intent"), lambda _: disk(accountRef="acct-other"),
                   lambda _: receipt(quotaPercent=[62, 62]), lambda _: receipt(proof="0" * 64),
                   lambda _: Journal(self.root).path(self.state()["requestId"]).unlink(),
                   lambda _: Journal(self.root).path(self.state()["requestId"]).write_text("{"),
                   lambda owner: owner.rec.update(messageSha256="0" * 64) or Journal(self.root).put(owner.rec),
                   lambda owner: owner.rec.update(decision=dict(owner.rec["decision"], turnCost="0"))
                   or Journal(self.root).put(owner.rec))
        draft = local.LocalOwner.draft
        for index, change in enumerate(changes):
            with self.subTest(case=index):
                self.setUp()

                def altered(owner):
                    draft(owner)
                    change(owner)
                with patch.object(local.LocalOwner, "draft", altered):
                    self.act("create", "uncertain", "create_unconfirmed")
                self.assertNotIn("send", self.events)
                if index != 5 and index != 6:
                    self.assertNotEqual(self.state()["phase"], "sending")

    def test_decision_expired_on_either_clock_never_enters_sending(self):
        draft = local.LocalOwner.draft
        for clock, shift in (("observed", -45), ("observed", 5), ("observedMs", -45000), ("observedMs", 5000)):
            with self.subTest(clock=clock, shift=shift):
                self.setUp()

                def late(owner):
                    draft(owner)
                    owner.decision[clock] += shift
                with patch.object(local.LocalOwner, "draft", late):
                    self.act("create", "uncertain", "create_unconfirmed")
                self.assertEqual(self.state()["phase"], "drafting")
                self.assertNotIn("send", self.events)

    def test_clock_step_during_selection_is_refused_before_the_draft(self):
        clock = iter([2_000_000_000_000_000_000, 1_900_000_000_000_000_000])
        with patch.object(local.time, "time_ns", lambda: next(clock)):
            self.act("create", "failed", "not_created")
        self.assertEqual(self.state("owner")["refusal"], "price_stale")
        self.assertNotIn("decision", self.state())
        self.assertNotIn("draft", self.events)

    def test_decision_receipt_never_grants_a_second_send(self):
        for old in (None, "missing", "altered", "foreign"):
            with self.subTest(journal=old):
                self.setUp()
                self.failure = "send"
                self.act("create", "uncertain", "create_unconfirmed")
                self.failure = None
                rec = self.state()
                receipt = rec.pop("decision")
                self.assertEqual(rec["phase"], "sending")
                if old == "altered":
                    rec["decision"] = dict(receipt, observedMs=receipt["observedMs"] + 1)
                elif old == "foreign":
                    rec["decision"] = dict(receipt, proof=local.decision_proof(dict(rec, nonce="0" * 32), receipt))
                if old:
                    Journal(self.root).put(rec)
                # Only the original task may be observed. The receipt is evidence, never a permission or a lock.
                for action in ("create", "lookup", "lookup", "create"):
                    first = action == "create" and self.state()["phase"] == "sending"
                    self.act(action, *(("uncertain", "create_unconfirmed") if first else ()))
                self.assertEqual((self.events.count("send"), self.events.count("identify")), (1, 1))
                self.assertEqual(self.quote.call_count, 1)

    def test_interrupted_draft_with_a_valid_receipt_is_never_resumed(self):
        self.failure = "draft"
        self.act("create", "uncertain", "create_unconfirmed")
        self.failure = None
        self.assertEqual(self.state()["phase"], "drafting")
        self.assertIn("decision", self.state())
        with patch.object(local.LocalOwner, "identify") as identify:
            for action in ("lookup", "create"):
                self.act(action, "uncertain", "create_unconfirmed")
        identify.assert_not_called()
        self.assertNotIn("send", self.events)

    def test_lost_replies_and_local_read(self):
        self.failure = "send"
        self.act("create", "uncertain", "create_unconfirmed")
        self.act("create", "uncertain", "create_unconfirmed")
        self.act("lookup")
        self.failure = "submit"
        self.act("bootstrap", "uncertain", "submission_unconfirmed")
        ack = self.act("check_bootstrap", reason="prepared")
        self.assertEqual(ack["probeId"], json.loads(wire("bootstrap"))["requestId"])
        trace = self.events[:]
        self.assertEqual(ack, self.act("check_bootstrap"))
        self.assertEqual(trace, self.events)
        self.act("verify")
        self.failure = "archive"
        self.act("destroy", "uncertain", "archive_unconfirmed")
        self.failure = "close"
        self.act("check_archive", "uncertain", "tab_unconfirmed")
        self.act("check_archive", reason="archived")
        self.audit()

    def test_only_read_attachment_after_lost_empty_prompt(self):
        self.act("create")
        self.failure = "empty"
        self.act("bootstrap", "blocked", "browser_unavailable")
        self.failure = None
        self.act("check_attachment", reason="terminal_armed")
        self.assertEqual(self.events.count("empty"), 3)
        self.assertNotIn("submit", self.events)
        self.act("continue_bootstrap", "blocked", "terminal_action_unsupported")
        self.act("bootstrap")
        self.act("verify")
        self.act("destroy")
        self.audit()

    def enable_attachment(self):
        self.rule["providers"]["openai"]["supports"].append(access.ATTACHMENT)
        self.policy.write_bytes(canonical(self.rule))

    def lose_attachment(self):
        self.enable_attachment()
        self.act("create")
        self.failure = "empty"
        self.act("bootstrap", "uncertain", "submission_unconfirmed")
        self.failure = None
        self.assertEqual(self.state("owner")["stage"], "attached")
        self.assertIsNone(self.state("ardia"))
        probe = json.loads(wire("bootstrap"))["requestId"]
        reply = self.act("check_bootstrap", "uncertain", "attachment_unconfirmed")
        self.assertEqual(reply, dict(version=1, status="uncertain", reason="attachment_unconfirmed",
                                     externalId=UUID, probeId=probe))
        return probe

    def test_attachment_confirmation_lost_replays_without_any_new_effect(self):
        probe = self.lose_attachment()
        self.act("continue_bootstrap", "uncertain", "terminal_unconfirmed")
        self.act("bootstrap", "uncertain", "submission_unconfirmed")
        ack = self.act("check_attachment", reason="terminal_armed")
        self.assertEqual(ack, dict(version=1, status="ok", reason="terminal_armed", externalId=UUID, probeId=probe))
        row, rec = self.state("ardia"), self.state()
        claim = (self.root / "ardia" / (rec["nonce"] + ".attach")).read_bytes()
        self.assertEqual(claim, canonical(protocol.parse(wire("bootstrap"))))
        fields = ["ardia-attachment-v1", rec["requestId"], probe, UUID, rec["nonce"],
                  access.sha(self.cfg.read_bytes()), access.sha(claim)]
        self.assertEqual(row["attachmentProof"], access.sha("\0".join(fields).encode()))
        self.assertEqual(ack, self.act("check_attachment"))
        self.assertEqual(row, self.state("ardia"))
        self.act("check_bootstrap", "uncertain", "attachment_unconfirmed")
        self.act("bootstrap", "uncertain", "submission_unconfirmed")
        self.assertNotIn("loader", self.events)
        prepared = self.act("continue_bootstrap", reason="prepared")
        self.assertEqual(prepared["probeId"], probe)
        self.assertEqual(prepared, self.act("check_bootstrap"))
        self.act("continue_bootstrap", "uncertain", "terminal_unconfirmed")
        self.act("verify")
        self.act("destroy")
        self.audit()

    def test_recover_original_armed_row_without_explicit_recovery_seal(self):
        self.enable_attachment()
        self.act("create")
        with patch.object(ctl.ArdiaAdapter, "submit_locked", side_effect=protocol.blocked("browser_unavailable")):
            self.act("bootstrap", "uncertain", "submission_unconfirmed")
        self.assertEqual(self.state("ardia")["phase"], "armed")
        self.assertNotIn("attachmentProof", self.state("ardia"))
        self.act("check_bootstrap", "uncertain", "attachment_unconfirmed")
        self.act("continue_bootstrap", "uncertain", "terminal_unconfirmed")
        self.act("check_attachment", reason="terminal_armed")
        self.act("continue_bootstrap", reason="prepared")
        self.act("verify")
        self.act("destroy")
        self.audit()

    def test_continuation_can_lose_reply_after_submitting_only_once(self):
        self.lose_attachment()
        self.act("check_attachment")
        self.failure = "submit"
        self.act("continue_bootstrap", "uncertain", "submission_unconfirmed")
        self.failure = None
        self.assertEqual(self.state("ardia")["phase"], "sending")
        self.act("check_attachment", "uncertain", "terminal_unconfirmed")
        self.act("bootstrap", "uncertain", "submission_unconfirmed")
        self.act("continue_bootstrap", "uncertain", "terminal_unconfirmed")
        self.act("check_bootstrap", reason="prepared")
        self.act("verify")
        self.act("destroy")
        self.audit()

    def test_ambiguous_control_or_changed_policy_never_initiates_attachment(self):
        self.enable_attachment()
        self.act("create")
        self.failure = "attach"
        self.act("bootstrap", "blocked", "browser_unavailable")
        self.failure = None
        self.act("check_bootstrap", "uncertain", "submission_unconfirmed")
        for action in ("check_attachment", "continue_bootstrap"):
            self.act(action, "uncertain", "terminal_unconfirmed")
        self.act("bootstrap", "uncertain", "submission_unconfirmed")
        self.assertEqual(self.events.count("attach"), 1)
        self.assertNotIn("empty", self.events)
        self.assertNotIn("loader", self.events)

    def test_attachment_seal_claim_or_request_changed_no_sender(self):
        self.lose_attachment()
        self.act("check_attachment")
        token = "ardia-" + "0" * 64
        for action in ("check_bootstrap", "check_attachment", "continue_bootstrap"):
            self.act(action, "failed", "request_conflict", requestId=token)
        row = self.state("ardia")
        for key, value in (("binding", {}), ("first", "a" * 864), ("attachmentProof", "0" * 64),
                           ("phase", "sending"), ("observed", {}), ("bootstrap", {})):
            self.update("ardia", **{key: value})
            for action in ("check_bootstrap", "check_attachment", "continue_bootstrap"):
                self.act(action, "uncertain", "submission_unconfirmed")
            Journal(self.root / "ardia").put(row)
        path = self.root / "ardia" / (self.state()["nonce"] + ".attach")
        path.write_bytes(path.read_bytes()+b"\n")
        self.act("continue_bootstrap", "failed", "request_conflict")
        path.unlink()
        self.act("continue_bootstrap", "uncertain", "terminal_unconfirmed")
        self.assertNotIn("loader", self.events)

    def test_fresh_terminal_and_original_policy_required_before_continuation(self):
        self.lose_attachment()
        self.faults["empty"] = False
        self.act("check_attachment", "blocked", "terminal_unconfirmed")
        self.assertIsNone(self.state("ardia"))
        self.faults.clear()
        self.act("check_attachment")
        row = self.state("ardia")
        self.faults["empty"] = False
        self.act("continue_bootstrap", "blocked", "terminal_unconfirmed")
        self.assertEqual(self.state("ardia"), row)
        self.faults.clear()
        self.policy.write_bytes(canonical(self.rule)+b"\n")
        self.act("continue_bootstrap", "failed", "record_changed")
        self.assertNotIn("loader", self.events)
        self.assertNotIn("submit", self.events)

    def test_occupied_prompt_does_not_authorise_sender(self):
        self.act("create")
        self.faults["empty"] = False
        self.act("bootstrap", "blocked", "terminal_unconfirmed")
        self.act("check_attachment", "blocked", "terminal_unconfirmed")
        self.act("check_bootstrap", "uncertain", "submission_unconfirmed")
        self.assertNotIn("loader", self.events)

    def test_no_attach_repeat_after_loss_of_control_ack(self):
        self.act("create")
        self.failure = "attach"
        self.act("bootstrap", "blocked", "browser_unavailable")
        self.act("check_attachment", "uncertain", "terminal_unconfirmed")
        self.act("bootstrap", "blocked", "terminal_unconfirmed")
        self.assertEqual(self.events.count("attach"), 1)
        self.assertNotIn("loader", self.events)

    def test_refusal_precedes_draft_and_requires_seal(self):
        self.faults["quota"] = 0
        self.act("create", "failed", "not_created")
        row = self.state()
        self.assertEqual(row["args"]["port"], 18999)
        fields = ["ardia-refused-v1", row["requestId"], row["name"], "1", "18999", row["nonce"],
                  row["ardiaConfigSha256"], row["accountRef"], row["projectRef"], access.TASK, "closed"]
        self.assertEqual(row["refusalProof"], access.sha("\0".join(fields).encode()))
        trace = self.events[:]
        self.act("lookup", "failed", "not_created")
        self.assertEqual(trace, self.events)
        self.assertEqual(self.events.count("reset"), 1)
        self.assertNotIn("draft", self.events)
        self.update(refusalProof="0"*64)
        self.act("lookup", "uncertain", "create_unconfirmed")

    def test_early_identity_refusal_closes_only_own_tab(self):
        self.faults["review"] = dict(REVIEW, accountId="acct_different")
        self.act("create", "failed", "not_created")
        self.assertNotIn("select", self.events)
        self.assertNotIn("reset", self.events)
        self.assertEqual(self.events.count("close"), 1)

    def test_unavailable_browser_is_refused_before_opening(self):
        self.failure = "groups"
        self.act("preflight", "blocked", "browser_unavailable")
        self.assertIsNone(self.state())
        self.act("create", "failed", "not_created")
        self.assertEqual(self.state("owner")["refusal"], "browser_unavailable")
        self.assertNotIn("window", self.state("owner"))
        self.failure, trace = None, self.events[:]
        self.act("lookup", "failed", "not_created")
        self.act("create", "failed", "not_created")
        self.assertEqual(self.events, trace)
        self.assertEqual(set(trace), {"version", "groups"})

    def test_lost_open_is_never_not_created(self):
        self.failure = "open"
        for action in ("create", "lookup", "create"):
            self.act(action, "uncertain", "create_unconfirmed")
        self.assertEqual(self.events.count("open"), 1)

    def test_lost_draft_is_never_not_created(self):
        self.failure = "draft"
        self.act("create", "uncertain", "create_unconfirmed")
        self.act("lookup", "uncertain", "create_unconfirmed")
        self.act("create", "uncertain", "create_unconfirmed")
        self.assertEqual(self.events.count("draft"), 1)
        self.assertNotIn("send", self.events)

    def test_restore_timeout_does_not_repeat(self):
        self.verified()
        self.failure = "restore"
        self.act("destroy", "uncertain", "selectors_unconfirmed")
        self.act("check_archive", "uncertain", "selectors_unconfirmed")
        self.assertEqual(self.events.count("restore"), 1)
        self.assertNotIn("close", self.events)

    def test_video_change_cannot_close_terminal(self):
        self.act("create")
        self.act("bootstrap")
        self.faults["video"] = "0"*3456
        self.act("verify", "failed", "result_mismatch")
        self.assertNotIn("exit", self.events)
        self.assertNotIn("archive", self.events)

    def test_lost_terminal_close_never_repeats(self):
        self.act("create")
        self.act("bootstrap")
        self.failure = "exit"
        self.act("verify", "uncertain", "terminal_unconfirmed")
        self.act("verify", "uncertain", "terminal_unconfirmed")
        self.act("destroy", "uncertain", "terminal_unconfirmed")
        self.assertEqual(self.events.count("exit"), 1)

    def test_missing_ownership_is_not_permission_to_move_or_close(self):
        self.faults["owned"] = dict(tabs=[dict(openedBySession=True, openedBy="someone", appTabId="anchor")])
        self.act("create", "uncertain", "create_unconfirmed")
        self.assertFalse(set(self.events) & {"join", "send", "select", "close"})

    def test_other_policy_rejects_all_later_effects(self):
        self.act("create")
        self.policy.write_bytes(canonical(dict(self.rule, budgetCents=1)))
        trace = self.events[:]
        self.act("bootstrap", "blocked", "adapter_not_approved")
        self.assertEqual(trace, self.events)

    def test_configuration_bytes_pinned_and_non_platform_refuses_first(self):
        self.cfg.write_bytes(self.cfg.read_bytes()+b"\n")
        self.act("preflight", "blocked", "adapter_not_approved")
        self.cfg.unlink()
        self.act("preflight", "blocked", "configuration_invalid")
        with patch.object(sys, "platform", "linux"):
            for action in access.ACTIONS:
                self.assertEqual(self.act(action, "blocked", "platform_unsupported"),
                                 dict(version=1, status="blocked", reason="platform_unsupported"))
        self.assertEqual(self.events, [])

    def test_configuration_requires_private_regular_file(self):
        self.cfg.chmod(0o644)
        self.act("preflight", "blocked", "configuration_invalid")
        self.cfg.chmod(0o600)
        dest = self.cfg.with_name("link")
        self.cfg.rename(dest)
        self.cfg.symlink_to(dest)
        self.act("preflight", "blocked", "configuration_invalid")

    def test_only_official_sibling_symlink(self):
        self.browser.rename(self.browser.with_name("verified.py"))
        self.browser.symlink_to("verified.py")
        self.act("preflight")
        self.browser.unlink()
        self.browser.symlink_to(self.browser.with_name("verified.py"))
        self.act("preflight", "blocked", "browser_unavailable")
        self.assertEqual(self.events, ["version", "groups", "tabs"])

    def test_policy_restricts_to_one_free_git_task(self):
        for path, value in ((("providers", "openai", "limit"), True), (("version",), True),
                            (("providers", "openai", "costCents"), 1), (("providers", "openai", "sha256"), "0"*64),
                            (("cloudPool","commands"), [["git","status"]]), (("profiles","openai-task"), "other"),
                            (("providers","openai","supports"), []), (("extra",), None)):
            policy = copy.deepcopy(self.rule)
            target = policy
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            self.policy.write_bytes(canonical(policy))
            self.act("preflight", "blocked")
        self.assertFalse(self.events)

    def test_neither_legacy_launcher_can_adopt_an_owned_task(self):
        self.act("create")
        rec = self.state()
        legacy = Adapter(load_config=lambda: dict(defaultTarget="lab", targets={"lab": access.TARGET}),
                         journal=Journal(self.root))
        for action in ("lookup", "verify"):
            with self.assertRaisesRegex(protocol.Outcome, "transport_changed"):
                asyncio.run(legacy.handle(protocol.parse(wire(action))))
        rec.pop("transport")
        Journal(self.root).put(rec)
        self.act("lookup", "blocked", "transport_changed")
        self.assertEqual(self.events.count("send"), 1)

    def test_wire_no_extra_options_or_cross_transport_requests(self):
        self.assertEqual(json.loads(ctl.dispatch(["--owner-fd", "3"], wire("create")))["reason"], "invalid_transport")
        for field in (dict(target="lab"), dict(profile=dict(access.PROFILE, cpa="other")),
                      dict(name="not-a-pool"), dict(generation=True), dict(port=0), dict(externalId=UUID),
                      dict(requestId="from-a-different-route")):
            with self.subTest(field=field), self.assertRaises(protocol.Outcome):
                access.request(wire("create", **field))
        self.assertFalse(self.events)

    def test_duplicate_keys_at_any_depth_fail_before_effects(self):
        raw = wire("create").replace(b'"git":"required"', b'"git":"required","git":"required"')
        self.assertEqual(json.loads(ctl.dispatch([], raw))["reason"], "invalid_json")
        self.cfg.write_bytes(self.cfg.read_bytes().replace(b'"archiveTask":true', b'"archiveTask":true,"archiveTask":true'))
        self.act("preflight", "blocked", "configuration_invalid")
        self.assertFalse(self.events)
class Guards(unittest.TestCase):
    def test_explicit_references_required_on_both_pages(self):
        config = dict(accountRef=cloudcli.reference("acct", REVIEW["accountId"]),
                      projectRef=cloudcli.reference("proj", REVIEW["projectId"]))
        self.assertEqual(local.identity(config, REVIEW), "Test User")
        for key in REVIEW:
            for value in (None, "", "wrong", "Test User"):
                with self.subTest(field=key, value=value), self.assertRaises(protocol.Outcome):
                    local.identity(config, dict(REVIEW, **{key: value}))

    def test_all_three_token_prices_are_checked_with_complete_coverage(self):
        local.prices(PRICES)
        invalid = [None, [], PRICES[:-1], [*PRICES, PRICES[0]], [[0], *PRICES], [*PRICES[:-1], ["GPT-5.6 Luna"]]]
        for k in (1, 2, 3):
            for value in ("0.01", "-1", "unknown", "NaN", "1e10", True):
                altered = copy.deepcopy(PRICES)
                altered[0][k] = value
                invalid.append(altered)
        for i, rows in enumerate(invalid):
            with self.subTest(index=i), self.assertRaises(protocol.Outcome):
                local.prices(rows)

    def test_fixed_program_and_unchanged_legacy_calculations(self):
        self.assertEqual(len(set(SCRIPTS.values())), len(SCRIPTS))
        for name, program in SCRIPTS.items():
            self.assertNotRegex(program, r"(?:localStorage|sessionStorage|document\.cookie|fetch\(|XMLHttpRequest|new WebSocket)")
            if name != "send":
                self.assertNotIn("name:'Send',exact:true}).click(", program)
            if name in ("identify", "video", "empty", "wait"):
                self.assertNotRegex(program, r"\.click\(|\.fill\(|\.press\(|\.type\(")
        self.assertEqual(ui.SEND.count("name:'Send',exact:true}).click({timeout:fresh()})"), 1)
        self.assertEqual(ui.ARCHIVE.count("click(...await archivePosition(false))"), 1)
        self.assertNotIn("tests/", Path(ui.__file__).read_text())

    @unittest.skipUnless(shutil.which("node"), "node unavailable")
    def test_every_fixed_javascript_program_compiles_without_a_browser(self):
        # Compile only. Do not execute network or UI operations.
        checker = ("const Async=Object.getPrototypeOf(async()=>{}).constructor;"
                   "for (const program of JSON.parse(require('fs').readFileSync(0,'utf-8'))) "
                   "new Async('page','bound','data',program)")
        subprocess.run(["node", "-e", checker], input=canonical(list(SCRIPTS.values())), check=True, timeout=8)

    def test_guest_payload_validates_t3_before_execution(self):
        import ast
        import zlib
        payload = local.ardia_guest.payload(b"not executed", b"a"*32)
        blob = bytes.fromhex("".join(payload["lines"]))
        self.assertIn(access.sha(blob), payload["command"])
        guest = zlib.decompress(blob)
        tree = ast.parse(guest)
        self.assertEqual(ast.literal_eval(tree.body[-1].value.args[0]), b"not executed")
        self.assertEqual(ast.literal_eval(tree.body[-1].value.args[1]), b"a"*32)
        self.assertLess(guest.index(b"2b1bf68473172390ea36885fb73cb5ef1c93e1d5"), guest.index(b"subprocess.run("))
