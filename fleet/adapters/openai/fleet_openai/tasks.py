"""Optional fixed first tasks, run in the preparation turn after T3 answered.

Each task is chosen by name from this allowlist. The target configuration names it and never
contributes text that reaches the shell. The receipt is recomputed here, outside the VM.
"""
import hashlib
import re

from . import revision as revisions
from .protocol import failed

GIT_ROUNDTRIP = "git-roundtrip-v1"
TASKS = (GIT_ROUNDTRIP,)
BLOB = re.compile(r"[0-9a-f]{40}")


def content(nonce, name, generation):
    """Synthetic blob bound to the request challenge and the worker identity. Ends with a newline."""
    assert re.fullmatch(r"[0-9a-f]{32}", nonce)
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name) and type(generation) is int
    return f"fleet {GIT_ROUNDTRIP} nonce={nonce} name={name} generation={generation}\n"


def blob(nonce, name, generation):
    """The Git SHA-1 object ID of the synthetic content, computed without Git."""
    raw = content(nonce, name, generation).encode()
    return hashlib.sha1(b"blob %d\x00" % len(raw) + raw).hexdigest()


def shell(task, *, nonce, name, generation, revision=None):
    """Bash lines for the probe, inside "$base" and before its cleanup. Sets $firsttask.

    A fresh repository without template, hooks or config, one loose blob from stdin,
    read back and compared byte for byte. No commit, ref, remote or network.
    """
    if revision is not None:
        assert task == revisions.OPERATION
        return revisions.shell(revision, nonce=nonce, name=name, generation=generation)
    if not task:
        return ""
    assert task == GIT_ROUNDTRIP
    text = content(nonce, name, generation).rstrip("\n")
    return f"""gitbin=$(command -v git) || fail git
case "$gitbin" in /*) ;; *) fail git ;; esac
mkdir -m 700 "$base/first" "$base/first/repo"
printf '%s\\n' '{text}' >"$base/first/in"
gitrun=(env -i HOME="$base/first" PATH=/usr/bin:/bin LANG=C.UTF-8 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 GIT_OPTIONAL_LOCKS=0 "$gitbin" -c core.hooksPath=/dev/null -C "$base/first/repo")
"${{gitrun[@]}}" init -q --template= --object-format=sha1 . >/dev/null 2>&1 || fail git
test ! -e "$base/first/repo/.git/hooks" || test -z "$(ls -A "$base/first/repo/.git/hooks")" || fail hooks
blob=$("${{gitrun[@]}}" hash-object -w --stdin <"$base/first/in" 2>/dev/null) || fail git
[[ "$blob" =~ ^[0-9a-f]{{40}}$ ]] || fail git
"${{gitrun[@]}}" cat-file blob "$blob" >"$base/first/out" 2>/dev/null || fail git
test "$(sha256sum <"$base/first/in")" = "$(sha256sum <"$base/first/out")" || fail roundtrip
if "${{gitrun[@]}}" rev-parse -q --verify HEAD >/dev/null 2>&1; then fail commit; fi
firsttask=" task={GIT_ROUNDTRIP}:$blob"
"""


def check(rec, prep):
    """Independent check of the recorded receipt against the request's nonce and identity."""
    task = rec.get("firstTask")
    got = prep.get("firstTask")
    if not task:
        if got:
            raise failed("result_mismatch")
        return
    if not got:
        raise failed("first_task_missing")
    if task == revisions.OPERATION or "task" in rec:
        revisions.check(rec, got)
        return
    if got != {"id": task, "blob": blob(rec["nonce"], rec["name"], rec["generation"])}:
        raise failed("first_task_mismatch")
