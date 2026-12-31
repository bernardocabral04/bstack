"""Build what a hosted check session sees: the hook, one approved command, the receipt and a disposable copy. Offline.

The hosted_*.py files are data here. They run in the session, never in this process, and any change to them gives another
commit. test_check_kit.py compares them with the laboratory that was observed in the cloud on 31 December 2026, except for
hosted_check.py, which changed after it and needs its own proof.
"""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zlib

from . import session_evidence as evidence, session_send as send
from .protocol import SHA256

HERE = Path(__file__).resolve().parent
CLIENT = "2.1.358"  # The only hosted version whose tool list was read.
SECONDS = 90  # The Bash tool of the session stops at two minutes by default.
ARCHIVE = "dependencies.tar.gz"
SETTINGS, GATE, POLICY = ".claude/settings.json", ".claude/fleet/gate.py", ".claude/fleet/policy.json"
HOSTED = {GATE: "hosted_gate.py", "once.py": "hosted_once.py", "bound.py": "hosted_bound.py", "task.py": "hosted_check.py"}
PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,40}")
SHELLS = {"sh", "bash", "dash", "zsh", "fish", "env", "sudo", "su", "unshare", "setpriv", "nsenter", "chroot"}
# Every tool of the public reference but Bash, and those seen in hosted sessions. The hook refuses the rest.
DENIED = """Agent Artifact AskUserQuestion CodeHost CronCreate CronDelete CronList Edit EnterPlanMode EnterWorktree ExitPlanMode
ExitWorktree Glob Grep ListAgents ListConnectors ListMcpResourcesTool ListPlugins ListSkills LSP McpEvents Monitor
NotebookEdit PowerShell propose_skills PushNotification Read ReadMcpResourceTool ReadNotifications RemoteTrigger
REPL ReportFindings ScheduleWakeup SearchMcpRegistry SearchPlugins SearchSkills SendFeedback SendMessage
SendUserFile ShareOnboardingGuide Skill SubagentHandback SuggestConnectors SuggestPluginInstall SuggestSkills
TaskCreate TaskGet TaskList TaskOutput TaskStop TaskUpdate TodoWrite ToolSearch WaitForMcpServers WebFetch WebSearch
Workflow Write mcp__* ShowOnboardingRolePicker MarkChapter McpTaskCheck McpTaskResumePolling McpTaskShowQuestion
SavePlugin WrapUp""".split()
# Everything a commit publishes besides its files. Fixed, so that no name, address, hour or zone of this machine goes.
WHO = {"NAME": "Fleet Lab", "EMAIL": "lab@example.invalid", "DATE": "2026-12-30T00:00:00+0000"}
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/var/empty", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_REPLACE_OBJECTS": "1",
       **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in WHO.items()}}


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def git(folder, *args):
    return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=folder, env=ENV, check=True, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=60).stdout


def settings():
    hook = {"type": "command", "command": "python3", "args": ["-IB", "${CLAUDE_PROJECT_DIR}/bound.py", "hook"], "timeout": 20, "onFailure": "block"}
    return {"permissions": {"deny": DENIED},
            # A lower file cannot turn the two hooks off.
            "disableAllHooks": False,
            "hooks": {"UserPromptSubmit": [{"hooks": [hook]}], "PreToolUse": [{"matcher": "*", "hooks": [hook]}]},
            "disableClaudeAiConnectors": True, "enableArtifact": False, "disableBundledSkills": True,
            "env": {"CLAUDE_CODE_DISABLE_CRON": "1", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}}


def approved(command):
    need(type(command) is list and 1 <= len(command) <= 40 and all(type(part) is str and 0 < len(part) <= 300 and part.isprintable()
                                                                   for part in command), "command_invalid")
    # A plain program found in PATH. A shell line would hide several commands in one approval.
    need(PROGRAM.fullmatch(command[0]) and command[0] not in SHELLS, "command_invalid")
    return command


def copied(folder):
    """(revision, files, executables) of the copy, read from its one commit and compared with its record."""
    doc = json.loads((folder / "copy.json").read_bytes(), object_pairs_hook=evidence.unique)
    repository = folder / "repository"
    need(git(repository, "rev-parse", "HEAD").decode().strip() == doc["commit"]
         and git(repository, "status", "--porcelain", "--ignored") == b"", "copy_changed")
    files, programs = {}, []
    for row in git(repository, "ls-tree", "-rz", doc["commit"]).decode().split("\0")[:-1]:
        meta, name = row.split("\t", 1)
        need(meta.startswith(("100644 blob ", "100755 blob ")), "copy_changed")
        if meta.startswith("100755"):
            programs.append(name)
        files[name] = git(repository, "cat-file", "blob", meta.split()[2])
    need(sorted(files) == doc["paths"], "copy_changed")
    return doc["revision"], files, programs


def tree(request, files, command, dependencies=None, programs=()):
    """The project goes to project/, away from the hook. The request is part of the policy, so an older checkout refuses it."""
    out = {name: (HERE / source).read_bytes() for name, source in HOSTED.items()}
    out[SETTINGS] = (json.dumps(settings(), indent=2) + "\n").encode()
    # hosted_once.py only accepts plain files, so hosted_check.py marks the programs again in its throwaway copy.
    marked = {"executable": sorted(programs)} if programs else {}
    out["check.json"] = (json.dumps({"command": command, "seconds": SECONDS, **marked}, indent=2) + "\n").encode()
    out.update({"project/" + name: data for name, data in files.items()})
    if dependencies:
        out[ARCHIVE] = dependencies.read_bytes()
    doc = {"version": 1, "prompt": prompt(request).split(". ", 1)[1], "command": send.COMMAND, "output": evidence.CHECKED,
           "files": {name: digest(data) for name, data in sorted(out.items())}}
    out[POLICY] = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()
    return out


def prompt(request):
    return send.PROMPT.format(request)


def write(folder, files):
    """The same bytes always give the same commit."""
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    git(folder, "init", "-q", "--template=", "-b", "main", "--object-format=sha1")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "policy")
    return git(folder, "rev-parse", "HEAD").decode().strip()


def arm(request, copy, command, out, dependencies=None):
    need(SHA256.fullmatch(request), "request_invalid")
    need(not any((folder / ".git").exists() for folder in out.parents), "folder_refused")
    revision, files, programs = copied(copy)
    files = tree(request, files, approved(command), dependencies, programs)
    out.mkdir(mode=0o700)
    (out / "repository").mkdir()
    commit = write(out / "repository", files)
    doc = {"canSend": False, "branch": send.branch(request), "revision": revision, "command": command,
           "plan": {"request": request, "commit": commit, "policySha256": digest(files[POLICY]), "clientVersion": CLIENT, "model": send.MODEL,
                    "effort": send.EFFORT, "command": send.COMMAND, "prompt": prompt(request), "output": evidence.CHECKED}}
    (out / "armed.json").write_text(json.dumps(doc, indent=2) + "\n")
    return doc


def result(measurement):
    """The fields, with the end of the output as text. Control characters could rewrite the terminal."""
    out = dict(row.split("=", 1) for row in measurement.split(" ", 1)[1].split(";"))
    if "tail" in out:
        try:
            text = zlib.decompressobj().decompress(base64.urlsafe_b64decode(out["tail"]), 8000).decode(errors="replace")
        except (ValueError, zlib.error):
            text = "(unreadable)"  # The result does not depend on it.
        out["tail"] = "".join(char if char.isprintable() or char in "\n\t" else "\ufffd" for char in text)
    return out
