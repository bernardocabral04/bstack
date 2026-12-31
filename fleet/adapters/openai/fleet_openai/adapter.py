"""Action handlers. Each returns (status, reason, fields) for protocol.response."""
import asyncio
import contextlib
import secrets
import sys

from . import cloudcli, codex, config, recovery, tasks, toolproof, profile as profiles
from .protocol import Outcome, blocked, failed, parse, require_emitter, response, uncertain
from .state import Journal

PREP_WAIT = 150
# Follow-up faults that a repeated recovery cannot change. Cleanup may still run.
DEFINITIVE = ("state_lost", "boot_changed", "identity_mismatch")
VERIFY_WAIT = 30
FOLLOW_WAIT = 235


class Adapter:
    transport = None  # Existing Chrome and official CLI journals predate the optional owner.
    revision_checks = False

    def same_transport(self, rec):
        if rec.get("transport") != self.transport:
            raise blocked("transport_changed")

    def __init__(self, *, load_config=config.load, journal=None, browser=codex.chrome, log=None, emitter=None):
        self.load_config = load_config
        self.emitter = emitter
        self.journal = journal or Journal(config.state_dir())
        self.browser = browser
        self.runs = cloudcli.Runs(self.journal.root / "cli")
        self.log = log or (lambda *a: print("fleet-openai:", *a, file=sys.stderr, flush=True))

    def require_turn(self, cfg, target):
        # A browser, an approved adapter digest and a login are not permission
        # to incur another turn. No ordinary entry point supplies an emitter.
        require_emitter(self.emitter).check(cfg, target, self.browser)

    async def handle(self, req):
        if req["action"] in ("check_bootstrap", "check_attachment", "continue_bootstrap", "continue_wait"):
            raise blocked("terminal_action_unsupported")
        return await getattr(self, req["action"])(req)

    # Records -----------------------------------------------------------------

    def record(self, req, *, created=True):
        rec = self.journal.by_external(req["externalId"])
        if not rec:
            raise failed("not_found")
        self.same_transport(rec)
        if rec["name"] != req["name"] or rec["generation"] != req["generation"]:
            raise failed("generation_mismatch")
        if rec.get("toolBinding") and req["target"] not in ("", rec["target"]):
            raise failed("target_changed")
        if created and rec["phase"] != "created":
            raise uncertain("create_unconfirmed")
        return rec

    def settings(self, rec):
        cfg = self.load_config()
        if rec["target"] not in cfg["targets"]:
            raise blocked("target_unknown")
        tgt = cfg["targets"][rec["target"]]
        if (tgt["environment"] != rec["environment"] or tgt.get("cli") != rec.get("cli")
                or tgt.get("firstTask") != rec.get("firstTask") or tgt.get("client") != rec.get("client")
                or toolproof.binding(cfg, tgt) != rec.get("toolBinding")):
            raise failed("target_changed")
        return cfg, tgt

    def same_profile(self, req, rec):
        if profiles.digest(profiles.normalize(req["profile"])) != rec["args"]["profile"]:
            raise failed("profile_changed")

    @staticmethod
    def prepared(rec):
        prep = rec.get("prep") or {}
        return {"externalId": rec.get("externalId", ""), "bootId": prep.get("bootId", ""),
                "environmentId": prep.get("environmentId", "")}

    # preflight ---------------------------------------------------------------

    async def preflight(self, req):
        """Read-only gate before the coordinator spends a task. A Codex task is turn-scoped:
        a profile that needs a server beyond the turn, a mesh or an integration is refused here."""
        prof = profiles.normalize(req["profile"])
        profiles.compatibility(prof)
        cfg = self.load_config()
        _, tgt = config.target(cfg, req["target"])
        with self.journal.lock():
            if self.journal.by_generation(req["name"], req["generation"]):
                raise failed("generation_exists")
        self.require_turn(cfg, tgt)
        if tgt.get("client"):
            cloudcli.check(cfg["codex"], tgt["client"])
        return "ok", "preflight_ready", {}

    # create ------------------------------------------------------------------

    async def create(self, req):
        prof = profiles.normalize(req["profile"])
        profiles.compatibility(prof)
        cfg = self.load_config()
        key, tgt = config.target(cfg, req["target"])
        args = {"name": req["name"], "generation": req["generation"], "target": key,
                "port": req["port"], "profile": profiles.digest(prof)}
        with self.journal.lock():
            rec = self.journal.get(req["requestId"])
            if rec:
                self.same_transport(rec)
                if toolproof.binding(cfg, tgt) != rec.get("toolBinding"):
                    raise blocked("target_changed")
                if rec["args"] != args:
                    raise failed("request_conflict")
                if req["externalId"] and rec.get("externalId", req["externalId"]) != req["externalId"]:
                    raise failed("request_conflict")
                if rec["phase"] == "created":
                    return "ok", "", self.prepared(rec)
                if (rec.get("cli") != tgt["cli"] or rec.get("firstTask") != tgt.get("firstTask")
                        or rec.get("client") != tgt.get("client")
                        or rec.get("client") and rec["environment"] != tgt["environment"]):
                    # The pinned image changed since the intent. Never send or adopt under another pin.
                    raise blocked("target_changed")
                if rec["phase"] == "intent" and rec.get("client") and self.runs.read(rec["nonce"]).state != "missing":
                    # The client's log exists, so the journal is older than the send or never saw it.
                    rec["phase"] = "sending"
                    self.journal.put(rec)
                if rec["phase"] == "sending" and rec.get("client"):
                    return await self.settle(rec, req["externalId"])
                if rec.get("client") and req["externalId"]:
                    raise failed("unknown_external_id")
                if rec["phase"] == "sending":
                    if req["externalId"]:
                        return await self.reconcile(rec, req["externalId"], cfg, tgt)
                    raise uncertain("create_unconfirmed")
                # Only a replay of an unsent intent can still need a turn.
                self.require_turn(cfg, tgt)
            else:
                if req["externalId"]:
                    raise failed("unknown_external_id")
                if self.journal.by_generation(req["name"], req["generation"]):
                    raise failed("generation_exists")
                self.require_turn(cfg, tgt)
                rec = {"requestId": req["requestId"], "args": args, "name": req["name"],
                       "generation": req["generation"], "target": key,
                       "environment": tgt["environment"], "profile": prof,
                       "nonce": secrets.token_hex(16), "phase": "intent"}
                if tgt["cli"]:
                    rec["cli"] = tgt["cli"]
                if tgt.get("firstTask"):
                    rec["firstTask"] = tgt["firstTask"]
                if tgt.get("client"):
                    rec["client"] = tgt["client"]
                    rec.update(cloudcli.references(tgt["client"], tgt["environment"]))
                if tgt.get("toolEnvironment"):
                    rec["toolBinding"] = toolproof.binding(cfg, tgt)
                self.journal.put(rec)
            if rec.get("guest") and (rec["guest"] != recovery.DIGEST or not tgt["preserveState"]):
                raise blocked("target_changed")
            if not tgt["preserveState"]:
                rec["startupProbe"] = 1
                rec["startupSample"] = tgt["sampleHTTP"]
            if tgt["preserveState"]:
                rec["guest"] = recovery.DIGEST
                message = recovery.prepare(rec, tgt)
            elif rec.get("toolBinding"):
                message = toolproof.prompt(rec, toolproof.command(rec, tgt))
                rec["toolPrompt"] = toolproof.digest(message)
            else:
                message = profiles.prompt(profiles.script(
                    nonce=rec["nonce"], name=rec["name"], generation=rec["generation"], port=req["port"],
                    t3_path=tgt["t3Path"], t3_version=tgt["t3Version"], profile=prof,
                    fetch=tgt.get("fetchT3", False), sample=tgt.get("sampleHTTP", False), cli=rec.get("cli"),
                    first_task=rec.get("firstTask")))

            def sending():
                rec["phase"] = "sending"
                self.journal.put(rec)

            if rec.get("client"):
                cloudcli.check(cfg["codex"], rec["client"])
                if rec.get("toolBinding"):
                    async with self.tool_page(cfg) as page:
                        await toolproof.check_operator(page)
                try:
                    argv = cloudcli.create_args(rec["environment"], rec["client"], version=cfg["codex"]["version"])
                    self.runs.launch(cfg["codex"], argv,
                                     message, rec["nonce"], tgt["turnLimit"], sending, emitter=self.emitter)
                except cloudcli.NotStarted:
                    raise self.not_sent(rec, "codex_unavailable") from None
                except Exception:
                    if rec["phase"] == "sending":
                        raise uncertain("create_unconfirmed") from None
                    raise
                return await self.settle(rec, wait=cloudcli.START_WAIT)

            task = None
            try:
                async with self.browser(cfg) as page:
                    task = await codex.create_task(page, tgt["environment"], message, sending, emitter=self.emitter)
            except Outcome as out:
                if task is None and rec["phase"] == "sending" and out.status != "uncertain":
                    raise uncertain("create_unconfirmed") from None
                if task is None:
                    raise
            except Exception:
                # A relay error while closing does not undo an observed task UUID.
                if task is None and rec["phase"] == "sending":
                    raise uncertain("create_unconfirmed") from None
                if task is None:
                    raise blocked("browser_unavailable") from None
            try:
                if self.journal.by_external(task):
                    raise uncertain("external_id_reused")
                rec.update(phase="created", externalId=task)
                self.journal.put(rec)
            except Outcome:
                raise
            except Exception:
                # The task exists but its record could not be written.
                raise uncertain("create_unrecorded", externalId=task) from None
            self.log("created", req["requestId"])
            return "ok", "", self.prepared(rec)

    async def reconcile(self, rec, external_id, cfg, tgt):
        """Adopt a task after a lost response, only if its page carries this request's nonce."""
        if self.journal.by_external(external_id):
            raise failed("request_conflict")

        def nonce(s):
            return rec["nonce"] in s.split("Page URL:", 1)[-1]

        _, found, _ = await self.read_id(cfg, tgt, external_id, nonce, nonce=rec["nonce"])
        if not found:
            raise failed("reconcile_mismatch")
        rec.update(phase="created", externalId=external_id)
        self.journal.put(rec)
        self.log("reconciled", rec["requestId"])
        return "ok", "", self.prepared(rec)

    # Official CLI ------------------------------------------------------------

    def not_sent(self, rec, reason):
        """The client proved that nothing was submitted. A repeated create may send under a new nonce."""
        rec.update(phase="intent", nonce=secrets.token_hex(16))
        self.journal.put(rec)
        return blocked(reason)

    async def settle(self, rec, external_id="", wait=0):
        """Resolve a send from this request's own client log. Never starts a client."""
        run = await self.runs.wait(rec["nonce"], wait, lambda r: r.thread)
        if run.state == "unsent":
            raise self.not_sent(rec, run.refusal or "client_not_submitted")
        if not run.thread:
            raise uncertain("create_unconfirmed")
        if external_id and external_id != run.thread:
            raise failed("reconcile_mismatch")
        if self.journal.by_external(run.thread):
            raise uncertain("external_id_reused")
        rec.update(phase="created", externalId=run.thread)
        try:
            self.journal.put(rec)
        except Exception:
            raise uncertain("create_unrecorded", externalId=run.thread) from None
        self.log("created", rec["requestId"])
        return "ok", "", self.prepared(rec)

    def archived(self, rec, run):
        """The official client reported this very task as archived, so no follow-up can reach it again.
        Somebody closed it in an interactive client. Recorded, because it is also the proof of that."""
        if run.archived != rec["externalId"]:
            return
        rec["archive"] = "done"
        self.journal.put(rec)
        raise failed("task_archived", externalId=rec["externalId"])

    @staticmethod
    def turn_token(rec):
        return (rec.get("steps") or [rec.get("reread") or {"token": rec["nonce"]}])[-1]["token"]

    async def read_log(self, rec, parse, wait):
        """Counterpart of codex.read_task. The third value describes the evidence, not page text."""
        run = await self.runs.wait(self.turn_token(rec), wait)
        if run.thread and run.thread != rec["externalId"]:
            raise failed("identity_mismatch")
        if run.state == "running":
            return "running", None, {}
        if run.state == "failed":
            raise failed("turn_failed")
        if run.state == "stopped":
            raise failed("turn_cancelled" if run.by == "cancel" else "turn_timeout")
        if run.state == "waiting":
            raise blocked("approval_required", externalId=rec["externalId"])
        if run.state != "completed":
            # No terminal event. The CLI cannot read the task again without another prompt.
            admitted = run.admitted or rec.get("reread") or rec.get("steps")
            raise uncertain("client_lost" if admitted else "submission_unconfirmed")
        parsed = parse(run.text)
        if not parsed:
            return "finished", None, {}
        # Prefer the console output in the stream over the model's own words, and record which it was.
        # 0.177.4 drops the console output of Cloud turns, so `message` is the normal case.
        kind = "reread" if rec.get("reread") and not rec.get("steps") else "command" if parse(run.commands) else "message"
        return "result", parsed, {"receipt": kind, "usage": run.usage}

    async def reread(self, req, cfg, tgt):
        """Recover the result of a turn whose client died. Sends at most one follow-up, which asks for the
        printed line and carries no script, so the work cannot run again. Never runs while the turn is active:
        the official client refuses to submit then."""
        with self.journal.lock():
            rec = self.record(req)
            if rec.get("prep"):
                return rec
            if rec.get("archive"):
                raise failed("task_archived", externalId=rec["externalId"])
            if rec.get("reread"):
                # Another follow-up is allowed only if the first provably submitted nothing.
                if self.runs.read(rec["reread"]["token"]).state != "unsent":
                    return rec
                rec.pop("reread")
            # Asking the model to quote a receipt would spend another turn.
            self.require_turn(cfg, tgt)
            cloudcli.check(cfg["codex"], rec["client"])
            token = secrets.token_hex(16)

            def mark():
                rec["reread"] = {"token": token}
                self.journal.put(rec)

            reason = "codex_unavailable"
            try:
                argv = cloudcli.resume_args(rec["externalId"], rec["client"], version=cfg["codex"]["version"])
                self.runs.launch(cfg["codex"], argv,
                                 cloudcli.reread(token), token, tgt["turnLimit"], mark, emitter=self.emitter)
                run = await self.runs.wait(token, cloudcli.START_WAIT, lambda r: r.thread)
                if run.state != "unsent":
                    return rec
                reason = run.refusal or "client_not_submitted"
                rec.pop("reread", None)
                self.archived(rec, run)
            except cloudcli.NotStarted:
                pass
            rec.pop("reread", None)
            self.journal.put(rec)
            raise blocked(reason, externalId=rec["externalId"])

    async def follow_log(self, cfg, tgt, rec, step, parse, mark):
        """Send one follow-up with `exec resume --cloud`, or only read the log of an earlier one."""
        steps = rec["steps"]
        wait = 25
        if step not in steps:
            require_emitter(self.emitter)
            state, prep, _ = await self.read_log(rec, self.parser(rec), 0)
            if state != "result" or prep != rec["prep"]:
                raise blocked("task_not_finished")
            cloudcli.check(cfg["codex"], rec["client"])
            message = recovery.follow(rec, step["token"], step["action"], tgt["resumeInterrupted"])
            try:
                argv = cloudcli.resume_args(rec["externalId"], rec["client"], version=cfg["codex"]["version"])
                self.runs.launch(cfg["codex"], argv,
                                 message, step["token"], tgt["turnLimit"], mark, emitter=self.emitter)
            except cloudcli.NotStarted:
                steps.remove(step)
                self.journal.put(rec)
                raise blocked("codex_unavailable") from None
            wait = FOLLOW_WAIT
        run = await self.runs.wait(step["token"], wait)
        if run.state == "unsent":
            steps.remove(step)
            self.journal.put(rec)
            self.archived(rec, run)
            raise blocked(run.refusal or "client_not_submitted")
        if run.state != "completed" or run.thread != rec["externalId"]:
            return None
        return parse(run.text)

    async def retire(self, req, rec):
        """The CLI has no Cloud archive. Clean what this adapter left running, then hand over."""
        fields = {"externalId": rec["externalId"]}
        if (req["environmentId"] != rec.get("prep", {}).get("environmentId", "")
                or req["port"] != rec["args"]["port"]):
            raise blocked("archive_identity_missing", **fields)
        if self.runs.read(self.turn_token(rec)).state == "running":
            raise blocked("turn_running", **fields)
        if rec.get("guest") and rec.get("prep") and not rec["prep"].get("closed"):
            await self.follow(req, "clean")
            if not self.record(req)["prep"].get("closed"):
                raise uncertain("cleanup_unconfirmed", **fields)
        if rec.get("archive") == "done":
            return "ok", "archived", fields
        raise blocked("archive_manual", **fields)

    # read-only ---------------------------------------------------------------

    async def lookup(self, req):
        """Local journal only. No browser, no external effect.

        An unsettled CLI send is resolved from its own log, which updates the journal."""
        if req["externalId"]:
            rec = self.journal.by_external(req["externalId"])
        else:
            rec = self.journal.get(req["requestId"])
            if not rec:
                hits = self.journal.by_generation(req["name"], req["generation"])
                if len(hits) > 1:
                    raise failed("state_corrupt")
                rec = hits[0] if hits else None
        if not rec:
            raise failed("not_found")
        self.same_transport(rec)
        if rec["name"] != req["name"] or rec["generation"] != req["generation"]:
            raise failed("generation_mismatch")
        if rec["phase"] in ("intent", "sending") and rec.get("client"):
            with self.journal.lock():
                rec = self.journal.get(rec["requestId"])
                # Never release a reservation based on a snapshot taken while
                # create holds the journal, or on an intent older than its log.
                if rec["phase"] == "intent" and self.runs.read(rec["nonce"]).state != "missing":
                    rec["phase"] = "sending"
                    self.journal.put(rec)
                if rec["phase"] == "sending":
                    await self.settle(rec, req["externalId"])
            if rec["phase"] != "created":
                raise failed("not_created")
        if rec["phase"] == "intent":
            raise failed("not_created")
        if rec["phase"] == "sending":
            raise uncertain("create_unconfirmed")
        return "ok", "prepared" if rec.get("prep") else "created", self.prepared(rec)

    async def observe(self, req):
        rec = self.record(req)
        cfg, tgt = self.settings(rec)
        parse = self.parser(rec)
        state, _, _ = await self.read(cfg, tgt, rec, parse, wait=0, expand=False)
        reason = {"result": "prepared", "running": "turn_running", "idle": "turn_idle",
                  "finished": "turn_finished", "model_unavailable": "model_unavailable"}[state]
        return "ok", reason, self.prepared(rec)

    # preparation and verification -------------------------------------------

    def parser(self, rec):
        if rec.get("guest"):
            step = rec["steps"][-1] if rec.get("steps") else None
            return lambda s: recovery.result(rec, s, step)
        return lambda s: profiles.result(s, rec["nonce"], rec["profile"], cli=bool(rec.get("cli")),
                                         first_task=rec.get("firstTask"), diagnostics=bool(rec.get("startupProbe")),
                                         sample=rec.get("startupSample"))

    async def read(self, cfg, tgt, rec, parse, **kw):
        if rec.get("client"):
            state, prep, evidence = await self.read_log(rec, parse, kw.get("wait", 0))
            if rec.get("toolBinding") and state == "result":
                if rec.get("archive"):
                    raise blocked("task_closed")
                async with self.tool_page(cfg) as page:
                    evidence["toolProof"] = await toolproof.observe(page, tgt, rec, self.runs, prep)
            return state, prep, evidence
        return await self.read_id(cfg, tgt, rec["externalId"], parse, nonce=rec["nonce"], **kw)

    @contextlib.asynccontextmanager
    async def tool_page(self, cfg):
        try:
            async with self.browser(cfg) as page:
                yield page
        except Outcome:
            raise
        except Exception:
            raise blocked("result_not_visible") from None

    async def read_id(self, cfg, tgt, external_id, parse, **kw):
        out = None
        try:
            async with self.browser(cfg) as page:
                out = await codex.read_task(page, tgt["environment"], external_id, parse, **kw)
        except Outcome:
            if out is None:
                raise
        except Exception:
            if out is None:
                raise blocked("browser_unavailable") from None
        return out

    async def bootstrap(self, req):
        """The preparation turn is sent with create. Collect and record its result."""
        rec = self.record(req)
        self.same_profile(req, rec)
        if rec.get("startupFailure"):
            raise failed("probe_" + rec["startupFailure"]["state"])
        if rec.get("prep") and not rec.get("toolBinding"):
            self.first_task(rec, rec["prep"])
            return "ok", "prepared", self.prepared(rec)
        cfg, tgt = self.settings(rec)
        for attempt in range(2):
            try:
                state, prep, evidence = await self.read(cfg, tgt, rec, self.parser(rec), wait=PREP_WAIT, expand=True)
                break
            except Outcome as out:
                if "startup" in out.fields and not rec.get("prep"):
                    with self.journal.lock():
                        if self.journal.get(rec["requestId"]) != rec:
                            raise uncertain("record_changed")
                        rec["startupFailure"] = out.fields["startup"]
                        self.journal.put(rec)
                if not attempt and tgt.get("recoverTurn") and out.reason in ("client_lost", "submission_unconfirmed"):
                    rec = await self.reread(req, cfg, tgt)
                    continue
                raise
        if state == "model_unavailable":
            raise failed("model_unavailable", externalId=rec["externalId"])
        if state == "running":
            raise blocked("turn_running", externalId=rec["externalId"])
        if state == "idle":
            raise blocked("result_not_visible", externalId=rec["externalId"])
        if state != "result":
            # The turn ended without the line: refused, failed or answered otherwise.
            # Never resend into the same task. A new generation is the recovery path.
            raise failed("preparation_missing", externalId=rec["externalId"])
        with self.journal.lock():
            current = self.journal.get(rec["requestId"])
            if current.get("archive") or current.get("startupFailure") or rec.get("toolBinding") and current != rec:
                raise uncertain("record_changed")
            if current.get("prep") and current["prep"] != prep:
                raise failed("result_changed")
            current["prep"] = prep
            if rec.get("client"):
                current["turn"] = evidence
            self.journal.put(current)
        # Recorded first, so a failed first task stays verifiable and its task archivable.
        self.first_task(current, prep)
        self.log("prepared", req["requestId"])
        return "ok", "prepared", self.prepared(current)

    async def verify(self, req):
        rec = self.record(req)
        self.same_profile(req, rec)
        if rec.get("archive") or rec.get("prep", {}).get("closed"):
            raise blocked("task_closed")
        if rec.get("prep", {}).get("pending"):
            raise blocked("interrupted_run")
        if rec.get("prep", {}).get("fault"):
            fault = rec["prep"]["fault"]
            raise Outcome(recovery.FAULTS[fault], fault, **self.prepared(rec))
        if rec.get("steps") and "after" not in rec["steps"][-1]:
            raise uncertain("followup_unconfirmed")
        prof = rec["profile"]
        profiles.compatibility(prof)
        if not rec.get("prep"):
            raise blocked("not_prepared", externalId=rec["externalId"])
        cfg, tgt = self.settings(rec)
        state, prep, _ = await self.read(cfg, tgt, rec, self.parser(rec), wait=VERIFY_WAIT, expand=True, history=bool(rec.get("guest")))
        fields = self.prepared(rec)
        if state != "result":
            raise blocked("result_not_visible", **fields)
        if prep != rec["prep"]:
            raise failed("result_changed", **fields)
        profiles.evaluate(prep, prof, cli=bool(rec.get("cli")))
        self.first_task(rec, prep)
        if req["environmentId"] != prep["environmentId"]:
            raise failed("environment_mismatch", **fields)
        if rec.get("toolBinding"):
            with self.journal.lock():
                if self.journal.get(rec["requestId"]) != rec:
                    raise uncertain("record_changed", **fields)
                rec["toolVerified"] = rec["turn"]["toolProof"]
                self.journal.put(rec)
        # A CLI receipt describes the turn that produced it. It says nothing about a server afterwards.
        return "ok", "turn_receipt" if rec.get("client") else "", {**fields, "verified": True}

    def first_task(self, rec, prep):
        try:
            tasks.check(rec, prep)
        except Outcome as out:
            raise Outcome(out.status, out.reason, **self.prepared(rec)) from None

    # task lifecycle ---------------------------------------------------

    async def wake(self, req):
        rec = self.record(req)
        raise blocked("wake_unsupported", **self.prepared(rec))

    async def cancel(self, req):
        """Interrupt the running turn through the client that sent it. Writes nothing to the journal: the
        client's own log and its parent's notes are the evidence, for this and for every later reading."""
        rec = self.record(req)
        self.settings(rec)
        fields = self.prepared(rec)
        if not rec.get("client"):
            raise blocked("cancel_unsupported", **fields)
        run, attended = await self.runs.cancel(self.turn_token(rec), cloudcli.CANCEL_WAIT)
        if run.thread and run.thread != rec["externalId"]:
            raise failed("identity_mismatch")
        if run.state in ("completed", "failed", "unsent"):
            return "ok", "turn_ended", fields
        if run.state == "stopped":
            return "ok", "cancelled", fields
        if run.state == "running" and attended:
            raise uncertain("cancel_unconfirmed", **fields)
        # No client is left to carry the interruption. The turn may still be running in Cloud.
        raise blocked("cancel_unavailable", **fields)

    async def capabilities(self, req):
        """Local description of the configured target. Starts no client and reads no account."""
        cfg = self.load_config()
        _, tgt = config.target(cfg, req["target"])
        if not tgt.get("client"):
            raise blocked("capabilities_unsupported")
        levels = {**cloudcli.CAPABILITIES, "accountUser": "automatic" if tgt["client"].get("user") else "disabled",
                  "reread": "automatic" if tgt["recoverTurn"] else "disabled",
                  "recoverServer": "automatic" if tgt["preserveState"] else "disabled"}
        if tgt.get("toolEnvironment"):
            levels.update(commandOutput="conditional", archive="conditional")
        if self.emitter is None:
            levels.update(create="disabled", resume="disabled", reread="disabled", recoverServer="disabled")
        return "ok", "", {**cloudcli.references(tgt["client"], tgt["environment"]), "capabilities": levels}

    async def recover(self, req):
        return await self.follow(req, "recover")

    async def check_recovery(self, req):
        return await self.follow(req, "recover", read_only=True)

    async def follow(self, req, action, read_only=False):
        with self.journal.lock():
            rec = self.record(req)
            if not rec.get("guest"):
                raise blocked("recover_unsupported", **self.prepared(rec))
            cfg, tgt = self.settings(rec)
            prep = rec.get("prep")
            if not tgt["preserveState"] or rec.get("archive") or not prep:
                raise blocked("task_not_recoverable")
            if (not req["environmentId"] or req["environmentId"] != prep["environmentId"]
                    or req["port"] != rec["args"]["port"] or req["target"] not in ("", rec["target"])):
                raise failed("identity_mismatch")
            if action == "recover":
                self.same_profile(req, rec)
            steps = rec.setdefault("steps", [])
            step = next((x for x in steps if x["id"] == req["requestId"]), None)
            if step:
                if step != steps[-1] or step["action"] != action:
                    raise failed("request_conflict")
                if "after" in step:
                    return self.finish(action, rec, step["after"])
            elif read_only or steps and "after" not in steps[-1]:
                raise uncertain("followup_unconfirmed")
            elif action == "recover" and rec["guest"] != recovery.DIGEST:
                raise blocked("guest_changed")
            elif prep.get("closed"):
                raise blocked("task_closed")
            elif action == "recover" and prep.get("fault") in DEFINITIVE:
                # A lost directory, another boot or another identity does not change back.
                raise Outcome(recovery.FAULTS[prep["fault"]], prep["fault"], **self.prepared(rec))
            else:
                # Both restart and cleanup are model prompts. An existing step
                # above can still be reconciled without issuing another one.
                self.require_turn(cfg, tgt)
                step = dict(id=req["requestId"], before=prep, action=action, token=secrets.token_hex(16))

            def mark():
                steps.append(step)
                self.journal.put(rec)

            def parse(text):
                return recovery.result(rec, text, step)

            try:
                if rec.get("client"):
                    after = await self.follow_log(cfg, tgt, rec, step, parse, mark)
                else:
                    async with self.browser(cfg) as page:
                        if step not in steps:
                            previous = self.parser(rec)
                            message = recovery.follow(rec, step["token"], action, tgt["resumeInterrupted"])
                            await codex.follow_task(page, rec, previous, message, mark, emitter=self.emitter)
                            after = await codex.wait_follow(page, rec, parse)
                        else:
                            _, after, _ = await codex.read_task(page, rec["environment"], rec["externalId"],
                                                               parse, wait=25, nonce=rec["nonce"], history=True)
                if not after:
                    raise uncertain("followup_unconfirmed")
                step["after"] = rec["prep"] = after
                self.journal.put(rec)
            except Exception as exc:
                if step in steps:
                    raise uncertain("followup_unconfirmed") from None
                if isinstance(exc, Outcome):
                    raise
                raise blocked("browser_unavailable") from None
            return self.finish(action, rec, after)

    def finish(self, action, rec, after):
        """Map a recorded follow-up receipt to the contract. Replays map identically."""
        fields = self.prepared(rec)
        fault = after.get("fault")
        if action == "clean":
            if after.get("closed"):
                return "ok", "closed", fields
            raise Outcome(recovery.FAULTS.get(fault, "uncertain"), fault or "followup_unconfirmed", **fields)
        if fault:
            raise Outcome(recovery.FAULTS[fault], fault, **fields)
        if after.get("pending"):
            return "blocked", "interrupted_run", fields
        return "ok", after.get("mode", ""), fields

    def archive_proof(self, req, rec, cfg, tgt):
        """Bind the pending click to its exact destroy, operator, target and task receipt."""
        request = {k: v for k, v in req.items() if k != "action"}
        receipt = {k: v for k, v in rec.items() if k not in ("archive", "archiveProof")}
        account = {k: cfg[k] for k in ("mac", "chromeProfile", "operator")}
        log = toolproof.journal(self.runs, rec)[0] if rec.get("toolBinding") else None
        return toolproof.digest([request, receipt, account, tgt, log])

    def confirm_archive(self, req, rec, cfg, tgt):
        """Call with the journal locked. Never infer a click from a different operation."""
        if self.journal.get(rec["requestId"]) != rec:
            raise uncertain("record_changed")
        if rec.get("archiveProof") != self.archive_proof(req, rec, cfg, tgt):
            raise uncertain("archive_unconfirmed")
        rec["archive"] = "done"
        self.journal.put(rec)

    async def check_archive(self, req):
        rec = self.record(req)
        cfg, tgt = self.settings(rec)
        fields = {"externalId": rec["externalId"]}
        steps = rec.get("steps") or []
        if (rec.get("guest") and not rec.get("archive") and steps and steps[-1]["id"] == req["requestId"]
                and steps[-1]["action"] == "clean" and "after" not in steps[-1]):
            # destroy lost its reply during cleanup. Read that receipt only. The archive was not clicked.
            with contextlib.suppress(Outcome):
                await self.follow(req, "clean", read_only=True)
            raise uncertain("archive_unconfirmed", **fields)
        # A hybrid target may have a pending click. Never click again on reconciliation.
        if (not (tgt.get("archiveTask") or rec.get("client")) or req["environmentId"] != rec.get("prep", {}).get("environmentId", "")
                or req["port"] != rec["args"]["port"] or rec.get("archive") not in ("sending", "done")):
            raise uncertain("archive_unconfirmed", **fields)
        try:
            if rec["archive"] == "sending" or "archiveProof" in rec:
                if rec.get("archiveProof") != self.archive_proof(req, rec, cfg, tgt):
                    raise uncertain("archive_unconfirmed")
            if rec["archive"] == "sending":
                url = codex.task_url(rec["externalId"])
                async with self.browser(cfg) as page:
                    await page.open(url)
                    await codex.archived(page, url, strict=bool(rec.get("toolBinding")))
                with self.journal.lock():
                    self.confirm_archive(req, rec, cfg, tgt)
        except Exception:
            raise uncertain("archive_unconfirmed", **fields) from None
        return "ok", "archived", fields

    async def destroy(self, req):
        rec = self.record(req)
        cfg, tgt = self.settings(rec)
        if rec.get("client") and not rec.get("toolBinding"):
            return await self.retire(req, rec)
        fields = {"externalId": rec["externalId"]}
        if not tgt.get("archiveTask"):
            raise blocked("archive_manual", **fields)
        if (req["target"] not in ("", rec["target"])
                or req["environmentId"] != rec.get("prep", {}).get("environmentId", "")
                or req["port"] != rec["args"]["port"]):
            raise blocked("archive_identity_missing", **fields)
        if rec.get("guest") and rec.get("prep") and not rec["prep"].get("closed"):
            await self.follow(req, "clean")
            rec = self.record(req)
            if not rec["prep"].get("closed"):
                raise uncertain("cleanup_unconfirmed", **fields)
        if rec.get("archive") == "done":
            return await self.check_archive(req)
        if rec.get("archive"):
            raise uncertain("archive_unconfirmed", **fields)
        if rec.get("toolBinding") and (not rec.get("toolVerified") or not rec.get("prep")):
            raise blocked("archive_not_ready", **fields)
        with self.journal.lock():
            current = self.journal.get(rec["requestId"])
            if current != rec:
                raise uncertain("record_changed", **fields)

            def mark():
                current["archiveProof"] = self.archive_proof(req, current, cfg, tgt)
                current["archive"] = "sending"
                self.journal.put(current)

            try:
                async with self.browser(cfg) as page:
                    if rec.get("toolBinding"):
                        await toolproof.observe(page, tgt, rec, self.runs, rec["prep"], mark)
                    else:
                        await codex.archive_task(page, rec, self.parser(rec), mark)
                self.confirm_archive(req, current, cfg, tgt)
            except Exception:
                if current.get("archive"):
                    raise uncertain("archive_unconfirmed", **fields) from None
                raise blocked("archive_not_ready", **fields) from None
        return "ok", "archived", fields


def main(raw, adapter=None):
    """Run one request. Returns the single stdout document."""
    try:
        if isinstance(raw, bytes):
            try:
                raw = raw.decode()
            except UnicodeDecodeError:
                raise failed("invalid_json") from None
        req = parse(raw, task=getattr(adapter, "revision_checks", False))
    except Outcome as out:
        return response(out.status, out.reason)
    adapter = adapter or Adapter()
    try:
        status, reason, fields = asyncio.run(adapter.handle(req))
    except Outcome as out:
        status, reason, fields = out.status, out.reason, out.fields
    except Exception:
        # Effects are journaled before they happen, so a crash here is reported, not hidden.
        status, reason, fields = "failed", "internal_error", {}
    fields = {k: v for k, v in fields.items() if k in ("externalId", "environmentId", "bootId", "verified")
              or req["action"] in ("check_bootstrap", "check_attachment", "continue_bootstrap", "continue_wait") and k == "probeId"
              or req["action"] == "capabilities" and k in ("accountRef", "projectRef", "capabilities")}
    if req["externalId"] and not fields.get("externalId") and req["action"] != "create":
        fields["externalId"] = req["externalId"]
    return response(status, reason, **fields)
