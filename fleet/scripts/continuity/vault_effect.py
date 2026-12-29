"""Receiver-side gate for the Fleet inference tool protocol.

Only 'serve' belongs on a worker's forced command. The tool and the quorum
channels are held exclusively at the trusted destination.
"""
import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault
import vault_quorum as quorum
from vault import Refused, decode, digest, encode, require

HEX = re.compile("[0-9a-f]{64}")
NAME = re.compile("[a-z][a-z0-9_]{0,62}")
MAX_RECEIPTS = 1024  # bounded majority register, never evict a deduplication key


def policy(path):
    cfg = vault.config(path)
    require(set(cfg) == {"version", "job", "threadId", "generation", "claimantSha256", "quorum",
                         "tool", "command"}, "invalid_policy")
    require(NAME.fullmatch(cfg["tool"]), "invalid_policy")
    claimant = cfg["claimantSha256"]
    require(claimant == "" if cfg["generation"] == 1 else HEX.fullmatch(claimant), "invalid_claimant")
    q = quorum.settings(cfg["quorum"])
    require((q["job"], q["threadId"]) == (cfg["job"], cfg["threadId"]), "identity_mismatch")
    # Revocation must work even when the adapter was removed.
    return cfg, q


def request(cfg, raw):
    require(len(raw) <= 64 << 10)
    req = decode(raw)
    require(type(req) is dict and type(req["version"]) is int and req["version"] == 1)
    require(req["tool"] == cfg["tool"] and HEX.fullmatch(req["requestId"]))
    fields = {"version", "requestId", "tool", "action"}
    if req["action"] == "apply":
        args = req.get("arguments", {})
        require(type(args) is dict and len(args) <= 16)
        require(all(NAME.fullmatch(k) and type(v) is str and 0 < len(v.encode()) <= 4096 and "\0" not in v
                    for k, v in args.items()))
        if "arguments" in req:
            fields.add("arguments")
    else:
        require(req["action"] == "lookup")
    require(set(req) == fields)
    return req


def holder(cfg, state):
    vault.admit(cfg, "apply", cfg["claimantSha256"], state)
    require(not state["sealed"], "generation_sealed")
    require(state["sequence"] > 0, "checkpoint_missing")
    # A disaster restore can lose a receipt even if the checkpoint survived.
    require(not state["recovered"], "effects_need_review")


def control(cfg, q, revoke):
    def step(state):
        holder(cfg, state)
        if revoke and not state.get("effectsRevoked"):
            updated = dict(state, effectsRevoked=True)
            # If dispatch never won a majority, it cannot win after revocation.
            if updated.get("effectPending", {}).get("phase") == "reserved":
                del updated["effectPending"]
            return updated, None
        return state, None

    state, _, seen = quorum.coordinate(q, step)
    pending = state.get("effectPending")
    return dict(vault.identity(cfg), revoked=bool(state.get("effectsRevoked")), copies=seen["copies"],
                pending=pending and pending["id"], receipts=len(state.get("effects", {})))


def invoke(argv, req, check):
    """Stop a running local adapter on lost authority. A kill is never a receipt."""
    with tempfile.TemporaryFile() as output, subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
        cwd=Path(argv[0]).parent, start_new_session=True,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    ) as proc:
        def stop():
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)

        try:
            end = time.monotonic() + 14
            data = encode(req)
            while True:
                try:
                    proc.communicate(data, timeout=0.4)
                    break
                except subprocess.TimeoutExpired:
                    data = None
                # A stalled majority request must not keep the adapter alive.
                left = end - time.monotonic()
                require(left > 0, "effect_unconfirmed")
                timer = threading.Timer(min(2, left), stop)
                timer.start()
                try:
                    check()
                finally:
                    timer.cancel()
                    timer.join()
        finally:
            stop()
        require(proc.returncode == 0, "effect_unconfirmed")
        output.seek(0)
        raw = output.read(16385)
    require(len(raw) <= 16384, "effect_unconfirmed")
    result = decode(raw)
    require(type(result) is dict and set(result) == {"version", "status", "requestId", "output"}
            and type(result["version"]) is int and result["version"] == 1 and result["status"] == "applied"
            and result["requestId"] == req["requestId"] and type(result["output"]) is str
            and 0 < len(result["output"].encode()) <= 8192, "effect_unconfirmed")
    return result


