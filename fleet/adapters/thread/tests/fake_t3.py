"""Synthetic T3 CLI for fleet-thread tests. Never touches a real T3.

Implements only `thread start <project> - ... --wait --json --base-dir B`.
Behaviour comes from B/fake-mode. Every call is appended to B/calls.jsonl.
"""

import contextlib
import json
import os
import secrets
import sqlite3
import sys
import time
from pathlib import Path

P = "orchestration_v2_projection_"
SCHEMA = [
    "create table if not exists projection_projects(project_id text, title text, workspace_root text)",
    f"create table if not exists {P}threads(thread_id text, project_id text, provider_instance_id text)",
    f"create table if not exists {P}runs(run_id text, ordinal integer, status text, thread_id text)",
    f"create table if not exists {P}messages(run_id text, role text, payload_json text, thread_id text, streaming integer)",
]


@contextlib.contextmanager
def connect(base):
    db = sqlite3.connect(Path(base) / "userdata" / "statev2.sqlite", timeout=10)
    try:
        with db:
            for stmt in SCHEMA:
                db.execute(stmt)
            yield db
    finally:
        db.close()


def init(base, project, environment_id="env-a", project_id="proj-1"):
    data = Path(base) / "userdata"
    data.mkdir(parents=True, exist_ok=True)
    (data / "environment-id").write_text(environment_id + "\n")
    with connect(base) as db:
        db.execute("insert into projection_projects values (?,?,?)", (project_id, "Work", str(project)))


def add_thread(base, project_id, provider, text, status="running"):
    tid = "thread-" + secrets.token_hex(6)
    with connect(base) as db:
        db.execute(f"insert into {P}threads values (?,?,?)", (tid, project_id, provider))
        db.execute(f"insert into {P}messages values (?,?,?,?,0)", ("run-1", "user", json.dumps({"text": text}), tid))
        db.execute(f"insert into {P}runs values (?,?,?,?)", ("run-1", 1, status, tid))
    return tid


def finish(base, tid, status="completed", reply="done"):
    with connect(base) as db:
        db.execute(f"update {P}runs set status=? where thread_id=?", (status, tid))
        if reply is not None:
            db.execute(f"insert into {P}messages values (?,?,?,?,0)", ("run-1", "assistant", json.dumps({"text": reply}), tid))


def main(argv):
    base = argv[argv.index("--base-dir") + 1]
    flags = {argv[i]: argv[i + 1] for i in range(len(argv) - 1) if argv[i] in ("--title", "--provider", "--model")}
    message = sys.stdin.read() if argv[3] == "-" else argv[3]
    with open(Path(base) / "calls.jsonl", "a") as fh:
        fh.write(json.dumps({"argv": argv, "message": message, "cwd": os.getcwd(),
                             "t3home": os.environ.get("T3CODE_HOME"), "pool": "CPA_POOL_KEY" in os.environ}) + "\n")
    assert argv[:2] == ["thread", "start"] and "--wait" in argv and "--json" in argv
    mode = (Path(base) / "fake-mode").read_text().strip()
    if mode == "crash_before":
        os._exit(9)
    with connect(base) as db:
        rows = db.execute("select project_id from projection_projects where workspace_root=?", (argv[2],)).fetchall()
    if len(rows) != 1:
        print(json.dumps({"error": "project"}))
        return 1
    tid = add_thread(base, rows[0][0], flags["--provider"], message)
    if mode == "crash_after":
        os._exit(9)
    if mode == "hold":
        release = Path(base) / "release"
        for _ in range(400):
            if release.exists():
                break
            time.sleep(0.05)
    if mode == "fail":
        finish(base, tid, "failed", None)
        print(json.dumps({"threadId": tid, "status": "failed"}))
        return 1
    if mode == "await":
        finish(base, tid, "waiting", None)
        print(json.dumps({"threadId": tid, "status": "waiting"}))
        return 2
    reply = "reply:" + message.strip()[:20]
    finish(base, tid, "completed", reply)
    if mode == "lie":
        print(json.dumps({"threadId": "thread-other", "status": "completed", "reply": reply}))
        return 0
    print(json.dumps({"threadId": tid, "status": "completed", "reply": reply}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
