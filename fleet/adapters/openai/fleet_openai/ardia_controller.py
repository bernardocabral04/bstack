"""Installed, opt-in Ardia controller. One process and at most one effect per intent."""
import hashlib
import re
import secrets
import sys

from . import ardia_scripts as js, ardia_ui as ui, codex, profile, revision as revisions
from .adapter import main
from .ardia import ArdiaAdapter, canonical
from .ardia_access import Approval, MODEL, PROFILE, TARGET, TASK, TRANSPORT, private_bytes, request, require, sha, strict
from .ardia_local import LocalOwner, body, bound, message, observation
from .ardia_owner import OwnedAdapter
from .protocol import Outcome, blocked, failed, response, uncertain
from .state import Journal


# A receipt that does not add up proves neither outcome of a revision check.
UNPROVEN = {"first_task_missing", "first_task_mismatch", "result_mismatch", "result_changed", "ambiguous_result",
            "identity_mismatch", "startup_missing", "invalid_startup", "invalid_window"}


def refusal_proof(rec):
    task = " ".join(revisions.command(rec["task"])) if "task" in rec else TASK
    fields = ("ardia-refused-v1", rec["requestId"], rec["name"], str(rec["generation"]), str(rec["args"]["port"]),
              rec["nonce"], rec["ardiaConfigSha256"], rec["accountRef"], rec["projectRef"], task, "closed")
    return sha("\0".join(fields).encode())


def attachment_proof(rec, original):
    fields = ("ardia-attachment-v1", rec["requestId"], original["requestId"], rec["externalId"], rec["nonce"],
              rec["ardiaConfigSha256"], sha(canonical(original)))
    return sha("\0".join(fields).encode())


def identity(req, approval):
    args = dict(name=req["name"], generation=req["generation"], port=req["port"],
                profile=profile.digest(PROFILE), target="lab")
    cfg = approval.settings
    task = {"task": req["task"]} if "task" in req else {}
    return dict(name=req["name"], generation=req["generation"], args=args, profile=PROFILE, target="lab",
                environment=TARGET["environment"], firstTask=revisions.OPERATION if task else TASK,
                startupProbe=1, startupSample=True,
                transport=TRANSPORT, ardiaConfigSha256=approval.pin,
                accountRef=cfg["accountRef"], projectRef=cfg["projectRef"], **task)


