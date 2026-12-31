"""Admission from Claude Code's structured /usage response. Never use its display text as authority."""

from datetime import datetime
import json
import math
import re

from .protocol import blocked

# Keep the built-in /usage command. A same-named local skill must never handle this read.
ARGS = ("-p", "/usage", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
        "--restricted", "--setting-sources", "", "--tools", "", "--permission-mode", "dontAsk",
        "--strict-mcp-config", "--no-chrome")
# When the usage request fails, Claude Code can show bars saved up to 60 minutes earlier. The structured
# report has no capture time, so this display text may veto a reading. It can never approve one.
# It is matched as JSON text, where a line break is written as a backslash and a letter.
REUSED = re.compile(r"last(?:\\[nrt]|\W)*known|rate(?:\\[nrt]|\W)*limited(?:\\[nrt]|\W)+until",
                    re.IGNORECASE)


def _unique(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            blocked("quota_unconfirmed")
        row[key] = value
    return row


def _finite(value):
    result = float(value)
    if not math.isfinite(result):
        blocked("quota_unconfirmed")
    return result


def _report(text, *, local_version=None):
    if not isinstance(text, str) or not text.endswith("\n") or len(text) > 1 << 20 or "\ufffd" in text:
        blocked("quota_unconfirmed")
    reports = []
    events = []
    try:
        for line in text[:-1].split("\n"):
            event = json.loads(line, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
            if (not isinstance(event, dict) or event.get("type") not in ("system", "assistant", "result",
                                                                       "rate_limit_event")
                    or event.get("error") or event.get("is_error") or event.get("aborted")):
                blocked("quota_unconfirmed")
            if event["type"] == "result" and (event.get("subtype") != "success"
                    or event.get("local_command") not in ("usage", "/usage") or event.get("modelUsage") != {}
                    or type(event.get("num_turns")) is not int or event["num_turns"] != 0):
                blocked("quota_unconfirmed")
            if event["type"] == "rate_limit_event":
                info = event.get("rate_limit_info")
                if (not isinstance(info, dict) or info.get("status") not in ("allowed", "allowed_warning")
                        or "errorCode" in info or info.get("overageEnabled", False) is not False):
                    blocked("quota_unconfirmed")
            if event["type"] == "assistant" and "usage_report" not in event:
                blocked("quota_unconfirmed")
            if "usage_report" in event:
                if event.get("type") != "assistant" or not isinstance(event["usage_report"], dict):
                    blocked("quota_unconfirmed")
                if REUSED.search(json.dumps(event.get("message"), ensure_ascii=False)):
                    blocked("quota_unconfirmed")
                reports.append(event["usage_report"].get("rate_limits"))
            if local_version is not None:
                events.append(event)
    except (ValueError, RecursionError, OverflowError):
        blocked("quota_unconfirmed")
    if len(reports) != 1 or not isinstance(reports[0], dict) or not isinstance(reports[0].get("limits"), list):
        # A cached response with limits=null cannot establish current capacity.
        blocked("quota_unconfirmed")
    if local_version is not None:
        _local(events, local_version)
    return reports[0]


def _idle(usage):
    """Reject token or tool activity contradicting a local command, including boolean counters."""
    if not isinstance(usage, dict) or usage.get("iterations") not in (None, []):
        return False

    def zero(value):
        return type(value) is int and value == 0

    for name in ("server_tool_use", "cache_creation"):
        group = usage.get(name)
        if group is not None and (not isinstance(group, dict) or not all(zero(value) for value in group.values())):
            return False
    return all(zero(value) for name, value in usage.items() if name.endswith("_tokens"))


def _idle_session(session, result):
    """The fresh /usage session and the final receipt describe the same zero-work ledger."""
    fields = {"total_cost_usd", "total_api_duration_ms", "total_duration_ms", "total_lines_added",
              "total_lines_removed", "model_usage"}
    if not isinstance(session, dict) or set(session) != fields:
        return False

    def zero(value):
        return type(value) in (int, float) and value == 0

    def elapsed(value):
        return type(value) in (int, float) and value >= 0

    return (zero(session["total_cost_usd"]) and session["model_usage"] == {}
            and zero(session["total_api_duration_ms"]) and zero(result.get("duration_api_ms"))
            and zero(session["total_lines_added"]) and zero(session["total_lines_removed"])
            and elapsed(session["total_duration_ms"]) and elapsed(result.get("duration_ms"))
            and result.get("api_error_status") is None and result.get("deferred_tool_use") is None)


def _local(events, version):
    """A local read must start and finish in the same foreground session, without a model or tools."""
    session = events[0].get("session_id")
    if (not isinstance(session, str) or not session or any(
            row.get("session_id") != session or row.get("parent_tool_use_id") is not None
            or "agent_id" in row or "resume_reason" in row
            or "origin" in row and row["origin"] != {"kind": "human"} for row in events)):
        blocked("quota_unconfirmed")
    main = [row for row in events if row["type"] != "rate_limit_event"]
    if ([row["type"] for row in main] != ["system", "assistant", "result"]
            or main[0] is not events[0] or main[-1] is not events[-1]):
        blocked("quota_unconfirmed")
    init, assistant, result = main
    if (init.get("subtype") != "init" or init.get("claude_code_version") != version
            or any(init.get(key) != [] for key in ("tools", "mcp_servers", "skills", "plugins", "slash_commands"))
            or any(init.get(key, []) != [] for key in ("agents", "plugin_errors", "terminal_slash_commands"))
            or init.get("apiKeySource") != "none" or init.get("permissionMode") != "dontAsk"):
        blocked("usage_isolation_unconfirmed")
    message = assistant.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    cost = result.get("total_cost_usd")
    if (not isinstance(content, list) or not content or message.get("role") != "assistant"
            or any(not isinstance(item, dict) or item.get("type") != "text" for item in content)
            or result.get("is_error") is not False or result.get("permission_denials") != []
            or type(result.get("queued_turn_count", 0)) is not int or result.get("queued_turn_count", 0) != 0
            or not _idle_session(assistant["usage_report"].get("session"), result)
            or not _idle(message.get("usage", {})) or not _idle(result.get("usage"))
            or type(cost) not in (int, float) or cost != 0):
        blocked("quota_unconfirmed")


def _scoped(row):
    kind, scope = row.get("kind"), row.get("scope")
    if not isinstance(kind, str) or not kind.strip():
        blocked("quota_unconfirmed")
    if scope is None:
        if kind not in ("session", "weekly", "weekly_all"):
            blocked("quota_scope_unconfirmed")
        return False
    if (not isinstance(scope, dict) or set(scope) - {"model", "surface"}
            or not any(value is not None for value in scope.values())):
        blocked("quota_scope_unconfirmed")
    for value in scope.values():
        if value is not None and (not isinstance(value, dict) or set(value) != {"display_name"}
                                  or not isinstance(value["display_name"], str) or not value["display_name"].strip()):
            blocked("quota_scope_unconfirmed")
    return True


def validate(text, returncode, *, now, for_turn, local_version=None):
    """Account diagnostics consider shared windows. Sending must also clear every scoped window.

    The service supplies localized labels rather than stable model and surface identifiers, so
    a spent scoped window cannot be proved irrelevant to a proposed turn. Never ignore it on send.
    """
    if type(returncode) is not int or returncode != 0:
        blocked("quota_unconfirmed")
    report = _report(text, local_version=local_version)
    shared, scoped = [], []
    for row in report["limits"]:
        if not isinstance(row, dict):
            blocked("quota_unconfirmed")
        used = row.get("percent")
        if type(used) not in (int, float) or not 0 <= used <= 100:
            blocked("quota_unconfirmed")
        reset = row.get("resets_at")
        if reset is not None:
            try:
                deadline = datetime.fromisoformat(reset)
                if deadline.tzinfo is None or deadline <= now:
                    blocked("quota_unconfirmed")
            except (TypeError, ValueError, OverflowError):
                blocked("quota_unconfirmed")
        (scoped if _scoped(row) else shared).append(used)
    if not shared:
        blocked("quota_unconfirmed")
    maximum = max(shared + scoped if for_turn else shared)
    if maximum >= 100:
        blocked("quota_exhausted")
    credits = report.get("extra_usage")
    enabled = credits.get("is_enabled") if isinstance(credits, dict) else None
    if enabled is not False:
        blocked("credits_available" if enabled is True else "credits_unconfirmed")
    return dict(commonWindows=len(shared), scopedWindows=len(scoped), maxUsedPercent=maximum, creditsEnabled=False)
