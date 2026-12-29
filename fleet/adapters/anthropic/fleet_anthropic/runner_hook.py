#!/usr/bin/env -S python3 -IB
"""Session evidence for Fleet, sent from the self-hosted runner. Standard library only.

One file with two roles. As a Claude Code hook it reports that a Fleet message reached the session,
that a permission prompt appeared, and how the turn ended. As the runner's `post-session` lifecycle
hook it reports that the session process ended. It never changes or delays a decision: it prints
nothing and always exits 0. Only FLEET_ lines leave the session, and only after a Fleet message.
Unsent evidence stays in a private folder and goes with the next event.
"""

import json
import os
from pathlib import Path
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

URL = "@FLEET_RECEIVER_URL@"
MESSAGE = re.compile(r"Fleet [A-Z]{2,16} ([0-9a-f]{16})\. ")
LINE = re.compile(r"FLEET_[A-Z]{2,16} [0-9a-f]{16} [\x20-\x7e]{1,1000}")
SESSION = re.compile(r"session_[A-Za-z0-9]{24}")
NAMES = {"UserPromptSubmit": "prompt", "PermissionRequest": "permission", "Stop": "stop", "StopFailure": "failed"}
# Seconds. The first bounds the wait of a new prompt, the second fits the timeouts written by the kit.
QUICK, PATIENT = 5, 20


def event(argv0, stdin, env):
    """The event of this invocation, or None."""
    if Path(argv0).name == "post-session":
        name, doc = "ended", {"error": env.get("CLAUDE_RUNNER_EXIT_REASON")}
    else:
        doc = json.load(stdin)
        name = NAMES.get(doc.get("hook_event_name"))
    if not name:
        return None
    out = {"id": secrets.token_hex(16), "event": name}
    if name == "prompt" and (match := MESSAGE.search(str(doc.get("prompt", ""))[:4096])):
        out["marker"] = match[1]
    if name == "stop" and (lines := LINE.findall(str(doc.get("last_assistant_message") or ""))):
        out["lines"] = lines[:4]
    if re.fullmatch(r"fleet-m-[0-9a-f]{32}", env.get("FLEET_MACHINE", "")):
        out["machine"] = env["FLEET_MACHINE"]  # set by hosting.py on the container that runs this
    if name in ("failed", "ended"):
        reason = str(doc.get("error"))
        out["reason"] = reason if re.fullmatch(r"[a-z][a-z_]{0,31}", reason) else "unknown"
    return out


def token(env):
    """The file follows token refreshes. The variable may be older."""
    try:
        return Path(env["CLAUDE_SESSION_INGRESS_TOKEN_FILE"]).read_text().strip()
    except (KeyError, OSError, ValueError):
        return env.get("CLAUDE_CODE_SESSION_ACCESS_TOKEN", "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def post(events, bearer, timeout):
    """True once stored, False when refused, None when it is worth another attempt."""
    target = urllib.parse.urlsplit(URL)
    if target.scheme != "https" and not (target.scheme == "http" and target.hostname == "127.0.0.1"):
        return False
    request = urllib.request.Request(URL, json.dumps({"version": 1, "events": events}).encode(), {
        "Authorization": "Bearer " + bearer, "Content-Type": "application/json"}, method="POST")
    # A loopback receiver is never reached through the runner's egress proxy.
    direct = [urllib.request.ProxyHandler({})] if target.scheme == "http" else []
    try:
        with urllib.request.build_opener(NoRedirect, *direct).open(request, timeout=timeout) as reply:
            return True if reply.status == 200 else None
    except urllib.error.HTTPError as error:
        with error:
            return False if error.code < 500 else None
    except (OSError, ValueError):
        return None


def main(argv0, stdin, env):
    session = env.get("CLAUDE_RUNNER_SESSION_ID") or env.get("CLAUDE_CODE_REMOTE_SESSION_ID", "")
    session = re.sub(r"^cse_", "session_", session)
    new = event(argv0, stdin, env)
    if not new or not SESSION.fullmatch(session):
        return
    folder = Path(env.get("HOME") or Path.home()) / ".local/state/fleet/anthropic-runner" / session
    if "marker" not in new and not folder.exists():
        return  # not a Fleet session
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    end = time.monotonic() + (QUICK if new["event"] in ("prompt", "permission") else PATIENT)
    # One file per event, so no hook waits for another. The receiver drops what it already has.
    part = folder / (new["id"] + ".part")
    part.write_text(json.dumps(new))
    part.rename(folder / f"{time.time_ns():020d}-{new['id']}.json")
    waiting, batch = [], []
    for path in sorted(folder.glob("*.json"))[-16:]:
        try:
            batch.append(json.loads(path.read_text()))
            waiting.append(path)
        except FileNotFoundError:
            pass  # another hook has just delivered it
    pause, stored = 0.5, None
    while stored is None and (left := end - time.monotonic()) > 0:
        stored = post(batch, token(env), min(left, 5))
        if stored is None:
            time.sleep(min(pause, max(0, end - time.monotonic())))
            pause *= 2
    if stored:
        for path in waiting:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main(sys.argv[0], sys.stdin, dict(os.environ))
    except Exception:
        pass
    sys.exit(0)
