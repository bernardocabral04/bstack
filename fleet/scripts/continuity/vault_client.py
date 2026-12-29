"""Worker side of a replicated vault. Speaks the RC55 request over several receivers.

Use it as `vaultCommand`. It tries another receiver after a failure, never reports
an unconfirmed write as done and refuses a head older than one already seen here.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault
from vault import Refused, decode, digest, encode, identity, private, require
import vault_quorum

BUDGET = 55  # the controller gives up after 60 seconds
FINAL = ("checkpoint_changed", "generation_fenced", "generation_sealed", "source_not_fenced", "identity_mismatch", "effect_unconfirmed",
         "checkpoint_missing", "already_active", "corrupt_checkpoint", "checkpoint_too_large", "invalid_claimant")


def policy(path):
    cfg = vault.config(path)
    require(not set(cfg) - {"version", "job", "threadId", "generation", "endpoints", "state", "minimumSequence",
                            "timeoutSeconds"}, "invalid_policy")
    require(type(cfg["endpoints"]) is list and 1 <= len(cfg["endpoints"]) <= 7, "invalid_policy")
    low, wait = cfg.setdefault("minimumSequence", 0), cfg.setdefault("timeoutSeconds", 25)
    require(type(low) is int and low >= 0 and type(wait) in (int, float) and 0 < wait <= 50, "invalid_policy")
    private(cfg["state"], True)
    return cfg


def mark_path(cfg):
    return Path(cfg["state"]) / ("mark-" + digest(encode([cfg["job"], cfg["threadId"]])) + ".json")


def read_mark(cfg):
    path = mark_path(cfg)
    if not os.path.lexists(path):
        return {"sequence": cfg["minimumSequence"], "sha256": None}
    mark = decode(private(path).read_bytes())
    require(type(mark["sequence"]) is int, "invalid_mark")
    return mark if mark["sequence"] >= cfg["minimumSequence"] else {"sequence": cfg["minimumSequence"], "sha256": None}


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def raise_mark(cfg, reply):
    # Not the folder itself: the controller holds that lock during a restore.
    fd = os.open(mark_path(cfg).with_suffix(".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        old = read_mark(cfg)
        if reply["sequence"] < old["sequence"] or (reply["sequence"], reply["sha256"]) == (old["sequence"], old["sha256"]):
            return
        with tempfile.NamedTemporaryFile(dir=cfg["state"], prefix=".mark-", delete=False) as out:
            try:
                out.write(encode({"sequence": reply["sequence"], "sha256": reply["sha256"]}))
                out.flush()
                os.fsync(out.fileno())
                os.replace(out.name, mark_path(cfg))
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(out.name)
                raise
        sync(cfg["state"])
    finally:
        os.close(fd)


def ordered(cfg):
    """Start with the receiver that answered last. A dead one makes writes uncertain."""
    path = mark_path(cfg).with_suffix(".last")
    last = private(path).read_text() if os.path.lexists(path) else ""
    return path, last, sorted(((digest(encode(c)), vault_quorum.pinned(c)) for c in cfg["endpoints"]),
                              key=lambda item: item[0] != last)


def judge(cfg, mark, reply):
    require(all(reply.get(k) == v for k, v in identity(cfg).items()), "identity_mismatch")
    copies = reply.get("quorum")
    require(type(copies) is dict and copies["copies"] >= copies["required"] >= 2, "quorum_required")
    require(type(reply["sequence"]) is int and reply["sequence"] >= mark["sequence"], "sequence_regressed")
    require(reply["sequence"] > mark["sequence"] or mark["sha256"] in (None, reply["sha256"]), "sequence_conflict")


def ask(cfg, req):
    vault.validate(cfg, req)
    wire = encode(req)
    require(len(wire) <= vault.MAX_WIRE, "checkpoint_too_large")
    path, last, commands = ordered(cfg)
    # Compare with what was known before asking. Another process may move on meanwhile.
    mark, end, doubt = read_mark(cfg), time.monotonic() + BUDGET, False
    writes = req["op"] in ("save", "handoff", "claim")
    for name, command in commands:
        left = end - time.monotonic()
        if left <= 0:
            break
        done = vault_quorum.channel(command, wire, min(left, cfg["timeoutSeconds"]), limit=vault.MAX_WIRE)
        try:
            reply = decode(done[1]) if done else None
        except ValueError:
            reply = None
        if done and done[0] == 0 and type(reply) is dict and "error" not in reply:
            judge(cfg, mark, reply)
            raise_mark(cfg, reply)
            if name != last:
                path.write_text(name)  # a hint, not evidence
            return reply
        why = reply.get("error") if done and done[0] == 3 and type(reply) is dict else None
        if why in FINAL:
            # After a lost reply, a refusal may be judging the write that got lost.
            # A claim is different: had it won, repeating it would have succeeded.
            require(not doubt or req["op"] == "claim" and why == "source_not_fenced", "transport_uncertain")
            raise Refused(why)
        # The receiver proposed nothing in these cases. Otherwise it may have.
        doubt = doubt or writes and why not in ("quorum_unavailable", "member_retired", "member_rolled_back",
                                                "not_initialised", "quorum_not_packaged")
    raise Refused("transport_uncertain" if doubt else "quorum_unavailable")


def main():
    os.umask(0o077)
    try:
        require(len(sys.argv) == 2)
        cfg = policy(sys.argv[1])
        raw = sys.stdin.buffer.read(vault.MAX_WIRE + 1)
        require(len(raw) <= vault.MAX_WIRE, "checkpoint_too_large")
        sys.stdout.buffer.write(encode(ask(cfg, decode(raw))) + b"\n")
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc, Refused) else "vault_unavailable"}))
        return 3


if __name__ == "__main__":
    sys.exit(main())
