"""Whose Codex login a dedicated home holds, asked through the official app-server before anything is sent.

`account/read` over stdio starts no thread and spends no turn. In the reviewed version ChatGPT confirms
the workspace with the saved credential. The user ID comes from the sign-in itself, without that round
trip. If ChatGPT rejects the credential, the app-server renews it by itself. That writes to the home,
so this module only runs with the dedicated one and never with the operator's daily login.

This process never opens the credential file.
"""
import json
import os
import signal
import subprocess
import threading

from .protocol import blocked

# The reviewed version gives up on the workspace after 15 s. Leave room for start-up and one renewal.
TIMEOUT = 60
CLOSE_WAIT = 10
MAX_LINE = 1 << 20
HELLO = {"clientInfo": {"name": "fleet_openai", "title": "Fleet", "version": "1"},
         "capabilities": {"experimentalApi": True}}


def ask(codex, env):
    """Result of one `account/read`. Raises ValueError when there is no usable answer."""
    client = subprocess.Popen([codex["path"], "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env, cwd="/",
                              start_new_session=True)

    def kill():
        try:
            os.killpg(client.pid, signal.SIGKILL)
        except OSError:
            pass

    def send(**message):
        client.stdin.write(json.dumps(message).encode() + b"\n")
        client.stdin.flush()

    def result(number):
        while True:
            line = client.stdout.readline(MAX_LINE)
            if not line.endswith(b"\n"):
                raise ValueError("no answer")
            message = json.loads(line)
            # Notifications and requests from the server also arrive here. Only answers have no method.
            if message.get("id") == number and "method" not in message:
                return message["result"]

    timer = threading.Timer(TIMEOUT, kill)
    timer.start()
    try:
        send(id=0, method="initialize", params=HELLO)
        result(0)
        send(method="initialized")
        send(id=1, method="account/read", params={})
        return result(1)
    finally:
        timer.cancel()
        # The end of its input is the orderly way to stop it.
        try:
            client.stdin.close()
        except OSError:
            pass
        try:
            client.wait(CLOSE_WAIT)
        except subprocess.TimeoutExpired:
            kill()
            client.wait()
        client.stdout.close()


def read(codex, env):
    """{user, workspace, name, plan} of the login in the dedicated home."""
    if not codex.get("home"):
        raise blocked("codex_home_required")
    try:
        answer = ask(codex, env)
        account = answer["account"]
        if account is None:
            raise blocked("codex_login_required")
        if account["type"] != "chatgpt":
            raise blocked("codex_account_unsupported")
        out = {"user": answer["userId"], "workspace": answer["workspaceRouting"]["chatgptAccountId"]}
        if not all(isinstance(v, str) and v for v in out.values()):
            raise ValueError("incomplete")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # Offline, renewal refused, another protocol. None of them says whose login it is.
        raise blocked("codex_account_unreadable") from None
    return {**out, "name": str(account.get("workspaceName") or ""), "plan": str(account.get("planType") or "")}


def check(codex, client, env):
    """Refuse to go on unless the login belongs to the pinned user in the pinned workspace."""
    found = read(codex, env)
    if (found["user"], found["workspace"]) != (client["user"], client["workspace"]):
        raise blocked("codex_account_mismatch")
