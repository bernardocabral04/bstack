"""Private, bounded jobs supervised by systemd or launchd."""

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess as sp
import sys
import tarfile
import threading
import time
from pathlib import Path

import reserve
from mailbox42 import (
    LOSS_SCENARIOS,
    ORPHAN_SCENARIOS,
    Mailbox,
    cancelled_proof,
    digest,
    issue_stop,
    reservation,
    tag,
    valid_outcome,
    valid_reservation,
    valid_stop,
    void_reservation,
)

ROOT = Path.cwd()
if not __debug__ or not re.fullmatch(r"\.fleet-rc4[23456789]-[a-f0-9]{10}", ROOT.name):
    raise RuntimeError("invalid run")
os.umask(0o077)


def write(name, obj):
    tmp = ROOT / (name + ".new")
    with tmp.open("w") as out:
        json.dump(obj, out)
        out.flush()
        os.fsync(out.fileno())
    tmp.replace(ROOT / name)
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(phase, query, attempt):
    log("ack_" + phase)
    if phase != "lost":
        write(
            "closure",
            {
                "phase": phase,
                "receiptId": query[0],
                "result": query[1],
                "attempts": attempt,
            },
        )


def log(step):
    with open(ROOT / "events", "a") as out:
        print(round(time.time(), 3), step, file=out)


def send(sock, data):
    sock.sendall(json.dumps(data).encode() + b"\n")


def arm_secondary(box, audit, proof, *, deadline=None):
    # This route cannot admit work or create a stop decision.
    (row,) = audit["rows"]
    name = "rc32-" + ROOT.name.split("-")[-1] + "-job1"
    assert audit["decisions"] == ["reserved", "dispatch", "spent", "complete"]
    assert row[0] == digest(name) and list(row[:2]) == proof["ticket"]
    assert list(row[2:]) == ["complete", hashlib.sha256(b'["succeeded",0]').hexdigest()]
    assert (
        proof["job"] == name
        and type(proof["generation"]) is int
        and proof["generation"] == 1
    )
    assert all(re.fullmatch("[a-f0-9]{64}", proof[k]) for k in ("receiptId", "result"))
    with box.lock:
        assert box.sent and not box.closing and box.query is None
        box.query = (proof["receiptId"], proof["result"])
        box.deadline = time.monotonic() + 50 if deadline is None else deadline
        box.closing = True
        if deadline is None:
            log("secondary_armed")


def enable_recovery(box, audit, loss=None):
    """Expose just the committed order, using the original receipt and deadline."""
    h = digest(audit)
    key = box.keys["ack"]
    proof = audit["proof"]
    assert valid_stop(audit["stop"], proof, key)
    assert loss is None or loss in LOSS_SCENARIOS
    box.loss, box.trace = loss, log

    def read_order():
        try:
            current = private_record("audit")
        except (AssertionError, OSError) as exc:
            raise ValueError("unavailable audit") from exc
        if digest(current) != h:
            raise ValueError()
        return current["stop"]

    def confirm(phase, query, attempt, via):
        now = time.time_ns() // 1_000_000
        if time.monotonic() >= box.deadline or not box.order[1] <= now < box.order[2]:
            raise ValueError()
        assert phase == "closed" and attempt == (2 if loss == "secondary-ack" else 1)
        assert query == box.query
        ack = {
            "phase": phase,
            "receiptId": query[0],
            "result": query[1],
            "attempts": attempt,
            "via": via,
            "decision": box.order[3],
            "atMs": now,
        }
        ack["seal"] = tag(tag(key, "settle", proof["job"]), "closed", h, digest(ack))
        write("closure", ack)
        log("stop_via_" + via)
        log("ack_closed")

    box.order = audit["stop"]
    box.read_order = read_order
    box.record = confirm


def gate(config):
    if not config.get("secondaryClose"):
        return arbitrate(config)
    box = Mailbox(record)
    box.sent = True
    box.keys = {"ack": secrets.token_hex(32)}
    with contextlib.ExitStack() as stack:
        audit_hash = arbitrate(config, box, stack)
        if box.closing:
            if box.closed.wait(max(0, box.deadline - time.monotonic())):
                log("secondary_confirmed")
                time.sleep(2)
            else:
                log("secondary_expired")
    if box.closing:
        closure = (
            json.loads((ROOT / "closure").read_bytes()) if box.closed.is_set() else None
        )
        settled = {"closure": closure}
        if config.get("authorityReceipt"):
            settled["auditDigest"] = audit_hash
        write("settled", settled)


def resolve_ticket(db, original, query, mode):
    """Single writer checks the original reservation, including its in-memory owner."""
    if (
        mode not in ("resume", "cancel")
        or not original
        or set(query) != {"action", "nonce", "original"}
        or query["action"] != "resolve"
        or not re.fullmatch("[0-9a-f]{24}", query["nonce"])
        or query["nonce"] == original["nonce"]
        or not hmac.compare_digest(query["original"], digest(original))
    ):
        return "denied"
    key, binding, owner = original["key"], original["binding"], original["ticket"]
    with (
        contextlib.closing(
            sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=8)
        ) as conn,
        conn,
    ):
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT key,binding,owner,phase,outcome FROM tickets"
        ).fetchall()
        if len(rows) != 1 or rows[0][:3] != (key, binding, owner):
            return "denied"
        phase, outcome = rows[0][3:]
        if phase != "reserved":
            return phase
        if outcome:
            return "denied"
        if mode == "resume":
            return "reserved"
        changed = conn.execute(
            "UPDATE tickets SET phase='cancelled' WHERE key=? AND binding=? AND owner=? AND phase='reserved' AND outcome=''",
            (key, binding, owner),
        )
        assert changed.rowcount == 1
        return "cancelled"


def cancel_audit(db, box, claim, decisions=("reserved", "cancelled")):
    proof = cancelled_proof(claim)
    with contextlib.closing(
        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    ) as conn:
        rows = [
            list(r)
            for r in conn.execute("SELECT key,binding,phase,outcome FROM tickets")
        ]
    assert rows == [claim["ticket"] + ["cancelled", ""]]
    audit = {
        "decisions": list(decisions),
        "rows": rows,
        "proof": proof,
        "stop": issue_stop(box.keys["ack"], proof),
    }
    audit["cancelSeal"] = tag(
        tag(box.keys["ack"], "settle", proof["job"]), "cancelled", digest(audit)
    )
    write("audit", audit)
    assert private_record("audit") == audit
    log("cancel_durable")
    arm_cancel(box, audit)
    return audit


