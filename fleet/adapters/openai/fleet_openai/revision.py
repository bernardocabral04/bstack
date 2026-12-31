"""`git-revision-v1`: confirm that one approved commit exists and is intact in the laboratory checkout.

The request selects an approval by its exact values. It never contributes a command or a path.
The approved tree stays in the coordinator's policy: the terminal has to read it from Git.
"""
import hashlib
from pathlib import Path
import re

from .protocol import GIT_OBJECT, REVISION_TASK, failed, revision_task

OPERATION = "git-revision-v1"
EXIT = {"verified": 0, "repository_missing": 10, "revision_missing": 11, "revision_not_commit": 12,
        "objects_invalid": 13}
MOUNT = re.compile(r"/workspace/[a-z0-9][a-z0-9-]{0,62}")
LINE = 398  # Printable bytes of the terminal frame, see ardia.unpack.


def valid(block):
    """The optional `target.revisionCheck` of the private configuration."""
    return (isinstance(block, dict) and set(block) == {*REVISION_TASK, "path"} and revision_task(selected(block))
            and isinstance(block["path"], str) and MOUNT.fullmatch(block["path"]) is not None)


def selected(block):
    return {key: block[key] for key in REVISION_TASK}


def command(task):
    """The approved argv. It also names the task in the sealed refusal."""
    return [task[key] for key in REVISION_TASK]


def header(task, *, nonce, name, generation):
    assert revision_task(task) and re.fullmatch(r"[0-9a-f]{32}", nonce)
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) and type(generation) is int
    return (f"fleet {OPERATION} nonce={nonce} name={name} generation={generation} "
            f"project={task['project']} revision={task['revision']}")


def blob(task, state, tree, **identity):
    """The Git object ID of the bound result, computed without Git."""
    raw = f"{header(task, **identity)} state={state} tree={tree or '-'}\n".encode()
    return hashlib.sha1(b"blob %d\x00" % len(raw) + raw).hexdigest()


def shell(block, **identity):
    """Bash lines for the probe, inside "$base" and before its cleanup. Sets $firsttask."""
    assert valid(block)
    source = Path(__file__).with_name("revision_guest.py").read_text()
    return f"""gitbin=$(command -v git) || fail git
case "$gitbin" in /*) ;; *) fail git ;; esac
checked=$(env -i HOME=/nonexistent PATH=/usr/bin:/bin LANG=C.UTF-8 python3 -IB - "$gitbin" \\
  {block['path']} {block['revision']} '{header(selected(block), **identity)}' 2>/dev/null <<'FLEET_REVISION'
{source}FLEET_REVISION
) || fail revision
firsttask=" task={OPERATION}:$checked"
"""


def read(line, code):
    """The fields after the receipt on the only line of the frame. None when they are not exact."""
    found = re.fullmatch(rf"FLEET_PREP [ -~]+ task={OPERATION}:{code} state=([a-z_]{{1,32}}) "
                         r"exit=(0|[1-9][0-9]{0,2}) tree=([0-9a-f]{40}|-)", line)
    if not found:
        return {}
    tree = {} if found[3] == "-" else {"tree": found[3]}
    return {"state": found[1], "exitCode": int(found[2]), **tree}


def check(rec, got):
    """Recompute the receipt outside the VM. A negative state is as conclusive as a positive one."""
    good = isinstance(got, dict) and rec.get("firstTask") == OPERATION and revision_task(rec.get("task"))
    if good:
        state, tree = got.get("state"), got.get("tree")
        good = (isinstance(state, str) and state in EXIT and type(got.get("exitCode")) is int
                and set(got) == {"id", "state", "exitCode", "blob"} | ({"tree"} if state == "verified" else set())
                and got["id"] == OPERATION and got["exitCode"] == EXIT[state]
                and (state != "verified" or isinstance(tree, str) and GIT_OBJECT.fullmatch(tree) is not None)
                and got["blob"] == blob(rec["task"], state, tree, nonce=rec["nonce"], name=rec["name"],
                                        generation=rec["generation"]))
    if not good:
        raise failed("first_task_mismatch")
