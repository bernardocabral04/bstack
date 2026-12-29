"""Opt-in pilot. The only post-dispatch operations are reading proof, archive and cleanup."""

import contextlib
import hashlib
import hmac
import json
import os
import shutil
import subprocess as sp
import tempfile
import time
from pathlib import Path

import rc33_provision as rc
from fleet_anthropic import claude, receipt
from rc32_cloud import save
from rc32_cloud_hooks import Halt, check, encrypt, private_file, sha, tool_path
from receipt.mailbox42 import (
    LOSS_SCENARIOS,
    ORPHAN_SCENARIOS,
    cancelled_proof,
    digest,
    reservation,
    tag,
    valid_outcome,
    valid_reservation,
    valid_stop,
    void_reservation,
)
from receipt.transport import (
    BACKUP,
    GATE,
    HERE,
    PACKAGE,
    Sites,
    dispatch,
    refusal,
    valid_pair,
)


def read(path):
    return json.loads(private_file(path).read_bytes())


def mark(path):
    with path.open("x") as f:
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def verify(bound, final, audit, *, pending=False):
    """Both remote sites must attest the same terminal admission."""
    expected = dict(bound, status="succeeded", exitCode=0, proof=receipt.proof(bound))
    doc = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
    rid = bound["receiptId"]
    closure = final.get("closure", {})
    check(
        final.get("job") == bound["requestId"]
        and final.get("receiptId") == rid
        and final.get("status") == "succeeded"
        and type(final.get("exitCode")) is int
        and final["exitCode"] == 0
        and final.get("epoch") == 2
        and (
            (not pending and "generation" not in final)
            or (
                final.get("result") == doc
                and type(final.get("generation")) is int
                and final["generation"] == bound.get("generation") == 1
                and isinstance(final.get("ticket"), list)
                and len(final["ticket"]) == 2
                and final["ticket"][0]
                == hashlib.sha256(json.dumps(bound["requestId"]).encode()).hexdigest()
            )
        ),
        "uncertain",
        "receipt_unconfirmed",
    )
    if not pending:
        check(
            closure.get("phase") == "closed"
            and closure.get("receiptId") == rid
            and closure.get("result") == doc
            and type(closure.get("attempts")) is int
            and closure["attempts"] >= 1,
            "uncertain",
            "closure_unconfirmed",
        )
    rows = audit.get("rows", [])
    check(
        audit.get("decisions") == ["reserved", "dispatch", "spent", "complete"]
        and isinstance(rows, list)
        and len(rows) == 1
        and isinstance(rows[0], list)
        and rows[0][:2] == final.get("ticket")
        and rows[0][2:] == ["complete", hashlib.sha256(b'["succeeded",0]').hexdigest()],
        "uncertain",
        "authority_unconfirmed",
    )
    return {
        "job": {
            "requestId": bound["requestId"],
            "status": "succeeded",
            "exitCode": 0,
            "generation": 1,
        },
        "receiptVerified": True,
        "closeConfirmed": not pending,
        **({} if pending else {"ackAttempts": closure["attempts"]}),
        "seconds": final["elapsed"],
        "release": "unproven",
    }


