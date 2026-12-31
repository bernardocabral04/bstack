"""Opt-in Codex Desktop transport for an already owned, single-turn Ardia task.

The owner supplies a script runner for one tab and a sender for the approved
probe. Neither the browser session nor a shell command comes from the VM.
"""
import hashlib
import json
import re

from . import ardia_scripts as js, codex, profile, tasks
from .adapter import Adapter
from .protocol import Outcome, blocked, failed, uncertain
from .state import Journal


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def unpack(bits, seed, nonce):
    if not isinstance(bits, str) or not re.fullmatch("[01]{3456}", bits):
        raise blocked("result_not_visible")
    packet = int(bits, 2).to_bytes(432, "big")
    n = int.from_bytes(packet[:2], "big")
    line = packet[2:2+n]
    if (not 0 < n <= 398 or packet[2+n:] != hashlib.sha256(seed + line).digest().ljust(430-n, b"\0")
            or not re.fullmatch(rb"FLEET_(PREP|FAIL) " + re.escape(nonce.encode()) + rb" [ -~]+", line)):
        raise failed("result_mismatch")
    return packet, line.decode("ascii")


def validate_reset(report):
    steps = ["model", "location", "base", "chat"]
    if (not isinstance(report, dict) or set(report) != {"start", "trace"} or report.get("start") not in steps
            or not isinstance(report.get("trace"), list)
            or not all(isinstance(row, dict) and set(row) == {"expected", "acknowledged"} and
                       type(row.get("acknowledged")) is bool for row in report["trace"])
            or [row.get("expected") for row in report["trace"]] != steps[steps.index(report["start"])+1:]):
        raise blocked("selectors_unconfirmed")


def close_proof(row):
    """Local integrity check for the owner-confirmed exit and both frame reads."""
    return hashlib.sha256(canonical(["terminal-closed-v1", row["requestId"], row["bootstrap"], row["binding"],
                                     row["observed"], row["first"], row["second"]])).hexdigest()


def reset_proof(row, rec):
    return hashlib.sha256(canonical(["selectors-restored-v1", row["closeProof"], rec["archiveProof"],
                                     row["reset"]])).hexdigest()


