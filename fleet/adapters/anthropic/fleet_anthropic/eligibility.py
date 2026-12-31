"""Read-only Claude Code eligibility report. No permission grants, session creation, or browser."""
from contextlib import contextmanager
from datetime import datetime, timezone
import signal
import time

from . import eligibility_client as client, eligibility_prices as prices, usage
from .protocol import TOKEN, Stop, blocked

TIMEOUT = 35
LIMITS = dict(isolation="tool_isolation_unconfirmed", catalog="model_catalog_unconfirmed",
              selection="cloud_model_selection_unconfirmed", effort="cloud_effort_unconfirmed",
              billing="cloud_billing_unconfirmed", archive="archive_manual", release="release_unconfirmed")
ORDER = ("config", "client", "account", "provider", "subscription", "isolation", "quota", "price",
         "catalog", "selection", "effort", "billing", "archive", "release")
FAILURES = {
    "config": ("config_missing", "config_not_private", "config_insecure", "config_invalid", "config_changed",
               "target_unknown", "cli_target_required", "cli_config_shared"),
    "client": ("cli_missing", "cli_insecure", "cli_unavailable", "cli_version_mismatch", "cli_digest_unconfirmed"),
    "account": ("cli_login_required", "cli_config_mismatch", "cli_account_mismatch", "cli_login_expired",
                "cli_credentials_exposed", "cli_status_unexpected"),
    "provider": ("provider_unconfirmed",),
    "subscription": ("subscription_unconfirmed",),
    "quota": ("usage_isolation_unconfirmed", "quota_unconfirmed", "quota_scope_unconfirmed",
              "quota_exhausted", "credits_unconfirmed", "credits_available"),
    "price": ("price_unconfirmed", "price_stale", "minimum_price_unconfirmed"),
}


@contextmanager
def _budget():
    """Cap the whole CLI action, including DNS and a slow HTTP response body."""
    def expired(signum, frame):
        raise TimeoutError

    def cancelled(signum, frame):
        # Unwind subprocess.run and TemporaryDirectory before leaving. No further reads on cancellation.
        raise SystemExit(128 + signum)

    handlers = {sig: signal.signal(sig, cancelled) for sig in (signal.SIGTERM, signal.SIGINT)}
    old = signal.signal(signal.SIGALRM, expired)
    deadline = time.monotonic() + TIMEOUT
    signal.setitimer(signal.ITIMER_REAL, TIMEOUT)
    try:
        yield deadline
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
        for sig, previous in handlers.items():
            signal.signal(sig, previous)


def _diagnose(name, checks, deadline):
    original = client.settings(name)
    checks["config"] = "ok"
    installed = client.Client(name, original, deadline)
    installed.version()
    checks["client"] = "ok"
    plan, expires = installed.account()
    # Safe mode retains managed hooks. Team, Enterprise and unknown logins cannot rule them out.
    if plan not in ("pro", "max", "ultra"):
        checks["subscription"] = "subscription_unconfirmed"
        blocked("usage_isolation_unconfirmed")
    try:
        quota = installed.quota()
    except Stop as stop:
        if stop.reason != "quota_unconfirmed":
            raise
        quota = None
    # The client is a new process for each read. A profile or account switch invalidates all intervening facts.
    after, renewal = installed.account()
    if renewal != expires:
        blocked("cli_status_unexpected")
    if plan != after:
        blocked("subscription_unconfirmed")
    installed.verify()
    try:
        price = prices.read(deadline)
    except Exception:
        price = "price_unconfirmed"
    installed.verify()
    now = datetime.now(timezone.utc)
    if expires is not None and datetime.fromisoformat(expires.replace("Z", "+00:00")) <= now:
        blocked("cli_login_expired")
    # An extension appearing during any read invalidates the account and price learned so far.
    checks.update(account="ok", provider="ok", subscription="ok" if plan == "ultra" else "subscription_unconfirmed",
                  price=price if price in ("ok", *FAILURES["price"]) else "price_unconfirmed")
    if quota is None:
        blocked("quota_unconfirmed")
    usage.validate(quota.stdout, quota.returncode, now=now, for_turn=True, local_version=client.VERSION)
    checks["quota"] = "ok"


def run(args):
    checks = {name: LIMITS.get(name, "not_checked") for name in ORDER}
    code = 1
    if len(args) > 1 or args and not TOKEN.fullmatch(args[0]):
        checks["config"] = "invalid_request"
        code = 2
    else:
        try:
            with _budget() as deadline:
                _diagnose(args[0] if args else "default", checks, deadline)
        except Exception as error:
            reason = error.reason if isinstance(error, Stop) else ""
            stage = next((name for name, allowed in FAILURES.items() if reason in allowed), None)
            if stage is None:
                if checks["config"] != "ok":
                    stage, reason = "config", "config_invalid"
                elif checks["client"] != "ok":
                    stage, reason = "client", "cli_unavailable"
                else:
                    stage, reason = "account", "cli_status_unexpected"
            if stage in ("config", "client", "account", "provider", "subscription"):
                for key in ("account", "provider", "subscription", "quota", "price"):
                    checks[key] = "not_checked"
            if stage == "config":
                checks["client"] = "not_checked"
            checks[stage] = reason
    blockers = list(dict.fromkeys(value for value in checks.values() if value not in ("ok", "not_checked")))
    return code, dict(version=1, command="eligibility", provider="anthropic", model=prices.MODEL,
                      status="blocked", canSend=False, browserOpened=False, modelTurns=0,
                      checks=checks, blockers=blockers)