class Pilot:
    def __init__(self, op, run, state):
        check(
            __debug__
            and rc.RUN.fullmatch(run)
            and set(op)
            == {"version", "state", "package", "anthropic", "receiptRecovery"}
            and type(op["version"]) is int
            and op["version"] == 1,
            "blocked",
            "policy_invalid",
        )
        cfg = op["receiptRecovery"]
        cuts = ("crashAuthority", "crashBeforeReply")
        delivery_cuts = ("cutBeforeDelivery", "loseDeliveryNotice")
        faults = ("dropFirstClose", "crashAfterClose", "crashPrimary")
        check(
            isinstance(cfg, dict)
            and set(cfg)
            - {
                *faults,
                "secondaryClose",
                "authorityReceipt",
                "holdPreparationReplies",
                "cutOnDelivery",
                "recoverStop",
                "lossScenario",
                "onReservationLoss",
                "dropReservationReply",
                "cancelOrphan",
                "orphanScenario",
                *delivery_cuts,
                *cuts,
            }
            == {"linux", "openssl", "task", "authority", "reserve"}
            and valid_pair(cfg["authority"], cfg["reserve"], cfg)
            and cfg["task"] == rc.TASK
            and all(
                type(cfg.get(k, False)) is bool
                for k in (
                    *faults,
                    "secondaryClose",
                    "authorityReceipt",
                    "holdPreparationReplies",
                    "cutOnDelivery",
                    "recoverStop",
                    "dropReservationReply",
                    "cancelOrphan",
                    *delivery_cuts,
                    *cuts,
                )
            )
            and (not cfg.get("cancelOrphan") or "onReservationLoss" in cfg)
            and (
                "orphanScenario" not in cfg
                or (
                    cfg["orphanScenario"] in ORPHAN_SCENARIOS
                    and cfg.get("cancelOrphan")
                    and not cfg.get("dropReservationReply")
                    and not any(cfg.get(k) for k in cuts)
                )
            )
            and (not cfg.get("holdPreparationReplies") or cfg.get("authorityReceipt"))
            and ("dropReservationReply" not in cfg or "onReservationLoss" in cfg)
            and (
                "onReservationLoss" not in cfg
                or (
                    cfg["onReservationLoss"] in ("resume", "cancel")
                    and cfg.get("recoverStop")
                    and "lossScenario" not in cfg
                    and not any(cfg.get(k) for k in (*faults, "holdPreparationReplies"))
                    and (
                        cfg["onReservationLoss"] == "resume"
                        or not any(cfg.get(k) for k in cuts)
                    )
                )
            )
            and (
                "lossScenario" not in cfg
                or (
                    cfg["lossScenario"] in LOSS_SCENARIOS
                    and cfg.get("recoverStop")
                    and not any(cfg.get(k) for k in (*faults, "holdPreparationReplies"))
                )
            )
            and (
                not cfg.get("recoverStop")
                or (cfg.get("authorityReceipt") and not cfg.get("crashAfterClose"))
            )
            and sum(cfg.get(k, False) for k in delivery_cuts)
            <= int(
                bool(
                    cfg.get("recoverStop")
                    and cfg.get("crashPrimary")
                    and not cfg.get("cutOnDelivery")
                )
            )
            and (
                not cfg.get("cutOnDelivery")
                or (cfg.get("crashPrimary") and cfg.get("authorityReceipt"))
            )
            and sum(cfg.get(k, False) for k in cuts)
            <= int(cfg.get("authorityReceipt", False))
            and sum(cfg.get(k, False) for k in faults) <= 1
            and (
                not (cfg.get("crashPrimary") or cfg.get("authorityReceipt"))
                or cfg.get("secondaryClose")
            ),
            "blocked",
            "policy_invalid",
        )
        check(rc.package_root(op["package"]) == PACKAGE, "blocked", "package_mismatch")
        self.cfg, self.run, self.state, self.d = cfg, run, state, state / run
        self.sites = Sites(run, cfg)
        self.name = "rc32-" + run
        self.op = op
        if self.d.exists():
            check(
                self.d.resolve() == self.d
                and self.d.is_dir()
                and self.d.stat().st_uid == os.getuid()
                and not self.d.stat().st_mode & 0o077
                and read(self.d / "operator") == op,
                "blocked",
                "policy_changed",
            )

    @property
    def gate(self):
        return getattr(self, "cfg", {}).get("authority", GATE)

    @property
    def backup(self):
        return getattr(self, "cfg", {}).get("reserve", BACKUP)

    @property
    def orphan(self):
        return bool(getattr(self, "cfg", {}).get("cancelOrphan"))

    def pilot(self, base):
        binary = PACKAGE / "bin/fleet"
        policy = {
            "package": self.op["package"],
            "fleet": {"path": str(binary), "sha256": sha(binary)},
            "task": rc.TASK,
            "anthropic": {
                "profile": "pilot",
                "config": self.op["anthropic"],
                "costCents": 0,
            },
        }
        p = rc.Provision(policy, "anthropic", self.run, base=base)
        p.name = self.name
        p.rid = self.name + "-create"
        return p

    def preflight(self):
        for k in ("linux", "openssl"):
            tool_path(self.cfg[k], k + "_mismatch")
        check(
            len(os.fsencode(self.pilot(self.d / "s").home / "relay.sock")) < 104,
            "blocked",
            "socket_path_too_long",
        )
        check(shutil.which("uv"), "blocked", "uv_missing")
        with tempfile.TemporaryDirectory(dir=self.state) as tmp:
            p = self.pilot(Path(tmp))
            p.plan()
            cfg = read(p.home / ".config/fleet/anthropic.json")
            check(
                cfg["targets"]["default"].get("channel"), "blocked", "channel_required"
            )
        return {
            "profile": "pilot",
            "task": rc.TASK,
            "authority": self.gate,
            "reserve": self.backup,
        }

    def browser(self, operation, data=None):
        cmd = [
            "uv",
            "run",
            "--offline",
            "--quiet",
            "--with",
            "mcp==1.30.0",
            "python",
            "-IB",
            str(HERE / "browser.py"),
            str(self.d),
            operation,
        ]
        result = sp.run(
            cmd,
            input=json.dumps(data).encode(),
            capture_output=True,
            timeout=210,
            cwd=self.d,
            check=False,
        )
        check(result.returncode == 0, "uncertain", operation + "_unconfirmed")

    def start(self):
        d = self.d
        self.preflight()
        fresh = not d.exists()
        if fresh:
            check(
                not any(
                    f.is_dir()
                    and rc.RUN.fullmatch(f.name)
                    and not (f / "closed").is_file()
                    for f in self.state.iterdir()
                ),
                "blocked",
                "another_run_active",
            )
            d.mkdir()
            save(d / "operator", self.op)
            (d / "s").mkdir()
            p = self.pilot(d / "s")
            p.plan()
            p.check_adapter()
            cfg = d / "close/.config/fleet"
            cfg.mkdir(parents=True)
            relay = d / "close/relay"
            shutil.copyfile(p.home / "relay", relay)
            relay.chmod(0o700)
            save(
                cfg / "anthropic.json",
                dict(
                    read(p.home / ".config/fleet/anthropic.json"),
                    macChromeMcp=str(relay),
                ),
            )
            mark(d / "staging")
        checkpoint = d / "stage-private"
        if self.cfg.get("authorityReceipt"):
            if not (d / "endpoint").exists():
                check(
                    (d / "staging").is_file()
                    and not any(
                        (d / k).exists()
                        for k in (
                            "allowed",
                            "creating",
                            "key.request",
                            "channel.sent",
                            "delivery",
                        )
                    ),
                    "uncertain",
                    "staging_mismatch",
                )
                url = self.sites.stage(checkpoint, resume=not fresh)
                save(d / "endpoint", url)
            checkpoint.unlink(missing_ok=True)
        elif fresh:
            save(d / "endpoint", self.sites.stage())
        check((d / "endpoint").is_file(), "blocked", "transport_unconfirmed")
        endpoints = read(d / "endpoint")
        dual = self.cfg.get("secondaryClose")
        routes = endpoints if dual else [endpoints]
        check(
            isinstance(routes, list)
            and len(routes) == (2 if dual else 1)
            and all(isinstance(route, str) for route in routes)
            and len(set(routes)) == len(routes),
            "blocked",
            "transport_changed",
        )
        url = routes[0]
        check(
            (d / "allowed").is_file()
            and private_file(d / "allowed").read_text().splitlines() == routes,
            "blocked",
            "domain_confirmation_required",
        )
        ep = self.sites.read(self.backup, "endpoint")
        check(ep and ep["url"] == url, "blocked", "transport_changed")
        if dual:
            second = self.sites.read(self.gate, "endpoint")
            check(
                second
                and second["url"] == routes[1]
                and second["key"] not in ep["keys"].values(),
                "blocked",
                "secondary_changed",
            )
            if self.cfg.get("authorityReceipt"):
                check(
                    read(d / "routes.digest") == digest([self.sites.name, ep, second]),
                    "uncertain",
                    "transport_changed",
                )
            ep["keys"]["standby"] = second["key"]
        p = self.pilot(d / "s")
        if not (d / "creating").exists():
            check(
                not any(
                    (d / k).exists()
                    for k in (
                        "key.request",
                        "archive.json",
                        "channel.intent",
                        "channel.sent",
                    )
                ),
                "uncertain",
                "creation_unconfirmed",
            )
            mark(d / "creating")
            p.create()
        p.verified()
        g = p.facts()["record"]
        check(
            g["sessionHash"] == claude.session_hash(g["session"])
            and g["externalId"] == "ant-" + g["sessionHash"][:32],
            "blocked",
            "identity_mismatch",
        )
        job = {k: g[k] for k in ("externalId", "bootId", "environmentId")}
        job.update(version=1, generation=1, name=p.name, requestId=p.name + "-job1")
        if self.cfg.get("recoverStop"):
            # Keep only a domain-separated verifier, never the VM channel key.
            verifier = tag(ep["keys"]["standby"], "settle", job["requestId"])
            path = d / "stop.verifier"
            if not (path.exists() or (d / "channel.intent").exists()):
                save(path, verifier)
            check(read(path) == verifier, "uncertain", "stop_verifier_changed")
        if self.orphan:
            # Public identity. Lets a later process close exactly this generation.
            if not (d / "job").exists():
                save(d / "job", job)
            check(read(d / "job") == job, "uncertain", "job_identity_changed")
        binding = digest([job, g["sessionHash"], g["seal"], g["port"], routes])
        if (d / "channel.intent").exists() or (d / "channel.sent").exists():
            check(
                read(d / "channel.digest") == binding
                and read(d / "archive.json")
                == {k: g[k] for k in ("session", "sessionHash", "externalId")},
                "uncertain",
                "channel_identity_changed",
            )
        else:
            save(d / "channel.digest", binding)
            save(
                d / "archive.json",
                {k: g[k] for k in ("session", "sessionHash", "externalId")},
            )
            if not (d / "public").exists():
                mark(d / "key.request")
                r = p.adapter(
                    {
                        "version": 1,
                        "action": "channel",
                        "requestId": p.name + "-channel-key",
                        "name": p.name,
                        "generation": 1,
                        "provider": "anthropic",
                        "target": "",
                        "externalId": g["externalId"],
                        "environmentId": g["environmentId"],
                        "port": g["port"],
                        "channel": {"stage": "key"},
                    }
                )
                check(
                    r["status"] == "ok" and all(r[k] == g[k] for k in rc.IDS),
                    "uncertain",
                    "key_unconfirmed",
                )
                save(d / "public", r["publicKey"])
            cipher = encrypt(self.cfg["openssl"], read(d / "public"), ep["keys"])
            mark(d / "channel.intent")
            self.browser(
                "open-held" if self.cfg.get("holdPreparationReplies") else "open",
                {
                    "cipher": cipher,
                    "url": url,
                    **({"standby": routes[1]} if dual else {}),
                    **(
                        {"authorityReceipt": True}
                        if self.cfg.get("authorityReceipt")
                        else {}
                    ),
                    **(
                        {"cutOnDelivery": True}
                        if self.cfg.get("cutOnDelivery")
                        or self.cfg.get("loseDeliveryNotice")
                        else {}
                    ),
                    **({"recoverStop": True} if self.cfg.get("recoverStop") else {}),
                    **(
                        {"cancelReserved": True}
                        if self.cfg.get("onReservationLoss") == "cancel" or self.orphan
                        else {}
                    ),
                    "job": job,
                    "session": g["sessionHash"],
                    "seal": g["seal"],
                    "port": g["port"],
                },
            )
        for _ in range(30):
            if self.sites.ready():
                break
            time.sleep(2)
        else:
            raise Halt("uncertain", "channel_unconfirmed")
        ensure_fresh(p)
        p.grant()
        if not self.deliver(p, job):
            return
        if any(
            self.cfg.get(k)
            for k in (
                "dropFirstClose",
                "crashAfterClose",
                "crashPrimary",
                "crashAuthority",
                "crashBeforeReply",
                "lossScenario",
                "dropReservationReply",
            )
        ):
            # Fault injection only. No observation from the source while the
            # remote controller handles the injected failure.
            time.sleep(35)

    def deliver(self, p, job):
        d = self.d
        mark(d / "delivery")
        try:
            dispatch(p, self.sites, job, d)
        except (
            Halt,
            OSError,
            LookupError,
            ValueError,
            AssertionError,
            sp.SubprocessError,
        ) as e:
            if not (d / "refusal").exists():
                known = isinstance(e, Halt)
                save(
                    d / "refusal",
                    refusal(
                        "dispatch",
                        e.status if known else "uncertain",
                        [e.reason if known else "interconnect_failed"],
                    ),
                )
            if not self.orphan:
                raise
            # The delivery is spent either way. Only read the authority's decision.
            return False
        mark(d / "detached")
        return True

    def status(self, wait=1):
        d = self.d
        if not d.exists():
            return {"phase": "absent"}
        if (d / "evidence").exists() and (
            not getattr(self, "cfg", {}).get("authorityReceipt")
            or (d / "archived").exists()
        ):
            return dict(
                read(d / "evidence"),
                phase="closed" if (d / "closed").exists() else "archive_pending",
            )
        if not (d / "delivery").exists():
            if (d / "channel.intent").exists() or (d / "channel.sent").exists():
                return {"phase": "channel_pending"}
            return {
                "phase": "preparing"
                if (d / "creating").exists()
                else "awaiting_domain"
                if (d / "endpoint").exists()
                else "staging"
            }
        if self.orphan and not (d / "bound").exists():
            result = self.authority_status(wait)
            if result["phase"] == "receipt_pending":
                result["phase"] = "dispatch_unconfirmed"
            return result
        if not (d / "bound").exists():
            return {"phase": "dispatch_unconfirmed"}
        if getattr(self, "cfg", {}).get("authorityReceipt"):
            return self.authority_status(wait)
        if getattr(self, "cfg", {}).get("secondaryClose"):
            return self.dual_status(wait)
        final = self.sites.read(self.backup, "finished", wait)
        if not final:
            outcome = self.sites.read(self.backup, "outcome")
            if outcome and outcome.get("status") == "succeeded" and "result" in outcome:
                return dict(
                    verify(
                        read(d / "bound"),
                        outcome,
                        self.sites.read(self.gate, "audit") or {},
                        pending=True,
                    ),
                    phase="close_pending",
                )
            return {
                "phase": "close_pending"
                if outcome and outcome.get("status") == "succeeded"
                else "receipt_pending",
                "closeConfirmed": False,
            }
        return dict(
            verify(read(d / "bound"), final, self.sites.read(self.gate, "audit") or {}),
            phase="archive_pending",
        )

    def authority_status(self, wait):
        # No probe of the reserve, even if the primary happened to survive.
        settled = self.sites.read(self.gate, "settled", wait)
        audit = self.sites.read(self.gate, "audit")
        if audit is None and settled is None:
            return {"phase": "receipt_pending", "closeConfirmed": False}
        if isinstance(audit, dict) and "cancelSeal" in audit:
            return self.cancel_status(audit, settled)
        if self.orphan and isinstance(audit, dict) and "quarantineSeal" in audit:
            return self.quarantine_status(audit, settled)
        check(
            isinstance(audit, dict) and valid_outcome(audit.get("proof")),
            "uncertain",
            "authority_proof_invalid",
        )
        outcome = audit["proof"]
        bound = read(self.d / "bound")
        if self.cfg.get("onReservationLoss"):
            check(
                read(self.d / "reservation") == reservation(bound, outcome["ticket"]),
                "uncertain",
                "reservation_mismatch",
            )
        check(
            (self.d / "admission").is_file()
            and isinstance(bound, dict)
            and bound.get("name") == self.name
            and type(bound.get("generation")) is int
            and all(
                isinstance(bound.get(k), str) and bound[k]
                for k in (
                    "receiptId",
                    "bootId",
                    "requestId",
                    "environmentId",
                    "externalId",
                )
            )
            and outcome["job"] == self.name + "-job1"
            and outcome["identity"] == digest(bound)
            and read(self.d / "admission")
            == {"ticket": outcome["ticket"], "identity": outcome["identity"]},
            "uncertain",
            "admission_mismatch",
        )
        pending = verify(bound, outcome, audit, pending=True)
        if self.cfg.get("recoverStop") and not self.confirmed_stop(audit, settled):
            return dict(pending, phase="close_pending", proofSource=self.gate)
        if settled is not None:
            check(
                isinstance(settled, dict)
                and set(settled) == {"auditDigest", "closure"}
                and settled["auditDigest"] == digest(audit),
                "uncertain",
                "audit_mismatch",
            )
            closure = settled["closure"]
            if closure is not None:
                check(isinstance(closure, dict), "uncertain", "closure_unconfirmed")
                result = verify(bound, dict(outcome, closure=closure), audit)
                if self.cfg.get("recoverStop"):
                    result["decisionRoute"] = closure["via"]
                return dict(
                    result,
                    phase="archive_pending",
                    closeRoute="secondary",
                    proofSource=self.gate,
                )
        return dict(pending, phase="close_pending", proofSource=self.gate)

    def cancel_status(self, audit, settled):
        check(
            (self.cfg.get("onReservationLoss") == "cancel" or self.orphan)
            and not (self.d / "admission").exists()
            and ((self.d / "reservation").is_file() or self.orphan)
            and (self.d / "stop.verifier").is_file(),
            "uncertain",
            "cancellation_unconfirmed",
        )
        decisions = ["reserved", "cancelled"]
        if self.orphan:
            proof = audit.get("proof")
            check(isinstance(proof, dict), "uncertain", "cancellation_unconfirmed")
            claim, bound = self.orphan_claim(
                {k: v for k, v in proof.items() if k not in ("status", "result")}
            )
            if audit.get("decisions") == ["cancelled"]:
                # Fenced with no reservation committed, whatever the source sent.
                decisions = ["cancelled"]
            else:
                check(
                    (self.d / "reservation").is_file()
                    and claim == read(self.d / "reservation"),
                    "uncertain",
                    "reservation_mismatch",
                )
        else:
            claim = read(self.d / "reservation")
            bound = read(self.d / "bound")
        check(
            valid_reservation(claim)
            and isinstance(bound, dict)
            and bound.get("name") == self.name
            and bound.get("requestId") == self.name + "-job1"
            and all(
                isinstance(bound.get(k), str) and bound[k]
                for k in ("bootId", "externalId", "environmentId", "receiptId")
            )
            and type(bound.get("generation")) is int
            and bound["generation"] == 1
            and claim == reservation(bound, claim["ticket"]),
            "uncertain",
            "reservation_mismatch",
        )
        expected = cancelled_proof(claim)
        body = audit.copy()
        seal = body.pop("cancelSeal")
        verifier = read(self.d / "stop.verifier")
        check(
            isinstance(verifier, str)
            and len(verifier) == 64
            and isinstance(seal, str)
            and seal.isascii()
            and hmac.compare_digest(seal, tag(verifier, "cancelled", digest(body)))
            and body.get("proof") == expected
            and body.get("decisions") == decisions
            and body.get("rows") == [claim["ticket"] + ["cancelled", ""]]
            and valid_stop(body.get("stop"), expected),
            "uncertain",
            "cancellation_unconfirmed",
        )
        confirmed = self.confirmed_stop(audit, settled)
        if confirmed:
            ack = settled["closure"]
            confirmed = (
                ack.get("via") == "primary"
                and ack.get("phase") == "closed"
                and ack.get("result") == expected["result"]
                and ack.get("receiptId") == expected["receiptId"]
            )
        return dict(
            phase="archive_pending" if confirmed else "close_pending",
            job={"requestId": claim["job"], "generation": 1, "status": "cancelled"},
            cancellationVerified=True,
            receiptVerified=False,
            closeConfirmed=confirmed,
            proofSource=self.gate,
            release="unproven",
            **({"reservationCommitted": len(decisions) == 2} if self.orphan else {}),
            **(
                {
                    "ackAttempts": 1,
                    "decisionRoute": "primary",
                    "closeRoute": "secondary",
                }
                if confirmed
                else {}
            ),
        )

    def orphan_claim(self, claim):
        """Rebuild the identity from what the source saved before delivery."""
        job = read(self.d / "job")
        check(
            valid_reservation(claim)
            and isinstance(job, dict)
            and "receiptId" not in job
            and job.get("name") == self.name
            and job.get("requestId") == self.name + "-job1",
            "uncertain",
            "reservation_mismatch",
        )
        bound = dict(job, receiptId=claim["receiptId"])
        saved = self.d / "bound"
        allowed = [void_reservation(bound)]
        if saved.exists():
            check(read(saved) == bound, "uncertain", "reservation_mismatch")
        if (self.d / "reservation").exists():
            allowed.append(read(self.d / "reservation"))
        check(
            claim == reservation(bound, claim["ticket"]) and claim in allowed,
            "uncertain",
            "reservation_mismatch",
        )
        return claim, bound

    def quarantine_status(self, audit, settled):
        """A ticket was spent without a result. Nothing here can resend, stop or archive."""
        body = audit.copy()
        seal = body.pop("quarantineSeal")
        claim, _ = self.orphan_claim(body.get("claim"))
        verifier = read(self.d / "stop.verifier")
        rows = body.get("rows")
        check(
            isinstance(verifier, str)
            and isinstance(seal, str)
            and seal.isascii()
            and hmac.compare_digest(seal, tag(verifier, "quarantined", digest(body)))
            and isinstance(rows, list)
            and len(rows) == 1
            and rows[0][:2] == claim["ticket"]
            and rows[0][2] in ("spent", "complete")
            and settled in (None, {"auditDigest": digest(audit), "closure": None}),
            "uncertain",
            "quarantine_unconfirmed",
        )
        return {
            "phase": "quarantined",
            "job": {
                "requestId": claim["job"],
                "generation": 1,
                "status": "uncertain",
            },
            "cancellationVerified": False,
            "receiptVerified": False,
            "closeConfirmed": False,
            "dispatchAcknowledged": (self.d / "admission").exists(),
            "proofSource": self.gate,
            "release": "unproven",
        }

    def withdraw(self):
        """Give up a generation that was never handed over, with its original identity."""
        d = self.d
        if (
            not self.orphan
            or not (d / "job").exists()
            or any((d / k).exists() for k in ("bound", "admission", "evidence"))
            or self.sites.read(self.gate, "audit") is not None
        ):
            return
        if not (d / "delivery").exists():
            check(
                (d / "channel.intent").exists() and self.sites.ready(),
                "uncertain",
                "channel_unconfirmed",
            )
            # `run` can no longer deliver, even if this process stops here.
            mark(d / "delivery")
        self.sites.withdraw(read(d / "job"))

    def confirmed_stop(self, audit, settled):
        # A bad or missing stop never hides a separately verified Git result.
        order = audit.get("stop")
        if not (
            valid_stop(order, audit["proof"])
            and isinstance(settled, dict)
            and set(settled) == {"auditDigest", "closure"}
            and settled["auditDigest"] == digest(audit)
            and isinstance(settled["closure"], dict)
        ):
            return False
        ack = settled["closure"].copy()
        seal = ack.pop("seal", None)
        try:
            verifier = read(self.d / "stop.verifier")
        except (OSError, ValueError, Halt):
            return False
        return (
            isinstance(verifier, str)
            and len(verifier) == 64
            and isinstance(seal, str)
            and seal.isascii()
            and hmac.compare_digest(
                seal, tag(verifier, "closed", digest(audit), digest(ack))
            )
            and ack.get("decision") == order[3]
            and ack.get("via") in ("primary", "secondary")
            and type(ack.get("atMs")) is int
            and order[1] <= ack["atMs"] < order[2]
            and type(ack.get("attempts")) is int
            and ack.get("attempts")
            == (2 if self.cfg.get("lossScenario") == "secondary-ack" else 1)
        )

    def dual_status(self, wait):
        settled = self.sites.read(self.gate, "settled", wait)
        outcome = self.sites.read(self.backup, "outcome")
        if not outcome or outcome.get("status") != "succeeded":
            return {"phase": "receipt_pending", "closeConfirmed": False}
        bound = read(self.d / "bound")
        audit = self.sites.read(self.gate, "audit") or {}
        pending = verify(bound, outcome, audit, pending=True)
        proof = {
            k: outcome[k]
            for k in ("ticket", "job", "generation", "receiptId", "result")
        }
        check(audit.get("proof") == proof, "uncertain", "secondary_unbound")
        if settled:
            secondary = settled.get("closure")
            if secondary is not None:
                final = dict(outcome, closure=secondary)
                route = "secondary"
            else:
                final = self.sites.read(self.backup, "finished")
                route = "primary"
            if final:
                result = verify(bound, final, audit)
                return dict(result, phase="archive_pending", closeRoute=route)
        return dict(pending, phase="close_pending")

    def close(self, wait=1):
        d = self.d
        result = self.status(wait)
        if result["phase"] == "closed":
            return result
        check(result["phase"] == "archive_pending", "uncertain", result["phase"])
        if not (d / "evidence").exists():
            save(d / "evidence", result)
        elif getattr(self, "cfg", {}).get("authorityReceipt"):
            check(read(d / "evidence") == result, "uncertain", "evidence_changed")
        if not (d / "archived").exists():
            self.browser("archive")
            mark(d / "archived")
        self.sites.cleanup()
        if getattr(self, "cfg", {}).get("recoverStop"):
            (d / "stop.verifier").unlink(missing_ok=True)
        mark(d / "closed")
        return self.status()


