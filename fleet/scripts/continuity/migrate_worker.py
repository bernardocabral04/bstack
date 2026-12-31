"""The machine side of `fleet continuity migrate`. One JSON request per invocation.

The same policy file as save, handoff and restore, plus `migration`. Nothing in a
reply comes from the provider, its settings or its credentials.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import controller
import thread_state
import vault
import workspace
from vault import Refused, decode, digest, encode, identity, private, require

# receiver_uncertain comes from a machine that is alive. transport_uncertain says nothing about it.
UNCERTAIN = ("transport_uncertain", "receiver_uncertain", "turn_uncertain", "worker_busy")
SOURCE = {"inspect": (), "seal": (), "fenced": ()}
FORMATS = (thread_state.FORMAT, thread_state.TRANSFER_FORMAT)
DESTINATION = {"prepare": ("provider", "t3Version"), "restore": ("sequence", "sha256"), "activate": (),
               "send": ("messageId", "text"), "turn": ("messageId",)}
WAIT = 30      # Seconds for a server to start or to stop.
QUIET = 2      # Seconds during which a started server must not act by itself.


def write(path, value):
    """Durable before return, so that an effect never precedes its record."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(value if type(value) is bytes else encode(value))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def hold(path, reason):
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused(reason) from None
        yield
    finally:
        os.close(fd)


def local(cfg, name, expected, **extra):
    """An operator's program on this machine. Only the exact expected answer counts."""
    try:
        reply = controller.remote(cfg["migration"][name], dict(extra, version=1, op=name), None)
    except Refused as why:
        raise Refused(str(why) if str(why) == "transport_not_pinned" else name.lower() + "_failed") from None
    require(reply == dict(expected, version=1), name.lower() + "_failed")


def t3(cfg, *args, stdin=b""):
    argv = controller.pinned(cfg["migration"]["t3Command"])
    proc = subprocess.run([*argv, *args], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=40, cwd="/", check=True,
                          env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(Path.home()),
                               "DISABLE_TELEMETRY": "1"})
    return proc.stdout


def version(cfg):
    try:
        text = t3(cfg, "--version").decode().strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        text = ""
    require(0 < len(text) <= 64, "t3_unavailable")
    return text


# Source


def stopped(cfg):
    """The files may be gone. A server that still holds its lock may not be there."""
    try:
        with controller.stopped(Path(cfg["t3"])):
            pass
    except Refused as why:
        if str(why) != "source_lock_missing":
            raise


def sealed_format(cfg, head):
    stopped(cfg)
    saved = controller.call(cfg, "read")
    require(saved["sealed"] and all(saved[k] == head[k] for k in ("sequence", "sha256")), "checkpoint_changed")
    return controller.checkpoint_format(saved)


def inspect(cfg, sequence=None, sha256=None):
    head = controller.call(cfg, "status")
    if sequence is not None:
        # A receipt lookup must never fall through to the live rehearsal, even if the vault changed.
        require(head["sealed"] and (sequence, sha256) == (head["sequence"], head["sha256"]), "checkpoint_changed")
        return dict(state="sealed", threadFormat=sealed_format(cfg, head), sequence=sequence, sha256=sha256)
    if head["sealed"]:
        return dict(state="sealed", provider=None, threadFormat=sealed_format(cfg, head), t3Version=version(cfg))
    # A complete rehearsal while T3 still runs. It also leaves a recent copy.
    done = controller.capture(cfg, "save", native=True)
    return dict(state="open", provider=done["provider"], threadFormat=done["threadFormat"], t3Version=version(cfg))


def seal(cfg, threadFormat=thread_state.FORMAT):
    head = controller.call(cfg, "status")
    if head["sealed"]:
        require(sealed_format(cfg, head) == threadFormat, "thread_format_mismatch")
    else:
        controller.capture(cfg, "save", native=True, expected_format=threadFormat)
        local(cfg, "stop", {"stopped": True})
        limit = time.monotonic() + WAIT
        while True:
            try:
                stopped(cfg)
                break
            except Refused:
                if time.monotonic() > limit:
                    raise
                time.sleep(0.2)
        head = controller.capture(cfg, "handoff", native=True, expected_format=threadFormat)
    return dict(sequence=head["sequence"], sha256=head["sha256"])


def fenced(cfg):
    stopped(cfg)
    return dict(stopped=True)


# Destination


def folder(cfg):
    dest = Path(cfg["destination"])
    require(dest.name not in ("", ".", ".."), "invalid_policy")
    private(dest.parent, True)
    return dest


