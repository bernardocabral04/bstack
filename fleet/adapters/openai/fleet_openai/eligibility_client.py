"""Read the pinned Codex client's account, default provider, catalog and allowance only."""
import contextlib
import json
import os
import signal
import subprocess
import threading
import time

from . import cloudcli, identity
from .protocol import blocked


ALLOWED = frozenset(("initialize", "account/read", "modelProvider/list", "model/list", "account/rateLimits/read",
                     "account/usage/read"))


def need(test, reason):
    if not test:
        raise blocked(reason)


def distinct(pairs):
    item = dict(pairs)
    if len(item) != len(pairs):
        raise ValueError()
    return item


@contextlib.contextmanager
def session(codex):
    env = cloudcli.environment(codex)
    need(bool(codex.get("home")) and env.get("CODEX_HOME") == codex["home"], "codex_home_required")
    # Fleet gives the adapter its own group and cancels that group as a unit.
    # Only a direct caller sharing a group needs a separate one for Codex.
    separate = os.getpgrp() != os.getpid()
    process = subprocess.Popen([codex["path"], "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               cwd="/", env=env, stderr=subprocess.DEVNULL, start_new_session=separate)

    def stop():
        try:
            if not separate:
                process.kill()
            elif process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass

    sequence = 0

    def send(message):
        process.stdin.write(json.dumps(message).encode() + b"\n")
        process.stdin.flush()

    def ask(method, params=None):
        nonlocal sequence
        need(method in ALLOWED, "unsupported_read")
        sequence += 1
        send(dict(id=sequence, method=method, params=params or {}))
        for _ in range(128):
            line = process.stdout.readline(identity.MAX_LINE)
            if not line.endswith(b"\n"):
                raise ValueError()
            message = json.loads(line, object_pairs_hook=distinct)
            if "method" in message or type(message.get("id")) is not int or message["id"] != sequence:
                continue
            if "error" in message or not isinstance(message.get("result"), dict):
                raise ValueError()
            return message["result"]
        raise ValueError()

    timer = threading.Timer(identity.TIMEOUT, stop)
    timer.start()
    try:
        ask("initialize", identity.HELLO)
        send({"method": "initialized"})
        yield ask
    finally:
        timer.cancel()
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(identity.CLOSE_WAIT)
        except subprocess.TimeoutExpired:
            stop()
            process.wait()
        process.stdout.close()


def account(ask, expected):
    info = ask("account/read")
    record = info.get("account")
    need(record is not None, "codex_login_required")
    need(record.get("type") == "chatgpt", "codex_account_unsupported")
    user, owner = info.get("userId"), (info.get("workspaceRouting") or {}).get("chatgptAccountId")
    need(user and owner, "codex_account_unreadable")
    need(user == expected["user"] and owner == expected["workspace"], "codex_account_mismatch")
    need(record.get("planType") == "pro", "plan_unconfirmed")


def provider(ask):
    report = ask("modelProvider/list")
    selected = [entry for entry in report["data"] if entry["id"] == "openai"]
    need(report.get("defaultProviderId") == "openai" and len(selected) == 1
         and selected[0]["settings"]["type"] == "openai"
         and selected[0].get("baseUrl") in (None, "https://api.openai.com/v1"), "provider_unconfirmed")


def check_efforts(entry):
    """Only treat low as the reviewed minimum if the visible model explicitly offers it."""
    offered = entry.get("supportedReasoningEfforts")
    known = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
    need(isinstance(offered, list) and 0 < len(offered) <= len(known), "model_catalog_unconfirmed")
    levels = set()
    for row in offered:
        need(isinstance(row, dict) and isinstance(row.get("description"), str)
             and row.get("reasoningEffort") in known, "model_catalog_unconfirmed")
        level = row["reasoningEffort"]
        need(level not in levels, "model_catalog_unconfirmed")
        levels.add(level)
    need(cloudcli.EFFORT in levels, "model_catalog_unconfirmed")


def catalogue(ask, public, *, require_effort=False):
    models, cursors = [], set()
    params = {"modelProvider": "openai"}
    for _ in range(8):
        result = ask("model/list", params)
        page = result.get("data")
        need(isinstance(page, list) and len(page) <= 128, "model_catalog_unconfirmed")
        for entry in page:
            need(isinstance(entry, dict) and type(entry.get("hidden")) is bool
                 and isinstance(entry.get("model"), str), "model_catalog_unconfirmed")
            if not entry["hidden"]:
                if require_effort and entry["model"] == cloudcli.MODEL:
                    check_efforts(entry)
                models.append(entry["model"])
        cursor = result.get("nextCursor")
        if cursor is None:
            need(sorted(models) == sorted(public), "model_catalog_unconfirmed")
            return
        need(isinstance(cursor, str) and 0 < len(cursor) <= 4096 and cursor not in cursors,
             "model_catalog_unconfirmed")
        cursors.add(cursor)
        params = dict(modelProvider="openai", cursor=cursor)
    raise blocked("model_catalog_unconfirmed")


def quota(ask, workspace):
    response = ask("account/rateLimits/read", {"excludeResetCreditDetails": True})
    need(response.get("accountId") == workspace, "budget_account_unconfirmed")
    need(response.get("ordinaryUsageAllowed") is True, "included_usage_unconfirmed")
    more = response.get("rateLimitsByLimitId")
    need(more is None or isinstance(more, dict), "quota_unconfirmed")
    valid_until = []
    for i, bucket in enumerate([response["rateLimits"], *(more or {}).values()]):
        need(isinstance(bucket, dict), "quota_unconfirmed")
        need(bucket.get("rateLimitReachedType") is None and bucket.get("spendControlReached") is not True,
             "limit_reached")
        need(bucket.get("spendControlReached") is False, "spend_control_unconfirmed")
        credits = bucket.get("credits")
        if i == 0 or credits is not None:
            need(isinstance(credits, dict), "credits_unconfirmed")
            need(credits.get("hasCredits") is False and credits.get("unlimited") is False, "credits_available")
        for window in (bucket.get("primary"), bucket.get("secondary")):
            if window is None:
                continue
            used, reset = window.get("usedPercent"), window.get("resetsAt")
            need(type(used) is int and 0 <= used <= 100, "quota_unconfirmed")
            need(type(reset) is int, "quota_expiry_unconfirmed")
            need(reset > time.time(), "quota_stale")
            need(used < 100, "allowance_exhausted")
            valid_until.append(reset)
        if i == 0:
            need(valid_until, "included_window_missing")
    return min(valid_until)