class Controller(OwnedAdapter):
    transport = TRANSPORT
    revision_checks = True

    def __init__(self, approval):
        root = approval.home / ".local/state/fleet/openai"
        for path in (root, root / "ardia", root / "owner"):
            require(path.resolve() == path and (path / "requests").resolve() == path / "requests",
                    "configuration_invalid")
        self.approval = approval
        self.actions = Journal(root / "owner", wait=2)
        self.owner = LocalOwner(approval, self.actions)
        ArdiaAdapter.__init__(self, evaluate=self.owner.evaluate, submit=self.owner.submit,
                              close_terminal=self.owner.close, load_config=self.configuration,
                              journal=Journal(root, wait=2), log=lambda *_: None)
        self.desktop.wait = 2

    def configuration(self):
        target = dict(TARGET, fetchT3=False, preserveState=False, cli=None)
        if self.fixed_task == revisions.OPERATION:
            target.update(firstTask=self.fixed_task, revisionCheck=self.approval.revision)
        return dict(mac="mac", chromeProfile=self.approval.settings["profile"], modelLabel=MODEL,
                    operator=self.owner.state["operator"], targets={"lab": target})

    def check(self, req, rec):
        self.same_transport(rec)
        if (not all(canonical(rec.get(k)) == canonical(v) for k, v in identity(req, self.approval).items())
                or any((k in rec) != ("task" in req) for k in ("task", "scriptSha256"))
                or not re.fullmatch(r"step-[a-f0-9]{64}", rec["requestId"])
                or not re.fullmatch(r"[a-f0-9]{32}", rec["nonce"])
                or any(k in rec for k in ("client", "cli", "steps", "guest", "toolBinding", "reread"))):
            raise failed("request_conflict")

    def record(self, req, **kwargs):
        rec = super().record(req, **kwargs)
        self.check(req, rec)
        if rec["requestId"] != self.owner.rec["requestId"]:
            raise failed("request_conflict")
        return rec

    def validate(self, cfg, tgt, rec, binding, observed):
        if (binding != bound(rec, cfg["operator"]) or observed != self.owner.state.get("observed")
                or rec.get("messageSha256") != sha(message(rec).encode())):
            raise failed("identity_mismatch")
        observation(binding, observed, ready=True)
        return super().validate(cfg, tgt, rec, binding, observed)

    async def handle(self, req):
        if "task" not in req:
            return await self.perform(req)
        self.fixed_task = revisions.OPERATION
        try:
            return await self.perform(req)
        except Outcome as error:
            if error.status == "failed" and error.reason in UNPROVEN:
                raise uncertain(error.reason, **error.fields) from None
            raise

    async def perform(self, req):
        action = req["action"]
        with self.actions.lock():
            self.approval.check()
            if "task" in req:
                check = self.approval.revision
                require(check and req["task"] == revisions.selected(check), "target_changed")
            if action == "preflight":
                with self.journal.lock():
                    if self.journal.by_generation(req["name"], req["generation"]):
                        raise failed("generation_exists")
                self.owner.browser.ready()
                return "ok", "preflight_ready", {}
            if action in ("create", "lookup"):
                with self.journal.lock():
                    return self.creation(req)
            if action == "continue_bootstrap" and not self.approval.attachment:
                raise blocked("terminal_action_unsupported")
            rec = super().record(req)
            self.check(req, rec)
            if action == "continue_wait" and not self.approval.attachment:
                raise blocked("terminal_action_unsupported")
            self.owner.bind(rec)
            if self.approval.attachment:
                if action == "check_bootstrap" and self.owner.state["stage"] == "waiting":
                    with self.desktop.lock(), self.journal.lock():
                        self.check_wait(dict(req, action="bootstrap"))
                    raise uncertain("turn_unfinished", externalId=req["externalId"], probeId=req["requestId"])
                if action in ("bootstrap", "continue_wait"):
                    original = dict(req, action="bootstrap")
                    if action == "bootstrap" and (self.owner.state["stage"] != "selected"
                                                  or self.desktop.get(rec["requestId"]) is not None):
                        raise uncertain("submission_unconfirmed")
                    if "task" in req:
                        with self.desktop.lock(), self.journal.lock():
                            if action == "bootstrap":
                                self.check_wait(original, entering=True)
                                self.owner.stage("waiting", waitFor=sha(canonical(original)))
                            self.check_wait(original)
                    elif action == "continue_wait":
                        raise blocked("terminal_action_unsupported")
                    try:
                        status, reason, fields = await super().handle(original)
                        if action == "continue_wait" and (status, reason) == ("ok", "prepared"):
                            fields = dict(fields, probeId=original["requestId"])
                        return status, reason, fields
                    except Outcome as error:
                        if error.reason == "browser_unavailable" and self.owner.state["stage"] == "attached":
                            raise uncertain("submission_unconfirmed") from None
                        raise
                if (action in ("continue_bootstrap", "check_attachment")
                        or action == "check_bootstrap" and self.owner.state["stage"] == "attached"):
                    return self.attachment(req)
            if action in ("destroy", "check_archive"):
                return self.retire_task(req)
            if action == "verify":
                return await self.verify_once(req)
            return await super().handle(req)

    def check_wait(self, original, *, entering=False):
        """Under all three locks, require a positive record of this particular pause."""
        rec = self.record(original)
        self.same_profile(original, rec)
        state = self.owner.state
        if ("task" not in original or not self.approval.attachment or rec != self.owner.rec
                or any(k in rec for k in ("archive", "archiveProof", "prep", "startupFailure"))
                or rec.get("messageSha256") != sha(message(rec).encode())
                or rec.get("scriptSha256") != sha(body(rec, self.approval.revision))):
            raise uncertain("terminal_unconfirmed")
        expected = {"requestId", "nonce", "label", "config", "policy", "stage", "window", "tab", "operator"}
        if not entering:
            if state.get("stage") != "waiting":
                raise uncertain("terminal_unconfirmed")
            expected.add("waitFor")
            if state.get("waitFor") != sha(canonical(original)):
                raise uncertain("request_conflict")
        if set(state) != expected or state["stage"] != ("selected" if entering else "waiting"):
            raise uncertain("submission_unconfirmed")
        for path in (self.desktop.root / (rec["nonce"] + ".attach"), self.desktop.path(rec["requestId"])):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            raise uncertain("terminal_unconfirmed")
        self.approval.check()
        stored = strict(private_bytes(self.actions.path(rec["requestId"])))
        if canonical(stored) != canonical(dict(state, proof=sha(canonical(state)))):
            raise uncertain("record_changed")

    def before_attach(self, req, rec):
        with self.journal.lock():
            super().before_attach(req, rec)
            if "task" in req and self.approval.attachment:
                self.check_wait(req)

    def unused_terminal(self, original):
        """Under all three locks, check the exact claim and the already attached operator."""
        rec = self.record(original)
        if (rec != self.owner.rec or any(k in rec for k in ("archive", "prep", "startupFailure"))
                or self.owner.state["stage"] != "attached"):
            raise uncertain("terminal_unconfirmed")
        previous = self.owner.state
        self.owner.bind(rec)
        if (self.owner.state != previous or set(previous) != {"requestId", "nonce", "label", "config", "policy",
                                                             "stage", "window", "tab", "operator", "observed"}):
            raise failed("record_changed")
        try:
            claim = private_bytes(self.desktop.root / (rec["nonce"] + ".attach"))
        except (OSError, Outcome):
            raise uncertain("terminal_unconfirmed") from None
        if claim != canonical(original):
            raise failed("request_conflict")
        self.same_profile(original, rec)
        proof = self.owner.call("attached", task=codex.task_url(rec["externalId"]))
        require(proof.get("unused") is True, "terminal_unconfirmed")
        cfg, tgt = self.settings(rec)
        program = self.validate(cfg, tgt, rec, proof["binding"], proof["observed"])
        row = dict(requestId=rec["requestId"], phase="armed", bootstrap=original, binding=proof["binding"],
                   observed=proof["observed"])
        sealed = dict(row, attachmentProof=attachment_proof(rec, original))
        current = self.desktop.get(rec["requestId"])
        if current is not None and canonical(current) not in (canonical(row), canonical(sealed)):
            raise uncertain("submission_unconfirmed")
        return current, sealed, program

    def attachment(self, req):
        """Inspect, attest or consume one unused attachment. Never navigate or attach here."""
        original = dict(req, action="bootstrap")
        ids = dict(externalId=req["externalId"], probeId=req["requestId"])
        with self.desktop.lock(), self.journal.lock():
            row, sealed, program = self.unused_terminal(original)
            if req["action"] == "check_bootstrap":
                raise uncertain("attachment_unconfirmed", **ids)
            continuing = req["action"] == "continue_bootstrap"
            if continuing and row != sealed:
                raise uncertain("terminal_unconfirmed")
            for _ in range(1 if continuing else 2):
                require(self.script(sealed["binding"], js.LIVE + js.EMPTY) is True, "terminal_unconfirmed")
            self.approval.check()
            if self.unused_terminal(original) != (row, sealed, program):
                raise failed("record_changed")
            if not continuing:
                if row != sealed:
                    self.desktop.put(sealed)
                return "ok", "terminal_armed", ids
            seed = hashlib.sha256(canonical(sealed["binding"]) + program).digest()
            self.submit_locked(sealed, program, seed)
        # A lost response after marking "sending" permits only this same receipt reader.
        return self.check_terminal(dict(original, action="check_bootstrap"))

    def creation(self, req):
        rec = self.journal.get(req["requestId"])
        if rec is not None:
            self.check(req, rec)
            if rec["requestId"] != req["requestId"]:
                raise failed("request_conflict")
            self.owner.bind(rec)
            if rec["phase"] == "created":
                return "ok", "", self.prepared(rec)
            if rec["phase"] == "refused":
                return self.refusal(rec)
            if rec["phase"] == "sending" and req["action"] == "lookup":
                return self.locate(rec, send=False)
            raise uncertain("create_unconfirmed")
        if req["action"] != "create":
            raise uncertain("create_unconfirmed")
        if self.journal.by_generation(req["name"], req["generation"]):
            raise failed("generation_exists")
        rec = dict(identity(req, self.approval), requestId=req["requestId"], nonce=secrets.token_hex(16),
                   phase="intent")
        if "task" in rec:
            rec["scriptSha256"] = sha(body(rec, self.approval.revision))
        rec["messageSha256"] = sha(message(rec).encode())
        self.journal.put(rec)
        self.owner.bind(rec, new=True)
        try:
            self.owner.prepare()
        except Exception as error:
            try:
                self.owner.state["refusal"] = error.reason if isinstance(error, Outcome) else "browser_unavailable"
                self.owner.refuse()
                rec.update(phase="refused", beforeSend="closed", refusalProof=refusal_proof(rec))
                self.journal.put(rec)
            except Exception:
                raise uncertain("create_unconfirmed") from None
            return self.refusal(rec)
        try:
            rec.update(phase="drafting", decision=self.owner.decision["receipt"])
            self.journal.put(rec)
            self.owner.draft()
            self.owner.confirm(self.journal.get(rec["requestId"]))
            rec["phase"] = "sending"
            self.journal.put(rec)
        except Exception:
            raise uncertain("create_unconfirmed") from None
        return self.locate(rec, send=True)

    def refusal(self, rec):
        if (rec.get("beforeSend") != "closed" or self.owner.state["stage"] != "closed"
                or any(k in rec for k in ("externalId", "prep", "archive", "archiveProof"))
                or rec.get("refusalProof") != refusal_proof(rec)):
            raise uncertain("create_unconfirmed")
        raise failed("not_created")

    def locate(self, rec, *, send):
        try:
            require(rec.get("messageSha256") == sha(message(rec).encode()) and self.owner.state["stage"] == "selected",
                    "request_conflict")
            external = self.owner.identify(send=send)
            if self.journal.by_external(external):
                raise uncertain("external_id_reused")
            rec.update(phase="created", externalId=external)
            self.journal.put(rec)
        except Exception:
            raise uncertain("create_unconfirmed") from None
        return "ok", "", self.prepared(rec)

    def closed_terminal(self, req, *, returned=None):
        rec, row = super().closed_terminal(req, returned=returned)
        if "task" in rec:
            state = self.owner.state
            allowed = ("returned",)
            if rec.get("archive") == "done" and row["phase"] == "restored":
                allowed += ("restored", "closing", "closed")
            if state.get("stage") not in allowed or state.get("terminalProof") != row["closeProof"]:
                raise uncertain("terminal_unconfirmed")
        return rec, row

    async def verify_once(self, req):
        rec = self.owner.rec
        if rec.get("archive"):
            raise blocked("task_closed")
        row = self.desktop.get(rec["requestId"]) or {}
        if row.get("phase") == "closing":
            state = self.owner.state
            if ("task" not in rec or state.get("stage") != "returned" or not state.get("terminalProof")
                    or state.get("verify") != req["requestId"]):
                raise uncertain("terminal_unconfirmed")
            # The owner acknowledged both UI checks before the terminal journal
            # lost its last write. Never call EXIT, CLOSE or a submission here.
            with self.desktop.lock(), self.journal.lock():
                original, closed = self.closed_terminal(req, returned=state["terminalProof"])
                if original != rec or row != self.desktop.get(rec["requestId"]):
                    raise uncertain("terminal_unconfirmed")
                self.desktop.put(closed)
                row = closed
        if row.get("phase") == "closed":
            if self.owner.state.get("verify") != req["requestId"]:
                raise failed("request_conflict")
            self.closed_terminal(req)
            return "ok", "", dict(self.prepared(rec), verified=True)
        if row.get("phase") != "observed" or not rec.get("prep"):
            raise uncertain("submission_unconfirmed")
        # A stale terminal journal must never rewind a confirmed exit.
        if (self.owner.state.get("stage") != "submitting" or "terminalProof" in self.owner.state
                or any(k in row for k in ("second", "closeProof", "reset", "resetProof"))):
            raise uncertain("terminal_unconfirmed")
        if req["environmentId"] != rec["prep"]["environmentId"]:
            raise failed("identity_mismatch")
        if self.owner.state.get("verify", req["requestId"]) != req["requestId"]:
            raise failed("request_conflict")
        if "task" in rec:
            self.first_task(rec, rec["prep"])  # Keep the terminal open while its result is unproven.
        self.owner.stage("submitting", verify=req["requestId"])
        return await super().handle(req)

    def retire_task(self, req):
        with self.desktop.lock(), self.journal.lock():
            rec, _ = self.closed_terminal(req)
            cfg, tgt = self.settings(rec)
            try:
                if not rec.get("archive"):
                    if req["action"] != "destroy":
                        raise uncertain("archive_unconfirmed")
                    rec.update(archive="sending", archiveProof=self.archive_proof(req, rec, cfg, tgt))
                    self.journal.put(rec)
                    self.owner.archive()
                if rec["archive"] == "sending":
                    self.owner.history()
                    self.confirm_archive(req, rec, cfg, tgt)
            except Exception:
                raise uncertain("archive_unconfirmed") from None
        result = self.finish_archive(req, ("ok", "archived", {"externalId": rec["externalId"]}))
        try:
            self.owner.finish(rec["archiveProof"])
        except Exception:
            raise uncertain("tab_unconfirmed") from None
        return result


def dispatch(argv, raw):
    if argv:
        return response("blocked", "invalid_transport")
    if sys.platform != "darwin":
        return response("blocked", "platform_unsupported")
    try:
        request(raw)
        return main(raw, Controller(Approval()))
    except Outcome as error:
        return response(error.status, error.reason)
    except Exception:
        return response("failed", "internal_error")