def note_path(cfg):
    dest = folder(cfg)
    return dest.parent / (".migrate-" + digest(encode([identity(cfg), str(dest)])))


def load(cfg):
    path = note_path(cfg)
    require(os.path.lexists(path), "journal_missing")
    return decode(private(path).read_bytes())


def settings(cfg):
    """The operator's own file. It is pinned here and never crosses a channel."""
    item, name = cfg["migration"]["providerSettings"], cfg["migration"]["provider"]
    raw = private(item["path"]).read_bytes()
    require(digest(raw) == item["sha256"], "provider_settings_changed")
    doc = decode(raw)
    # Otherwise T3 cancels an open turn on its next start and sends another one.
    require(doc.get("continueThreadsAfterServerUpdate") is False, "automatic_resume_enabled")
    instance = (doc.get("providerInstances") or {}).get(name)
    require(name in thread_state.BUILTIN if instance is None else instance.get("enabled", True) is True,
            "provider_disabled")
    return raw


def provider_ready(cfg):
    name = cfg["migration"]["provider"]
    try:
        local(cfg, "providerCheck", {"provider": name, "ready": True}, provider=name)
    except Refused:
        raise Refused("provider_not_ready") from None


def observe(cfg):
    data = folder(cfg) / "t3/userdata"
    owned = thread_state._owned(data)
    with contextlib.closing(thread_state._open(data / thread_state.DATABASE)) as db:
        tid = cfg["threadId"]
        row = db.execute(f"SELECT payload_json FROM {thread_state.P}threads WHERE thread_id = ?", (tid,)).fetchone()
        require(row is not None, "thread_not_found")
        seen, runs, _ = thread_state._observe(db, tid, owned)
        users = [(m["text"], m.get("runId")) for m in thread_state._payloads(db, "messages", tid)
                 if m["role"] == "user"]
    return dict(owned=owned, idle=seen["state"] == "idle" and not seen["requiresReconciliation"],
                provider=json.loads(row[0]).get("providerInstanceId"), users=users,
                count=[seen["messages"], len(runs)], runs={r["id"]: r["status"] for r in runs})


def prepare(cfg, provider, t3Version):
    require(not os.path.lexists(folder(cfg)), "destination_exists")
    require(provider in (None, cfg["migration"]["provider"]), "provider_mismatch")
    found = version(cfg)
    require(t3Version in (None, found), "t3_version_mismatch")
    settings(cfg)
    provider_ready(cfg)
    controller.call(cfg, "status", claiming=True)  # The receiver answers from here too.
    return dict(provider=cfg["migration"]["provider"], t3Version=found, threadFormats=list(FORMATS))


def restore(cfg, sequence, sha256):
    head = controller.call(cfg, "read", claiming=True)
    require((head["sequence"], head["sha256"]) == (sequence, sha256), "checkpoint_changed")
    done = controller.restore(cfg, head)
    if not os.path.lexists(note_path(cfg)):
        # activate needs this record, so T3 has not run here yet, even after a lost answer.
        thread = head["bundle"]["thread"]
        native = (folder(cfg) / "t3/userdata" / thread_state.DATABASE).is_file()
        note = dict(restored="native" if native else "handoff", messages=thread["messages"],
                    requiresReconciliation=not native or done["abrupt"] or thread["state"] != "idle"
                    or thread["requiresReconciliation"])
        if native:
            seen = observe(cfg)
            require(seen["count"][0] == thread["messages"], "restore_unverified")
            note.update(count=seen["count"], users=len(seen["users"]))
        write(note_path(cfg), note)
    note = load(cfg)
    return {k: note[k] for k in ("restored", "messages", "requiresReconciliation")}


def activate(cfg):
    note = load(cfg)
    require(note["restored"] == "native" and not note["requiresReconciliation"], "reconciliation_required")
    require("dispatch" not in note, "already_dispatched")
    raw = settings(cfg)
    if note.get("settings") != digest(raw):
        target = folder(cfg) / "t3/userdata/settings.json"
        if os.path.lexists(target):
            require(private(target).read_bytes() == raw, "provider_conflict")
        else:
            write(target, raw)
        note["settings"] = digest(raw)
        write(note_path(cfg), note)
    provider_ready(cfg)

    def untouched():
        seen = observe(cfg)
        require(seen["provider"] == cfg["migration"]["provider"], "provider_mismatch")
        require(seen["count"] == note["count"] and seen["idle"], "thread_advanced")
        return seen["owned"]

    if untouched() is not True:
        local(cfg, "start", {"started": True})
    limit = time.monotonic() + WAIT
    while True:
        try:
            require(untouched() is True, "server_not_ready")
            show = decode(t3(cfg, "thread", "show", cfg["threadId"], "--json", "--base-dir",
                             str(folder(cfg) / "t3")))["thread"]
            break
        except (Refused, OSError, ValueError, subprocess.SubprocessError) as why:
            if isinstance(why, Refused) and str(why) != "server_not_ready":
                raise
            require(time.monotonic() < limit, "server_not_ready")
            time.sleep(0.2)
    require(show["threadId"] == cfg["threadId"] and show["activeRunId"] is None
            and show["providerInstanceId"] == cfg["migration"]["provider"], "identity_mismatch")
    time.sleep(QUIET)
    untouched()
    note["ready"] = True
    write(note_path(cfg), note)
    return dict(ready=True)


