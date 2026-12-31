"""Claude Code hook committed with one approved command. It only ever refuses.

UserPromptSubmit runs before the model sees a prompt, PreToolUse before a tool runs. Passing means
"no objection": the session's own permission rules still decide. Any doubt or crash is a refusal.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / ".claude/fleet/policy.json"
# The marker that session_projects.start() puts before the approved text.
MARKER = re.compile(r"Fleet project [0-9a-f]{64}\. ")
CANARY = re.compile(r"Fleet canary ([0-9a-f]{32})")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unchanged(policy):
    return all(digest((ROOT / name).read_bytes()) == value for name, value in policy["files"].items())


def unused(path):
    """One empty folder and its marker: the account was read and no plugin came with it."""
    found = sorted(path.iterdir())
    if len(found) != 2:
        return False
    mark, folder = found if found[0].name.startswith(".bucket-") else found[::-1]
    info = mark.lstat()
    return (mark.name.startswith(".bucket-" + folder.name) and stat.S_ISREG(info.st_mode) and not info.st_mode & 0o111
            and info.st_size <= 4096 and stat.S_ISDIR(folder.lstat().st_mode) and not any(folder.iterdir()))


def extended(env):
    """An account plugin can carry a mod, and on a personal plan a mod can overrule this hook."""
    folders = {Path.home() / ".claude", Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")}
    return any(path.is_symlink() or path.is_dir() and any(path.iterdir()) and not (kind == "synced" and unused(path))
               for folder in folders for kind in ("synced", "cache") for path in [folder / "plugins" / kind])


def objection(policy, doc, env):
    """Why this event must not go ahead, or None."""
    if not unchanged(policy):
        return "policy_changed"
    if extended(env):
        return "extensions_present"
    if doc["hook_event_name"] == "UserPromptSubmit":
        prompt = doc["prompt"]
        if CANARY.fullmatch(prompt):
            return "canary"
        found = MARKER.match(prompt)
        if not found or prompt[found.end():] != policy["prompt"] or doc.get("attachments"):
            return "prompt_mismatch"
        return None
    if doc["hook_event_name"] != "PreToolUse":
        return "event_unexpected"
    call = doc["tool_input"]
    if (doc["tool_name"] != "Bash" or "agent_id" in doc or call.get("command") != policy["command"]
            or not set(call) <= {"command", "description", "timeout"}):
        return "tool_refused"
    return None


def inventory(env):
    """Kinds, sizes and masked names, so that a person can tell what made `extended` refuse."""
    rows = []
    for home in sorted({Path.home() / ".claude", Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")}):
        for name in ("synced", "cache"):
            path = home / "plugins" / name
            if path.is_symlink() or not path.is_dir():
                rows.append(name + ("=link" if path.is_symlink() else "=absent"))
                continue
            for entry in sorted(path.iterdir())[:8]:
                mode = entry.lstat().st_mode
                kind = ("link" if stat.S_ISLNK(mode) else "file:%d" % entry.lstat().st_size if stat.S_ISREG(mode)
                        else "dir:%d" % len(list(entry.iterdir())) if stat.S_ISDIR(mode) else "other")
                shown = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "ID", entry.name)
                rows.append(name + "/" + re.sub(r"[^A-Za-z0-9@._-]", "?", shown)[:48] + "=" + kind)
    return " ".join(rows) or "empty"


def line(reason, raw, doc, env):
    """What a person sees. It says where it ran and never proves by itself who wrote it."""
    hosted = env.get("CLAUDE_CODE_REMOTE") == "true"
    session = env.get("CLAUDE_CODE_REMOTE_SESSION_ID", "") if hosted else ""
    canary = CANARY.fullmatch(str(doc.get("prompt", "")))
    return " ".join(("FLEET_GATE", reason, "hosted" if hosted else "local", canary[1] if canary else "-",
                     digest(raw), digest(session.encode()) if session else "-", *([inventory(env)] if canary or reason == "extensions_present" else [])))


def main(stdin, env):
    doc, raw = json.load(stdin), POLICY.read_bytes()
    reason = objection(json.loads(raw), doc, env)
    if reason is None:
        return
    text = line(reason, raw, doc, env)
    if doc["hook_event_name"] == "PreToolUse":
        out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                      "permissionDecisionReason": text}}
    else:
        out = {"decision": "block", "reason": text}
    print(json.dumps(out))


if __name__ == "__main__":
    try:
        main(sys.stdin, os.environ)
    except Exception:
        print("FLEET_GATE gate_failed", file=sys.stderr)
        sys.exit(2)
