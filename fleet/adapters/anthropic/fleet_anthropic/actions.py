"""Lifecycle actions. Each one is idempotent per requestId and records intent before any effect."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import os
import secrets
import time

from . import turns
from . import claude, claude_code, guest, journal, presence, project
from .journal import CLAIMED, DONE, SENDING, SENT
from .protocol import TAILNET_IP, Stop, blocked, failed, response, uncertain

GUEST_BLOCKED = {"t3_missing", "t3_version_mismatch", "fleet_missing", "fleet_mismatch",
                 "fleet_profile_mismatch", "openssl_missing", "tailscale_missing", "archive_unavailable"}
# Channel codes whose effect in the VM is unknown: never resent, settled by discard or check.
CHANNEL_UNCERTAIN = {"channel_pending"}
CHANNEL_REASONS = {"key": "channel_key_ready", "open": "channel_opened", "discard": "channel_discarded",
                   "check": "channel_closed"}


def capable(profile):
    """Refuse, before any effect, what this adapter cannot provide or prove in an Anthropic VM.

    agentHomeSync and revision belong to the coordinator's integration adapter. They are accepted,
    not applied and not proven here, so the Go wire format stays unchanged.
    """
    if profile.os not in ("", "linux"):
        blocked("unsupported_os")
    for table, items, reason in ((guest.TOOLS, profile.tools, "unsupported_tool"),
                                 (guest.AGENTS, profile.agents, "unsupported_agent")):
        if any(level == "required" and name not in table for name, level in items.items()):
            blocked(reason)
    if profile.cpa:
        blocked("cpa_unsupported")
    if profile.transport:
        blocked("transport_unsupported")
    if profile.desktop == "required":
        blocked("desktop_unsupported")
    if profile.peers or profile.scope:
        blocked("mesh_unsupported")


def prepared(target):
    """Refuse, before spending a session, a Bun project that is missing, unsafe or not the approved one."""
    if target.bunProject:
        project.approved(target.bunProject)


def creatable(target, gen, name):
    """Without a terminal, sessions come from a self-hosted environment or a routine. Any other needs a
    person, and a prepared handoff is never bypassed: it may already have a session."""
    handoff = (gen or {}).get("handoff")  # written by handoff.py
    if handoff and handoff["target"] != (name or "default"):
        failed("target_mismatch")
    if handoff and not (target.cli and target.cli.hosted):
        blocked("handoff_target_changed")
    if handoff and not handoff.get("session"):
        blocked("create_handoff_pending")
    if target.cli and not (handoff or target.cli.create or target.cli.routine):
        blocked("create_interactive_only")


def guest_code(code):
    if code == "ok":
        return
    if code in GUEST_BLOCKED or code.startswith("missing_"):
        blocked(code)
    failed(code)


class Adapter:
    def __init__(self, cfg, *, browser=None, ready=None, sleep=asyncio.sleep, clock=time.monotonic,
                 limits=None, emitter=None):
        self.emitter = emitter
        self.cfg = cfg
        self.browser = browser or claude.mac_chrome
        self.ready = ready or claude.chrome_ready
        self.sleep = sleep
        self.clock = clock
        self.limits = {**claude.LIMITS, **(limits or {})}
        self.effect = False
        self.external = ""
        self.deadline = None

    async def run(self, request):
        self.effect = False
        self.external = ""
        self.deadline = self.clock() + self.limits["budget"]
        try:
            with journal.machine(self.cfg.stateDir, request.name) as m:
                if request.action in ("check_bootstrap", "check_verify", "check_wake", "check_recover"):
                    return await self.check_turn(request, m)
                return await getattr(self, request.action)(request, m)
        except Stop as stop:
            return response(stop.status, stop.reason, externalId=self.external)
        except claude.BrowserError:
            status = "uncertain" if self.effect else "blocked"
            return response(status, "browser_error", externalId=self.external)
        except Exception:
            status = "uncertain" if self.effect else "failed"
            return response(status, "internal_error", externalId=self.external)

    # Shared steps

    def remote(self, target):
        """The official client. It needs no browser slot: only the machine lock serializes it."""
        return claude_code.Remote(target.cli, self.cfg.stateDir, sleep=self.sleep, clock=self.clock,
                                  limits=self.limits, deadline=self.deadline, emitter=self.emitter)

    def withdraw(self, m, op):
        """The client refused before queueing anything, so the same request may send again."""
        self.effect = False
        m.advance(op, CLAIMED)

    async def browser_slot(self):
        """Wait a bounded time for the operator's Chrome. Nothing has been sent while waiting."""
        end = self.clock() + self.limits["queue"]
        if self.deadline is not None:
            end = min(end, self.deadline)
        while (fd := journal.try_browser(self.cfg.stateDir)) is None:
            if self.clock() >= end:
                blocked("browser_busy")
            await self.sleep(self.limits["step"])
        return fd

    @asynccontextmanager
    async def session(self, target):
        if target.cli:
            yield self.remote(target)
            return
        self.ready(self.cfg)
        fd = await self.browser_slot()
        try:
            async with self.browser(self.cfg) as chrome:
                ui = claude.Claude(chrome, self.cfg, target, sleep=self.sleep, clock=self.clock,
                                   limits=self.limits, deadline=self.deadline, emitter=self.emitter)
                try:
                    yield ui
                finally:
                    await ui.finish()
        finally:
            os.close(fd)

    def known(self, m, req, *, live=True):
        gen = m.generation(req.generation)
        if not gen or not gen.get("externalId"):
            failed("not_found")
        if req.externalId != gen["externalId"]:
            failed("external_id_mismatch")
        if gen["target"] != (req.target or "default"):
            failed("target_mismatch")
        self.external = gen["externalId"]
        if live and gen.get("archived"):
            failed("archived")
        return gen

    def turn_operation(self, m, gen, req):
        """Refuse before writing an intent, a bootstrap seal or a presence fence."""
        op = gen["ops"].get(req.requestId)
        if op is not None:
            m.operation(gen, req)  # validate even an unsent intent against the original request
        if not op or op["phase"] not in (SENDING, SENT, DONE):
            turns.require(self.emitter)
        return op or m.operation(gen, req)

    def finish(self, m, op, result):
        m.advance(op, DONE, result=result)
        return result

    def params(self, req, gen, mode, eid=""):
        target = self.cfg.targets.get(gen.get("target") or "default")
        image = target.image.params() if target and target.image else []
        return {"mode": mode, "dir": f"{req.name}-g{req.generation}", "port": gen["port"],
                "t3": self.cfg.t3Version, "checks": guest.checks(req.profile), "eid": eid,
                "seal": gen.get("seal", ""), "image": image, "sid": gen["sessionHash"]}

    def claim(self, m, op, gen, req, kind, value, reason):
        """Bind an identity to this machine generation. Another owner means crossed state."""
        if not journal.claim(self.cfg.stateDir, kind, value, req.name, req.generation):
            self.finish(m, op, response("failed", reason, externalId=gen["externalId"]))
            failed(reason)

    @staticmethod
    def unanswered(gen, current):
        """Messages of this generation that were, or may have been, sent without a proof yet."""
        for op in gen["ops"].values():
            for item, parent in ((op, None), (op.get("stop"), op)):
                if not item or item is current or item.get("answered"):
                    continue
                if parent is not None and parent.get("stopped"):
                    continue
                if item.get("phase") in (SENDING, SENT):
                    yield item

    async def gate(self, ui, m, gen, op, *, closing=False):
        """Refuse a new message while an earlier one has no visible proof. Sends nothing.

        The earlier request resumes with its own requestId. A proof that has since appeared settles
        it here, so a finished turn never blocks the next one. Reading may expand finished command
        outputs, as wait() does, and never answers a permission prompt. When closing, a turn that the
        runner reported as over does not hold back the stop, even without a proof of what it did.
        """
        official = isinstance(ui, claude_code.Remote)
        for other in list(self.unanswered(gen, op)):
            kind, marker = other.get("kind"), other.get("marker")
            ui.marker = marker
            if kind in guest.KINDS and await ui.wait(lambda s: guest.proof(s, kind, marker),
                                                     self.limits["confirm"]):
                other["answered"] = True
                m.save()
                continue
            if official:
                turn = ui.turn(marker)
                if closing and turn.over:
                    continue
                blocked("permission_required" if turn.state == "permission" else "previous_unconfirmed")
            s = await ui.snapshot()
            if claude.PERMISSION in s:
                blocked("permission_required")
            if 'button "Stop"' in s:
                blocked("session_busy")
            blocked("previous_unconfirmed")

    async def converse(self, ui, m, gen, op, kind, params, *, serve=False, timeout=None, extra=None):
        """Send one fixed command message, or resume waiting for it. Never sends twice.

        With `extra`, a successful proof also needs that parser's value from the same page, and the
        result is the pair (proof, value)."""
        if op["phase"] == CLAIMED:
            turns.require(self.emitter)
        url = claude.CLOUD + "/" + gen["session"]
        await ui.open(url)
        if op["phase"] == CLAIMED:
            await self.gate(ui, m, gen, op, closing=kind == "STOP")
            op["kind"] = kind
            enrollment = None

            def prepare_remote():
                # The official client calls this only after checking the account and quota.
                nonlocal enrollment
                body = ui.deliverable(params, m.data["name"], m.number(gen), op["marker"])
                if kind == "VERIFY" and ui.cli.delivery and ui.cli.delivery.presence:
                    enrollment, body["presence"] = presence.enroll(
                        ui.cli, gen, m.data["name"], m.number(gen), op["marker"])
                return guest.prompt(kind, op["marker"], body, serve=serve)

            async def mark():
                self.effect = True
                # Persist the fence with the intent, before any possible restart. A
                # later proof may only lift the fence set by its own verify turn.
                if op.get("action") in ("wake", "recover", "verify"):
                    gen["serviceProbe"] = enrollment or {"marker": op["marker"], "verified": False}
                m.advance(op, SENDING)
            try:
                message = prepare_remote if isinstance(ui, claude_code.Remote) else guest.prompt(
                    kind, op["marker"], params, serve=serve)
                await ui.send(message, op["marker"], mark)
            except claude_code.Refused:
                self.withdraw(m, op)
                raise
            m.advance(op, SENT)
        elif op["phase"] == SENDING:
            self.effect = True
            if not await ui.delivered(op["marker"]):
                uncertain("send_unconfirmed")
            m.advance(op, SENT)
        self.effect = True
        ui.marker = op["marker"]

        def found(s):
            p = guest.proof(s, kind, op["marker"])
            if p is None or extra is None:
                return p
            value = extra(s) if p.code == "ok" else ()
            return None if value is None else (p, value)
        got = await ui.wait(found, timeout or self.limits["turn"])
        if got is None:
            if isinstance(ui, claude_code.Remote):
                ui.unproven(op["marker"])
            uncertain("result_pending")
        p = got[0] if extra else got
        op["answered"] = True
        m.save()
        if p.sid != gen["sessionHash"]:
            self.finish(m, op, response("failed", "identity_mismatch", externalId=gen["externalId"]))
            failed("identity_mismatch")
        if op.get("action") in ("wake", "recover", "verify"):
            if gen.get("serviceProbe", {}).get("marker", op["marker"]) != op["marker"]:
                self.finish(m, op, response("failed", "probe_superseded", externalId=gen["externalId"]))
                failed("probe_superseded")
            if p.code == "ok" and p.boot == "-":
                self.finish(m, op, response("failed", "boot_unconfirmed", externalId=gen["externalId"]))
                failed("boot_unconfirmed")
        return got

    def settle(self, m, op, gen, p, reason, **extra):
        """Record a guest result for replay and turn its code into a protocol status."""
        boot = "" if p.boot == "-" else p.boot
        try:
            guest_code(p.code)
        except Stop as stop:
            self.finish(m, op, response(stop.status, stop.reason, externalId=gen["externalId"], bootId=boot))
            raise
        if boot:
            gen["bootId"] = boot
        return self.finish(m, op, response("ok", reason, externalId=gen["externalId"], bootId=boot, **extra))

    # Actions

    async def preflight(self, req, m):
        """Read-only gate before the coordinator spends a session: configuration, target, profile,
        this generation's journal and the Chrome relay status, or the official client, its login, the
        checkout and the replies folder. Opens no tab and sends nothing. A busy browser is transient
        and left to create, which waits for its slot."""
        target = self.cfg.target(req.target)
        if req.externalId or req.environmentId:
            failed("invalid_request")
        capable(req.profile)
        gen = m.generation(req.generation)
        if gen:
            if gen.get("externalId"):
                failed("generation_exists")
            if any(o["action"] == "create" and o["phase"] in (SENDING, SENT) for o in gen["ops"].values()):
                blocked("create_unconfirmed")
        turns.require(self.emitter)
        prepared(target)
        creatable(target, gen, req.target)
        if target.cli:
            self.remote(target).check(create=True)
        else:
            self.ready(self.cfg)
        return response("ok", "preflight_ready")

    def bind(self, req, m, gen, op, session):
        """Tie a created session to this machine generation, once."""
        sid = claude.session_hash(session)
        external = "ant-" + sid[:32]
        # Another machine's session reached by a stray navigation is never bound. The message
        # went somewhere, so the outcome stays uncertain and nothing is resent.
        if any(g.get("externalId") == external for g in m.data["generations"].values()) or \
                not journal.claim(self.cfg.stateDir, "session", sid, req.name, req.generation):
            uncertain("session_crossed")
        gen.update(session=session, sessionHash=sid, externalId=external)
        self.external = external
        m.advance(op, SENT)
        return sid

    def answered_create(self, req, m, gen, op, target):
        """Find a create whose acknowledgement was lost by its marker in the evidence. Sends nothing.

        False leaves it unconfirmed: the absence of evidence never proves that no session exists."""
        if not target.cli or op.get("stray") or gen.get("target") != (req.target or "default"):
            return False
        replies = self.remote(target).replies
        try:
            replies.check()
            session = gen.get("session") or (gen.get("handoff") or {}).get("session") or replies.find(op["marker"])
            p = session and guest.proof(replies.read(session), "ID", op["marker"])
        except OSError:
            return False
        except Stop as stop:
            uncertain(stop.reason)
        if not session:
            return False
        if not gen.get("externalId"):
            self.bind(req, m, gen, op, session)
        if not p:
            # The session is known, as after an acknowledged create. The boot id comes with bootstrap.
            self.finish(m, op, response("ok", "identity_pending", externalId=gen["externalId"]))
            return True
        if p.sid != gen["sessionHash"]:
            uncertain("session_crossed")
        self.external = gen["externalId"]
        op["answered"] = True
        self.settle(m, op, gen, p, "created")
        return True

    async def create(self, req, m):
        target = self.cfg.target(req.target)
        if req.externalId:
            failed("invalid_request")
        gen = m.generation(req.generation)
        if gen:
            op = gen["ops"].get(req.requestId)
            if op is not None:
                m.operation(gen, req)  # refuses changed arguments
                if op["phase"] == DONE:
                    return op["result"]
                if op["phase"] != CLAIMED:
                    if self.answered_create(req, m, gen, op, target):
                        return op["result"]
                    uncertain("create_unconfirmed")
            elif gen.get("externalId"):
                failed("generation_exists")
            elif any(o["action"] == "create" and o["phase"] in (SENDING, SENT) for o in gen["ops"].values()):
                uncertain("create_unconfirmed")
        capable(req.profile)
        handoff = gen and gen.get("handoff")
        if not handoff or not handoff.get("session"):
            turns.require(self.emitter)
        prepared(target)
        creatable(target, gen, req.target)
        gen = m.generation(req.generation, create=True)
        gen["target"] = req.target or "default"
        op = m.operation(gen, req)
        op["kind"] = "ID"
        if handoff := gen.get("handoff"):
            # The person already sent this message. Bind their session and read. Never send another.
            op["marker"] = handoff["marker"]
            m.save()
            try:
                if self.answered_create(req, m, gen, op, target):
                    return op["result"]
            except Stop as stop:
                if op["phase"] != CLAIMED:
                    raise
                blocked(stop.reason)  # nothing was sent, so `adopt` can still correct the session
            blocked("replies_unavailable")
        async with self.session(target) as ui:
            async def mark():
                self.effect = True
                m.advance(op, SENDING)
            try:
                session = await ui.new_session(guest.prompt("ID", op["marker"], {"mode": "id"}), mark,
                                               op["marker"])
            except claude_code.Refused:
                self.withdraw(m, op)
                raise
            except Stop as stop:
                if stop.reason == "environment_unconfirmed":
                    # Never bound later by a reply. Kept so the operator can find and archive it.
                    op["stray"] = ui.session
                    m.save()
                raise
            sid = self.bind(req, m, gen, op, session)
            ui.marker = op["marker"]
            try:
                p = await ui.wait(lambda s: guest.proof(s, "ID", op["marker"]), self.limits["turn"])
            except Stop:
                p = None
            if p is None:
                return self.finish(m, op, response("ok", "identity_pending", externalId=self.external))
            op["answered"] = True
            if p.sid != sid:
                return self.finish(m, op, response("failed", "identity_mismatch", externalId=self.external))
            return self.settle(m, op, gen, p, "created")

    async def lookup(self, req, m):
        """Local journal and, with the official client, local replies. No browser, no provider call."""
        target = self.cfg.target(req.target)
        gen = m.generation(req.generation)
        if not gen:
            failed("not_found")
        if not gen.get("externalId"):
            for op in gen["ops"].values():
                if op["action"] == "create" and op["phase"] in (SENDING, SENT):
                    self.answered_create(req, m, gen, op, target)
        if gen.get("externalId"):
            if req.externalId and req.externalId != gen["externalId"]:
                failed("external_id_mismatch")
            return response("ok", "archived" if gen.get("archived") else "known",
                            externalId=gen["externalId"], environmentId=gen.get("environmentId", ""),
                            bootId=gen.get("bootId", ""))
        if any(op["action"] == "create" and op["phase"] in (SENDING, SENT) for op in gen["ops"].values()):
            uncertain("create_unconfirmed")
        failed("not_found")

    async def observe(self, req, m):
        """Read the session page. Sends nothing."""
        target = self.cfg.target(req.target)
        gen = self.known(m, req, live=False)
        ids = {"externalId": gen["externalId"], "environmentId": gen.get("environmentId", "")}
        if gen.get("archived"):
            return response("ok", "archived", **ids)
        if target.cli and target.cli.delivery and target.cli.delivery.presence:
            return await presence.observe(target.cli, self.cfg.stateDir, gen, req)
        if target.cli:
            # The client has no read command, and an old reply says nothing about the present. The
            # runner does: its metrics while it holds the session, and its report when it lets go.
            ui = self.remote(target)
            await ui.open(claude.CLOUD + "/" + gen["session"])
            if state := ui.state():
                return response("ok", state, bootId=gen.get("bootId", ""), **ids)
            blocked("observe_unavailable")
        async with self.session(target) as ui:
            s = await ui.open(claude.CLOUD + "/" + gen["session"])
            boot = guest.latest(s, gen["sessionHash"]) or gen.get("bootId", "")
            if claude.PERMISSION in s:
                state = "permission_required"
            elif 'button "Stop"' in s:
                state = "busy"
            else:
                state = "idle"
            return response("ok", state, bootId=boot, **ids)

    async def bootstrap(self, req, m):
        target = self.cfg.target(req.target)
        gen = self.known(m, req)
        capable(req.profile)
        if not 1024 <= req.port <= 65535:
            failed("invalid_port")
        if gen.get("port", req.port) != req.port:
            failed("port_mismatch")
        op = self.turn_operation(m, gen, req)
        if op["phase"] == DONE:
            return op["result"]
        first_boot = "port" not in gen
        gen["port"] = req.port
        # One random seal per generation, written once in the VM state folder. Finding the same
        # seal later proves that the state, not only the server, survived.
        gen.setdefault("seal", secrets.token_hex(16))
        m.save()
        async with self.session(target) as ui:
            try:
                p = await self.converse(ui, m, gen, op, "BOOT", self.params(req, gen, "boot"), serve=True,
                                        timeout=self.limits["boot"])
            except Stop as stop:
                # No server could have been started. Archiving must not require a paid stop turn.
                if first_boot and not target.cli and stop.reason == "weekly_limit_reached" and op["phase"] == CLAIMED:
                    del gen["port"]
                    m.save()
                raise
            if p.code == "ok":
                if gen.get("environmentId", p.eid) != p.eid:
                    self.finish(m, op, response("failed", "environment_changed", externalId=gen["externalId"]))
                    failed("environment_changed")
                self.claim(m, op, gen, req, "environment", p.eid, "environment_reused")
                gen["environmentId"] = p.eid
            return self.settle(m, op, gen, p, "bootstrapped", environmentId=gen.get("environmentId", ""))

    async def verify(self, req, m):
        target = self.cfg.target(req.target)
        gen = self.known(m, req)
        capable(req.profile)
        if "port" not in gen or not gen.get("environmentId"):
            failed("not_bootstrapped")
        if req.port != gen["port"]:
            failed("port_mismatch")
        if req.environmentId and req.environmentId != gen["environmentId"]:
            failed("environment_mismatch")
        op = self.turn_operation(m, gen, req)
        if op["phase"] == DONE:
            if op["result"].get("verified") and gen.get("serviceProbe", {}).get("marker", op["marker"]) != op["marker"]:
                failed("probe_superseded")
            return op["result"]
        async with self.session(target) as ui:
            p = await self.converse(ui, m, gen, op, "VERIFY",
                                    self.params(req, gen, "verify", gen["environmentId"]))
            if p.code == "ok" and p.eid != gen["environmentId"]:
                self.finish(m, op, response("failed", "environment_mismatch", externalId=gen["externalId"]))
                failed("environment_mismatch")
            if p.code == "ok":
                if p.boot != gen.get("bootId"):
                    return self.finish(m, op, response("failed", "boot_changed", externalId=gen["externalId"],
                                                       bootId=p.boot))
                self.claim(m, op, gen, req, "environment", p.eid, "environment_reused")
                if target.cli and target.cli.delivery and target.cli.delivery.presence:
                    await presence.observe(target.cli, self.cfg.stateDir, gen,
                                           replace(req, environmentId=p.eid), verifying=True)
                    gen["serviceProbe"]["verified"] = True
                else:
                    gen["serviceProbe"] = {"marker": op["marker"], "verified": True}
            return self.settle(m, op, gen, p, "verified", environmentId=gen["environmentId"],
                               verified=p.code == "ok")

    async def wake(self, req, m):
        """A message resumes an idle cloud session. The boot id tells whether the VM restarted."""
        target = self.cfg.target(req.target)
        gen = self.known(m, req)
        if req.environmentId and req.environmentId != gen.get("environmentId"):
            failed("environment_mismatch")
        op = self.turn_operation(m, gen, req)
        if op["phase"] == DONE:
            return op["result"]
        previous = gen.get("bootId", "")
        async with self.session(target) as ui:
            p = await self.converse(ui, m, gen, op, "ID", {"mode": "id"})
            reason = "rebooted" if previous and p.boot not in ("-", previous) else "awake"
            return self.settle(m, op, gen, p, reason, environmentId=gen.get("environmentId", ""))

    async def recover(self, req, m):
        """Restart only the T3 server of this session, on its preserved state. Never replaces the VM."""
        target = self.cfg.target(req.target)
        gen = self.known(m, req)
        capable(req.profile)
        if "port" not in gen or not gen.get("environmentId"):
            failed("not_bootstrapped")
        if req.port != gen["port"]:
            failed("port_mismatch")
        if req.environmentId and req.environmentId != gen["environmentId"]:
            failed("environment_mismatch")
        if not gen.get("seal"):
            failed("state_lost")
        op = self.turn_operation(m, gen, req)
        if op["phase"] == DONE:
            return op["result"]
        async with self.session(target) as ui:
            p = await self.converse(ui, m, gen, op, "RECOVER",
                                    self.params(req, gen, "recover", gen["environmentId"]), serve=True,
                                    timeout=self.limits["boot"])
            if p.code == "ok" and p.eid != gen["environmentId"]:
                return self.finish(m, op, response("failed", "environment_mismatch", externalId=gen["externalId"]))
            return self.settle(m, op, gen, p, "recovered", environmentId=gen["environmentId"])

    async def channel(self, req, m):
        """RC32 private channel, one stage per request. Not sent by the Go coordinator.

        The VM checks its session, boot, T3 environment and server against this journal before any
        effect. `key` makes a one-use key in the VM, `open` starts the userspace node and the package
        receiver, `discard` removes an unopened key and `check` reads the cleanup after close.
        """
        target = self.cfg.target(req.target)
        if target.channel is None:
            blocked("channel_unconfigured")
        gen = self.known(m, req)
        if "port" not in gen or not gen.get("environmentId") or not gen.get("bootId"):
            failed("not_bootstrapped")
        if req.port != gen["port"]:
            failed("port_mismatch")
        if req.environmentId != gen["environmentId"]:
            failed("environment_mismatch")
        stage = req.channel["stage"]
        op = self.turn_operation(m, gen, req)
        if op["phase"] == DONE:
            return op["result"]
        params = {"mode": "channel-" + stage, "dir": f"{req.name}-g{req.generation}", "port": gen["port"],
                  "eid": gen["environmentId"], "sid": gen["sessionHash"], "boot": gen["bootId"],
                  "name": req.name, "seal": gen.get("seal", ""), "image": [], "t3": "", "checks": [],
                  **target.channel.params()}
        if stage == "open":
            params.update(cipher=req.channel["cipher"], digest=req.channel["digest"])
        ids = {"externalId": gen["externalId"], "environmentId": gen["environmentId"]}
        async with self.session(target) as ui:
            p, value = await self.converse(
                ui, m, gen, op, "CHANNEL", params, serve=stage == "open",
                timeout=self.limits["boot"] if stage == "open" else None,
                extra=lambda s: guest.channel_extra(s, params["mode"], op["marker"]))
            if p.code in CHANNEL_UNCERTAIN:
                self.finish(m, op, response("uncertain", p.code, **ids))
                uncertain(p.code)
            if p.code == "ok" and (p.boot != gen["bootId"] or p.eid != gen["environmentId"]):
                self.finish(m, op, response("failed", "identity_mismatch", **ids))
                failed("identity_mismatch")
            try:
                guest_code(p.code)
            except Stop as stop:
                self.finish(m, op, response(stop.status, stop.reason, **ids))
                raise
            extra = {}
            if stage == "key":
                extra["publicKey"] = value
            elif stage == "open":
                extra["nodeKey"], extra["address"] = value
                if not TAILNET_IP.fullmatch(extra["address"]):
                    self.finish(m, op, response("failed", "node_unexpected", **ids))
                    failed("node_unexpected")
            return self.finish(m, op, response("ok", CHANNEL_REASONS[stage], bootId=gen["bootId"], **ids,
                                               **extra))

    async def check_turn(self, req, m):
        """Only reconcile an existing CLI dispatch. Never enter the sending branch of converse."""
        req = replace(req, action=req.action.removeprefix("check_"))
        target = self.cfg.target(req.target)
        gen = self.known(m, req)
        op = gen["ops"].get(req.requestId)
        if (not target.cli or not op or op.get("action") != req.action
                or op.get("phase") not in (SENDING, SENT, DONE)
                or op.get("digest") != journal.digest(req.digest_fields())):
            uncertain("turn_unconfirmed")
        # The machine lock holds through the read. A missing proof is inconclusive,
        # even when the previous client died before its acknowledgement.
        if op["phase"] != DONE:
            ui = self.remote(target)
            await ui.open(claude.CLOUD + "/" + gen["session"])
            if not guest.proof(await ui.snapshot(), op["kind"], op["marker"]):
                ui.unproven(op["marker"])
        return await getattr(self, req.action)(req, m)

    async def check_archive(self, req, m):
        """Reconcile a lost archive acknowledgement without another stop or click."""
        gen = self.known(m, req, live=False)
        op = gen["ops"].get(req.requestId)
        if not op or op["action"] != "destroy" or req.port != gen.get("port", 0) or (
                req.environmentId != gen.get("environmentId", "")):
            uncertain("archive_unconfirmed")
        if gen.get("archived"):
            return response("ok", "archived", externalId=gen["externalId"])
        target = self.cfg.target(req.target)
        if target.cli:
            stop = op.get("stop")
            if stop and not op.get("stopped") and stop["phase"] in (SENDING, SENT):
                p = guest.proof(self.remote(target).replies.read(gen["session"]), "STOP", stop["marker"])
                if p and p.sid == gen["sessionHash"] and p.code == "ok":
                    stop["answered"] = op["stopped"] = True
                    m.save()
            hosting = self.remote(target).hosting
            if hosting and not op.get("stopped"):
                try:
                    hosting.absent(hosting.read(), gen["session"])
                except Stop:
                    uncertain("archive_unconfirmed")
                op["stopped"] = True
                m.save()
            if "port" in gen and not op.get("stopped"):
                uncertain("archive_unconfirmed")
            blocked("archive_manual")
        if ("port" in gen and not op.get("stopped")) or op.get("archive", {}).get("phase") != SENDING:
            uncertain("archive_unconfirmed")
        async with self.session(target) as ui:
            if not await ui.archived(gen["session"]):
                uncertain("archive_unconfirmed")
        gen["archived"] = True
        m.advance(op["archive"], DONE)
        return self.finish(m, op, response("ok", "archived", externalId=gen["externalId"]))

    async def check_release(self, req, m):
        """Prove that the machine is gone. Reads the ledger, the evidence and the engine of this host.

        Only a target whose containers this host starts can answer. For the others, neither the stopped
        T3 nor an archive says anything about the provider's VM."""
        gen = self.known(m, req, live=False)
        if not gen.get("environmentId") or req.environmentId != gen["environmentId"]:
            failed("environment_mismatch")
        target = self.cfg.target(req.target)
        ui = self.remote(target) if target.cli else None
        if not ui or not ui.hosting:
            blocked("release_unavailable")
        if not any(op["action"] == "destroy" for op in gen["ops"].values()):
            blocked("machine_not_retired")
        ui.replies.check()
        ui.hosting.released(gen["session"], ui.replies.machines(gen["session"]))
        return response("ok", "released", externalId=gen["externalId"], environmentId=gen["environmentId"],
                        verified=True)

    async def destroy(self, req, m):
        """Stop our T3 server, then archive the session. Archiving does not prove VM deletion."""
        target = self.cfg.target(req.target)
        gen = self.known(m, req, live=False)
        if gen.get("archived"):
            return response("ok", "archived", externalId=gen["externalId"])
        prior = gen["ops"].get(req.requestId, {})
        if prior:
            m.operation(gen, req)
        # A local container can be stopped directly. An archive and a previously
        # sent STOP also need no new turn.
        if ("port" in gen and not (target.cli and target.cli.machines)
                and prior.get("phase") != DONE and not prior.get("stopped")
                and prior.get("stop", {}).get("phase") not in (SENDING, SENT)):
            turns.require(self.emitter)
        op = prior or m.operation(gen, req)
        if op["phase"] == DONE:
            return op["result"]
        async with self.session(target) as ui:
            if target.cli and ui.hosting and not op.get("stopped"):
                # Removing the container ends T3 and any turn. It needs no message, login or finished
                # turn, and it is safe to repeat, so an interruption never leaves an unknown effect.
                try:
                    ui.hosting.retire(gen["session"])
                    op["stopped"] = True
                    m.save()
                except Stop as stop:
                    # Never started here and no T3 was ever proven: nothing to stop, and it cannot start.
                    if stop.reason != "machine_unknown" or "port" in gen:
                        raise
            if "port" in gen and not op.get("stopped"):
                stop = op.setdefault("stop", {"phase": CLAIMED, "marker": op["marker"]})
                p = await self.converse(ui, m, gen, stop, "STOP", self.params(req, gen, "stop"))
                guest_code(p.code)
                op["stopped"] = True
                m.save()
            if target.cli:
                # The client cannot archive. The Chrome route can finish this same requestId later.
                blocked("archive_manual")
            archive = op.setdefault("archive", {"phase": CLAIMED})
            if archive["phase"] != CLAIMED:
                uncertain("archive_unconfirmed")

            async def mark():
                self.effect = True
                m.advance(archive, SENDING)
            if not await ui.archive(gen["session"], mark):
                blocked("session_not_listed")
            gen["archived"] = True
            m.advance(archive, DONE)
            return self.finish(m, op, response("ok", "archived", externalId=gen["externalId"]))
