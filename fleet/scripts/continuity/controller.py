"""One isolated thread and checkout per job. Never dispatch model turns or tools."""
import base64
import contextlib
import fcntl
import gzip
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault
from vault import Refused, decode, digest, encode, identity, private, require

MAX_BYTES = 24 << 20
MAX_FILES = 4096
ACTIONS = ("save", "watch", "handoff", "restore", "verify", "follow")
VAULT_ERRORS = ("checkpoint_changed", "generation_fenced", "generation_sealed", "source_not_fenced",
                "identity_mismatch", "checkpoint_missing", "already_active", "corrupt_checkpoint", "effect_unconfirmed",
                "quorum_unavailable", "quorum_required", "sequence_regressed", "sequence_conflict")


def policy(filename):
    cfg = vault.config(filename)
    allowed = {"version", "package", "job", "threadId", "generation", "vault", "vaultCommand",
               "workspace", "t3", "destination", "intervalSeconds", "migration"}
    require(not set(cfg) - allowed and ("vault" in cfg) != ("vaultCommand" in cfg), "invalid_policy")
    require(not any((d / ".git").exists() for d in Path(filename).parents), "unsafe_policy")
    interval = cfg.get("intervalSeconds", 60)
    require(type(interval) is int and 5 <= interval <= 86400, "invalid_interval")
    return cfg


def pinned(command):
    require(type(command) is dict and set(command) == {"argv", "sha256"}, "invalid_transport")
    args = command["argv"]
    require(type(args) is list and 1 <= len(args) <= 64 and
            all(type(s) is str and 0 < len(s) <= 4096 for s in args), "invalid_transport")
    exe = Path(args[0])
    info = exe.lstat()
    require(exe.is_absolute() and exe.resolve(strict=True) == exe and stat.S_ISREG(info.st_mode)
            and info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o022
            and digest(exe.read_bytes()) == command["sha256"], "transport_not_pinned")
    return args


def remote(command, request, errors=VAULT_ERRORS, timeout=60):
    """One request to a pinned program. errors=None accepts any short code, with 5 for uncertain."""
    args = pinned(command)
    wire = encode(request)
    require(len(wire) <= vault.MAX_WIRE, "checkpoint_too_large")
    with tempfile.TemporaryFile() as output:
        try:
            proc = subprocess.run(args, input=wire, stdout=output, stderr=subprocess.DEVNULL,
                                  timeout=timeout, cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                                                            "HOME": str(Path.home())})
            output.seek(0)
            raw = output.read(vault.MAX_WIRE + 1)
            require(len(raw) <= vault.MAX_WIRE, "invalid_response")
            reply = decode(raw)
        except (ValueError, OSError, subprocess.SubprocessError):
            raise Refused("transport_uncertain") from None
    require(type(reply) is dict, "transport_uncertain")
    why = reply.get("error")
    if type(why) is str and (proc.returncode == 3 and why in errors if errors else
                             proc.returncode in (3, 5) and re.fullmatch("[a-z0-9_:.]{1,120}", why)):
        raise Refused(why)
    require(proc.returncode == 0, "transport_uncertain")
    return reply


def call(cfg, op, head=None, *, claiming=False, **extra):
    req = dict(identity(cfg), op=op, **extra)
    if op == "status" and cfg["generation"] > 1 and "destination" not in cfg:
        req["claimant"] = os.urandom(32).hex()  # An observer. It can never hold the claim.
    elif cfg["generation"] > 1:
        dest = Path(cfg["destination"])
        parent = private(dest.parent, True)
        name = digest(encode([identity(cfg), str(dest)]))
        token = parent / (".claim-" + name)
        if claiming and not os.path.lexists(token):
            with token.open("xb") as f:
                f.write(os.urandom(32))
                f.flush()
                os.fsync(f.fileno())
        if not claiming and op == "read" and not os.path.lexists(token):
            req["claimant"] = os.urandom(32).hex()
        else:
            require(private(token).stat().st_size == 32, "invalid_claimant")
            req["claimant"] = token.read_bytes().hex()
    if head is not None:
        req.update(sequence=head["sequence"], sha256=head["sha256"])
    if "vault" in cfg:
        reply = vault.exchange(vault.config(cfg["vault"]), req)
    else:
        reply = remote(cfg["vaultCommand"], req)
    require(all(reply.get(k) == v for k, v in identity(cfg).items()), "identity_mismatch")
    for key in ("owner", "origin", "sequence", "savedAt"):
        require(type(reply[key]) is int and reply[key] >= 0, "invalid_response")
    require(type(reply["sealed"]) is bool and type(reply["abrupt"]) is bool
            and reply["owner"] in (cfg["generation"], cfg["generation"] - 1)
            and (re.fullmatch("[a-f0-9]{64}", reply["sha256"]) if reply["sequence"]
                 else reply["sha256"] == ""), "invalid_response")
    if op == "read":
        bundle = reply["bundle"]
        require(digest(encode(bundle)) == reply["sha256"] and bundle["version"] == 1
                and bundle["identity"] == dict(identity(cfg), generation=reply["origin"]), "corrupt_checkpoint")
    if op in ("save", "handoff", "claim"):
        changed = op != "claim"
        require(reply["owner"] == cfg["generation"] and reply["sequence"] == head["sequence"] + changed
                and reply["sealed"] == (op == "handoff")
                and reply["sha256"] == (digest(encode(extra["bundle"])) if changed else head["sha256"]),
                "transport_uncertain")
    return reply