class ArdiaAdapter(Adapter):
    """Continue the browser adapter from the original terminal, never from a fresh tab."""
    fixed_task = tasks.GIT_ROUNDTRIP

    def __init__(self, *, evaluate, submit, close_terminal, **kwargs):
        super().__init__(**kwargs)
        self.evaluate = evaluate
        self.submit = submit
        self.close_terminal = close_terminal
        self.desktop = Journal(self.journal.root / "ardia")

    async def handle(self, req):
        if req["action"] not in ("bootstrap", "verify", "check_archive"):
            raise blocked("terminal_action_unsupported")
        return await super().handle(req)

    def script(self, binding, source):
        try:
            return self.evaluate("const bound=" + canonical(binding).decode() + ";\n" + source)
        except Exception:
            raise blocked("browser_unavailable") from None

    def validate(self, cfg, tgt, rec, binding, observed):
        if (rec.get("client") or rec.get("cli") or rec.get("guest") or rec.get("toolBinding")
                or rec.get("firstTask") != self.fixed_task or not tgt["sampleHTTP"]
                or not tgt["archiveTask"] or tgt["environment"] != "Fleet RC97 T3 Lab"):
            raise blocked("target_changed")
        body = profile.script(nonce=rec["nonce"], name=rec["name"], generation=rec["generation"],
                              port=rec["args"]["port"], t3_path=tgt["t3Path"], t3_version=tgt["t3Version"],
                              profile=rec["profile"], sample=True, first_task=rec["firstTask"],
                              revision=tgt.get("revisionCheck")).encode()
        expected = dict(task=codex.task_url(rec["externalId"]), profile=cfg["operator"]+"\nPro",
                        environment=tgt["environment"], model="GPT-6 Luna Light", nonce=rec["nonce"],
                        maxTurns=1, maxExtraCents=0)
        if (not all(binding.get(k) == v for k, v in expected.items())
                or rec["nonce"] not in binding.get("message", "")
                or not binding["message"].endswith("Script SHA256 " + hashlib.sha256(body).hexdigest())
                or observed.get("finished") is not True or observed.get("control") is not False
                or any(observed.get(k) != expected[k] for k in ("nonce", "task", "model", "environment"))):
            raise failed("identity_mismatch")
        return body

    def arm(self, req, binding, observed):
        """Persist the exact bootstrap and visible task before handing off to another process."""
        with self.desktop.lock():
            self.arm_locked(req, binding, observed)

    def arm_locked(self, req, binding, observed, *, readings=1):
        rec = self.record(req)
        self.same_profile(req, rec)
        cfg, tgt = self.settings(rec)
        self.validate(cfg, tgt, rec, binding, observed)
        if (req["action"] != "bootstrap" or req["port"] != rec["args"]["port"]
                or req["target"] not in ("", rec["target"]) or self.desktop.get(rec["requestId"])
                or rec.get("archive") or rec.get("prep") or rec.get("startupFailure")):
            raise blocked("terminal_already_bound")
        for _ in range(readings):
            if self.script(binding, js.LIVE + js.EMPTY) is not True:
                raise blocked("terminal_unconfirmed")
        self.desktop.put(dict(requestId=rec["requestId"], phase="armed", binding=binding,
                              observed=observed, bootstrap=req))

    def load_terminal(self, rec, cfg, tgt):
        row = self.desktop.get(rec["requestId"])
        if not row or row.get("requestId") != rec["requestId"]:
            raise blocked("terminal_unconfirmed")
        body = self.validate(cfg, tgt, rec, row["binding"], row["observed"])
        return row, body

    async def bootstrap(self, req):
        rec = self.record(req)
        with self.desktop.lock():
            row, _ = self.load_terminal(rec, *self.settings(rec))
            if row["bootstrap"] != req or rec.get("archive"):
                raise failed("request_conflict")
        return await super().bootstrap(req)

    def sample(self, row, seed, nonce, parse, *, saved=False):
        if saved:
            first = row.get("first")
            if not isinstance(first, str) or not re.fullmatch("[a-f0-9]{864}", first):
                raise failed("result_mismatch")
            bits = format(int(first, 16), "03456b")
        else:
            for attempt in range(4):
                try:
                    bits = self.script(row["binding"], js.LIVE + js.VIDEO)
                    # The frame can change between the browser's wait and its
                    # final sample. Retry only an absent frame, never a payload.
                    if bits is None and attempt < 3:
                        continue
                    break
                except Outcome as error:
                    if error.reason != "browser_unavailable" or attempt == 3:
                        raise
        packet, text = unpack(bits, seed, nonce)
        if "first" in row and row["first"] != packet.hex():
            raise failed("result_changed")
        prep = parse(text)
        if prep is None:
            raise failed("result_mismatch")
        return packet, prep

    def submit_locked(self, row, body, seed):
        """One irreversible boundary shared by bootstrap and explicit continuation."""
        if row.get("phase") != "armed":
            raise uncertain("submission_unconfirmed")
        row["phase"] = "sending"
        self.desktop.put(row)
        try:
            self.submit(row["binding"], body, seed)
        except Exception:
            raise uncertain("submission_unconfirmed") from None

    async def read(self, cfg, tgt, rec, parse, **kw):
        if not kw.get("expand"):
            raise blocked("terminal_action_unsupported")
        with self.desktop.lock(), self.journal.lock():
            row, body = self.load_terminal(rec, cfg, tgt)
            binding = row["binding"]
            seed = hashlib.sha256(canonical(binding) + body).digest()
            if rec.get("archive") or self.journal.get(rec["requestId"]) != rec:
                raise blocked("record_changed")
            if row["phase"] == "armed":
                if rec.get("prep") or self.script(binding, js.LIVE + js.EMPTY) is not True:
                    raise blocked("terminal_unconfirmed")
                # If we lose the sender, only a valid frame can move us forward.
                self.submit_locked(row, body, seed)
            if row["phase"] not in ("sending", "observed"):
                raise blocked("terminal_unconfirmed")
            packet, prep = self.sample(row, seed, rec["nonce"], parse)
            if rec.get("prep"):
                if rec["prep"] != prep or row.get("first") != packet.hex():
                    raise failed("result_changed")
                row.update(phase="closing", second=packet.hex())
                self.desktop.put(row)
                try:
                    if "task" in rec:
                        # Keep a separate acknowledgement after the UI confirms the exit.
                        self.close_terminal(binding, proof=close_proof(row))
                    else:
                        self.close_terminal(binding)
                except Exception:
                    raise uncertain("terminal_unconfirmed") from None
                row.update(phase="closed", closeProof=close_proof(row))
            else:
                row.update(phase="observed", first=packet.hex())
            self.desktop.put(row)
            return "result", prep, {}

    def closed_terminal(self, req, *, returned=None):
        """Validate both sides of the close before archive or selector effects."""
        rec = self.record(req)
        self.same_profile(req, rec)
        cfg, tgt = self.settings(rec)
        row, body = self.load_terminal(rec, cfg, tgt)
        if returned is not None:
            # Only the original verify may finish the interrupted journal write.
            # Validate the candidate record below before persisting a single byte.
            if (req["action"] != "verify" or "task" not in rec or row.get("phase") != "closing"
                    or "closeProof" in row or not isinstance(returned, str)):
                raise uncertain("terminal_unconfirmed")
            row = dict(row, phase="closed", closeProof=returned)
        boot = row.get("bootstrap")
        if (row.get("phase") not in ("closed", "restoring", "restored") or not rec.get("prep")
                or not row.get("first") or row["first"] != row.get("second") or not isinstance(boot, dict)):
            raise uncertain("terminal_unconfirmed")
        if (not boot.get("requestId") or boot != dict(req, action="bootstrap", requestId=boot["requestId"], environmentId="")
                or req["environmentId"] != rec["prep"].get("environmentId") or req["port"] != rec["args"]["port"]
                or req["target"] not in ("", rec["target"])):
            raise failed("request_conflict")
        if row.get("closeProof") != close_proof(row):
            raise uncertain("terminal_unconfirmed")
        seed = hashlib.sha256(canonical(row["binding"]) + body).digest()
        _, prep = self.sample(row, seed, rec["nonce"], self.parser(rec), saved=True)
        if prep != rec["prep"]:
            raise failed("result_changed")
        profile.evaluate(prep, rec["profile"])
        self.first_task(rec, prep)
        if rec.get("archive") and rec.get("archiveProof") != self.archive_proof(req, rec, cfg, tgt):
            raise uncertain("archive_unconfirmed")
        if row["phase"] == "restored":
            validate_reset(row.get("reset"))
            if rec.get("archive") != "done" or row.get("resetProof") != reset_proof(row, rec):
                raise uncertain("selectors_unconfirmed")
        elif row["phase"] != "closed" or "reset" in row or "resetProof" in row:
            # A previous owner may already have clicked. Never retry a selector.
            raise uncertain("selectors_unconfirmed")
        return rec, row

    async def destroy(self, req):
        with self.desktop.lock():
            self.closed_terminal(req)
        return self.finish_archive(req, await super().destroy(req))

    async def check_archive(self, req):
        with self.desktop.lock():
            self.closed_terminal(req)
        return self.finish_archive(req, await super().check_archive(req))

    def finish_archive(self, req, result):
        """Both a normal archive and a recovered click must restore the same tab."""
        with self.desktop.lock():
            rec, row = self.closed_terminal(req)
            if rec.get("archive") != "done":
                raise uncertain("archive_unconfirmed")
            if row["phase"] == "restored":
                return result
            row["phase"] = "restoring"
            self.desktop.put(row)
            try:
                report = self.script(row["binding"], js.RESTORE)
                validate_reset(report)
            except Exception:
                raise uncertain("selectors_unconfirmed") from None
            row.update(phase="restored", reset=report)
            row["resetProof"] = reset_proof(row, rec)
            self.desktop.put(row)
        return result
