"""Read the evidence behind one availability observation. No command, network or state writes."""
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat

import guest

HEX = re.compile(r"[a-f0-9]{64}")
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
LOCATOR = re.compile(r"(?:session_|cse_)[a-zA-Z0-9]{24}|" + UUID.pattern)
PROVIDERS = ("anthropic", "openai")


class Invalid(ValueError):
    """Only fixed reason codes may leave this module."""


def need(ok, reason):
    if not ok:
        raise Invalid(reason)


def number(n):
    return type(n) in (float, int) and math.isfinite(n)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def pairs(items):
        need(len(dict(items)) == len(items), "duplicate_field")
        return dict(items)

    def finite(text):
        n = float(text)
        need(math.isfinite(n), "invalid_number")
        return n

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_float=finite, parse_constant=finite)


def directory(path):
    path = Path(path).absolute()
    need(path.resolve(strict=True) == path and guest.private(path).is_dir(), "folder_invalid")
    return path


def read(path, limit=1 << 20):
    """Evidence is private. Refuse aliases, links, huge inputs and files still being written."""
    path = Path(path).absolute()
    need(path.resolve(strict=True) == path, "file_alias")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        before = os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_uid == os.getuid()
             and not before.st_mode & 0o077 and 0 < before.st_size <= limit, "file_invalid")
        raw = f.read(limit + 1)
        after = os.fstat(f.fileno())
        need(len(raw) == before.st_size and before.st_mtime_ns == after.st_mtime_ns
             and before.st_ctime_ns == after.st_ctime_ns and os.path.samestat(before, path.lstat()), "file_changed")
    return raw