def perform(cfg, q, req, reconcile=False):
    key, apply = req["requestId"], req["action"] == "apply"
    require(not reconcile or not apply)
    argv = quorum.pinned(cfg["command"])
    require(len(argv) == 1 and os.access(argv[0], os.X_OK), "invalid_transport")
    binding = digest(encode([cfg["tool"], cfg["command"]["sha256"]]))
    ticket = {"id": key, "adapter": binding, "intent": digest(encode(req)), "nonce": os.urandom(16).hex(),
              "phase": "reserved"}
    dispatched = dict(ticket, phase="dispatching")

    def allowed(state):
        holder(cfg, state)
        require(reconcile or not state.get("effectsRevoked"), "effects_revoked")

    def begin(state):
        allowed(state)
        receipts = state.get("effects", {})
        prior = receipts.get(key)
        pending = state.get("effectPending")
        if prior:
            require(not apply, "effect_already_applied")
            require(prior["adapter"] == binding, "identity_mismatch")
            return state, None
        if not apply:
            require(pending and pending["id"] == key and pending["adapter"] == binding
                    and pending["phase"] == "dispatching", "effect_unknown")
            return state, None
        if pending == ticket:  # an internal retry of this very proposal
            return state, None
        require(not pending, "effect_unconfirmed")
        require(len(receipts) < MAX_RECEIPTS, "effect_history_full")
        return dict(state, effectPending=ticket), None

    before, _, _ = quorum.coordinate(q, begin)
    active = before.get("effectPending")
    expected = before.get("effects", {}).get(key)

    def dispatch(state):
        allowed(state)
        if state.get("effectPending") == dispatched:
            return state, None
        require(state.get("effectPending") == ticket, "effect_unconfirmed")
        return dict(state, effectPending=dispatched), None

    def check():
        def step(state):
            allowed(state)
            if apply:
                require(state.get("effectPending") == dispatched, "effect_unconfirmed")
            return state, None
        quorum.coordinate(q, step)

    def settle(state):
        holder(cfg, state)
        records = state.get("effects", {})
        if key in records:
            require(records[key] == receipt, "receipt_mismatch")
            return state, None
        require(not expected and state.get("effectPending") == active, "effect_unconfirmed")
        updated = dict(state, effects={**records, key: receipt})
        del updated["effectPending"]
        return updated, None

    try:
        if apply:
            require(active == ticket, "effect_unconfirmed")
            ready, _, _ = quorum.coordinate(q, dispatch)
            active = ready["effectPending"]
            require(active == dispatched, "effect_unconfirmed")
        result = invoke(argv, req, check)
        receipt = {"adapter": binding, "intent": (expected or active)["intent"], "result": digest(encode(result))}
        after, _, _ = quorum.coordinate(q, settle)
    except Exception:  # noqa: BLE001 - any loss after reservation needs reconciliation
        # Never turn a lost acknowledgement into permission to reapply.
        raise Refused("effect_unconfirmed") from None
    require(reconcile or not after.get("effectsRevoked"), "effects_revoked")
    return result


def main():
    os.umask(0o077)
    try:
        require(len(sys.argv) == 3)
        mode = sys.argv[1]
        cfg, q = policy(sys.argv[2])
        if mode in ("status", "revoke"):
            reply = control(cfg, q, mode == "revoke")
        else:
            require(mode in ("serve", "reconcile"))
            req = request(cfg, sys.stdin.buffer.read((64 << 10) + 1))
            reply = perform(cfg, q, req, mode == "reconcile")
        sys.stdout.buffer.write(encode(reply) + b"\n")
        return 5 if mode == "revoke" and reply["pending"] else 0
    except Exception as exc:  # noqa: BLE001 - redact transport and tool failures
        reason = str(exc) if isinstance(exc, Refused) else "effect_unavailable"
        print(encode({"error": reason}).decode())
        return 5 if reason in ("effect_unconfirmed", "transport_uncertain", "effect_unavailable") else 3


if __name__ == "__main__":
    sys.exit(main())
