"""Keep each cloud request to one send. Local files only: this never sends and never allows a send by itself.

    record  {plan}              store the plan before anything is sent
    claim   {request}           take the only send of this request. A second claim is refused, whatever happened to the first
    bind    {request, session}  tie the one session that the send created
    settle  {request, events}   run session_evidence with the stored plan and session, and keep a conclusive answer
    lookup  {request}           show the stage reached

Each stage is one complete file that only one process can create and nothing here removes. A claim without a session
stays unknown: the click may have happened. The register covers this state folder, not another machine or a person.
"""
from contextlib import contextmanager
import json
import os
import sys
import tempfile

from . import config, journal, session_evidence as evidence
from .protocol import SHA256, Stop, blocked, failed, uncertain

SCOPE = "session-request-v1"
FIELDS = {"record": {"plan"}, "claim": {"request"}, "bind": {"request", "session"}, "settle": {"request", "events"},
          "lookup": {"request"}}
STAGES = ("plan", "claim", "session", "evidence")
# Anything else can be read again when more events arrive.
CONCLUSIVE = ("run_confirmed", "refused_before_model")


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_mode & 0o077 or info.st_uid != os.getuid():
        blocked("config_insecure")
    return path


@contextmanager
def opened(cfg):
    """The register, held by one process at a time."""
    root = cfg.stateDir / "session-requests"
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    private(root)
    with journal.browser_slot(root):
        yield root


def once(path, value):
    """Create one complete stage. False if it exists, whatever it says."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".")
    try:
        with os.fdopen(handle, "w") as file:
            json.dump({"value": value, "digest": journal.digest(value)}, file)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            return False
    finally:
        os.unlink(temporary)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return True


def stored(path):
    if not os.path.lexists(path):
        return None
    try:
        doc = json.loads(path.read_bytes(), object_pairs_hook=evidence.unique)
        if path.is_symlink() or doc["digest"] != journal.digest(doc["value"]):
            uncertain("journal_corrupt")
        return doc["value"]
    except (OSError, ValueError, KeyError, TypeError):
        uncertain("journal_corrupt")


def stages(folder):
    found = {name: stored(folder / name) for name in STAGES}
    present = [found[name] is not None for name in STAGES]
    if present != sorted(present, reverse=True):
        uncertain("journal_corrupt")
    return found


def step(root, q):
    action = q["action"]
    request = q["plan"]["request"] if action == "record" else q["request"]
    folder = root / request
    if action == "record":
        private(folder)
        if not once(folder / "plan", q["plan"]) and stored(folder / "plan") != q["plan"]:
            failed("request_mismatch")
        stages(folder)
        return {"reason": "plan_recorded"}
    if not os.path.lexists(folder / "plan"):
        failed("not_found")
    private(folder)
    found = stages(folder)
    if action == "lookup":
        last = [name for name in STAGES if found[name] is not None][-1]
        return {"reason": {"plan": "plan_recorded", "claim": "send_unconfirmed", "session": "session_bound",
                           "evidence": "settled"}[last], **(found["evidence"] or {})}
    if action == "claim":
        if not once(folder / "claim", True):
            uncertain("send_attempted")
        return {"reason": "send_claimed"}
    if found["claim"] is None:
        blocked("claim_required")
    if action == "bind":
        owners = [path.name for path in root.iterdir() if path.is_dir() and path != folder
                  and stored(path / "session") == q["session"]]
        if owners:
            uncertain("session_crossed")
        # Another session for the same request means that it was sent twice.
        if not once(folder / "session", q["session"]) and stored(folder / "session") != q["session"]:
            uncertain("send_repeated")
        return {"reason": "session_bound"}
    if found["session"] is None:
        blocked("session_required")
    if found["evidence"] is None:
        out = evidence.read(found["plan"], found["session"], q["events"])
        # An older checkout refused the prompt. The turn never ran, so there is nothing left to wait for.
        unspent = out.get("problem") == "policy_stale" and out["modelAnswered"] is False
        if out["result"] not in CONCLUSIVE and not unspent:
            uncertain(out["problem"])
        once(folder / "evidence", out)
        found["evidence"] = stored(folder / "evidence")
    return {"reason": "settled", **found["evidence"]}


def validate(q):
    if (type(q) is not dict or type(q.get("version")) is not int or q["version"] != 1 or type(q.get("action")) is not str
            or q["action"] not in FIELDS or set(q) != {"version", "action", *FIELDS[q["action"]]}):
        failed("invalid_request")
    if "plan" in q:
        evidence.check_plan(q["plan"])
    elif type(q["request"]) is not str or not SHA256.fullmatch(q["request"]):
        failed("invalid_request")
    if "session" in q and (type(q["session"]) is not str or not evidence.SESSION.fullmatch(q["session"])):
        failed("invalid_request")
    if "events" in q and type(q["events"]) is not list:
        failed("invalid_request")


def command(args):
    """One JSON exchange. It prints codes and digests, never a session, a plan or a path."""
    info = {"scope": SCOPE, "canSend": False}
    try:
        q = evidence.receive(sys.stdin.buffer)
        validate(q)
        with opened(config.load()) as root:
            return {**info, "status": "ok", **step(root, q)}
    except Stop as stop:
        return {**info, "status": stop.status, "reason": stop.reason}
    except Exception:
        return {**info, "status": "uncertain", "reason": "request_unconfirmed"}
