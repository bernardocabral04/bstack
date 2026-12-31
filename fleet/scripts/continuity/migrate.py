"""Move one idle conversation to a reserved machine and go on with the same ID.

Every step is recorded before it acts and can be repeated after a lost answer.
The turn is the exception: the destination sends it once and later only looks.
See docs/continuity.md.
"""
import json
import os
from pathlib import Path
import re
import time

import controller
from migrate_worker import FORMATS, UNCERTAIN, hold, write
from thread_state import FORMAT, TRANSFER_FORMAT
from vault import Refused, config, decode, digest, encode, identity, private, require

NAME = re.compile("[a-z0-9][a-z0-9-]{0,62}")  # The same names as the Go broker.
MARGIN = 120   # A reservation needs this much time left before the source stops.
POLL = 5
CHANNEL = 300
# The machine is not suitable and nothing was done on it. Any other refusal waits for the operator.
INELIGIBLE = {"destination_exists", "machine_mismatch", "t3_unavailable", "t3_version_mismatch",
              "provider_mismatch", "provider_settings_changed", "provider_disabled", "provider_not_ready",
              "automatic_resume_enabled", "thread_format_unsupported"}


def number(doc, key, low, high, default=None):
    value = doc.get(key, default)
    require(type(value) is int and low <= value <= high, "invalid_policy")
    return value


def named(machine):
    """A name the broker accepts and the digest of that installation's identity file."""
    return (type(machine) is dict and set(machine) == {"name", "identity"}
            and all(type(v) is str for v in machine.values())
            and bool(NAME.fullmatch(machine["name"]) and re.fullmatch("[a-f0-9]{64}", machine["identity"])))


def policy(filename):
    cfg = config(filename)
    require(set(cfg) <= {"version", "package", "job", "threadId", "generation", "vault", "vaultCommand", "state",
                         "source", "sourceMachine", "reserve", "destination", "message", "turnWaitSeconds"}
            and {"state", "source", "reserve", "destination"} <= set(cfg)
            and ("vault" in cfg) != ("vaultCommand" in cfg) and cfg["generation"] > 1, "invalid_policy")
    require(not any((d / ".git").exists() for d in Path(filename).parents), "unsafe_policy")
    require("sourceMachine" not in cfg or named(cfg["sourceMachine"]), "invalid_policy")
    rules = cfg["reserve"]
    require(type(rules) is dict and set(rules) <= {"command", "profile", "machines", "maxAttempts", "leaseSeconds",
                                                   "waitSeconds", "maxCreates", "maxCostCents"}
            and NAME.fullmatch(rules["profile"]), "invalid_policy")
    names = rules.get("machines")
    require(names is None or type(names) is list and 0 < len(names) <= 100
            and all(type(n) is str and NAME.fullmatch(n) for n in names) and len(set(names)) == len(names),
            "invalid_policy")
    for key, low, high in (("maxAttempts", 1, 5), ("leaseSeconds", 300, 86400), ("maxCreates", 0, 1),
                           ("maxCostCents", 0, 10**9)):
        number(rules, key, low, high)
    number(rules, "waitSeconds", 0, 3600, 600)
    number(cfg, "turnWaitSeconds", 0, 86400, 600)
    text = cfg.get("message")
    require(text is None or type(text) is str and 0 < len(text) <= 20000 and text == text.strip()
            and "\0" not in text, "invalid_message")
    return cfg


