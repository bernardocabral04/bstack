"""Conservative Codex Cloud diagnostics. This action never issues permission or a model turn."""
import json
import os
import re
import stat
import time

from . import cloudcli, config, eligibility_client as client, eligibility_prices as prices
from . import eligibility_native as native
from .protocol import Outcome, TARGET, blocked

MODEL = cloudcli.MODEL
# Facts unavailable before a new cloud turn in the reviewed CLI.
LIMITS = dict(environment="cloud_environment_unconfirmed", selection="cloud_model_selection_unconfirmed",
              effort="cloud_effort_unsupported", speed="cloud_speed_unconfirmed",
              autoReload="auto_reload_unconfirmed",
              billing="cloud_billing_unconfirmed", archive="archive_manual", release="release_unconfirmed")


def profile_path():
    profile = os.environ.get("FLEET_PROVIDER_PROFILE")
    if profile is None:
        return config.config_path().expanduser()
    client.need(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", profile), "config_invalid")
    return config.home() / ".config/fleet" / ("openai-" + profile + ".json")


def settings(name):
    """A named profile has one private location and cannot fall back to another login."""
    path = profile_path()
    client.need(config.private_location(path) and path == path.resolve(), "config_location")
    try:
        info = path.lstat()
        client.need(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077 and info.st_uid == os.getuid()
                    and info.st_nlink == 1 and 0 < info.st_size <= 65536, "config_insecure")
        stamp = native.identity(info)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            client.need(native.identity(os.fstat(stream.fileno())) == stamp, "config_changed")
            raw = stream.read(65537)
            client.need(native.identity(os.fstat(stream.fileno())) == stamp, "config_changed")
        client.need(len(raw) == info.st_size and path == path.resolve() and
                    native.identity(path.lstat()) == stamp, "config_changed")
        value = json.loads(raw, object_pairs_hook=client.distinct)
    except FileNotFoundError:
        raise blocked("config_missing") from None
    except OSError:
        raise blocked("config_unreadable") from None
    except (ValueError, RecursionError):
        raise blocked("config_invalid") from None
    cfg = config.validate(value)
    _, target = config.target(cfg, name)
    operator = target.get("client")
    client.need(operator and operator["name"] == cloudcli.NAME and not target.get("toolEnvironment"),
                "cli_target_required")
    client.need(cfg["codex"].get("home"), "codex_home_required")
    client.need(operator.get("user"), "user_unpinned")
    owner, sep, identifier = target["environment"].partition("~")
    client.need(sep and re.fullmatch(r"asenvcfg_[a-zA-Z0-9_-]{8,119}", identifier)
                and identifier not in config.DEFAULT_ENV_IDS, "environment_unqualified")
    client.need(owner == operator["workspace"], "environment_workspace_mismatch")
    return (path, stamp, raw), cfg["codex"], operator


def run(args):
    checks = dict.fromkeys(("config", "client", "account", "provider", "catalog", "quota", "price"), "not_checked")
    report = dict(version=1, command="eligibility", provider="openai", status="blocked", canSend=False,
                  browserOpened=False, modelTurns=0, checks=checks, model=MODEL)

    effort_supported = False

    def finish(code=1):
        checks.update(LIMITS)
        if effort_supported and checks["config"] == checks["client"] == "ok":
            checks["effort"] = "cloud_effort_unconfirmed"
        report["blockers"] = list(dict.fromkeys(r for r in checks.values() if r not in ("ok", "not_checked")))
        return code, json.dumps(report, separators=(",", ":"))

    if len(args) > 1 or args and not TARGET.fullmatch(args[0]):
        checks["config"] = "invalid_request"
        return finish(2)

    name = args[0] if args else ""
    stage = "config"
    try:
        original = settings(name)
        _, codex, operator = original
        checks["config"] = "ok"
        stage = "client"
        client.need(codex["version"] in cloudcli.REVIEWED, "codex_version_unreviewed")
        review = native.verify(codex)
        resolved = dict(codex, path=str(review[0]))
        cloudcli.check_version(resolved)
        native.verify(codex, review)
        effort_supported = bool(cloudcli.effort_args(codex["version"]))
        with client.session(resolved) as ask:
            native.verify(codex, review, rehash=False)
            checks["client"] = "ok"
            stage = "account"
            client.account(ask, operator)
            stage = "provider"
            client.provider(ask)
            stage = "catalog"
            expiry = None
            try:
                client.catalogue(ask, prices.PUBLIC.values(), require_effort=effort_supported)
                checks["catalog"] = "ok"
            except Outcome as error:
                checks["catalog"] = error.reason
            stage = "quota"
            try:
                expiry = client.quota(ask, operator["workspace"])
                checks["quota"] = "ok"
            except Outcome as error:
                checks["quota"] = error.reason
            stage = "provider"
            client.provider(ask)
            stage = "account"
            client.account(ask, operator)
        stage = "client"
        native.verify(codex, review, rehash=False)
        checks.update(account="ok", provider="ok")
        if checks["catalog"] == "ok":
            stage = "price"
            try:
                quote = prices.read(MODEL)
                checks["price"] = "ok" if quote else "minimum_price_unconfirmed"
                if quote:
                    report["price"] = quote
            except prices.OldQuote:
                checks["price"] = "price_stale"
            except Exception:
                checks["price"] = "price_unconfirmed"
        stage = "client"
        native.verify(codex, review, rehash=False)
        stage = "config"
        client.need(settings(name) == original, "config_changed")
        if expiry is not None and expiry <= time.time():
            checks["quota"] = "quota_stale"
    except Exception as error:
        # Discard intermediate facts if either end of the account/provider
        # comparison fails, the selected settings change, or a read is corrupt.
        if stage in ("config", "client", "account", "provider"):
            for key in ("account", "provider", "catalog", "quota", "price"):
                checks[key] = "not_checked"
            report.pop("price", None)
        default = {"catalog": "model_catalog_unconfirmed", "account": "codex_account_unreadable"}
        checks[stage] = error.reason if isinstance(error, Outcome) else default.get(stage, stage + "_unconfirmed")
    return finish()