def valid_name(name):
    parts = name.split("/")
    require(2 <= len(parts) <= 32 and parts[0] in ("workspace", "thread") and len(name) <= 2048
            and all(part not in ("", ".", "..") and "\\" not in part and "\0" not in part
                    for part in parts), "unsafe_file")


def pack(root):
    files, total = {}, 0
    for p in sorted(root.rglob("*")):
        if stat.S_ISDIR(p.lstat().st_mode):
            private(p, True)
            continue
        name = p.relative_to(root).as_posix()
        valid_name(name)
        total += private(p).stat().st_size
        require(total <= MAX_BYTES and len(files) < MAX_FILES, "checkpoint_too_large")
        files[name] = base64.b64encode(p.read_bytes()).decode("ascii")
    return files


def unpack(files, root):
    require(type(files) is dict and 1 < len(files) <= MAX_FILES, "invalid_files")
    total = 0
    for name, value in files.items():
        valid_name(name)
        data = base64.b64decode(value, validate=True)
        total += len(data)
        require(total <= MAX_BYTES, "checkpoint_too_large")
        if root:
            p = root / name
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with p.open("xb") as out:
                out.write(data)
    require({n.split("/")[0] for n in files} == {"thread", "workspace"}, "invalid_files")


def metadata(cfg, info):
    require(info["threadId"] == cfg["threadId"] and info["state"] in
            ("idle", "running", "interrupted", "unknown") and type(info["messages"]) is int
            and info["messages"] >= 0 and type(info["requiresReconciliation"]) is bool, "invalid_thread")
    return {k: info[k] for k in ("state", "messages", "requiresReconciliation")}


def receipt(head):
    return {k: head[k] for k in ("job", "threadId", "generation", "sequence", "sha256")}


def result(head):
    return dict(receipt(head), owner=head["owner"], sealed=head["sealed"], abrupt=head["abrupt"],
                ageSeconds=max(0, int(time.time()) - head["savedAt"]) if head["sequence"] else None)


@contextlib.contextmanager
def stopped(t3):
    # Keep T3's server lock from the first read through the seal.
    path = t3 / "userdata/server-owner.sqlite"
    require(path.is_file() and path.resolve() == path, "source_lock_missing")
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise Refused("source_busy") from None
        yield


def checkpoint_format(head):
    """Identify a stored copy before allocating a reader or stopping its owner."""
    import thread_state

    try:
        raw = base64.b64decode(head["bundle"]["files"]["thread/manifest.json"], validate=True)
        manifest = decode(raw)
        require(manifest["thread"]["threadId"] == head["threadId"], "corrupt_checkpoint")
        kind = manifest["format"]
    except (KeyError, TypeError, ValueError):
        raise Refused("corrupt_checkpoint") from None
    require(kind in (thread_state.FORMAT, thread_state.TRANSFER_FORMAT), "thread_format_mismatch")
    return kind


