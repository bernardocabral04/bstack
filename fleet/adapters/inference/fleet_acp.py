"""ACP bridge for T3 v0.1.16. Tool execution stays on the coordinator."""

import argparse
import contextlib
import json
import os
import secrets
import select
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

NOTE = "Continue where you left off. Your last turn was cut short"
TABLE = "orchestration_v2_projection_"


def require(condition):
    if not condition:
        raise ValueError("unverified conversation")


def snapshot(data, final=False, *, thread=None, session=None):
    """Match the original turn, never the restart instruction, to the CPA result."""
    environment = (data / "environment-id").read_text().strip()
    with contextlib.closing(
        sqlite3.connect((data / "statev2.sqlite").as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("BEGIN")
        if thread is None:
            [(thread,)] = db.execute("SELECT thread_id FROM " + TABLE + "threads")
        require(
            thread
            and db.execute(
                "SELECT 1 FROM " + TABLE + "threads WHERE thread_id=?", (thread,)
            ).fetchone()
        )
        require(
            not db.execute(
                "SELECT 1 FROM "
                + TABLE
                + "runs WHERE thread_id=? AND provider_instance_id IS NOT 'external' LIMIT 1",
                (thread,),
            ).fetchone()
        )
        runs = list(
            db.execute(
                "SELECT run_id,status FROM "
                + TABLE
                + "runs WHERE thread_id=? ORDER BY ordinal",
                (thread,),
            )
        )
        if session is not None:
            require(session and runs)
            # provider_thread_id can still be pending. Match the native ACP
            # session on this exact T3 attempt, including after a restart.
            [(native,)] = db.execute(
                "SELECT json_extract(payload_json,'$.nativeThreadId') FROM "
                + TABLE
                + "run_attempts WHERE thread_id=? AND run_id=?",
                (thread, runs[-1][0]),
            )
            require(native == session)
        rows = list(
            db.execute(
                "SELECT run_id,role,streaming,payload_json FROM "
                + TABLE
                + "messages WHERE thread_id=? ORDER BY rowid",
                (thread,),
            )
        )
    require(runs and runs[-1][1] == ("completed" if final else "running"))
    history, groups = [], []
    for rid, role, streaming, payload in rows:
        msg = json.loads(payload)
        text = msg.get("text")
        require(
            not streaming
            and isinstance(text, str)
            and text
            and not msg.get("attachments")
        )
        if role == "user":
            groups.append((rid, text, []))
        else:
            require(role == "assistant" and groups and rid == runs[len(groups) - 1][0])
            groups[-1][2].append(text)
    require(len(groups) == len(runs))
    for i, ((rid, status), (user_run, prompt, pieces)) in enumerate(zip(runs, groups)):
        require(user_run == rid and status in ("cancelled", "completed", "running"))
        if i and runs[i - 1][1] == "cancelled":
            require(NOTE in prompt)
        else:
            require(NOTE not in prompt)
            original = rid
            history.append({"role": "user", "text": prompt})
            persisted = ""
        persisted += "".join(pieces)
        if i < len(runs) - 1 and status != "cancelled":
            require(status == "completed" and persisted)
            history.append({"role": "assistant", "text": persisted})
    return (
        {
            "environmentId": environment,
            "threadId": thread,
            "runId": original,
            "messages": history,
            "persisted": persisted,
        },
        prompt,
        original != runs[-1][0],
    )


def invoke(args, action, request):
    if getattr(args, "transport", None):
        return args.transport(action, request)
    doc = request.copy()
    if action in ("start", "status"):
        del doc["persisted"]
    if action == "status":
        del doc["messages"]
    # A separate process group keeps the HTTP reader alive across T3 exit.
    proc = subprocess.run(
        [
            args.fleet,
            "inference",
            action,
            args.name,
            "--generation",
            args.generation,
            "--json",
        ],
        input=json.dumps(doc).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        check=False,
        timeout=1650,
    )
    receipt = json.loads(proc.stdout)
    if (
        action == "start"
        and proc.returncode == 5
        and (receipt.get("data") or {}).get("reason")
        in ("effect_unconfirmed", "continuation_pending")
    ):
        return None
    if action == "status" and proc.returncode == 5:
        return None
    require(proc.returncode == 0)
    return receipt["data"]


def respond(args, params):
    require(isinstance(params["sessionId"], str) and params["sessionId"])

    def current():
        return snapshot(
            args.data,
            thread=os.environ["T3CODE_THREAD_ID"],
            session=params["sessionId"],
        )

    # The projection can lag the ACP notification by a few milliseconds.
    for attempt in range(40):
        try:
            request, prompt, continuation = current()
            break
        except (ValueError, sqlite3.Error):
            if attempt == 39:
                raise
            time.sleep(0.05)
    content = params["prompt"]
    require(all(p["type"] == "text" for p in content))
    require(prompt in " ".join(p["text"] for p in content))
    pending = False
    if not continuation:
        require(not request["persisted"])
        pending = invoke(args, "start", request) is None
    if continuation or pending:
        # A continuation is strictly read-only with respect to the provider.
        for _ in range(150):
            if invoke(args, "status", request):
                break
            time.sleep(2)
        else:
            raise TimeoutError
    # An orphan can finish waiting for CPA after its T3 has died. Leave the
    # saved result untouched for the new ACP process. Pending cancellation or
    # further input also prevents a handoff while this prompt is outstanding.
    if os.getppid() != args.parent or select.select([sys.stdin], [], [], 0)[0]:
        raise SystemExit(0)
    require(current() == (request, prompt, continuation))
    result = invoke(args, "resume", request)
    require(result["status"] in ("issued", "complete", "confirmed"))
    require(current() == (request, prompt, continuation))
    if result.get("suffix"):
        emit(
            method="session/update",
            params={
                "sessionId": params["sessionId"],
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": result["suffix"]},
                },
            },
        )

    return request


def confirm_completed(args, request):
    # The JSON-RPC response precedes T3's commit. Never infer persistence
    # from a successful pipe write. A missing commit leaves an issued receipt.
    for _ in range(40):
        try:
            final = snapshot(args.data, final=True, thread=request["threadId"])[0]
        except (ValueError, sqlite3.Error):
            time.sleep(0.05)
            continue
        if final == {**request, "persisted": final["persisted"]}:
            invoke(args, "confirm", final)
        return


def emit(**obj):
    print(json.dumps(dict(jsonrpc="2.0", **obj)), flush=True)


def serve(args):
    for line in sys.stdin:
        q = json.loads(line)
        if "id" not in q:
            continue
        method, params = q["method"], q.get("params", {})
        result = {}
        if method == "initialize":
            result = {
                "protocolVersion": 1,
                "agentCapabilities": {"loadSession": True},
                "agentInfo": {"name": "Fleet", "version": "1"},
            }
        elif method in ("session/new", "session/load", "session/resume"):
            result = {
                "sessionId": params.get("sessionId", secrets.token_hex(16)),
                "models": {
                    "currentModelId": "default",
                    "availableModels": [{"modelId": "default", "name": "Fleet"}],
                },
            }
        elif method == "session/prompt":
            try:
                request = respond(args, params)
            except (
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                sqlite3.Error,
                OSError,
                subprocess.SubprocessError,
            ):
                emit(
                    id=q["id"],
                    error={"code": -32000, "message": "Fleet reconciliation required"},
                )
                continue
            result = {"stopReason": "end_turn"}
        elif method not in ("session/set_model", "session/set_mode"):
            emit(id=q["id"], error={"code": -32601, "message": "Unsupported"})
            continue
        emit(id=q["id"], result=result)
        if method == "session/prompt":
            with contextlib.suppress(
                ValueError, OSError, sqlite3.Error, subprocess.SubprocessError
            ):
                confirm_completed(args, request)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["serve", "confirm"])
    parser.add_argument("fleet", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("name")
    parser.add_argument("generation")
    parser.add_argument("--thread")
    args = parser.parse_args()
    args.parent = os.getppid()
    require(args.fleet.is_absolute() and args.data.is_absolute())
    if args.action == "serve":
        serve(args)
    else:
        print(
            json.dumps(
                invoke(
                    args,
                    "confirm",
                    snapshot(args.data, final=True, thread=args.thread)[0],
                )
            )
        )
