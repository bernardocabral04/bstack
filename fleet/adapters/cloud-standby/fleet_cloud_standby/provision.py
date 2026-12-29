"""Provisioning executable for Protection.Path (internal/control/protect.go).

create     provider create (one requestId per plan, ever) -> provider boot -> tailnet node -> guest
configure  guest writes its local template once, after the same identity is proven again
activate   guest checks revision 1 and starts `fleet daemon watch --notify-ready` once
lookup     finishes or re-proves the recorded stage under the same identifiers; never a new effect
"""

import hmac
import re
import time

from . import channel, provider, tailnet, wire
from .common import UUID, Stop, canonical, require, sha256_text
from .receipts import Journal

ORDER = ("create", "configure", "activate")


class Deadline:
    def __init__(self, seconds, clock=time.monotonic):
        self.clock = clock
        self.end = clock() + seconds

    def left(self, reserve=0):
        left = self.end - self.clock() - reserve
        require(left > 1, "uncertain", "deadline")
        return left


def binding(provider_name, external, boot, node, pin):
    """Fleet's bootId: one hash over the provider session, Linux boot, tailnet node and guest key."""
    return sha256_text(canonical({"v": 1, "provider": provider_name, "externalId": external, "boot": boot,
                                  "node": node, "pin": pin}))


def guest_identity(plan, reply, provider_boot, external):
    """The guest's own view must match what the provider adapter read from the session page."""
    boot, file_sha, session = reply.get("boot"), reply.get("bootFile"), reply.get("session")
    require(isinstance(boot, str) and UUID.fullmatch(boot) and isinstance(file_sha, str)
            and isinstance(session, str), "uncertain", "guest_reply_invalid")
    if plan.provider == "anthropic":
        require(hmac.compare_digest(provider_boot, boot), "failed", "boot_mismatch")
        if plan.session_proof:
            require(len(session) == 64 and hmac.compare_digest(external, "ant-" + session[:32]), "failed",
                    "session_mismatch")
    else:
        require(hmac.compare_digest(provider_boot, file_sha), "failed", "boot_mismatch")
    return boot


def prove(cfg, plan, create, deadline, message=None, timeout=15):
    """Same node (WhoIs), same guest key (pin), same Linux boot and session, then the message's reply."""
    require(hmac.compare_digest(tailnet.whois(cfg.tailscale_path(), create["ip"]), create["node"]),
            "failed", "node_mismatch")
    _, reply = channel.exchange(cfg, create["ip"], plan.guest_port, create["pin"], message or {"op": "hello"},
                                timeout=min(timeout, deadline.left(1)))
    boot = guest_identity(plan, reply, create["providerBoot"], create["externalId"])
    require(binding(plan.provider, create["externalId"], boot, create["node"], create["pin"])
            == create["bootId"], "failed", "boot_mismatch")
    return reply