def stamp(value):
    # Fleet serializes time.Time in UTC with up to 9 fractional digits. Keep
    # the last nanosecond when checking that a release preceded its recording.
    need(type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z", value),
         "time_invalid")
    seconds, _, fraction = value[:-1].partition(".")
    base = datetime.fromisoformat(seconds).replace(tzinfo=timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return base.days * 86400 + base.seconds + Decimal("0." + (fraction or "0"))


def resource(provider, external):
    # internal/control/release_evidence.go resourceRef. No private locator leaves the process.
    return digest(guest.canonical(["release-resource-v1", provider, external]))


def original_openai(path, launch, me, client):
    """RC61 kept a startup mark beside the launch and the corresponding binding beside the event stream.

    Only this exact launcher has that record layout. A label, launch number, or UUID
    copied by hand can never bridge the ticket and the manager's native resource ID.
    """
    ticket = guest.derive(launch["proof"], "ticket")
    need(me["externalId"] == guest.external("openai", ticket), "ticket_mismatch")
    if client is None or (me["name"], me["generation"]) != ("rc61-openai", 1):
        return None
    folder = directory(client)
    binding = decode(read(folder / "startup-binding.json"))["digest"]
    need(HEX.fullmatch(binding), "startup_mismatch")
    # Same value as availability.startup_mark. The observer already bound the
    # operator key. No need to reopen key.pem when verifying a finished launch.
    mark = digest(b"fleet startup proof " + guest.canonical([me, binding]))
    startup = decode(read(path / "startup.json"))
    need(type(startup["version"]) is int and startup["version"] == 1 and startup["identity"] == mark,
         "startup_mismatch")
    reserved = decode(read(folder / "reservation.json"))["at"]
    attempted = decode(read(folder / "attempt.json"))["at"]
    need(all(number(t) for t in (reserved, attempted, startup["checkedAt"]))
         and reserved <= launch["at"] <= attempted <= startup["checkedAt"], "launch_time_invalid")
    raw = read(folder / "rc61-openai.jsonl", 16 << 20)
    need(raw.endswith(b"\n"), "client_incomplete")
    events = [decode(line) for line in raw.splitlines() if line.strip()]
    states = [e["type"] for e in events if e["type"] in ("thread.started", "turn.completed", "turn.failed")]
    need(states == ["thread.started", "turn.completed"] and events[-1]["type"] == "turn.completed",
         "client_unconfirmed")
    task = next(e["thread_id"] for e in events if e["type"] == "thread.started")
    need(UUID.fullmatch(task), "task_invalid")
    return resource("openai", task)


def manager(file, now):
    """Load a single export, including pending cases. Never promote a replica or simulation."""
    export = decode(read(file, 16 << 20))
    need(type(export["version"]) is int and export["version"] == 1
         and export["command"] == "operation release-audit", "manager_format")
    data = export["data"]
    need(data["basis"] == "recorded_evidence" and type(data["cases"]) is list and type(data["reasons"]) is list
         and type(data["simulated"]) is bool, "manager_format")
    if export["source"] != "fleet" or data["simulated"] is not False or "replica_copy" in data["reasons"]:
        return None
    at = stamp(export["observedAt"])
    need(at <= Decimal(str(now)), "manager_in_future")
    rows, seen, reasons = {}, set(), set()
    for case in data["cases"]:
        ref = case.get("resourceRef")
        need(HEX.fullmatch(case["retirementRef"]) and case["retirementRef"] not in seen, "retirement_repeated")
        seen.add(case["retirementRef"])
        need(case["provider"] in PROVIDERS and type(case["generation"]) is int and case["generation"] > 0
             and type(case["complete"]) is bool and type(case["reasons"]) is list
             and sorted(set(case["reasons"])) == case["reasons"]
             and case["complete"] == (not case["reasons"]), "manager_inconsistent")
        reasons.update(case["reasons"])
        if ref is None:
            need(not case["complete"], "manager_binding_missing")
            continue
        need(HEX.fullmatch(ref), "manager_binding_invalid")
        rows.setdefault(ref, []).append(case)
    count = sum(not c["complete"] for c in data["cases"])
    if not seen:
        reasons.add("no_cases")
    need(type(data["unresolved"]) is int and data["unresolved"] == count
         and data["reasons"] == sorted(reasons)
         and data["complete"] is (bool(seen) and count == 0 and not data["reasons"])
         and export["status"] == ("ok" if data["complete"] else "unconfirmed"), "manager_inconsistent")
    return at, rows


def statement_matches(provider, text, ref):
    """Apply the same single-resource rule as control.statementResource."""
    matches = list(LOCATOR.finditer(text))
    if len(matches) != 1 or "\x00" in text:
        return False
    found, = matches
    before, after = text[:found.start()], text[found.end():]
    if (re.search(r"[a-zA-Z0-9_-]\Z", before) or re.match(r"[a-zA-Z0-9_-]", after)
            or not (before + after).strip()):
        return False
    native = found.group()
    if provider == "openai" and UUID.fullmatch(native):
        return ref == resource(provider, native)
    if provider == "anthropic" and native.startswith(("cse_", "session_")):
        session = "cse_" + native.split("_", 1)[1]
        return ref == resource(provider, "ant-" + digest(session.encode())[:32])
    return False


def proof(case, statement, release):
    """Reproduce EvidenceReview.digest on the exact operator-reviewed statement.

    Go marshals the fields in declaration order. The only variable text here
    consists of fixed names, digests, ISO timestamps, and an ISO currency.
    """
    need(type(statement) is str and 0 < len(statement.encode()) <= 16384, "statement_invalid")
    need(statement_matches(case["provider"], statement, case["resourceRef"]), "statement_unbound")
    review = dict(provider=case["provider"], generation=case["generation"], retirementRef=case["retirementRef"],
                  journalRef=case["journalRef"], statementSha256=digest(statement.encode()),
                  kind="released" if release else "final_bill")
    if release:
        review["releasedAt"] = case["releasedAt"]
    else:
        review.update(billedCents=case["billedCents"], currency=case["currency"])
    review["confirmation"] = ""
    wire = ["operator-evidence-v1", False, case["resourceRef"], review]
    return digest(json.dumps(wire, separators=(",", ":")).encode())


def bill(audit, provider, ref, closing, latest, files, used, missing):
    """Return a cost and currency only when the resource, release and bill agree."""
    if not ref:
        missing.add("resource_unbound")
        return None
    if audit is None:
        missing.add("manager_unconfirmed")
        return None
    observed, cases = audit
    candidates = cases.get(ref, [])
    if not candidates:
        missing.add("unmanaged_resource")
        return None
    need(len(candidates) == 1, "manager_resource_repeated")
    case, = candidates
    need(case["provider"] == provider and type(case["generation"]) is int and case["generation"] > 0,
         "manager_resource_mismatch")
    if not case["complete"] or case["state"] != "settled" or case.get("releaseOrigin") not in (
            "provider_receipt", "operator_document"):
        missing.add("retirement_incomplete")
        return None
    need(HEX.fullmatch(case["journalRef"]) and HEX.fullmatch(case["billingRef"]), "manager_binding_invalid")
    recorded = stamp(case["releaseRecordedAt"])
    billed = stamp(case["billRecordedAt"])
    latest = Decimal(str(latest))
    need(latest <= recorded <= observed and latest <= billed <= observed, "receipt_chronology")
    cents = case["billedCents"]
    need(type(cents) is int and 0 <= cents <= (1 << 53) - 1 and case["currency"] in ("EUR", "USD"), "bill_invalid")
    if closing["costCents"] is not None:
        need(number(closing["costCents"]) and closing["costCents"] == cents, "cost_mismatch")
    key = closing.get("evidence")
    if not key or not files:
        missing.add("document_missing")
        return None
    need(HEX.fullmatch(key), "document_invalid")
    raw = read(directory(files) / (key + ".json"))
    need(digest(raw) == key and key not in used, "document_mismatch")
    docs = decode(raw)
    need(set(docs) == {"version", "bill", "release"} and type(docs["version"]) is int
         and docs["version"] == 1, "document_invalid")
    used.add(key)
    need(proof(case, docs["bill"], False) == case["billingRef"], "bill_mismatch")
    if case["releaseOrigin"] == "operator_document":
        need(latest <= stamp(case["releasedAt"]) <= recorded, "release_chronology")
        need(proof(case, docs["release"], True) == case["releaseEvidenceRef"], "release_mismatch")
    else:
        need(docs["release"] is None and not ("releasedAt" in case or "releaseEvidenceRef" in case),
             "receipt_mismatch")
        # A local timestamp of receipt cannot place the provider event after
        # the last observed job. The bill is still independently verifiable.
        missing.add("release_time_unknown")
    for statement in (docs["bill"], docs["release"]):
        if statement is not None:
            pin = digest(statement.encode())
            need(pin not in used, "document_repeated")
            used.add(pin)
    return cents, case["currency"]
