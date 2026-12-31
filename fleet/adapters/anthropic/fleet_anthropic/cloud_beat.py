"""Keep cloud machines awake from a machine that is always on. `cloud_beat.py FOLDER`, runs until stopped.

FOLDER has sessions.json, {"NAME": "session_..."}, written by the controller, and login, a folder of `claude auth login`.
A session pauses some minutes after its last message. This sends `fleet wake` before that, by the command line of Claude Code.
The hook of the session answers it, so it reaches no model. Standard library only.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

EVERY, SLOWEST = 150, 1800


def send(folder, session):
    env = {"HOME": str(Path.home()), "PATH": f"{Path.home()}/.local/bin:/usr/local/bin:/usr/bin:/bin", "CLAUDE_CONFIG_DIR": str(folder / "login")}
    done = subprocess.run(["claude", "-p", "fleet wake", "--cloud", session, "--output-format", "json"], env=env, cwd=folder, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=90)
    if '"ok":true' in done.stdout.replace(" ", ""):
        return None
    return (done.stdout.strip() or done.stderr.strip() or "no answer")[-200:]


def turn(folder, state, now):
    """One look at the list. `state` keeps, for each session, when the next message is due and how many failed."""
    try:
        sessions = json.loads((folder / "sessions.json").read_text())
    except (OSError, ValueError):
        return
    for name, session in sorted(sessions.items()):
        due, failed = state.get(session, (0, 0))
        if now < due:
            continue
        try:
            problem = send(folder, session)
        except (OSError, subprocess.SubprocessError) as error:
            problem = type(error).__name__
        failed = failed + 1 if problem else 0
        state[session] = (now + min(SLOWEST, EVERY if failed < 2 else 60 * 2 ** failed), failed)
        if problem:
            print(f"{name}: {problem}", flush=True)


def main(folder):
    state = {}
    while True:
        turn(folder, state, time.time())
        time.sleep(10)


if __name__ == "__main__":
    main(Path(sys.argv[1]).expanduser())