def capture(cfg, action, native=False, *, expected_format=None):
    """With native, refuse whatever could not go on as the same conversation."""
    import thread_state
    import workspace

    head = call(cfg, "status")
    require(head["owner"] == cfg["generation"] and not head["sealed"], "not_writable")
    git = Path(cfg["workspace"])
    t3 = Path(cfg["t3"])
    require(git.is_absolute() and t3.is_absolute() and git.resolve(strict=True) == git
            and t3.resolve(strict=True) == t3 and not git.is_relative_to(t3)
            and not t3.is_relative_to(git), "unsafe_source")
    if cfg["generation"] > 1:
        folder = private(cfg["destination"], True)
        marker = decode(private(folder / "receipt.json").read_bytes())
        require(git == folder / "workspace" and t3 == folder / "t3"
                and all(marker[k] == v for k, v in identity(cfg).items())
                and (head["origin"] == cfg["generation"] or marker == receipt(head)), "restore_required")
    guard = stopped(t3) if action == "handoff" else contextlib.nullcontext()
    with guard, tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        src = root / "snapshot"
        src.mkdir()
        (src / "thread").mkdir()
        (src / "workspace").mkdir()
        seen = thread_state.capture(t3, cfg["threadId"], src / "thread",
                                    wait_checkpoint=native and action == "save")
        info = metadata(cfg, seen)
        if native:
            require(info["state"] == "idle" and not info["requiresReconciliation"], "thread_not_idle")
            require(seen["nativeCandidate"], "native_required:" + "".join(seen["blockers"][:1]))
            require(expected_format in (None, seen["format"]), "thread_format_mismatch")
        with gzip.open(src / "thread/handoff.json.gz") as stream:
            context = decode(stream.read(96 << 20))
        require(not context["worktreePath"] and context["workspaceRoot"] == str(git), "workspace_mismatch")
        git_info = workspace.capture(git, src / "workspace")
        require(not git_info["requiresBase"], "independent_base_required")
        files = pack(src)
        if action == "handoff":
            require(info["state"] == "idle" and not info["requiresReconciliation"], "thread_not_idle")
            check = root / "check"
            (check / "thread").mkdir(parents=True)
            (check / "workspace").mkdir()
            workspace.capture(git, check / "workspace")
            again = metadata(cfg, thread_state.capture(t3, cfg["threadId"], check / "thread"))
            require(info == again and pack(check) == files, "source_changed")
        bundle = dict(version=1, identity=identity(cfg), thread=info, files=files)
        done = dict(result(call(cfg, action, head, bundle=bundle)), **info)
        return dict(done, provider=context["provider"], threadFormat=seen["format"]) if native else done


@contextlib.contextmanager
def lock(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def restore(cfg, head):
    import thread_state
    import workspace

    dest = Path(cfg["destination"])
    parent = private(dest.parent, True)
    require(dest.name not in ("", ".", "..") and head["origin"] == cfg["generation"] - 1,
            "wrong_generation")
    with lock(parent):
        if os.path.lexists(dest):
            marker = private(private(dest, True) / "receipt.json")
            require(head["owner"] == cfg["generation"] and decode(marker.read_bytes()) == receipt(head),
                    "destination_exists")
            return dict(result(head), alreadyRestored=True, canResume=False, requiresReconciliation=True)
        with tempfile.TemporaryDirectory(dir=parent) as tmp:
            root = Path(tmp)
            src, staging = root / "snapshot", root / "ready"
            staging.mkdir()
            unpack(head["bundle"]["files"], src)
            (staging / "workspace").mkdir()
            workspace.restore(src / "workspace", staging / "workspace")
            info = thread_state.restore(src / "thread", staging / "t3", cfg["threadId"], workspace=dest / "workspace")
            meta = metadata(cfg, info)
            require(meta == head["bundle"]["thread"] and info["restored"] in ("native", "handoff")
                    and type(info["canResume"]) is bool, "invalid_restore")
            (staging / "receipt.json").write_bytes(encode(receipt(head)))
            active = call(cfg, "claim", head)
            require(not os.path.lexists(dest), "destination_exists")
            staging.rename(dest)
            reconcile = active["abrupt"] or meta["state"] != "idle" or meta["requiresReconciliation"]
            return dict(result(active), restoreMode=info["restored"], state=meta["state"],
                        messages=meta["messages"], requiresReconciliation=reconcile,
                        canResume=info["canResume"] and not reconcile)


def run(cfg, action):
    require(action in ACTIONS)
    if action in ("save", "handoff"):
        return capture(cfg, action)
    if action == "watch":
        while True:
            print(json.dumps(dict(capture(cfg, "save"), status="ok", version=1)), flush=True)
            time.sleep(cfg.get("intervalSeconds", 60))
    if action == "follow":
        require(cfg["generation"] > 1, "wrong_generation")
        while not call(cfg, "status", claiming=True)["claimable"]:
            time.sleep(cfg.get("intervalSeconds", 60))
        action = "restore"
    head = call(cfg, "read", claiming=action == "restore")
    if action == "restore":
        return restore(cfg, head)
    unpack(head["bundle"]["files"], None)
    return dict(result(head), **metadata(cfg, dict(head["bundle"]["thread"], threadId=cfg["threadId"])))


def main():
    os.umask(0o077)
    try:
        require(len(sys.argv) == 3)
        if sys.argv[1] == "serve":
            import migrate_worker
            return migrate_worker.main(sys.argv[2])
        if sys.argv[1] == "migrate":
            import migrate
            return migrate.main(sys.argv[2])
        reply = run(policy(sys.argv[2]), sys.argv[1])
        print(json.dumps(dict(reply, version=1, status="ok")))
        return 0
    except Exception as exc:
        why = str(exc) if isinstance(exc, Refused) else "continuity_unavailable"
        uncertain = why == "transport_uncertain"
        print(json.dumps(dict(version=1, status="uncertain" if uncertain else "blocked", reason=why)))
        return 5 if uncertain else 3


if __name__ == "__main__":
    sys.exit(main())