class Migration:
    def __init__(self, cfg):
        self.cfg, self.rules = cfg, cfg["reserve"]
        self.observer = {k: cfg[k] for k in ("job", "threadId", "generation", "vault", "vaultCommand") if k in cfg}
        self.id = digest(encode(["fleet-migrate/1", identity(cfg)]))
        self.path = Path(cfg["state"]) / f"migration-{self.id[:32]}.json"
        binding = digest(encode([identity(cfg), cfg.get("message")]))
        if os.path.lexists(self.path):
            self.log = decode(private(self.path).read_bytes())
            require(self.log["binding"] == binding, "policy_changed")
            if self.log["phase"] in ("reserve", "prepare", "release", "seal", "commit"):
                if "origin" not in self.log:
                    self.log["phase"] = "inspect"  # No claim yet. Ask who the source is.
                elif "seal" in self.log:
                    # The old inspect format did not prove what the source eventually sealed.
                    self.log["threadFormat"] = self.log.get("sealedFormat")
                elif "threadFormat" not in self.log:
                    # Older journals can assume v1 only after inspecting a live source.
                    live = not self.log["abrupt"] and self.log.get("provider") is not None
                    self.log["threadFormat"] = FORMAT if live else None
            require(cfg.get("sourceMachine") in (None, self.log.get("origin", cfg.get("sourceMachine"))),
                    "source_mismatch")
        else:
            # The nonce lets a new journal ask again. The broker keeps one active reservation per job.
            self.log = dict(version=1, id=self.id, nonce=os.urandom(16).hex(), binding=binding, phase="inspect",
                            attempt=1, abrupt=False, exclude=[], history=[])

    def run(self):
        while self.log["phase"] != "done":
            self.save()
            self.enter(getattr(self, "do_" + self.log["phase"])())
        return self.result()

    def enter(self, phase):
        self.log["phase"] = phase
        self.save()

    def save(self):
        log = self.log
        if not log["history"] or log["history"][-1][0] != log["phase"]:
            log["history"] = [*log["history"], [log["phase"], int(time.time())]][-100:]
        write(self.path, log)

    def result(self):
        log = self.log
        require(log["outcome"] in ("continued", "ready"), log["outcome"])
        return dict(self.detail(), threadId=self.cfg["threadId"], outcome=log["outcome"], **log["seal"])

    def detail(self):
        log = self.log
        return dict(phase=log["phase"], attempt=log["attempt"], abrupt=log["abrupt"],
                    requestId=log.get("request", {}).get("requestId"), machine=log.get("machine", {}).get("name"),
                    **({"lastRefusal": log["refusal"]} if "refusal" in log else {}))

    # Channels. The argv always comes from the policy. A machine name only travels as data.

    def ask(self, role, op, **extra):
        who = identity(self.cfg)
        if role == "source":
            who["generation"] -= 1
        else:
            extra["machine"] = self.log["machine"]["name"]
        reply = controller.remote(self.cfg[role], dict(who, version=1, op=op, **extra), None, CHANNEL)
        require(reply.get("version") == 1 and all(type(reply.get(k)) is type(v) and reply[k] == v
                                                  for k, v in who.items()), "identity_mismatch")
        if role == "destination":
            require(reply.get("machine") == self.log["machine"], "machine_mismatch")
        else:
            known = self.log.get("origin", self.cfg.get("sourceMachine", reply.get("machine")))
            require(named(known) and reply.get("machine") == known, "source_mismatch")
        return reply

    def head(self):
        """What the receiver holds. After a claim only its holder may ask."""
        try:
            return controller.call(self.observer, "status")
        except Refused as why:
            require(str(why) != "generation_fenced", "already_claimed")
            raise

    def broker(self, op):
        request = self.log["request"]
        reply = controller.remote(self.rules["command"], request if op == "acquire" else
                                  dict({k: request[k] for k in ("version", "requestId", "job", "generation")}, op=op),
                                  None)
        require(reply.get("version") == 1 and all(reply.get(k) == request[k] for k in
                                                  ("requestId", "job", "generation"))
                and reply.get("state") in ("pending", "held", "committed", "released", "refused"),
                "invalid_reservation")
        return reply

    def give_up(self, why, exclude=False):
        self.log["refusal"] = why
        if exclude and self.log["machine"]["name"] not in self.log["exclude"]:
            self.log["exclude"].append(self.log["machine"]["name"])
        return "release"

    def bounded(self, reply):
        """The broker's answer against the limits that were asked for."""
        machine, limits, now = reply.get("machine"), self.log["request"]["limits"], time.time()
        return (named(machine) and machine["name"] not in self.log["request"]["exclude"]
                and machine["name"] in (self.log["request"]["machines"] or [machine["name"]])
                and type(reply.get("creates")) is int and 0 <= reply["creates"] <= limits["creates"]
                and type(reply.get("costCents")) is int and 0 <= reply["costCents"] <= limits["costCents"]
                and (reply["state"] == "committed" or type(reply.get("expiresAt")) is int
                     and reply["expiresAt"] <= now + limits["leaseSeconds"] + 60))

    # Steps. Each returns the next one.

    def do_inspect(self):
        head = self.head()
        try:
            seen = self.ask("source", "inspect")
            kind = seen.get("threadFormat", FORMAT)
            require(kind in FORMATS, "thread_format_mismatch")
            self.log.update(origin=seen["machine"], provider=seen["provider"], t3Version=seen["t3Version"],
                            threadFormat=kind)
        except Refused as why:
            if str(why) != "transport_uncertain":
                raise
            # Silence is not proof of loss. A seal is, and so is the receiver's own grant.
            require(head["claimable"], "source_not_fenced")
            # It cannot say who it is, and it may be on the broker's list. Only the operator knows.
            require("sourceMachine" in self.cfg, "source_undeclared")
            self.log.update(origin=self.cfg["sourceMachine"], abrupt=not head["sealed"], provider=None,
                            t3Version=None, threadFormat=None)
        return "reserve"

    def do_reserve(self):
        rules = self.rules
        if self.log.get("refused") == self.log["attempt"]:  # Final for that request.
            self.next_attempt()
        attempt = self.log["attempt"]
        if self.log.get("request", {}).get("attempt") != attempt:
            # Kept as sent. A repeated request has to be identical.
            self.log["request"] = dict(
                version=1, op="acquire", attempt=attempt, requestId=digest(encode([self.id, self.log["nonce"], attempt])),
                job=self.cfg["job"], generation=self.cfg["generation"], profile=rules["profile"],
                machines=rules.get("machines"), exclude=sorted({self.log["origin"]["name"], *self.log["exclude"]}),
                limits=dict(machines=1, creates=rules["maxCreates"], costCents=rules["maxCostCents"],
                            leaseSeconds=rules["leaseSeconds"]))
            self.log.pop("machine", None)
            self.log.pop("threadFormats", None)  # A previous reservation cannot vouch for the next reader.
            self.save()
        limit = time.monotonic() + rules.get("waitSeconds", 600)
        reply = self.broker("acquire")
        while reply["state"] == "pending":
            require(time.monotonic() < limit, "reservation_pending")
            time.sleep(POLL)
            reply = self.broker("status")
        if reply["state"] == "refused":
            self.log.update(refusal=str(reply.get("reason"))[:120], refused=attempt)
            self.save()
            raise Refused("reservation_refused")
        if reply["state"] == "released":
            return self.give_up("reservation_expired")
        if not self.bounded(reply):
            return self.give_up("reservation_out_of_bounds")
        self.log["machine"] = reply["machine"]
        if reply["machine"]["identity"] == self.log["origin"]["identity"]:  # Listed under another name.
            return self.give_up("destination_is_source", exclude=True)
        return "prepare"

    def compatible(self, formats):
        # If the source is gone, leave the conversation in the vault and require a reader of both.
        kind = self.log["threadFormat"]
        return (type(formats) is list and all(type(f) is str for f in formats)
                and (kind in formats if kind else all(f in formats for f in FORMATS)))

    def prepare_reader(self):
        reply = self.ask("destination", "prepare", provider=self.log["provider"], t3Version=self.log["t3Version"])
        formats = reply.get("threadFormats", [FORMAT])
        require(type(formats) is list and all(type(f) is str for f in formats)
                and any(f in formats for f in FORMATS), "thread_format_unsupported")
        self.log["threadFormats"] = [f for f in FORMATS if f in formats]
        if "seal" in self.log and self.log["threadFormat"] is None:
            # Decide whether to verify the exact seal using only this reader's current capabilities.
            self.log["threadFormat"] = self.log["sealedFormat"] = self.confirm_format(self.log["seal"])
        require(self.compatible(formats), "thread_format_unsupported")

    def do_prepare(self, *, resuming_commit=False):
        # A machine may die right after it was reserved. Its silence proves nothing. The end of the
        # reservation, in the broker's own words, does: it was never told to restore, so another may be.
        lease = self.broker("status")
        if lease["state"] == "released":
            return self.give_up("reservation_expired", exclude=True)
        require(lease["state"] in ("held", "committed") and lease.get("machine") == self.log["machine"],
                "invalid_reservation")
        try:
            self.prepare_reader()
        except Refused as why:
            if str(why) not in INELIGIBLE or (resuming_commit and lease["state"] == "committed"):
                raise
            require(lease["state"] != "committed", "reservation_committed")
            return self.give_up(str(why), exclude=True)
        if resuming_commit:
            return "restore" if lease["state"] == "committed" else "commit"
        return "seal"

    def do_release(self):
        state = self.broker("release")["state"]
        require(state != "committed", "reservation_committed")  # Only the operator can end that one.
        require(state == "released", "release_uncertain")
        self.next_attempt()
        return "reserve"

    def next_attempt(self):
        require(self.log["attempt"] < self.rules["maxAttempts"], "reservation_exhausted")
        self.log["attempt"] += 1

    def confirm_format(self, receipt):
        """Only a read of this exact seal can narrow the required formats after a lost reply."""
        if self.log["abrupt"] or self.log.get("threadFormats") == list(FORMATS):
            return None
        try:
            saved = self.ask("source", "inspect", **receipt)
        except Refused as why:
            if str(why) in ("transport_uncertain", "receiver_uncertain", "invalid_request"):
                return None  # Older workers cannot inspect a specific receipt.
            raise
        if (saved.get("state") == "sealed" and saved.get("threadFormat") in FORMATS
                and all(type(saved.get(k)) is type(v) and saved[k] == v for k, v in receipt.items())):
            return saved["threadFormat"]
        return None

    def do_seal(self):
        kind = self.log["threadFormat"]
        if kind is None and "threadFormats" not in self.log:
            return self.do_prepare()  # Confirm the existing reader after upgrading an older journal.
        lease = self.broker("status")
        if lease["state"] != "committed" and (lease["state"] != "held" or not self.bounded(lease)
                                              or lease["expiresAt"] < time.time() + MARGIN):
            return self.give_up("reservation_expired")
        require(lease["machine"] == self.log["machine"], "machine_mismatch")
        reply = lost = None
        if not self.log["abrupt"] and kind is not None and "seal" not in self.log:
            try:
                reply = self.ask("source", "seal", **({"threadFormat": kind} if kind == TRANSFER_FORMAT else {}))
            except Refused as why:
                lost = str(why)
                if lost not in ("transport_uncertain", "receiver_uncertain"):
                    raise
        head = self.head()
        if reply is None and not head["sealed"]:
            require(head["claimable"] and lost != "receiver_uncertain", lost or "source_not_fenced")
        else:
            require(head["sealed"], "checkpoint_changed")
        self.log["abrupt"] = not head["sealed"]
        receipt = dict(sequence=head["sequence"], sha256=head["sha256"])
        require(self.log.get("seal", receipt) == receipt, "checkpoint_changed")
        if reply is not None:
            require(all(type(reply.get(k)) is type(v) and reply[k] == v for k, v in receipt.items()),
                    "checkpoint_changed")
        elif "sealedFormat" not in self.log:
            kind = self.confirm_format(receipt)
        self.log.update(seal=receipt, threadFormat=kind, sealedFormat=kind)
        if not self.compatible(self.log.get("threadFormats", [FORMAT])):
            require(lease["state"] != "committed", "reservation_committed")
            return self.give_up("thread_format_unsupported", exclude=True)
        return "commit"

    def do_commit(self):
        if "sealedFormat" not in self.log or "threadFormats" not in self.log:
            # A previous build may already have committed. Ask the broker before contacting its machine.
            return self.do_prepare(resuming_commit=True)
        reply = self.broker("commit")
        if reply["state"] == "released":
            return self.give_up("reservation_expired")
        require(reply["state"] == "committed" and reply.get("machine") == self.log["machine"],
                "invalid_reservation")
        return "restore"

    def source_silent(self):
        """The seal is the proof. A server seen running again contradicts it."""
        try:
            self.ask("source", "fenced")
        except Refused as why:
            if str(why) != "transport_uncertain":
                raise

    def do_restore(self):
        # From here the claim may exist on this machine. No other one can be tried.
        self.source_silent()
        reply = self.ask("destination", "restore", **self.log["seal"])
        if reply["requiresReconciliation"] or reply["restored"] != "native":
            self.log["outcome"] = "reconciliation_required"
            return "done"
        return "activate"

    def do_activate(self):
        self.source_silent()
        self.ask("destination", "activate")
        if self.cfg.get("message") is None:
            self.log["outcome"] = "ready"
            return "done"
        return "send"

    def do_send(self):
        self.source_silent()
        item = digest(encode([self.id, "message"]))
        try:
            reply = self.ask("destination", "send", messageId=item, text=self.cfg["message"])
        except Refused as why:
            if str(why) == "server_stopped":  # Refused before the message, so it may start again.
                self.enter("activate")
            raise
        limit = time.monotonic() + self.cfg.get("turnWaitSeconds", 600)
        while reply["turn"] == "running":
            require(time.monotonic() < limit, "turn_pending")
            time.sleep(POLL)
            reply = self.ask("destination", "turn", messageId=item)
        self.log["outcome"] = "continued" if reply["turn"] == "completed" else "turn_" + reply["turn"]
        return "done"


def main(filename):
    os.umask(0o077)
    move = None
    try:
        cfg = policy(filename)
        with hold(private(cfg["state"], True), "migration_busy"):
            move = Migration(cfg)
            print(json.dumps(dict(move.run(), version=1, status="ok")))
        return 0
    except Exception as exc:
        why = str(exc) if isinstance(exc, Refused) else "migration_unavailable"
        uncertain = why in UNCERTAIN or why == "release_uncertain"
        print(json.dumps(dict(move.detail() if move else {}, version=1, reason=why,
                              status="uncertain" if uncertain else "blocked")))
        return 5 if uncertain else 3
