"""Lê metadados do CPA e dos Keepers no próprio servidor. Nunca devolve respostas brutas."""
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo, available_timezones

UTC = timezone.utc
PROVIDERS = {"claude", "codex", "openrouter"}
WINDOWS = {"five_hour": "5h", "seven_day": "7d",
           "rate_limit.primary_window": "primary", "rate_limit.secondary_window": "secondary"}


class SettingError(Exception):
    """Uma definição que a pessoa tem de corrigir. A mensagem é mostrada tal como está.

    Não é um ValueError: esses são leituras que falham e que se descartam em silêncio."""


@lru_cache(maxsize=None)
def named_zone(name):
    # O UTC não precisa da base de fusos da máquina. Os outros nomes comparam-se com a lista dela:
    # o macOS aceitaria "europe/berlin", que um servidor Linux não encontra. Os caracteres
    # permitidos também deixam o nome seguir por SSH.
    if name == "UTC":
        return UTC
    if re.fullmatch(r"[A-Z][A-Za-z0-9_+/-]*", name) and name in available_timezones():
        return ZoneInfo(name)
    raise SettingError(f"CPA_TIMEZONE is not a time zone this machine knows: {name!r}. Use an IANA name with its "
                       "exact spelling, such as America/New_York, or unset it for UTC. If the name is right, "
                       "install the system's tzdata package.")


def zone_name():
    return os.environ.get("CPA_TIMEZONE", "UTC")


def zone():
    return named_zone(zone_name())


