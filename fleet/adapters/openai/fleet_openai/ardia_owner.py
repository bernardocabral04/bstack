"""One inherited, connected Unix socket to the owner of the selected Ardia tab.

No network listener, browser address or tab credentials are accepted. Each call
is bound to the Fleet action and monotonic sequence for this process.
"""
from contextlib import asynccontextmanager
import hashlib
import json
import os
import re
import socket

from . import ardia_scripts as js, codex, profile
from .adapter import Adapter, main
from .ardia import ArdiaAdapter, canonical
from .protocol import Outcome, blocked, failed, parse, response, uncertain


LIMIT = 128 * 1024
SCRIPTS = {"empty": js.LIVE + js.EMPTY, "video": js.LIVE + js.VIDEO, "restore": js.RESTORE}


class Owner:
    def __init__(self, stream, req):
        self.stream = stream
        self.request_id = req["requestId"]
        self.action = req["action"]
        self.seq = 0

    def call(self, operation, **data):
        self.seq += 1
        identity = dict(version=1, requestId=self.request_id, action=self.action, seq=self.seq)
        raw = canonical(dict(identity, op=operation, data=data)) + b"\n"
        try:
            if len(raw) > LIMIT:
                raise ValueError()
            self.stream.write(raw)
            self.stream.flush()
            line = self.stream.readline(LIMIT + 1)
            if len(line) > LIMIT or not line.endswith(b"\n"):
                raise ValueError()
            reply = json.loads(line)
            result = reply.pop("result")
            if reply != identity:
                raise ValueError()
            return result
        except Exception:
            self.stream.close()
            raise blocked("browser_unavailable") from None

    @asynccontextmanager
    async def browser(self, cfg):
        async def relay(tool, args):
            return self.call("page", tool=tool, args=args)
        yield codex.Page(relay, cfg)

    def settle(self, task):
        """The peer reads the turn inside its own "attach". This wire has no separate operation for it."""

    def evaluate(self, binding, script):
        # Only the three fixed package scripts may be selected. Nothing in the
        # socket response can provide a script or replace the terminal payload.
        token, = [name for name, value in SCRIPTS.items() if value == script]
        return self.call(token, binding=binding)

    def submit(self, binding, body, seed):
        if self.call("submit", binding=binding, body=body.decode(), seed=seed.hex()) is not True:
            raise ValueError()

    def close(self, binding):
        if self.call("close", binding=binding) is not True:
            raise ValueError()