def refused(d):
    """Why the dispatch did not happen, next to the state that it left behind."""
    path = d / "refusal"
    return {"refusal": read(path)} if path.exists() else {}


def ensure_fresh(p):
    # Streaming the binary, seeding the replica and electing the writer take
    # time. Leave a minute for that work. Go still enforces the five-minute TTL.
    if p.stale(margin_seconds=60):
        previous = p.journal.get("refresh")
        check(
            not previous or previous.get("phase") == "done",
            "uncertain",
            "refresh_unconfirmed",
        )
        p.refresh()
        check(not p.stale(margin_seconds=60), "blocked", "verification_expired")


def main(argv, op, state, lock):
    job = argv[0] == "job"
    run = argv[2].split("-")[1] if job else argv[1] if len(argv) == 2 else "0000000000"
    with contextlib.nullcontext() if argv[0] in ("status", "job") else lock(state):
        pilot = Pilot(op, run, state)
        try:
            if job:
                check(argv[1] == "status", "blocked", "logs_not_available")
                result = pilot.status()
                check(
                    result.get("job", {}).get("requestId") == argv[2],
                    "blocked",
                    "job_not_verified",
                )
            elif argv[0] == "preflight":
                result = pilot.preflight()
            elif argv[0] == "status":
                result = pilot.status()
            elif argv[0] == "close":
                pilot.withdraw()
                result = pilot.close(65 if pilot.orphan else 1)
            else:
                check(argv[0] == "run", "blocked", "invalid_arguments")
                if not (pilot.d / "delivery").exists():
                    pilot.start()
                else:
                    pilot.withdraw()
                result = pilot.close(65)
            why = {}
            if result.get("job", {}).get("status") != "succeeded":
                why = refused(pilot.d)
            return rc.emit("ok", argv[0], run=run, **result, **why)
        except Halt as e:
            return rc.emit(e.status, e.reason, run=run, **refused(pilot.d))
        except (OSError, ValueError, sp.SubprocessError, AssertionError):
            return rc.emit(
                "uncertain", "recovery_unconfirmed", run=run, **refused(pilot.d)
            )