def arm_cancel(box, audit):
    proof = audit["proof"]
    box.query = (proof["receiptId"], proof["result"])
    box.deadline = time.monotonic() + max(
        0, (audit["stop"][2] - time.time_ns() // 1_000_000) / 1000
    )
    box.closing = True
    enable_recovery(box, audit)
    # A cancellation must never be returned by the result recovery endpoint.
    box.cancelling = True


def quarantine_audit(db, box, claim):
    """Terminal without a verdict. A spent ticket may have reached the VM: never cancel or resend."""
    with contextlib.closing(
        sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
    ) as conn:
        rows = [
            list(r)
            for r in conn.execute("SELECT key,binding,phase,outcome FROM tickets")
        ]
    (row,) = rows
    assert row[:2] == claim["ticket"] and row[2] in ("spent", "complete")
    audit = {
        "decisions": ["reserved", "dispatch", "spent", "complete"][
            : 4 if row[2] == "complete" else 3
        ],
        "rows": rows,
        "claim": claim,
    }
    audit["quarantineSeal"] = tag(
        tag(box.keys["ack"], "settle", claim["job"]), "quarantined", digest(audit)
    )
    write("audit", audit)
    assert private_record("audit") == audit
    log("quarantine_durable")
    return audit


def withdraw_ticket(db, box, q):
    """The holder is gone, so its token is neither needed nor recovered. Only fence and report."""
    import authority

    claim = q.get("claim")
    if (
        set(q) != {"action", "nonce", "claim"}
        or not re.fullmatch("[0-9a-f]{24}", q["nonce"])
        or not valid_reservation(claim)
        or claim["job"] != "rc32-" + ROOT.name.split("-")[-1] + "-job1"
        or ((ROOT / "claim").exists() and private_record("claim") != claim)
    ):
        return "denied", None
    decision = authority.withdraw(db, *claim["ticket"])
    log("withdraw_" + decision)
    if decision in ("spent", "complete"):
        return decision, quarantine_audit(db, box, claim)
    if decision not in ("cancelled", "void"):
        return decision, None
    steps = ["reserved", "cancelled"] if decision == "cancelled" else ["cancelled"]
    return decision, cancel_audit(db, box, claim, steps)


def withdrawal_reply(config, q, decision, audit):
    reply = {"request": q, "decision": decision}
    if audit is not None:
        reply["audit"] = audit
    reply["seal"] = tag(config["withdraw"], "withdraw", digest(reply))
    return reply


def serve_withdrawal(listener, config, box, audit):
    """Repeat the committed cancellation if its reply was lost. No other request is read."""
    claim = {k: v for k, v in audit["proof"].items() if k not in ("status", "result")}
    decision = "cancelled" if audit["decisions"][0] == "reserved" else "void"
    listener.settimeout(0.2)
    while not box.closed.is_set() and time.monotonic() < box.deadline:
        try:
            sock, peer = listener.accept()
        except TimeoutError:
            continue
        with sock, contextlib.suppress(ValueError, TypeError, KeyError, OSError):
            if peer[0] != config["client"]:
                continue
            sock.settimeout(1)
            key, q = json.loads(sock.makefile("rb").readline(4097))
            if (
                q["action"] == "withdraw"
                and hmac.compare_digest(key, config["withdraw"])
                and set(q) == {"action", "nonce", "claim"}
                and q["claim"] == claim
            ):
                send(sock, withdrawal_reply(config, q, decision, audit))
                log("withdrawal_repeated")


def arbitrate(config, box=None, stack=None, *, route=None, fd=None, restored=False):
    import authority

    db = ROOT / "tickets.sqlite"
    orphan = config.get("cancelOrphan", False)
    scenario = config.get("orphanScenario")
    events = []
    if restored:
        # The previous process died. Its memory held the only consumable copy,
        # so this one may report, finish spent work or cancel. Never admit.
        with contextlib.closing(
            sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        ) as conn:
            phases = [r[0] for r in conn.execute("SELECT phase FROM tickets")]
        assert len(phases) <= 1
        steps = ["reserved", "dispatch", "spent", "complete"]
        if phases and phases[0] in steps:
            count = {"reserved": 1, "spent": 3, "complete": 4}[phases[0]]
            events = steps[:count]
        log("arbiter_restored")
    else:
        authority.initialise(db)
        if orphan:
            write(
                "arbiter-private",
                {"run": ROOT.name, "config": config, "ack": box.keys["ack"]},
            )
    original = None
    mode = config.get("onReservationLoss")
    with socket.socket(fileno=fd) as server:
        if fd is None:
            server.bind((config["address"], 0))
            server.listen(4)
        server.settimeout(900)
        write("port", server.getsockname()[1])
        if box:
            url = route or stack.enter_context(tunnel(box))
            write("endpoint", {"url": url, "key": box.keys["ack"]})
            log("secondary_ready")
        while True:
            sock, peer = server.accept()
            with sock:
                if peer[0] != config["client"]:
                    continue
                sock.settimeout(4)
                try:
                    key, q = json.loads(sock.makefile("rb").readline(4097))
                    role = (
                        "source"
                        if q["action"] in ("reserve", "consume", "resolve")
                        else "withdraw"
                        if q["action"] == "withdraw"
                        else "reserve"
                    )
                    if not hmac.compare_digest(key, config[role]) or q[
                        "action"
                    ] not in (
                        "reserve",
                        "consume",
                        "inspect",
                        "complete",
                        "audit",
                        "resolve",
                        "withdraw",
                    ):
                        continue
                except (ValueError, TypeError, KeyError, OSError):
                    continue
                if q["action"] == "withdraw":
                    decision, audit = withdraw_ticket(db, box, q)
                    if audit is not None:
                        (ROOT / "endpoint").unlink(missing_ok=True)
                        if box.cancelling:
                            db.unlink()
                    with contextlib.suppress(OSError):
                        send(sock, withdrawal_reply(config, q, decision, audit))
                    if audit is not None:
                        return digest(audit)
                    continue
                if restored and q["action"] in ("reserve", "consume"):
                    log("restored_refusal")
                    with contextlib.suppress(OSError):
                        send(sock, {"request": q, "decision": "denied"})
                    continue
                if q["action"] == "resolve":
                    decision = resolve_ticket(db, original, q, mode)
                    reply = {"request": q, "decision": decision}
                    if (
                        decision == "cancelled"
                        and mode == "cancel"
                        and events == ["reserved"]
                    ):
                        log("cancelled")
                        audit = cancel_audit(db, box, original["claim"])
                        reply["audit"] = audit
                        db.unlink()
                        (ROOT / "endpoint").unlink()
                        print(digest(audit), flush=True)
                    else:
                        log("reservation_" + decision)
                    reply["seal"] = tag(config["source"], "resolve", digest(reply))
                    with contextlib.suppress(OSError):
                        send(sock, reply)
                    if "audit" in reply:
                        return digest(audit)
                    continue
                if q["action"] == "audit":
                    with contextlib.closing(sqlite3.connect(db)) as conn:
                        rows = conn.execute(
                            "select key,binding,phase,outcome from tickets"
                        ).fetchall()
                    audit = {"decisions": events, "rows": rows}
                    if (
                        orphan
                        and "proof" not in q
                        and len(rows) == 1
                        and rows[0][2] == "spent"
                    ):
                        audit = quarantine_audit(db, box, private_record("claim"))
                        (ROOT / "endpoint").unlink(missing_ok=True)
                        with contextlib.suppress(OSError):
                            send(sock, audit)
                        return digest(audit)
                    if box and len(rows) == 1 and rows[0][2] == "complete":
                        if config.get("authorityReceipt"):
                            assert valid_outcome(q["proof"])
                        arm_secondary(box, audit, q["proof"])
                        (ROOT / "endpoint").unlink()
                        audit["proof"] = q["proof"]
                        if config.get("recoverStop"):
                            audit["stop"] = issue_stop(box.keys["ack"], audit["proof"])
                    write("audit", audit)
                    if config.get("authorityReceipt") and "proof" in audit:
                        # Return the committed image, never an in-memory promise.
                        committed = json.loads((ROOT / "audit").read_bytes())
                        assert digest(committed) == digest(audit)
                        log("proof_durable")
                        audit = committed
                        if config.get("recoverStop"):
                            enable_recovery(box, audit, config.get("lossScenario"))
                            log("stop_durable")
                    if route and "proof" in audit:
                        if "lookupKey" in config:
                            box.lookup = {
                                "key": config["lookupKey"],
                                "client": config["client"],
                            }
                        pin = save_authority(box, audit)
                        print(pin, flush=True)
                        if config.get("crashBeforeReply"):
                            db.unlink()
                            log("cut_before_reply")
                            os.kill(os.getpid(), signal.SIGKILL)
                    send(sock, audit)
                    if len(rows) == 1 and rows[0][2] == "complete":
                        db.unlink()
                        if route and config.get("crashAuthority"):
                            log("authority_cut")
                            os.kill(os.getpid(), signal.SIGKILL)
                    return digest(audit)
                if mode and q["action"] == "reserve":
                    claim = q.get("claim")
                    if (
                        original
                        or not valid_reservation(claim)
                        or claim["job"] != "rc32-" + ROOT.name.split("-")[-1] + "-job1"
                        or claim["ticket"] != [q["key"], q["binding"]]
                    ):
                        send(sock, {"request": q, "decision": "denied"})
                        continue
                    if orphan:
                        # Public digests, durable before the reservation they name.
                        write("claim", claim)
                    decision = authority.decide(
                        db, {k: v for k, v in q.items() if k != "claim"}
                    )
                    if decision == "reserved":
                        original = q
                else:
                    decision = authority.decide(db, q)
                if not (restored and decision in events):
                    events.append(decision)
                log(decision)
                if decision == "reserved" and scenario == "authority":
                    log("holder_cut")
                    os.kill(os.getpid(), signal.SIGKILL)
                if decision == "dispatch" and scenario == "consume-reply":
                    log("consume_reply_dropped")
                    continue
                if (
                    decision == "reserved"
                    and mode
                    and config.get("dropReservationReply")
                ):
                    log("reserve_reply_dropped")
                    continue
                # If the reserve timed out during COMMIT, keep serving its lookup.
                try:
                    send(sock, {"request": q, "decision": decision})
                except OSError:
                    if not orphan and (not mode or decision != "reserved"):
                        raise


def call(config, q):
    with socket.create_connection(
        (config["address"], config["port"]), timeout=6
    ) as sock:
        role = (
            "source"
            if q["action"] in ("reserve", "consume", "resolve")
            else "withdraw"
            if q["action"] == "withdraw"
            else "reserve"
        )
        send(sock, [config[role], q])
        if q["action"] in ("resolve", "withdraw"):
            sock.settimeout(10)
        line = sock.makefile("rb").readline(4097)
        if not line.endswith(b"\n"):
            raise EOFError("authority reply incomplete")
        result = json.loads(line)
        if q["action"] != "audit":
            assert result["request"] == q
        if q["action"] in ("resolve", "withdraw"):
            seal = result.pop("seal")
            assert hmac.compare_digest(
                seal, tag(config[role], q["action"], digest(result))
            )
        return result


def accept_cancellation(box, claim, audit, decisions):
    """Bind the authority's answer to this generation, then arm the only order the VM may get."""
    proof = cancelled_proof(claim)
    assert audit["proof"] == proof and valid_stop(audit["stop"], proof)
    assert audit["rows"] == [claim["ticket"] + ["cancelled", ""]]
    assert audit["decisions"] == decisions
    log("cancel_verified")
    with box.lock:
        assert not box.query and not box.sent and box.ready.is_set()
        box.order = audit["stop"]
        remaining = (box.order[2] - time.time_ns() // 1_000_000) / 1000
        assert 0 < remaining <= 50
        box.deadline = time.monotonic() + remaining
        box.query = (proof["receiptId"], proof["result"])
        box.cancelling = box.closing = True


def wait_route(url):
    # DNS propagation can exceed the old 45 short probes. Allow at most
    # 140 s after registration, within the 390 s preparation window.
    deadline = time.monotonic() + 140
    while True:
        timeout = int(min(5, deadline - time.monotonic()))
        if timeout < 1:
            break
        check = sp.run(
            [
                "curl",
                "-q",
                "-s",
                "--max-time",
                str(timeout),
                "-w",
                "%{http_code}",
                "-d",
                "[]",
                url + "/poll",
            ],
            check=False,
            capture_output=True,
        )
        if check.returncode == 0 and check.stdout == b"[]403":
            log("unauthenticated_denied")
            return
        log(
            f"route curl={check.returncode} http={check.stdout[-3:].decode('ascii', 'replace')} size={len(check.stdout)}"
        )
        time.sleep(max(0, min(2, deadline - time.monotonic())))
    raise TimeoutError("public route")


def install_tunnel(path):
    mac = sys.platform == "darwin"
    if mac:
        assert os.uname().machine == "arm64"
        artifact = "cloudflared-darwin-arm64.tgz"
        expected = "9a01239dc2fbdb1af4b7ea7230db612069ae2e6a2ca4466ee70e18b04b7156e3"
    else:
        assert sys.platform == "linux" and os.uname().machine == "x86_64"
        artifact = "cloudflared-linux-amd64"
        expected = "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"
    source = ROOT / artifact
    try:
        sp.run(
            [
                "curl",
                "-q",
                "-fLsS",
                "--max-time",
                "180",
                "https://github.com/cloudflare/cloudflared/releases/download/2026.12.2/"
                + artifact,
                "-o",
                source,
            ],
            check=True,
        )
        assert hashlib.sha256(source.read_bytes()).hexdigest() == expected
        if mac:
            with tarfile.open(source, "r:gz") as archive:
                (member,) = archive.getmembers()
                assert member.name == "cloudflared" and member.isfile()
                with archive.extractfile(member) as binary, path.open("xb") as out:
                    shutil.copyfileobj(binary, out)
        else:
            source.rename(path)
        path.chmod(0o700)
    finally:
        source.unlink(missing_ok=True)


@contextlib.contextmanager
def tunnel(box, supervised=False):
    server = box.listen()
    origin = f"http://127.0.0.1:{server.server_port}"
    path = ROOT / "cloudflared"
    try:
        install_tunnel(path)
        with (
            open(ROOT / "cf.log", "wb") as fd,
            sp.Popen(
                [
                    path,
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    "http2",
                    "--url",
                    origin,
                ],
                env={"HOME": str(ROOT), "PATH": "/usr/bin:/bin"},
                stdin=sp.DEVNULL,
                stderr=fd,
                stdout=fd,
            ) as proc,
        ):
            try:
                for _ in range(120):
                    lines = (ROOT / "cf.log").read_text()
                    hit = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", lines)
                    if hit and "Registered tunnel connection" in lines:
                        break
                    assert proc.poll() is None
                    time.sleep(0.5)
                else:
                    raise TimeoutError("tunnel")
                url = hit[0]
                wait_route(url)
                if ROOT.name.startswith(
                    (
                        ".fleet-rc45-",
                        ".fleet-rc46-",
                        ".fleet-rc47-",
                        ".fleet-rc48-",
                        ".fleet-rc49-",
                    )
                ):
                    log(f"tunnel_pid={proc.pid}")
                if supervised:
                    server.shutdown()
                    yield url, server.fileno()
                else:
                    yield url
            finally:
                proc.terminate()
                try:
                    proc.wait(8)
                except sp.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    finally:
        path.unlink(missing_ok=True)
        server.shutdown()
        server.server_close()
        log("tunnel_stopped")


class Link:
    def __init__(self, config, stream, box):
        self.config = config
        self.stream = stream
        self.box = box
        self.ident = None
        self.pending = None
        self.ticket = None
        self.offline = False
        self.result = None
        self.checked = False
        self.cancelled = False
        self.original = None
        self.resolved = False
        self.can_consume = False
        self.orphan = config.get("cancelOrphan", False)
        self.job = None
        self.patience = lambda seconds: None

    def register(self, job):
        """From here the generation can be closed without the process that sends the work."""
        assert self.orphan and self.job is None and self.box.ready.is_set()
        assert isinstance(job, dict) and "receiptId" not in job
        assert job["requestId"] == "rc32-" + ROOT.name.split("-")[-1] + "-job1"
        self.checkpoint(void_reservation(job))
        self.job = job
        log("withdrawal_registered")

    def checkpoint(self, claim):
        # No token, admission key or authority signing key. This state can only
        # ask for a cancellation and carry the signed answer to the VM.
        write(
            "withdrawal-private",
            {
                "run": ROOT.name,
                "claim": claim,
                "keys": self.box.keys,
                "config": {
                    k: self.config[k] for k in ("address", "port", "withdraw")
                },
            },
        )

    def lookup_reservation(self):
        assert self.original
        query = {
            "action": "resolve",
            "original": digest(self.original),
            "nonce": secrets.token_hex(12),
        }
        return call(self.config, query)

    def admission(self, q):
        if not self.config.get("onReservationLoss"):
            return call(self.config, q)
        assert self.ident and not self.ticket and not self.cancelled
        if q["action"] == "consume":
            assert (
                self.can_consume
                and self.original
                and all(q[k] == self.original[k] for k in ("key", "binding", "ticket"))
            )
            assert self.original["claim"] == reservation(
                self.ident, [q["key"], q["binding"]]
            )
            self.can_consume = False
            # Never repeat or infer a consume, even if its own response is lost.
            value = call(self.config, q)
            if (
                self.resolved
                and self.config.get("dropReservationReply")
                and value["decision"] == "dispatch"
            ):
                assert self.lookup_reservation()["decision"] == "spent"
                log("spent_verified")
            return value
        assert q["action"] == "reserve" and self.original is None
        claim = reservation(self.ident, [q["key"], q["binding"]])
        self.original = dict(q, claim=claim)
        if self.orphan:
            assert self.job
            self.checkpoint(claim)
        try:
            answer = call(self.config, self.original)
        except (OSError, EOFError):
            log("reserve_reply_lost")
            answer = self.lookup_reservation()
            self.resolved = True
            mode = self.config["onReservationLoss"]
            if answer["decision"] == "cancelled" and mode == "cancel":
                self.box.repeat_cancel = self.orphan
                accept_cancellation(
                    self.box, claim, answer["audit"], ["reserved", "cancelled"]
                )
                self.cancelled = True
            elif answer["decision"] == "reserved" and mode == "resume":
                log("reservation_verified")
            else:
                raise ValueError("unconfirmed reservation")
        self.can_consume = answer["decision"] == "reserved"
        if self.can_consume and self.config.get("orphanScenario") == "reserve":
            log("holder_cut")
            os.kill(os.getpid(), signal.SIGKILL)
        return {"request": q, "decision": answer["decision"]}

    def receive(self):
        if self.offline:
            assert self.pending is not None
            value, self.pending = self.pending, None
            return value
        while True:
            raw = self.stream.readline(32 << 20)
            if not raw:
                if self.orphan and not self.ticket and not self.cancelled:
                    # The supervisor starts the only process that may cancel.
                    log("holder_lost")
                    raise SystemExit(3)
                assert (self.ticket or self.cancelled) and self.ident
                self.offline = True
                del self.config["source"]
                self.original = None
                self.stream.close()
                log("ssh_disconnected")
                return "cancelled" if self.cancelled else "cut"
            action, q = json.loads(raw)
            if action == "replica":
                return q
            if action == "job":
                self.register(q)
                value = True
            elif action == "bind":
                assert not self.ident and self.box.ready.is_set()
                if self.orphan:
                    assert self.job and q == dict(self.job, receiptId=q["receiptId"])
                    self.checkpoint(void_reservation(q))
                self.ident = q
                value = True
            elif action == "gate":
                assert self.ident and q["action"] in ("reserve", "consume")
                value = self.admission(q)
                if value["decision"] == "dispatch":
                    self.ticket = [q["key"], q["binding"]]
                    self.patience(900)
            else:
                raise ValueError()
            self.reply(value)

    def reply(self, value):
        self.stream.write(json.dumps(value).encode() + b"\n")
        self.stream.flush()

    def emit(self, data):
        if not self.offline:
            if data != "ready":
                self.reply(data)
            return
        if "request" not in data:
            self.result = data
            return
        q = data["request"]
        action = q["action"]
        log(action)
        if action == "status":
            from receipt import proof

            assert self.checked and q == dict(self.ident, action="status")
            expected = dict(
                self.ident, status="succeeded", exitCode=0, proof=proof(self.ident)
            )
            self.box.ask(self.ident, expected)
            self.pending = expected if self.box.received.wait(9) else {}
            log("validated" if self.pending else "absent")
        else:
            assert action in ("inspect", "complete")
            assert self.ticket == [q["key"], q["binding"]]
            if action == "complete":
                assert self.box.received.is_set()
                assert q["outcome"] == hashlib.sha256(b'["succeeded",0]').hexdigest()
            self.pending = call(self.config, q)
            if action == "inspect":
                assert self.pending["decision"] == "spent"
                self.checked = True

    def finish(self):
        if self.cancelled:
            assert not self.ticket and self.result is None
            assert self.box.closed.wait(max(0, self.box.deadline - time.monotonic()))
            write("cancelled", True)
            log("guest_stopped")
            time.sleep(2)
            shutil.rmtree(ROOT / "pilot")
            return
        r = self.result
        assert r["receiptId"] == self.ident["receiptId"]
        request = {"action": "audit"}
        if self.config.get("secondaryClose") and r["status"] == "succeeded":
            request["proof"] = {
                "ticket": self.ticket,
                "job": self.ident["requestId"],
                "generation": self.ident["generation"],
                "receiptId": r["receiptId"],
                "result": self.box.query[1],
            }
            if self.config.get("authorityReceipt"):
                request["proof"].update(r, identity=digest(self.ident))
                assert valid_outcome(request["proof"])
        audit = final_audit(self.config, request)
        if self.config.get("recoverStop") and "proof" in request:
            assert valid_stop(audit.get("stop"), request["proof"])
            self.box.order = audit["stop"]
        if "proof" in request:
            assert digest(audit["proof"]) == digest(request["proof"])
            if self.config.get("authorityReceipt"):
                log("proof_confirmed")
        (row,) = audit["rows"]
        assert row[:2] == self.ticket
        outcome = {
            "status": r["status"],
            "seconds": r["elapsed"],
            "epoch": r["epoch"],
            "decisions": audit["decisions"],
        }
        if not self.box.before_send or r["status"] == "uncertain":
            write("outcome", outcome)
        if r["status"] == "uncertain":
            assert row[2] == "spent" and not self.box.closing
            log("pending")
            if self.orphan:
                write("quarantined", True)
            return
        assert (
            r["status"] == "succeeded" and r["exitCode"] == 0 and row[2] == "complete"
        )
        assert audit["decisions"] == ["reserved", "dispatch", "spent", "complete"]
        if self.box.before_send:
            write(
                "outcome",
                dict(
                    r,
                    ticket=self.ticket,
                    job=self.ident["requestId"],
                    result=self.box.query[1],
                    generation=self.ident["generation"],
                ),
            )
            remaining = 50
            if self.config.get("recoverStop"):
                remaining = (self.box.order[2] - time.time_ns() // 1_000_000) / 1000
                assert 0 < remaining <= 50
            self.box.deadline = time.monotonic() + remaining
        log("confirmed")
        self.box.close(row[2])
        if self.config.get("recoverStop"):
            # A lost HTTP response need not mean the reserve died. The VM
            # can now finish entirely via the authority. Release this listener
            # at the original deadline without claiming to have seen an ACK.
            self.box.closed.wait(max(0, self.box.deadline - time.monotonic()))
            with self.box.lock:
                if not self.box.closed.is_set():
                    assert time.monotonic() >= self.box.deadline
                    assert self.config["authorityReceipt"] and self.box.order
                    write("primary-expired", digest(audit))
                    log("primary_ack_expired")
                    shutil.rmtree(ROOT / "pilot")
                    return
        else:
            assert self.box.closed.wait(50)
        log("guest_stopped")
        time.sleep(2)
        shutil.rmtree(ROOT / "pilot")


def checkpoint(box):
    outcome = json.loads((ROOT / "outcome").read_bytes())
    write(
        "resume",
        {
            "run": ROOT.name,
            "outcome": digest(outcome),
            "ack": box.keys["ack"],
            "seen": sorted(box.seen),
            "deadline": box.deadline,
        },
    )
    log("ack_checkpoint")


def restore():
    path = ROOT / "resume"
    assert path.resolve() == path and path.stat().st_uid == os.getuid()
    assert path.stat().st_mode & 0o777 == 0o600 and path.stat().st_nlink == 1
    state = json.loads(path.read_bytes())
    path.unlink()
    outcome = json.loads((ROOT / "outcome").read_bytes())
    closure = json.loads((ROOT / "closure").read_bytes())
    name = "rc32-" + ROOT.name.split("-")[-1] + "-job1"
    assert state["run"] == ROOT.name and state["outcome"] == digest(outcome)
    assert outcome["job"] == name and outcome["ticket"][0] == digest(name)
    assert type(outcome["generation"]) is int and outcome["generation"] == 1
    assert (
        outcome["status"] == "succeeded"
        and outcome["epoch"] == 2
        and outcome["exitCode"] == 0
    )
    assert closure["phase"] in ("closing", "closed")
    assert all(
        closure[k] == outcome[k] and re.fullmatch("[a-f0-9]{64}", outcome[k])
        for k in ("receiptId", "result")
    )
    assert re.fullmatch("[a-f0-9]{64}", state["ack"])
    box = Mailbox(record)
    box.keys = {"ack": state["ack"]}
    box.seen = set(state["seen"])
    assert len(box.seen) == len(state["seen"]) < 1600
    box.deadline = state["deadline"]
    assert 0 < box.deadline - time.monotonic() <= 50
    box.query = (closure["receiptId"], closure["result"])
    box.sent = box.closing = True
    if closure["phase"] == "closed":
        box.closed.set()
    return box


def wait_closed(box, fd):
    with box.listen(fd) as server:
        try:
            log("ack_listener_restored")
            if not box.closed.wait(max(0, box.deadline - time.monotonic())):
                log("close_pending")
                raise TimeoutError("close_pending")
            log("guest_stopped")
            time.sleep(2)
        finally:
            server.shutdown()


def workers(url, fd):
    # Keep the listener bound across exec. Only the first worker opens settings.
    def run(role, data):
        with sp.Popen(
            [sys.executable, "-EB", "node.py", role, str(fd)],
            stdin=sp.PIPE,
            pass_fds=(fd,),
        ) as proc:
            log(f"{role}_pid={proc.pid}")
            proc.communicate(data)
            log(f"{role}_exit={proc.returncode}")
            return proc.returncode

    code = run("reserve", url.encode())
    if code and (ROOT / "resume").exists():
        code = run("ack", b"")
    elif code and (ROOT / "withdrawal-private").exists():
        code = run("withdraw", b"")
    if code:
        raise RuntimeError("reserve incomplete")


def crash_group():
    # The only eligible session leader is our dedicated supervisor, never Fleet or SSH.
    leader = os.getppid()
    assert leader > 1 and leader == os.getsid(0) == os.getpgrp()
    assert leader == json.loads((ROOT / "leader").read_bytes())
    log("primary_cut")
    os.killpg(leader, signal.SIGKILL)


def isolated_primary():
    # The wrapper observes the exit and removes disposable files. It cannot
    # restart the supervisor, serve HTTP or contact the other Linux Box.
    with sp.Popen(
        [sys.executable, "-EB", "node.py", "primary"],
        stdin=sp.DEVNULL,
        start_new_session=True,
    ) as proc:
        log(f"supervisor_pid={proc.pid}")
        code = proc.wait()
    log(f"supervisor_exit={code}")
    if code == -signal.SIGKILL:
        for name in (
            "resume",
            "resume.new",
            "withdrawal-private",
            "withdrawal-private.new",
            "endpoint",
            "settings",
            "cloudflared",
        ):
            (ROOT / name).unlink(missing_ok=True)
        if (ROOT / "pilot").exists():
            shutil.rmtree(ROOT / "pilot")
        log("exited")
    elif code:
        raise RuntimeError("primary failed")
    if (
        ROOT.name.startswith(
            (".fleet-rc46-", ".fleet-rc47-", ".fleet-rc48-", ".fleet-rc49-")
        )
        and not (ROOT / "aborted").exists()
        # Keep what is left of an inconclusive generation for its reconciliation.
        and not (ROOT / "quarantined").exists()
    ):
        retire_reserve(code)


def retire_reserve(code):
    # This one-shot parent outlives the isolated group. Its private directory
    # can disappear before the Mac returns. The test trace has no recovery data.
    assert ROOT.parent == Path.home().resolve() and ROOT.resolve() == ROOT
    assert ROOT.stat().st_uid == os.getuid() and not ROOT.stat().st_mode & 0o077
    assert re.fullmatch(r"\.fleet-rc4[6789]-[a-f0-9]{10}", ROOT.name)
    events = (ROOT / "events").read_text()
    steps = [line.split()[1] for line in events.splitlines()]
    assert "exited" in steps
    cancelled = (ROOT / "cancelled").is_file()
    orphan = "withdrawal_registered" in steps
    if cancelled:
        assert code == 0 and "cancel_verified" in steps and "guest_stopped" in steps
        assert "proof_confirmed" not in steps and "status" not in steps
        assert steps.count("ack_closed") == 1 <= steps.count("close_sent")
        assert orphan or steps.count("close_sent") == 1
    elif "primary_ack_expired" in steps:
        assert code == 0 and (ROOT / "primary-expired").is_file()
        assert "guest_stopped" not in steps and not (ROOT / "finished").exists()
        assert orphan or steps.count("close_sent") <= 1
        assert "cut_before_delivery" not in steps
    else:
        assert steps.count("close_sent") + steps.count("cut_before_delivery") == 1
    if not cancelled:
        assert "proof_confirmed" in steps or orphan and "cancel_verified" in steps
    if code == -signal.SIGKILL:
        assert "primary_cut" in steps and (ROOT / "fault-trace").is_file()
    elif "primary_ack_expired" not in steps and not cancelled:
        assert code == 0 and (ROOT / "finished").is_file()
    if (ROOT / "fault-trace").is_file():
        with (ROOT.parent / (ROOT.name + ".events")).open("x") as trace:
            trace.write(events)
    os.chdir(ROOT.parent)
    shutil.rmtree(ROOT)
    assert not ROOT.exists()


def supervise():
    log("admitted")
    try:
        with tunnel(Mailbox(), supervised=True) as (url, fd):
            workers(url, fd)
        if any(
            (ROOT / name).is_file()
            for name in ("aborted", "primary-expired", "cancelled", "quarantined")
        ):
            return
        closure = json.loads((ROOT / "closure").read_bytes())
        outcome = json.loads((ROOT / "outcome").read_bytes())
        assert closure["phase"] == "closed"
        assert all(closure[k] == outcome[k] for k in ("receiptId", "result"))
        log("done")
        write("finished", dict(outcome, closure=closure))
    finally:
        for name in (
            "resume",
            "resume.new",
            "withdrawal-private",
            "withdrawal-private.new",
            "endpoint",
            "settings",
        ):
            (ROOT / name).unlink(missing_ok=True)
        log("exited")


def backup(config, fd=None):
    box = Mailbox(record, config.get("dropFirstClose", False))
    with contextlib.ExitStack() as stack:
        if fd is None:
            url = stack.enter_context(tunnel(box)) if config["cloud"] else ""
        else:
            url = sys.stdin.read()
            assert config["cloud"] and url
            box.keys["ack"] = secrets.token_hex(32)
            box.before_send = checkpoint
            if config.get("lossScenario"):
                assert (
                    config["lossScenario"] in LOSS_SCENARIOS and config["recoverStop"]
                )
                box.loss, box.trace = config["lossScenario"], log

            def sent():
                log("close_sent")
                if config.get("crashPrimary") and not (
                    config.get("cutOnDelivery") or config.get("loseDeliveryNotice")
                ):
                    crash_group()
                if config.get("crashAfterClose"):
                    os.kill(os.getpid(), signal.SIGKILL)

            def delivered():
                # Inject the drop before recording any successful delivery.
                log(
                    "notice_dropped"
                    if config.get("loseDeliveryNotice")
                    else "close_received"
                )
                crash_group()

            def withheld():
                log("cut_before_delivery")
                crash_group()

            if config.get("cutBeforeDelivery"):
                assert config.get("crashPrimary") and config.get("recoverStop")
                box.before_reply = withheld
            if config.get("cutOnDelivery") or config.get("loseDeliveryNotice"):
                assert config.get("crashPrimary") and config.get("authorityReceipt")
                box.on_delivery = delivered
            box.after_send = sent
            server = stack.enter_context(box.listen(fd))
            stack.callback(server.shutdown)
        if not url:
            box.ready.set()
        write("endpoint", {"url": url, "keys": box.keys})
        ctl = stack.enter_context(socket.socket(socket.AF_UNIX))
        ctl.bind("link")
        ctl.listen(1)
        ctl.settimeout(900)
        while True:
            sock, _ = ctl.accept()
            with sock:
                sock.settimeout(900)
                # Unbuffered, the replica arrived one byte per system call. That
                # used most of the source's 25 s limit and of the observation's TTL.
                with sock.makefile("rwb") as stream:
                    command = stream.readline(100)
                    if command == b"abort\n":
                        if fd is not None:
                            write("aborted", True)
                        return
                    if command == b"check\n":
                        send(sock, box.ready.is_set())
                        continue
                    if command == b"withdraw\n":
                        # Nothing was transferred yet. The source names its own
                        # generation, and then it can no longer be started.
                        try:
                            Link(config, stream, box).register(
                                json.loads(stream.readline(4097))
                            )
                        except (AssertionError, KeyError, TypeError, ValueError):
                            send(sock, False)
                            continue
                        send(sock, True)
                        raise SystemExit(3)
                    assert command == b"start\n" and box.ready.is_set()
                    ctl.close()
                    (ROOT / "link").unlink()
                    (ROOT / "endpoint").unlink()
                    pilot = ROOT / "pilot"
                    pilot.mkdir()
                    driver = Link(config, stream, box)
                    if driver.orphan:
                        # A frozen source must not outlive the VM's own window.
                        sock.settimeout(120)
                        driver.patience = sock.settimeout
                    if not url:

                        def fake():
                            while box.query is None:
                                time.sleep(0.1)
                            if config["missing"]:
                                return
                            box.received.set()
                            while not box.closing:
                                time.sleep(0.1)
                            box.closed.set()

                        threading.Thread(target=fake, daemon=True).start()
                    reserve.run(
                        pilot,
                        driver.receive,
                        driver.emit,
                        config.get("linuxSha256"),
                        config["host"],
                    )
                    driver.finish()
                    break
    if (ROOT / "primary-expired").is_file():
        return
    log("done")
    if fd is None and config.get("linuxSha256") and box.closed.is_set():
        closure = json.loads((ROOT / "closure").read_bytes())
        assert (
            closure["phase"] == "closed"
            and closure["receiptId"] == driver.result["receiptId"]
        )
        write(
            "finished",
            dict(
                driver.result,
                closure=closure,
                job=driver.ident["requestId"],
                ticket=driver.ticket,
            ),
        )


def stop_stray_reader():
    # A killed reserve cannot stop its passive Fleet reader. The path is unique
    # to this run. Only Linux hosts a reserve.
    binary = os.fsencode(ROOT / "pilot/fleet")
    for proc in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(OSError):
            if (proc / "cmdline").read_bytes().split(b"\0")[0] == binary:
                os.kill(int(proc.name), signal.SIGKILL)
                log("stray_reader_stopped")


def withdraw(fd):
    """Close a generation whose holder died, or record that nobody can prove it unused."""
    state = private_record("withdrawal-private")
    claim = state["claim"]
    assert set(state) == {"run", "claim", "keys", "config"}
    assert state["run"] == ROOT.name and valid_reservation(claim)
    assert set(state["keys"]) == {"read", "close", "ack"}
    stop_stray_reader()
    box = Mailbox(record)
    box.keys = state["keys"]
    # Registration required an authenticated VM. It has never been told to read.
    box.ready.set()
    box.repeat_cancel = True
    box.after_send = lambda: log("close_sent")
    with box.listen(fd) as server:
        try:
            reply = ask_withdrawal(state["config"], claim)
            decision = reply and reply["decision"]
            if decision not in ("cancelled", "void"):
                log("withdrawal_" + (decision or "unanswered"))
                write("quarantined", True)
                return
            accept_cancellation(
                box,
                claim,
                reply["audit"],
                ["reserved", "cancelled"] if decision == "cancelled" else ["cancelled"],
            )
            if box.closed.wait(max(0, box.deadline - time.monotonic())):
                write("cancelled", True)
                log("guest_stopped")
                time.sleep(2)
            else:
                write("primary-expired", digest(reply["audit"]))
                log("primary_ack_expired")
        finally:
            server.shutdown()
    if (ROOT / "pilot").exists():
        shutil.rmtree(ROOT / "pilot")


def ask_withdrawal(config, claim, patience=60):
    # Safe to repeat: the authority commits one decision and returns it again.
    deadline = time.monotonic() + patience
    while time.monotonic() < deadline:
        query = {"action": "withdraw", "nonce": secrets.token_hex(12), "claim": claim}
        try:
            return call(config, query)
        except (OSError, EOFError, ValueError):
            log("withdrawal_reply_lost")
            time.sleep(1)
    return None


def save_authority(box, audit):
    assert box.sent and box.closing and not box.closed.is_set()
    # No HTTP reader has started and no prior challenge can have been accepted.
    assert not box.seen and not (ROOT / "closure").exists()
    state = {
        "run": ROOT.name,
        "auditDigest": digest(audit),
        "deadline": box.deadline,
        "ack": box.keys["ack"],
    }
    if hasattr(box, "lookup"):
        state["lookup"] = box.lookup
    if box.loss:
        state["lossScenario"] = box.loss
    write("authority-resume", state)
    log(f"authority_deadline={box.deadline!r}")
    # Only this digest goes to the supervisor, never the ACK or admission keys.
    return digest(state)


def private_record(name):
    path = ROOT / name
    assert path.resolve() == path and path.is_file()
    st = path.stat()
    assert st.st_uid == os.getuid() and st.st_mode & 0o777 == 0o600 and st.st_nlink == 1
    return json.loads(path.read_bytes())


def restore_authority(pin):
    state = private_record("authority-resume")
    assert set(state) - {"lookup", "lossScenario"} == {
        "run",
        "auditDigest",
        "deadline",
        "ack",
    }
    assert state["run"] == ROOT.name and hmac.compare_digest(digest(state), pin)
    assert re.fullmatch("[a-f0-9]{64}", state["ack"])
    assert (
        type(state["deadline"]) is float
        and 0 < state["deadline"] - time.monotonic() <= 50
    )
    assert not any(
        (ROOT / k).exists() for k in ("closure", "settled", "settings", "endpoint")
    )
    audit = private_record("audit")
    assert digest(audit) == state["auditDigest"] and valid_outcome(audit.get("proof"))
    box = Mailbox(record)
    box.sent = True
    box.keys = {"ack": state["ack"]}
    if "lookup" in state:
        box.lookup = state["lookup"]
        assert set(box.lookup) == {"key", "client"} and re.fullmatch(
            "[a-f0-9]{64}", box.lookup["key"]
        )
        assert box.lookup["key"] != state["ack"]
    arm_secondary(box, audit, audit["proof"], deadline=state["deadline"])
    if "stop" in audit:
        enable_recovery(box, audit, state.get("lossScenario"))
    (ROOT / "authority-resume").unlink()
    log(f"restored_deadline={box.deadline!r}")
    return box, state["auditDigest"]


def final_audit(config, request):
    # Only an absent or truncated reply warrants consulting the sealed record.
    try:
        return call(config, request)
    except (OSError, EOFError, json.JSONDecodeError):
        if not (
            config.get("authorityReceipt")
            and "lookupKey" in config
            and "proof" in request
        ):
            raise
    log("audit_reply_lost")
    proof = request["proof"]
    assert valid_outcome(proof)
    expected = {
        "decisions": ["reserved", "dispatch", "spent", "complete"],
        "rows": [
            proof["ticket"]
            + ["complete", hashlib.sha256(b'["succeeded",0]').hexdigest()]
        ],
        "proof": proof,
    }
    key = config["lookupKey"]
    nonce = secrets.token_hex(16)
    binding = (ROOT.name, nonce, digest(expected))
    with socket.create_connection(
        (config["address"], config["lookupPort"]), timeout=6
    ) as sock:
        send(sock, [nonce, tag(key, "lookup", *binding)])
        with sock.makefile("rb") as stream:
            audit, mac = json.loads(stream.readline(4097))
    original = audit.copy()
    if config.get("recoverStop"):
        assert valid_stop(original.pop("stop", None), proof)
        binding = (*binding, digest(audit))
    assert hmac.compare_digest(mac, tag(key, "decision", *binding))
    assert digest(original) == binding[2]
    log("lookup_verified")
    return audit


def serve_lookup(listener, box, audit_hash):
    # Only one answer. A request contains no authority command or reusable key.
    if (ROOT / "lookup-used").exists():
        return
    key = box.lookup["key"]
    expected_hash = audit_hash
    if box.order:
        original = private_record("audit")
        assert digest(original) == audit_hash and original.pop("stop") == box.order
        expected_hash = digest(original)
    listener.settimeout(0.2)
    while not box.closed.is_set() and time.monotonic() < box.deadline:
        try:
            sock, peer = listener.accept()
        except TimeoutError:
            continue
        with sock:
            if peer[0] != box.lookup["client"]:
                continue
            try:
                sock.settimeout(1)
                with sock.makefile("rb") as stream:
                    nonce, mac = json.loads(stream.readline(257))
                if not re.fullmatch("[0-9a-f]{32}", nonce):
                    continue
                binding = (ROOT.name, nonce, expected_hash)
                if not hmac.compare_digest(mac, tag(key, "lookup", *binding)):
                    continue
            except (TypeError, ValueError, OSError):
                continue
            audit = private_record("audit")
            assert digest(audit) == audit_hash
            if box.closed.is_set() or time.monotonic() >= box.deadline:
                return
            (ROOT / "lookup-used").touch(mode=0o600, exist_ok=False)
            if box.order:
                binding = (*binding, audit_hash)
            send(sock, [audit, tag(key, "decision", *binding)])
            log("decision_served")
            return


def restore_arbiter():
    """One restart after a signal, with the original keys, listener and stop window."""
    state = private_record("arbiter-private")
    config = state["config"]
    assert set(state) == {"run", "config", "ack"} and state["run"] == ROOT.name
    assert config["cancelOrphan"] and re.fullmatch("[a-f0-9]{64}", state["ack"])
    box = Mailbox(record)
    box.sent = True
    box.keys = {"ack": state["ack"]}
    return box, config


def restore_decision(box):
    """The audit was committed before the cut. Serve it, never decide or sign again."""
    audit = private_record("audit")
    if "quarantineSeal" in audit:
        return audit
    body = {k: v for k, v in audit.items() if k != "cancelSeal"}
    proof = audit["proof"]
    key = tag(box.keys["ack"], "settle", proof["job"])
    assert hmac.compare_digest(
        audit["cancelSeal"], tag(key, "cancelled", digest(body))
    ) and valid_stop(audit["stop"], proof, box.keys["ack"])
    arm_cancel(box, audit)
    if (ROOT / "closure").exists():
        ack = private_record("closure")
        seal = ack.pop("seal")
        assert hmac.compare_digest(seal, tag(key, "closed", digest(audit), digest(ack)))
        box.closed.set()
    (ROOT / "tickets.sqlite").unlink(missing_ok=True)
    (ROOT / "endpoint").unlink(missing_ok=True)
    log("decision_restored")
    return audit


def arbiter_pending():
    if not (ROOT / "arbiter-private").exists():
        return False
    if not (ROOT / "audit").exists():
        return True
    return bool({"cancelSeal", "quarantineSeal"} & set(private_record("audit")))


def decide_orphans(config, box, url, fds, *, restored=False):
    fd, lookup_fd, decisions_fd = fds
    if restored and (ROOT / "audit").exists():
        audit_hash = digest(restore_decision(box))
    else:
        # Keep our copy of the listener for a repeated cancellation reply.
        audit_hash = arbitrate(
            config, box, route=url, fd=os.dup(decisions_fd), restored=restored
        )
    if not box.closing:
        assert "quarantineSeal" in private_record("audit")
        print(json.dumps({"auditDigest": audit_hash, "closure": None}), flush=True)
        return
    receive_authority(box, audit_hash, fd, lookup_fd, decisions_fd, config)


def receive_authority(
    box, audit_hash, fd, lookup_fd=None, decisions_fd=None, config=None
):
    # Neither inherited listener can admit work.
    with box.listen(fd) as server:
        try:
            log("authority_listening")
            if lookup_fd is not None and not box.cancelling:
                with socket.socket(fileno=lookup_fd) as listener:
                    serve_lookup(listener, box, audit_hash)
            if box.cancelling and config is not None:
                with socket.socket(fileno=decisions_fd) as listener:
                    serve_withdrawal(listener, config, box, private_record("audit"))
            if box.closed.wait(max(0, box.deadline - time.monotonic())):
                log("secondary_confirmed")
                time.sleep(2)
            else:
                log("secondary_expired")
        finally:
            server.shutdown()
    closure = private_record("closure") if box.closed.is_set() else None
    if closure is not None and box.order:
        assert closure["decision"] == box.order[3] and closure["attempts"] == (
            2 if box.loss == "secondary-ack" else 1
        )
        assert closure["phase"] == "closed" and closure["via"] in (
            "primary",
            "secondary",
        )
    elif closure is not None:
        assert closure == {
            "phase": "closed",
            "receiptId": box.query[0],
            "result": box.query[1],
            "attempts": 1,
        }
    print(json.dumps({"auditDigest": audit_hash, "closure": closure}), flush=True)


def run_authority(url, fd):
    # The supervisor keeps the read-only queue bound across the cut.
    with contextlib.ExitStack() as stack:
        fds = (fd,)
        if (ROOT / "lookup-address").exists():
            listener = stack.enter_context(socket.socket())
            listener.bind((private_record("lookup-address"), 0))
            listener.listen(4)
            write("lookup-port", listener.getsockname()[1])
            fds += (listener.fileno(),)
        if (ROOT / "withdrawal").exists():
            # Survives the arbiter, so a decision is never lost with its port.
            decisions = stack.enter_context(socket.socket())
            decisions.bind((private_record("lookup-address"), 0))
            decisions.listen(8)
            fds += (decisions.fileno(),)
        return authority_workers(url, fds)


def authority_workers(url, fds):
    def worker(role, data):
        with sp.Popen(
            [sys.executable, "-EB", "node.py", role, *map(str, fds)],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            pass_fds=fds,
        ) as proc:
            log(f"{role}_pid={proc.pid}")
            output, _ = proc.communicate(data.encode())
            log(f"{role}_exit={proc.returncode}")
            return proc.returncode, output.decode().splitlines()

    orphan = (ROOT / "withdrawal").exists()
    code, lines = worker("authority", url)
    if code < 0 and orphan and arbiter_pending():
        code, lines = worker("arbiter", url)
    if code:
        # A single bounded retry can only read the decision and receive the ACK.
        assert len(lines) == 1 and re.fullmatch("[0-9a-f]{64}", lines[0])
        code, lines = worker("receiver", lines[0])
    else:
        assert len(lines) == 2 or orphan and len(lines) == 1
        lines = lines[-1:]
    assert code == 0 and len(lines) == 1
    result = json.loads(lines[0])
    assert result["auditDigest"] == digest(private_record("audit"))
    return result


def supervise_authority():
    log("admitted")
    write("admitted", True)
    try:
        with tunnel(Mailbox(), supervised=True) as (url, fd):
            result = run_authority(url, fd)
        write("settled", result)
    finally:
        for name in (
            "authority-resume",
            "authority-resume.new",
            "arbiter-private",
            "arbiter-private.new",
            "endpoint",
            "settings",
        ):
            (ROOT / name).unlink(missing_ok=True)
        log("exited")


if __name__ == "__main__":
    if len(sys.argv) == 1 and (ROOT / "supervise-authority").is_file():
        if sys.platform == "darwin":
            signal.alarm(1350)
            local = private_record("settings")
            assert (
                local["gate"] and local["authorityReceipt"] and local["secondaryClose"]
            )
            assert socket.gethostname() == local["host"]
        supervise_authority()
        sys.exit(0)
    if sys.argv[1:2] == ["receiver"]:
        receive_authority(*restore_authority(sys.stdin.read()), *map(int, sys.argv[2:]))
        sys.exit(0)
    if sys.argv[1:2] == ["arbiter"]:
        saved_box, saved = restore_arbiter()
        decide_orphans(
            saved, saved_box, sys.stdin.read(), map(int, sys.argv[2:]), restored=True
        )
        sys.exit(0)
    if sys.argv[1:2] == ["withdraw"]:
        withdraw(int(sys.argv[2]))
        sys.exit(0)
    if sys.argv[1:] == ["primary"]:
        assert os.getsid(0) == os.getpid()
        write("leader", os.getpid())
        supervise()
        sys.exit(0)
    if len(sys.argv) == 1 and (ROOT / "isolate").is_file():
        isolated_primary()
        sys.exit(0)
    if len(sys.argv) == 1 and (ROOT / "supervise").is_file():
        supervise()
        sys.exit(0)
    if sys.argv[1:2] == ["ack"]:
        wait_closed(restore(), int(sys.argv[2]))
        if (ROOT / "pilot").exists():
            shutil.rmtree(ROOT / "pilot")
        sys.exit(0)
    cfg = json.loads(Path("settings").read_bytes())
    Path("settings").unlink()
    assert socket.gethostname() == cfg["host"]
    if sys.argv[1:2] == ["authority"]:
        assert cfg["gate"] and cfg["authorityReceipt"] and cfg["secondaryClose"]
        box = Mailbox(record)
        box.sent = True
        box.keys = {"ack": secrets.token_hex(32)}
        if cfg.get("cancelOrphan"):
            assert cfg["recoverStop"] and cfg["onReservationLoss"]
            assert cfg.get("orphanScenario") in (None, *ORPHAN_SCENARIOS)
            decide_orphans(cfg, box, sys.stdin.read(), map(int, sys.argv[2:]))
            sys.exit(0)
        audit_hash = arbitrate(cfg, box, route=sys.stdin.read())
        assert box.closing
        receive_authority(box, audit_hash, *map(int, sys.argv[2:]))
        sys.exit(0)
    if sys.argv[1:2] == ["reserve"]:
        assert not cfg["gate"]
        backup(cfg, int(sys.argv[2]))
        sys.exit(0)
    log("admitted")
    try:
        if cfg.get("localGate"):
            child = sp.Popen(
                [
                    sys.executable,
                    "-B",
                    "-c",
                    "import json, node, sys; node.gate(json.load(sys.stdin))",
                ],
                stdin=sp.PIPE,
            )
            child.stdin.write(json.dumps(cfg).encode())
            child.stdin.close()
            for _ in range(75):
                if Path("port").exists():
                    break
                time.sleep(0.1)
            cfg["port"] = json.loads(Path("port").read_bytes())
        (gate if cfg["gate"] else backup)(cfg)
    finally:
        if "child" in globals():
            if not (ROOT / "audit").exists():
                child.terminate()
            child.wait(10)
        (ROOT / "endpoint").unlink(missing_ok=True)
        log("exited")
