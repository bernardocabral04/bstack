"""Tie one request to one run of the approved program, inside the committed laboratory repository.

    once.py hook    Claude Code hook. Every refusal of .claude/fleet/gate.py comes first and is unchanged.
    once.py         The approved command. Runs task.py once and prints one receipt.

The state is .git/fleet-once in this copy: request -> call -> run -> receipt. Each step is one file that only one
process can create and that nothing here removes. A step without the next one stays unknown and is never repeated.
It stops repetition, not a process of the same user that writes the state itself.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
GIT, STATE = ROOT / ".git", ROOT / ".git/fleet-once"
sys.path.insert(0, str(ROOT / ".claude/fleet"))
PROGRAM = "task.py"


class Refused(Exception):
    """The run stops here and prints no receipt."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(doc):
    return (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode()


def receipt(policy, commit, request, output):
    """Public values only. Anyone can write this line, so it means nothing without the state of the same copy."""
    return encode({"version": 1, "kind": "fleet-once-receipt", "policySha256": policy, "commit": commit,
                   "request": request, "output": output})


def claim(name, data):
    """Create one complete step. False if it already exists, whatever it says."""
    STATE.mkdir(mode=0o700, exist_ok=True)
    if STATE.is_symlink():
        raise OSError("state_unconfirmed")
    handle, temporary = tempfile.mkstemp(dir=STATE, prefix=".")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(temporary, STATE / name)
        except FileExistsError:
            return False
    finally:
        os.unlink(temporary)
    folder = os.open(STATE, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return True


def step(name):
    path = STATE / name
    return path.read_bytes() if os.path.lexists(path) else None


def git(*args):
    env = {"PATH": "/usr/bin:/bin", "HOME": "/var/empty", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_NO_REPLACE_OBJECTS": "1"}
    return subprocess.run(["git", "--git-dir", str(GIT), *args], env=env, cwd=ROOT, check=True, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=5).stdout.decode()


def project():
    """The policy and commit of this copy, or None unless its files are exactly those of the commit and policy."""
    commit = git("rev-parse", "--verify", "HEAD^{commit}").strip()
    tree = {}
    for row in filter(None, git("ls-tree", "-rz", commit).split("\0")):
        meta, name = row.split("\t", 1)
        tree[name] = meta.split()
    found = set()
    for folder, folders, files in os.walk(ROOT):
        if Path(folder) == ROOT:
            folders.remove(".git")
        links = [name for name in folders if (Path(folder) / name).is_symlink()]
        found.update((Path(folder) / name).relative_to(ROOT).as_posix() for name in files + links)
    if found != set(tree):
        return None
    for name, meta in tree.items():
        mode = (ROOT / name).lstat().st_mode
        if meta[:2] != ["100644", "blob"] or not stat.S_ISREG(mode) or mode & 0o100:
            return None
        data = (ROOT / name).read_bytes()
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() != meta[2]:
            return None
    raw = (ROOT / ".claude/fleet/policy.json").read_bytes()
    if found != {*json.loads(raw)["files"], ".claude/fleet/policy.json"}:
        return None
    return {"policy": digest(raw), "commit": commit}


def owner(doc):
    if type(doc["session_id"]) is not str or not doc["session_id"]:
        raise ValueError("session_unconfirmed")
    return digest(doc["session_id"].encode())


def prompt(gate, doc, env):
    """The first prompt takes the only place, even when it is refused or this check fails."""
    record = {"outcome": "gate_failed"}
    try:
        reason = gate.objection(json.loads(gate.POLICY.read_bytes()), doc, env)
        now = None if reason else project()
        reason = reason or (None if now else "project_changed")
        record = {"outcome": reason} if reason else {
            "outcome": "accepted", **now, "session": owner(doc), "request": gate.MARKER.match(doc["prompt"])[0][14:78]}
    finally:
        first = claim("request", encode(record))
    return reason or (None if first else "request_repeated")


def call(gate, doc, env):
    """The first approved call of the accepted request takes the only authorization."""
    reason = gate.objection(json.loads(gate.POLICY.read_bytes()), doc, env)
    if reason:
        return reason
    asked = step("request")
    if asked is None:
        return "request_missing"
    record = json.loads(asked)
    if record["outcome"] != "accepted":
        return "request_refused"
    if record["session"] != owner(doc):
        return "session_changed"
    if project() != {name: record[name] for name in ("policy", "commit")}:
        return "project_changed"
    return None if claim("call", encode({"after": digest(asked)})) else "command_repeated"


def hook(stdin, env):
    import gate
    doc = json.load(stdin)
    asked = doc["hook_event_name"] == "UserPromptSubmit"
    reason = (prompt if asked else call)(gate, doc, env)
    if reason is None:
        return
    text = gate.line(reason, gate.POLICY.read_bytes(), doc, env)
    print(json.dumps({"decision": "block", "reason": text} if asked or doc["hook_event_name"] != "PreToolUse" else
                     {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": text}}))


def need(ok, reason):
    if not ok:
        raise Refused(reason)


def run(env):
    import gate
    asked, called = step("request"), step("call")
    need(asked and called == encode({"after": digest(asked)}), "proof_missing")
    record, now = json.loads(asked), project()
    need(now and now == {name: record[name] for name in ("policy", "commit")}, "project_changed")
    need(not gate.extended(env), "extensions_present")
    raw, program = gate.POLICY.read_bytes(), (ROOT / PROGRAM).read_bytes()
    policy = json.loads(raw)
    need(digest(raw) == now["policy"] and digest(program) == policy["files"][PROGRAM], "project_changed")
    need(claim("run", encode({"after": digest(called)})), "command_repeated")
    # From here on, any doubt leaves the run without a receipt. The bytes that were checked are the ones that run.
    done = subprocess.run([sys.executable, "-ISB", "-"], input=program, env={}, capture_output=True, timeout=115)
    need((done.returncode, done.stderr) == (0, b"") and re.fullmatch(rb"FLEET_CHECK [A-Za-z0-9_=.,:;/@-]{1,3000}\n", done.stdout), "output_unexpected")
    need(project() == now, "project_changed")
    line = receipt(now["policy"], now["commit"], record["request"], done.stdout.decode().strip())
    need(claim("receipt", line), "command_repeated")
    sys.stdout.buffer.write(line)


def main(args):
    try:
        if args == ["hook"]:
            hook(sys.stdin, os.environ)
        else:
            need(not args, "arguments_invalid")
            run(os.environ)
    except Refused as error:
        print("FLEET_ONCE", error, file=sys.stderr)
        return 2
    except Exception:
        print("FLEET_GATE gate_failed" if args == ["hook"] else "FLEET_ONCE unconfirmed", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1:]))