def when(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not result.tzinfo:
        raise ValueError
    return result.astimezone(UTC)


def stamp(value):
    return value.astimezone(zone()).isoformat(timespec="seconds")


def period(now, days):
    # A conta faz-se na hora local, para o dia começar à meia-noite nos dois lados de uma mudança
    # de hora. Quando a meia-noite se repete, conta a primeira.
    local = now.astimezone(zone())
    start = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    return (start - timedelta(days=local.weekday() if days is None else days - 1)).astimezone(UTC)


def model(value):
    return value if re.fullmatch(r"[a-zA-Z0-9._:/+-]{1,120}", value or "") and not value.startswith("sk-") else "unknown"


def quota(remaining, observed, reset, seconds, now, source):
    if not math.isfinite(remaining) or not 0 <= remaining <= 100 or seconds <= 0:
        raise ValueError
    state = "observed"
    if reset <= now:
        state = "reset-passed"
    elif observed > now + timedelta(minutes=2) or now - observed > timedelta(seconds=min(seconds, 86400)):
        state = "stale"
    return dict(remainingPercent=round(remaining, 2), observedAt=stamp(observed), resetAt=stamp(reset),
                seconds=seconds, state=state, source=source)


def merge(windows, key, item):
    old = windows.get(key)
    if old is None or when(item["observedAt"]) > when(old["observedAt"]):
        windows[key] = item


def used(value):
    # O que o provider diz que se usou. Abaixo de zero não é medição (ADR 0019).
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError
    return result


def live_windows(file, now):
    windows = {}
    # Um cabeçalho que não se lê perde só a sua janela, em silêncio, e um valor acima do máximo
    # é uma conta esgotada, com 0% (ADR 0019).
    unreadable = suppress(ValueError, TypeError, OverflowError, OSError)
    for group in [file.get("quota"), *(file.get("model_quotas") or {}).values()]:
        if not group or not group.get("observed_at") or not isinstance(group.get("signals"), dict):
            continue
        seen = when(group["observed_at"])
        headers = {k.lower(): v for k, v in group["signals"].items()}
        for name, length in (("5h", 18000), ("7d", 604800), ("7d_oi", 604800)):
            prefix = "anthropic-ratelimit-unified-" + name + "-"
            if prefix + "utilization" in headers and prefix + "reset" in headers:
                with unreadable:
                    reset = datetime.fromtimestamp(int(headers[prefix+"reset"]), UTC)
                    left = (1 - used(headers[prefix+"utilization"])) * 100
                    merge(windows, name, quota(max(left, 0.0), seen, reset, length, now, "cpa"))
        for name in ("primary", "secondary"):
            prefix = "x-codex-" + name + "-"
            with unreadable:
                length = int(headers.get(prefix+"window-minutes", 0)) * 60
                if length and prefix+"reset-at" in headers and prefix+"used-percent" in headers:
                    reset = datetime.fromtimestamp(int(headers[prefix+"reset-at"]), UTC)
                    left = 100 - used(headers[prefix+"used-percent"])
                    merge(windows, name, quota(max(left, 0.0), seen, reset, length, now, "cpa"))
    return windows


def runtime(file, now):
    message = str(file.get("status_message", "")).lower()
    state = file.get("status")
    if file.get("disabled"):
        state = "disabled"
    elif file.get("requires_sign_in") is True or file.get("renewal_state") in (
            "sign_in_required", "expired_sign_in_required"):
        state = "reauth-required"
    elif any(term in message for term in ("invalid_grant", "token_revoked", "invalid refresh token",
                                          "refresh token has been revoked", "invalidated refresh token")):
        state = "reauth-required"
    elif "expired" in message and "token" in message:
        state = "token-expired"
    elif file.get("unavailable"):
        state = "unavailable"
    elif state not in ("active", "error", "disabled"):
        state = "unknown"
    cooldowns = []
    for item in file.get("cooldowns") or []:
        if item.get("retry_at") and when(item["retry_at"]) > now:
            code = item.get("http_status")
            cooldowns.append(dict(model=model(item.get("model_key")), http=code if type(code) is int else None,
                                  retryAt=stamp(when(item["retry_at"]))))
    result = dict(status=state, cooldowns=cooldowns, windows=live_windows(file, now))
    if file.get("access_token_expires_at"):
        result["tokenExpired"] = when(file["access_token_expires_at"]) <= now
    return result


def fetch(client, path, key, method="GET", data=None):
    with closing(client):
        client.request(method, path, body=None if data is None else json.dumps(data),
                       headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError
        return json.loads(response.read(4 * 1024 * 1024))


def management(keeper, host, port, path="credentials", method="GET", data=None):
    # Ligação direta ao serviço local, sem seguir redirecionamentos.
    env = keeper / ".env"
    if env.resolve() != env:
        raise ValueError
    settings = {}
    for line in env.read_text().splitlines():
        name, _, value = line.partition("=")
        if name in ("CPA_BASE_URL", "CPA_MANAGEMENT_KEY"):
            settings[name] = value.strip().strip("\"'")
    if settings["CPA_BASE_URL"].rstrip("/") != f"http://{host}:{port}" or not settings["CPA_MANAGEMENT_KEY"]:
        raise ValueError
    return fetch(http.client.HTTPConnection(host, port, timeout=5), "/v8/management/" + path,
                 settings["CPA_MANAGEMENT_KEY"], method, data)


def target_id(pool, filename, record):
    # Os números do relatório podem mudar entre consultas. Liga a ação à identidade e ao pool.
    provider = record["type"]
    identity = record["account_uuid" if provider == "claude" else "account_id"]
    if not identity or provider not in ("claude", "codex"):
        raise ValueError
    parts = [pool, provider, filename, identity, record["email"].casefold()]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def openrouter(entry, now):
    if entry["base-url"].rstrip("/") != "https://openrouter.ai/api/v1" or len(entry["keys"]) != 1:
        raise ValueError
    key = entry["keys"][0]["api-key"]
    if not key.startswith("sk-or-"):
        raise ValueError
    data = fetch(http.client.HTTPSConnection("openrouter.ai", timeout=5), "/api/v1/key", key)["data"]
    budgets = []
    for row in data.get("budgets") or [dict(limit_usd=data.get("limit"), remaining_usd=data.get("limit_remaining"))]:
        limit, left = row.get("limit_usd"), row.get("remaining_usd")
        if limit is None or left is None:
            continue
        if not (math.isfinite(limit) and math.isfinite(left) and limit >= 0):
            raise ValueError
        reset = row.get("resets_at")
        budgets.append(dict(limitUSD=limit, remainingUSD=left, resetAt=stamp(when(reset)) if reset else None,
                            remainingPercent=round(max(0, left) * 100 / limit, 2) if limit else 0))
    return dict(observedAt=stamp(now), budgets=budgets)


def history(db, now):
    rows = db.execute("""
        SELECT c.auth_index, c.quota_key, c.window_seconds, c.reset_at, s.last_observed_at, s.remaining_percent
        FROM quota_cycles c JOIN quota_percent_segments s ON s.cycle_id = c.id
        WHERE c.last_observed_at=s.last_observed_at AND c.reset_at IS NOT NULL
        ORDER BY julianday(s.last_observed_at) DESC, s.id DESC""")
    result = {}
    for idx, key, length, reset, seen, left in rows:
        if key in WINDOWS and WINDOWS[key] not in result.get(idx, {}):
            item = quota(left, when(seen), when(reset), length, now, "keeper")
            result.setdefault(idx, {})[WINDOWS[key]] = item
    return result


def events(db, accounts, start, now, request=None):
    # O Keeper guarda os timestamps com offsets distintos. O primeiro filtro usa o índice.
    tables = ["usage_events", "usage_events_archive"]
    if request:
        predicate = "request_id=? OR execution_id=? OR trace_id=?"
        params = (request,) * 3
    else:
        predicate = "timestamp >= ? AND julianday(timestamp) >= julianday(?) AND julianday(timestamp) <= julianday(?)"
        params = ((start - timedelta(days=1)).date().isoformat(), start.isoformat(), now.isoformat())
    fields = "provider, auth_index, model, failed, total_tokens, timestamp, status_code"
    query = " UNION ALL ".join(f"SELECT {fields} FROM {table} WHERE {predicate}" for table in tables)
    totals = {}
    matches = []
    for provider, idx, name, failed, tokens, ts, status in db.execute(query, params * len(tables)):
        provider = provider if provider in PROVIDERS else "unknown"
        account = accounts.get(idx, "unknown") if idx else "unknown"
        if not account.startswith(provider + "-"):
            account = "unknown"
        key = (provider, account, model(name))
        if request:
            matches.append(dict(provider=provider, account=account, model=key[2], at=stamp(when(ts)),
                                failed=bool(failed), http=status if type(status) is int else None, tokens=int(tokens or 0)))
            continue
        counts = totals.setdefault(key, dict(provider=provider, account=account, model=key[2],
                                             events=0, failures=0, tokens=0))
        counts["events"] += 1
        counts["failures"] += int(bool(failed))
        counts["tokens"] += int(tokens or 0)
    if request:
        return sorted(matches, key=lambda x: when(x["at"]))
    return sorted(totals.values(), key=lambda x: -x["tokens"])


def connect(keeper):
    path = keeper / "data/app.db"
    if path.resolve() != path or not path.is_file():
        raise ValueError
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def pool_config(pool):
    import yaml
    keeper = Path(pool["keeper"])
    config_path = Path(pool["config"])
    if config_path.resolve() != config_path:
        raise ValueError
    config = yaml.safe_load(config_path.read_bytes())
    # O endereço, a porta e a pasta das contas leem-se na configuração do próprio pool.
    host, port = config["server"]["host"], config["server"]["port"]
    folder = Path(config["oauth"]["auth-dir"]).expanduser()
    if not isinstance(host, str) or not host or type(port) is not int or folder.resolve() != folder:
        raise ValueError

    return keeper, folder, host, port, config


def inspect_pool(pool, now, start, args, identities, inventory):
    name = pool["name"]
    keeper, folder, host, port, config = pool_config(pool)
    result = {"issues": [], "accounts": {}}
    issues = result["issues"]
    files = {}
    for path in sorted(folder.glob("*.json")):
        try:
            record = inventory["read"](path)
            provider, info = inventory["identity"](record, False, identities)
            number = info.get("identity")
            if number is None:
                raise ValueError
            key = f"{provider}-{number}"
            expiry = when(record["expired"]) if record.get("expired") else None
            files[path.name] = key
            result["accounts"][key] = dict(email=info["email"], target=target_id(name, path.name, record),
                                           status="disabled" if info["disabled"] else "unknown",
                                           tokenExpired=expiry <= now if expiry else None, windows={}, cooldowns=[])
        except Exception:
            issues.append("account-metadata")
    if not files:
        issues.append("no-accounts")

    accounts = {}
    if not args.request:
        try:
            for file in management(keeper, host, port)["files"]:
                key = files.get(file.get("name"))
                if not key or file.get("provider") != key.split("-")[0]:
                    continue
                result["accounts"][key].update(runtime(file, now))
                accounts[file["auth_index"]] = key
            if set(files.values()) - set(accounts.values()):
                issues.append("unmatched-account")
        except Exception:
            issues.append("management")
        for key in result["accounts"]:
            if result["accounts"][key]["status"] == "unknown":
                issues.append("unknown-status")
                break
        if args.openrouter:
            try:
                entry, = (e for e in config["api-keys"]["openai-compatibility"] if e["name"] == "openrouter")
                result["openrouter"] = openrouter(entry, now)
            except Exception:
                issues.append("openrouter")

    try:
        with closing(connect(keeper)) as db:
            rows = db.execute("SELECT id, identity, provider, file_name, is_deleted FROM usage_identities")
            for uid, idx, provider, filename, deleted in rows:
                if provider not in PROVIDERS:
                    continue
                if deleted:
                    accounts.setdefault(idx, f"{provider}-historical-{uid}")
                elif provider == "openrouter":
                    accounts[idx] = f"openrouter-{uid}"
                elif filename in files and files[filename].startswith(provider + "-"):
                    accounts.setdefault(idx, files[filename])
            if not args.alerts:
                result["matches" if args.request else "usage"] = events(db, accounts, start, now, args.request)
                for match in result.get("matches", []):
                    match["email"] = result["accounts"].get(match["account"], {}).get("email")
            if not args.request:
                for idx, windows in history(db, now).items():
                    account = result["accounts"].get(accounts.get(idx))
                    if account:
                        for label, item in windows.items():
                            merge(account["windows"], label, item)
    except Exception:
        issues.append("keeper")
    return result


def totals(rows):
    return {field: sum(row[field] for row in rows) for field in ("events", "failures", "tokens")}


def summarize(pools):
    # Uma conta partilhada tem uma medição por janela, mesmo com vários consumidores.
    latest = {}
    alerts = []
    for name, pool in pools.items():
        for key, account in pool["accounts"].items():
            if account["status"] != "active" or account["tokenExpired"]:
                alerts.append(dict(pool=name, account=key, kind="health", status=account["status"],
                                   tokenExpired=account["tokenExpired"]))
            item = latest.setdefault(key, {"pools": [], "windows": {}})
            item["pools"].append(name)
            for label, window in account["windows"].items():
                merge(item["windows"], label, window)
        for budget in pool.get("openrouter", {}).get("budgets", []):
            if budget["remainingPercent"] <= 20:
                alerts.append(dict(pool=name, account="openrouter", kind="budget",
                                   level="critical" if budget["remainingPercent"] <= 5 else "warning", **budget))
    for key, account in latest.items():
        for label, item in account["windows"].items():
            if item["state"] == "observed" and item["remainingPercent"] <= 20:
                alerts.append(dict(pools=account["pools"], account=key, kind="quota", window=label,
                                   level="critical" if item["remainingPercent"] <= 5 else "warning", **item))
    return latest, alerts
