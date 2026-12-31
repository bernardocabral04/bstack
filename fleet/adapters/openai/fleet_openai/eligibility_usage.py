"""Read what one consumed Cloud task used, through the official app-server. Sends no prompt.

The service groups its estimate by the model, effort and speed that ran. That is the only effective
selection the reviewed client reports, and it exists only after the consumption. It never permits a turn.
"""
import json

from . import cloudcli, eligibility, eligibility_client as client, eligibility_native as native
from .protocol import EXTERNAL_ID, Outcome, TARGET

SPEED = "standard"
MAX_MICROS = 10 ** 15


def amount(value, optional=False):
    if value is None and optional:
        return None
    client.need(type(value) is int and 0 <= value <= MAX_MICROS, "thread_usage_unconfirmed")
    return value


def read(ask, task):
    """Never call this method without a task: it would return the activity of the whole account."""
    client.need(isinstance(task, str) and EXTERNAL_ID.fullmatch(task), "invalid_request")
    usage = ask("account/usage/read", {"threadId": task}).get("threadUsage")
    client.need(usage is not None, "thread_usage_unavailable")
    client.need(isinstance(usage, dict) and usage.get("threadId") == task, "thread_usage_unconfirmed")
    credits = amount(usage.get("estimatedUsageCreditsMicros"))
    dollars = amount(usage.get("nativeUsageUsdMicros"), optional=True)
    groups = usage.get("groups")
    client.need(isinstance(groups, list) and len(groups) <= 64 and all(isinstance(g, dict) for g in groups),
                "thread_usage_unconfirmed")
    client.need(sum(amount(g.get("estimatedUsageCreditsMicros")) for g in groups) <= credits,
                "thread_usage_unconfirmed")

    def ran(field, expected):
        values = [g.get(field) for g in groups]
        if not values or not all(isinstance(v, str) and v for v in values):
            return "unconfirmed"
        return "ok" if set(values) == {expected} else "different"

    return dict(
        checks=dict(model=ran("model", cloudcli.MODEL), effort=ran("reasoningEffort", cloudcli.EFFORT),
                    speed=ran("speed", SPEED),
                    # An estimate does not name what paid for it. A missing amount in dollars is unknown, not zero.
                    funding="native_charge" if dollars else "funding_unconfirmed"),
        estimatedCreditsMicros=credits, nativeUsdMicros=dollars)


def run(args):
    report = dict(version=1, command="usage", provider="openai", canSend=False, browserOpened=False, modelTurns=0)

    def finish(code, status, **fields):
        return code, json.dumps(dict(report, status=status, **fields), separators=(",", ":"))

    if not 1 <= len(args) <= 2 or not EXTERNAL_ID.fullmatch(args[0]) or args[1:] and not TARGET.fullmatch(args[1]):
        return finish(2, "blocked", reason="invalid_request")
    try:
        original = eligibility.settings(args[1] if args[1:] else "")
        _, codex, operator = original
        client.need(codex["version"] in cloudcli.REVIEWED, "codex_version_unreviewed")
        review = native.verify(codex)
        resolved = dict(codex, path=str(review[0]))
        cloudcli.check_version(resolved)
        native.verify(codex, review)
        with client.session(resolved) as ask:
            native.verify(codex, review, rehash=False)
            client.account(ask, operator)
            client.provider(ask)
            facts = read(ask, args[0])
            client.provider(ask)
            client.account(ask, operator)
        native.verify(codex, review, rehash=False)
        client.need(eligibility.settings(args[1] if args[1:] else "") == original, "config_changed")
    except Outcome as error:
        return finish(1, "blocked", reason=error.reason)
    except Exception:
        return finish(1, "blocked", reason="thread_usage_unconfirmed")
    return finish(0, "ok", **facts)