class OwnedAdapter(ArdiaAdapter):
    def __init__(self, owner):
        self.owner = owner
        super().__init__(evaluate=owner.evaluate, submit=owner.submit, close_terminal=owner.close,
                         browser=owner.browser)

    def script(self, binding, source):
        return self.owner.evaluate(binding, source)

    async def handle(self, req):
        if req["action"] not in ("preflight", "create", "bootstrap", "verify", "destroy", "check_archive",
                                 "check_bootstrap", "check_attachment"):
            raise blocked("terminal_action_unsupported")
        cfg = self.load_config()
        if any(t.get("client") or t.get("cli") or t["fetchT3"] or t["preserveState"] or not t["archiveTask"]
               or t["t3Version"] != "0.1.16" or t["t3Path"] != "/workspace/.fleet-t3-0.1.16/t3"
               or not t["sampleHTTP"] or t["environment"] != "Fleet RC97 T3 Lab" or
               t.get("firstTask") != self.fixed_task for t in cfg["targets"].values()):
            raise blocked("target_changed")
        if req["action"] in ("preflight", "create", "destroy"):
            return await Adapter.handle(self, req)
        if req["action"] in ("check_bootstrap", "check_attachment"):
            return self.check_terminal(req)
        if req["action"] == "verify":
            rec = self.record(req)
            self.same_profile(req, rec)
            if (req["port"] != rec["args"]["port"] or req["target"] not in ("", rec["target"])
                    or req["environmentId"] != rec.get("prep", {}).get("environmentId")):
                raise failed("request_conflict")
        return await super().handle(req)

    def claim(self, rec):
        try:
            return (self.desktop.root / (rec["nonce"] + ".attach")).read_bytes()
        except OSError:
            raise uncertain("terminal_unconfirmed") from None

    def closed_terminal(self, req, *, returned=None):
        rec, row = super().closed_terminal(req, returned=returned)
        if self.claim(rec) != canonical(row["bootstrap"]):
            raise failed("request_conflict")
        return rec, row

    def check_terminal(self, req):
        """Only observe a claimed terminal. The sender and closer are deliberately unreachable."""
        original = dict(req, action="bootstrap")
        with self.desktop.lock(), self.journal.lock():
            rec = self.record(req)
            self.same_profile(req, rec)
            cfg, tgt = self.settings(rec)
            if (rec.get("archive") or rec.get("startupFailure") or req["port"] != rec["args"]["port"]
                    or req["target"] not in ("", rec["target"])):
                raise blocked("target_changed")
            claimed = self.claim(rec)
            if claimed != canonical(original):
                raise failed("request_conflict")
            row = self.desktop.get(rec["requestId"])
            if req["action"] == "check_attachment":
                if row is not None or rec.get("prep"):
                    raise blocked("terminal_already_bound")
                # The owner may only return evidence of an already attached,
                # unused terminal on the original tab. Never ask it to attach.
                proof = self.owner.call("attached", task=codex.task_url(rec["externalId"]))
                if not isinstance(proof, dict) or proof.get("unused") is not True:
                    raise uncertain("terminal_unconfirmed")
                self.arm_locked(original, proof["binding"], proof["observed"], readings=2)
                return "ok", "terminal_armed", {"externalId": rec["externalId"]}
            if not row or row.get("phase") not in ("sending", "observed", "closed"):
                raise uncertain("submission_unconfirmed")
            row, body = self.load_terminal(rec, cfg, tgt)
            if canonical(row.get("bootstrap")) != claimed:
                raise failed("request_conflict")
            saved = row["phase"] != "sending"
            if (not saved and ("first" in row or rec.get("prep"))
                    or row["phase"] == "closed" and (not rec.get("prep") or row.get("second") != row.get("first"))
                    or row["phase"] != "closed" and "second" in row):
                raise failed("result_changed")
            seed = hashlib.sha256(canonical(row["binding"]) + body).digest()
            try:
                packet, prep = self.sample(row, seed, rec["nonce"], self.parser(rec), saved=saved)
            except Outcome as error:
                if error.reason in ("result_not_visible", "browser_unavailable"):
                    raise uncertain("submission_unconfirmed") from None
                raise
            if rec.get("prep") and rec["prep"] != prep:
                raise failed("result_changed")
            profile.evaluate(prep, rec["profile"])
            self.first_task(rec, prep)
            if not saved:
                row.update(phase="observed", first=packet.hex())
                self.desktop.put(row)
            if not rec.get("prep"):
                # A crash between the writes leaves a complete revalidatable frame.
                rec["prep"] = prep
                self.journal.put(rec)
            return "ok", "prepared", dict(self.prepared(rec), probeId=original["requestId"])

    def before_attach(self, req, rec):
        if self.record(req) != rec:
            raise uncertain("record_changed")

    async def bootstrap(self, req):
        rec = self.record(req)
        self.same_profile(req, rec)
        self.settings(rec)
        if rec.get("archive") or req["port"] != rec["args"]["port"] or req["target"] not in ("", rec["target"]):
            raise blocked("target_changed")
        if self.desktop.get(rec["requestId"]) is None:
            # One request may ask the owner to attach the terminal. Never attach
            # again after an interrupted handshake, even if no reply reached us.
            with self.desktop.lock():
                if self.desktop.get(rec["requestId"]) is not None or rec.get("prep"):
                    raise blocked("terminal_already_bound")
                claim = self.desktop.root / (rec["nonce"] + ".attach")
                if os.path.lexists(claim):
                    raise blocked("terminal_unconfirmed")
                # Only reads until the irreversible, exclusive attachment claim.
                task = codex.task_url(rec["externalId"])
                self.owner.settle(task)
                self.before_attach(req, rec)
                try:
                    with open(claim, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
                        f.write(canonical(req))
                        f.flush()
                        os.fsync(f.fileno())
                    directory = os.open(claim.parent, os.O_RDONLY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                except FileExistsError:
                    raise blocked("terminal_unconfirmed") from None
                observation = self.owner.call("attach", task=task)
                self.arm_locked(req, observation["binding"], observation["observed"])
        return await super().bootstrap(req)


def dispatch(argv, raw):
    if not argv:
        return main(raw)
    if (len(argv) != 4 or argv[:3] != ["--transport", "ardia", "--owner-fd"]
            or not re.fullmatch("[1-9][0-9]{0,8}", argv[3]) or int(argv[3]) < 3):
        return response("blocked", "invalid_transport")
    try:
        req = parse(raw)
        with socket.socket(fileno=int(argv[3])) as channel:
            if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
                raise blocked("invalid_transport")
            channel.getpeername()
            channel.settimeout(305)
            with channel.makefile("rwb") as stream:
                return main(raw, OwnedAdapter(Owner(stream, req)))
    except Outcome as error:
        return response(error.status, error.reason)
    except (OSError, ValueError):
        return response("blocked", "invalid_transport")