def send(cfg, messageId, text):
    note = load(cfg)
    require(note.get("ready"), "not_activated")
    if "dispatch" not in note:
        seen = observe(cfg)
        require(seen["owned"] is True, "server_stopped")
        require(seen["count"] == note["count"] and seen["idle"], "thread_advanced")
        # From here on this machine never sends again, whatever happens next.
        note["dispatch"] = dict(id=messageId, text=digest(text.encode()))
        write(note_path(cfg), note)
        # A failed command proves nothing. Only the conversation does.
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            t3(cfg, "thread", "send", cfg["threadId"], "-", "--json", "--base-dir",
               str(folder(cfg) / "t3"), stdin=text.encode())
    require(note["dispatch"] == dict(id=messageId, text=digest(text.encode())), "message_changed")
    return turn(cfg, messageId)


def turn(cfg, messageId):
    note = load(cfg)
    require("dispatch" in note and note["dispatch"]["id"] == messageId, "message_changed")
    limit = time.monotonic() + 5
    while True:
        seen = observe(cfg)
        mine = [run for text, run in seen["users"][note["users"]:]
                if digest(text.encode()) == note["dispatch"]["text"]]
        if mine:
            break
        require(time.monotonic() < limit, "turn_uncertain")
        time.sleep(0.2)
    require(len(mine) == 1, "turn_repeated")
    state = seen["runs"].get(mine[0], "running")
    if state in thread_state.ACTIVE:
        # Nobody restarts it from here: the open turn may already have had effects.
        state = "running" if seen["owned"] is True else "interrupted"
    return dict(turn=state)


def policy(filename):
    cfg = controller.policy(filename)
    item = cfg.get("migration")
    require(type(item) is dict and set(item) <= {"machine", "t3Command", "stop", "start", "provider",
                                                 "providerCheck", "providerSettings"}
            and set(item["machine"]) == {"name", "identityFile"}, "invalid_policy")
    return cfg


def answer(filename, req):
    cfg = policy(filename)
    op = req["op"]
    expected = {**SOURCE, **DESTINATION}[op]
    if op == "inspect" and "sequence" in req:
        require(type(req["sequence"]) is int and req["sequence"] > 0 and type(req.get("sha256")) is str)
        expected = ("sequence", "sha256")
    if op == "seal" and "threadFormat" in req:
        require(req["threadFormat"] == thread_state.TRANSFER_FORMAT)
        expected = ("threadFormat",)
    require(req["version"] == 1 and set(req) == {"version", "op", *identity(cfg), *expected,
                                                 *(["machine"] if op in DESTINATION else [])})
    require(all(type(req[k]) is type(v) and req[k] == v for k, v in identity(cfg).items()), "identity_mismatch")
    machine = cfg["migration"]["machine"]
    require(op in SOURCE or req["machine"] == machine["name"], "machine_mismatch")
    secret = private(machine["identityFile"]).read_bytes()
    require(len(secret) >= 32, "machine_mismatch")
    # An interrupted channel may leave the previous call at work.
    with hold(filename, "worker_busy"):
        reply = globals()[op](cfg, **{k: req[k] for k in expected})
    return dict(reply, version=1, **identity(cfg), machine=dict(name=machine["name"], identity=digest(secret)))


def main(filename):
    try:
        raw = sys.stdin.buffer.read((1 << 20) + 1)
        require(len(raw) <= 1 << 20)
        print(json.dumps(answer(filename, decode(raw))))
        return 0
    except Exception as exc:
        if isinstance(exc, (Refused, thread_state.ThreadStateError)):
            why = "receiver_uncertain" if str(exc) == "transport_uncertain" else str(exc)
        else:
            why = "workspace_" + exc.code if isinstance(exc, workspace.WorkspaceError) else "worker_unavailable"
        print(json.dumps(dict(error=why)))
        return 5 if why in UNCERTAIN else 3
