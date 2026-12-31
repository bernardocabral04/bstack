"""Stand-in for `codex` 0.177.4. Real process, scripted by scenario.json beside it. No network.

Every `exec` appends one line to calls.jsonl, so tests count submissions across processes. The Cloud
side outlives its clients: work.jsonl gets one line per executed script, and cloud.json keeps what the
turn printed. `active` beside them means that the turn is still running.
"""
import hashlib
import json
import os
import re
import signal
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
BOOT = "ab" * 32
ENV_ID = "env_3f1a9c0b2d"
KEY = "a" * 64
INTERRUPTED = []


def emit(**event):
    print(json.dumps(event), flush=True)


def item(kind, **fields):
    emit(type="item.completed", item={"id": "item_0", "type": kind, **fields})


def receipt(prompt, scenario):
    follow = re.search(r"guest\.py \d+ (recover|recover-interrupted|clean) ([0-9a-f]{32})", prompt)
    if follow and follow[1] == "clean":
        return f"FLEET_CLOSED {follow[2]} {KEY}"
    if follow:
        return f"FLEET_RESTORED {follow[2]} {BOOT} {ENV_ID} {KEY} 94 300 restarted"
    nonce = re.search(r"(?:FLEET_FAIL|init) ([0-9a-f]{32})", prompt)[1]
    names = [pair.split(":")[0] for pair in re.search(r"for pair in (.*); do", prompt)[1].split()]
    tools = ",".join(f"{name}:{int(name != 'codex')}" for name in names)
    if "guest.py" in prompt:
        return f"FLEET_STATE {nonce} {BOOT} 1000 {ENV_ID} {KEY} 93 199 {tools}"
    line = f"FLEET_PREP {nonce} {BOOT} 1000 t3=1 env={ENV_ID} tools={tools}"
    if "FLEET_STARTUP" in prompt:
        line += " startup=120,260"
    task = re.search(r"'(fleet git-roundtrip-v1 nonce=[^']*)'", prompt)
    if task:
        raw = task[1].encode() + b"\n"
        blob = scenario.get("blob") or hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
        line += " task=git-roundtrip-v1:" + blob
    return line


def work(line):
    with open(HERE / "work.jsonl", "a") as out:
        out.write(json.dumps(line) + "\n")
    (HERE / "cloud.json").write_text(json.dumps(line))


def reread(prompt, scenario):
    if scenario.get("rereadLost"):
        emit(type="turn.started")
        os.kill(os.getpid(), signal.SIGKILL)
    path = HERE / "cloud.json"
    line = json.loads(path.read_text()) if path.exists() else re.search(r"FLEET_NONE [0-9a-f]{32}", prompt)[0]
    item("agent_message", text="```\n" + line + "\n```")
    emit(type="turn.completed", usage={"input_tokens": 5, "output_tokens": 2})
    return 0


def app_server(scenario):
    """Answer `account/read` only. Anything else would be a call the adapter must not make."""
    with open(HERE / "server.jsonl", "a") as out:
        out.write(json.dumps({"pid": os.getpid(), "home": os.environ.get("CODEX_HOME", "")}) + "\n")
    if scenario.get("serverHangs"):
        time.sleep(30)
    for line in sys.stdin:
        message = json.loads(line)
        if message["method"] == "initialize":
            emit(id=message["id"], result={"userAgent": "fake"})
        elif message["method"] == "account/read":
            if scenario.get("serverRaw") is not None:
                print(scenario["serverRaw"], flush=True)
                return 0
            # The real server also talks unasked, and may reuse a number for its own request.
            emit(method="account/updated", params={"authMode": "chatgpt"})
            emit(id=message["id"], method="account/chatgptAuthTokens/refresh", params={})
            account = {"type": "chatgpt", "email": "private detail", "planType": "business", "workspaceName": "Lab"}
            emit(id=message["id"], result=scenario.get("account", {
                "account": account, "userId": scenario.get("user", "user-lab0000000001"), "requiresOpenaiAuth": True,
                "workspaceRouting": {"chatgptAccountId": scenario.get("workspace", "11111111-1111-4111-8111-111111111111")}}))
        elif message["method"] != "initialized":
            raise SystemExit("unexpected " + message["method"])
    return 0


def main():
    scenario = json.loads((HERE / "scenario.json").read_text())
    args = sys.argv[1:]
    signal.signal(signal.SIGINT, lambda *_: INTERRUPTED.append(1))
    if args == ["--version"]:
        print("codex-cli " + scenario.get("version", "0.177.4"))
        return 0
    if args[0] == "login":
        print(scenario.get("login", "Logged in using ChatGPT"), file=sys.stderr)
        return 0 if "login" not in scenario else 1
    if args == ["app-server"]:
        return app_server(scenario)
    prompt = sys.stdin.read()
    with open(HERE / "calls.jsonl", "a") as out:
        out.write(json.dumps({"args": args, "prompt": prompt, "env": sorted(os.environ), "pid": os.getpid(),
                              "home": os.environ.get("CODEX_HOME", "")}) + "\n")
    if scenario.get("stderr"):
        print(scenario["stderr"], file=sys.stderr)
        return 1
    time.sleep(scenario.get("startDelay", 0))
    if scenario.get("noThread"):
        return 1
    if "resume" in args and (HERE / "active").exists():
        print("Error: remote thread already has an active turn", file=sys.stderr)
        return 1
    emit(type="thread.started", thread_id=scenario.get("thread", UUID))
    if scenario.get("submitLost"):
        print(f"Error: Check Cloud thread {UUID} (message x) before retrying submission", file=sys.stderr)
        return 1
    if prompt.startswith("Do not run any command"):
        return reread(prompt, scenario)
    emit(type="turn.started")
    if scenario.get("approval"):
        print(f"Error: Cloud thread {scenario.get('thread', UUID)} is waiting for approval or user input. "
              "Open it in an interactive client to continue.", file=sys.stderr)
        return 1
    if scenario.get("orphan"):
        # The client dies, the Cloud turn goes on and finishes the work.
        (HERE / "active").touch()
        work(receipt(prompt, scenario))
        os.kill(os.getpid(), signal.SIGKILL)
    deadline = time.monotonic() + 30
    while scenario.get("hold") and not (HERE / "release").exists() and time.monotonic() < deadline:
        if INTERRUPTED and not scenario.get("deaf"):
            if scenario.get("brokenStop"):
                print("Error: app-server disconnected before turn completion", file=sys.stderr)
            return 1
        time.sleep(0.02)
    if scenario.get("cut"):
        return 1
    line = receipt(prompt, scenario)
    work(line)
    if not scenario.get("noCommand"):
        item("command_execution", command="bash", aggregated_output=line + "\n", exit_code=0, status="completed")
    if scenario.get("failed"):
        emit(type="turn.failed", error={"message": "private detail"})
        return 1
    if not scenario.get("silent"):
        item("agent_message", text="```\n" + scenario.get("claim", line) + "\n```")
    emit(type="turn.completed", usage={"input_tokens": 12, "output_tokens": 3})
    return 0


if __name__ == "__main__":
    sys.exit(main())