class Run:
    def __init__(self, cfg, q, clock=time.monotonic):
        self.cfg, self.q = cfg, q
        self.plan = cfg.plan(q)
        self.deadline = Deadline(cfg.budget, clock)
        self.journal = Journal(cfg.state / "receipts", self.plan.scope())

    def __call__(self):
        with self.journal.locked():
            self.rec = self.journal.load()
            entry = self.admit()
            try:
                boot = getattr(self, self.q["stage"])(entry)
            except Stop as e:
                self.journal.note(self.rec, self.q["stage"], e.reason)
                raise
        return wire.reply(self.q, boot)

    def save(self):
        self.journal.save(self.rec)

    def admit(self):
        q, stages = self.q, self.rec["stages"]
        stage, core = q["stage"], wire.core(q)
        entry = stages.get(stage)
        if entry is not None:
            if entry["request"]["requestId"] != q["requestId"]:
                raise Stop("failed", "plan_already_used" if stage == "create" else "stage_already_requested")
            require(entry["request"] == core, "failed", "request_mismatch")
            return entry
        require(q["action"] == stage, "failed", "unknown_request")
        if stage == "create":
            require(not stages, "failed", "plan_already_used")
        else:
            before = stages.get(ORDER[ORDER.index(stage) - 1])
            done = "bound" if stage == "configure" else "done"
            require(before is not None and before["phase"] == done, "failed", "previous_stage_unconfirmed")
            create = stages["create"]
            require(q["bootId"] == create["bootId"], "failed", "boot_mismatch")
            require(q["epoch"] == create["request"]["epoch"], "failed", "epoch_mismatch")
        entry = {"request": core, "phase": "intent", "at": int(time.time())}
        stages[stage] = entry
        self.save()  # durable before the first external effect
        return entry

    # create ---------------------------------------------------------------------------------
    def create(self, e):
        pid = "fcs-" + self.q["requestId"]
        if e["phase"] == "provider_failed":
            raise Stop("failed", "provider_failed")
        if e["phase"] == "intent":
            try:
                r = provider.call(self.plan, "create", pid, timeout=min(240, self.deadline.left(20)))
            except Stop as s:
                if s.status != "blocked":
                    e["phase"] = "provider_uncertain"
                    self.save()
                raise
            self.provider_result(e, r)
        if e["phase"] == "provider_uncertain":
            # Journal-only read in the provider adapter. Never a second create.
            r = provider.call(self.plan, "lookup", pid, timeout=min(60, self.deadline.left(20)))
            require(r["status"] == "ok" and r.get("externalId") and r.get("reason") != "archived",
                    "uncertain", "provider_uncertain")
            e["phase"], e["externalId"] = "provider_ok", r["externalId"]
            if r.get("bootId"):
                e["providerBoot"] = r["bootId"]
            self.save()
        if e["phase"] == "provider_ok":
            if not e.get("providerBoot"):
                self.provider_boot(e, pid)
            self.bind(e)
        require(e["phase"] == "bound", "uncertain", "create_unconfirmed")
        self.verify(e)
        return e["bootId"]

    def provider_result(self, e, r):
        status = r["status"]
        e["providerReason"] = r.get("reason", "")
        if status == "ok":
            require(r.get("externalId"), "uncertain", "provider_receipt_invalid")
            e["phase"], e["externalId"] = "provider_ok", r["externalId"]
            if r.get("bootId"):
                e["providerBoot"] = r["bootId"]
            self.save()
            return
        if status == "blocked":  # the provider adapters send nothing before a block
            self.save()
            raise Stop("blocked", "provider_blocked")
        e["phase"] = "provider_failed" if status == "failed" else "provider_uncertain"
        self.save()
        raise Stop(status, "provider_" + status)

    def provider_boot(self, e, pid):
        """Read-only: Anthropic `observe` reads the page; OpenAI `bootstrap` reads the prepared turn."""
        action = "observe" if self.plan.provider == "anthropic" else "bootstrap"
        r = provider.call(self.plan, action, pid + "-" + action, external=e["externalId"],
                          timeout=min(180, self.deadline.left(20)))
        require(r["status"] == "ok" and r.get("externalId") == e["externalId"] and r.get("bootId")
                and r.get("reason") != "archived", "uncertain", "provider_boot_pending")
        e["providerBoot"] = r["bootId"]
        self.save()

    def bind(self, e):
        """Tailnet node by name and tags, WhoIs, then the guest over mTLS. All read-only."""
        ts = self.cfg.tailscale_path()
        wait_until = min(self.deadline.end - 15, self.deadline.clock() + self.plan.bind_seconds)
        while True:
            try:
                ip, node = tailnet.find(ts, self.plan.hostname, self.plan.tags)
                break
            except Stop as s:
                if s.reason not in ("node_absent", "node_offline") or self.deadline.clock() > wait_until:
                    raise
                time.sleep(2)
        pin, hello = channel.exchange(self.cfg, ip, self.plan.guest_port, None, {"op": "hello"},
                                      timeout=min(15, self.deadline.left(5)))
        require(hello.get("ok") is True, "uncertain", "guest_refused")
        boot = guest_identity(self.plan, hello, e["providerBoot"], e["externalId"])
        e.update(phase="bound", ip=ip, node=node, pin=pin, boot=boot,
                 bootId=binding(self.plan.provider, e["externalId"], boot, node, pin))
        self.save()

    # identity on every later call ---------------------------------------------------------------
    def verify(self, create, message=None, timeout=15):
        return prove(self.cfg, self.plan, create, self.deadline, message, timeout)

    # configure and activate ---------------------------------------------------------------------
    def guest_stage(self, e, timeout):
        create = self.rec["stages"]["create"]
        request = dict(self.q)
        request["action"] = request["stage"]  # the guest deduplicates by the identical request
        reply = self.verify(create, {"op": self.q["stage"], "request": request}, timeout)
        if reply.get("ok") is not True:
            reason = reply.get("reason")
            require(isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", reason),
                    "uncertain", "guest_reply_invalid")
            raise Stop("failed" if reply.get("final") is True else "uncertain", "guest_" + reason)
        require(reply.get("stage") == self.q["stage"] and reply.get("requestId") == self.q["requestId"],
                "uncertain", "guest_reply_invalid")
        return reply

    def configure(self, e):
        self.guest_stage(e, 60)
        if e["phase"] != "done":
            e["phase"] = "done"
            self.save()
        return e["request"]["bootId"]

    def activate(self, e):
        reply = self.guest_stage(e, 90)
        require(reply.get("watching") is True and reply.get("digest") == self.q["digest"], "uncertain",
                "observer_unconfirmed")
        if e["phase"] != "done":
            e["phase"] = "done"
            self.save()
        return e["request"]["bootId"]


def handle(cfg, raw, clock=time.monotonic):
    q = wire.parse(raw)
    return Run(cfg, q, clock)()
