"""Avisos de quota do CPA por Pushover ou webhook HTTPS. O estado privado não contém endereços nem IDs do fornecedor."""
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlencode, urlsplit

from cpa_monitor import when, zone_name


def location(variable, default):
    # Uma variável definida manda sempre: se estiver vazia, for relativa ou passar por uma ligação
    # simbólica, falha em vez de voltar em silêncio ao caminho por omissão.
    value = os.environ.get(variable)
    path = Path.home() / default if value is None else Path(value)
    if path.resolve() != path:
        raise ValueError(f"{variable} requires an absolute path without symbolic links.")
    return path


def credentials():
    path = location("CPA_PUSHOVER_CONFIG", ".config/cpa-management/pushover.conf")
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("The private Pushover configuration (0600) is missing.")
    entries = dict(re.findall(r"^PUSHOVER_(USER_KEY|APP_TOKEN)=([a-zA-Z0-9]+)$",
                              path.read_text(), re.M))
    if len(entries) != 2:
        raise ValueError("The Pushover configuration is incomplete.")
    return {"user": entries["USER_KEY"], "token": entries["APP_TOKEN"]}


def summary(events):
    body = "\n".join(
        f'CPA · {item["provider"].capitalize()} · {item["window"]} · {item["remainingPercent"]:g}% remaining. '
        f'Resets {item["resetAt"][:16].replace("T", " ")} ({zone_name()}).' for item in events)
    if len(body) > 1024:
        return f"CPA · {len(events)} quota alerts. Check the local report."
    return body


def pushover(auth, events):
    message = summary(events)
    if not 1 <= len(message) <= 1024:
        raise ValueError("The message must have between 1 and 1024 characters.")
    data = urlencode(dict(auth, message=message, priority=1))
    client = http.client.HTTPSConnection("api.pushover.net", timeout=10)
    try:
        client.request("POST", "/1/messages.json", data,
                       {"Content-Type": "application/x-www-form-urlencoded"})
        response = client.getresponse()
        if response.status != 200 or json.load(response).get("status") != 1:
            raise ValueError("Pushover did not confirm the alert.")
    finally:
        client.close()


def webhook():
    path = location("CPA_WEBHOOK_CONFIG", ".config/cpa-management/webhook.json")
    if not path.is_file() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o777 != 0o600:
        raise ValueError("The webhook requires a private file (0600).")
    config = json.loads(path.read_bytes())
    if not isinstance(config, dict) or set(config) - {"url", "bearerToken"}:
        raise ValueError
    url = config.get("url")
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]+", url) or "#" in url or "\\" in url:
        raise ValueError
    endpoint = urlsplit(url)
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
            or endpoint.port == 0 or endpoint.netloc.endswith(":") or "%" in endpoint.netloc):
        raise ValueError
    target = (endpoint.path or "/") + ("?" + endpoint.query if endpoint.query else "")
    headers = {"Content-Type": "application/json"}
    if "bearerToken" in config:
        token = config["bearerToken"]
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
            raise ValueError
        headers["Authorization"] = "Bearer " + token

    def send(events):
        body = json.dumps(dict(event="cpa.quota.v1", text=summary(events), alerts=events)).encode()
        client = http.client.HTTPSConnection(endpoint.netloc, timeout=10)
        try:
            client.request("POST", target, body, headers)
            if not 200 <= client.getresponse().status < 300:
                raise ValueError
        finally:
            client.close()

    return send


def delivery():
    channel = os.environ.get("CPA_ALERT_CHANNEL", "pushover")
    if channel == "webhook":
        return "webhook", webhook()
    if channel == "pushover":
        auth = credentials()
        return "Pushover", lambda events: pushover(auth, events)
    raise ValueError("Unknown alert channel.")


def reserve(state, report, identities):
    ids = {f"{provider}-{number}": hashlib.sha256(f"{provider}/{uid}".encode()).hexdigest()
           for provider, entries in identities.items() for uid, number in entries.items()}
    events = []
    now = when(report["at"]).timestamp()
    for key in list(state):
        if state[key]["reset"] < now - 86400:
            del state[key]
    for alert in report["alerts"]:
        if alert["kind"] != "quota":
            continue
        account, window = alert["account"], alert["window"]
        key = ids[account] + "/" + window
        previous = state.get(key)
        reset = when(alert["resetAt"])
        seen = when(alert["observedAt"]).timestamp()
        threshold = 5 if alert["level"] == "critical" else 20
        # A reposição anunciada pode variar alguns segundos entre medições.
        if previous and (seen < previous["reset"] or abs(reset.timestamp() - previous["reset"]) < 120):
            if previous["threshold"] <= threshold:
                continue
        state[key] = dict(threshold=threshold, reset=reset.timestamp())
        # Só estes campos podem sair da máquina. A identidade fica no estado de deduplicação.
        events.append(dict(provider=account.split("-")[0], window=window, level=alert["level"],
                           remainingPercent=alert["remainingPercent"], resetAt=alert["resetAt"],
                           observedAt=alert["observedAt"]))
    return events


def notify(report, identities, send, channel="Pushover"):
    folder = location("CPA_ALERT_STATE_DIR", ".local/state/cpa-management/alerts")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.stat().st_mode & 0o077:
        raise ValueError
    path = folder / "thresholds.json"
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(path.read_bytes()) if path.exists() else {}
        events = reserve(state, report, identities)
        if not events:
            return 0
        # Reserva antes do envio. Uma resposta perdida não deve repetir uma notificação.
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as out:
            json.dump(state, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, path)
        try:
            send(events)
        except Exception:
            raise SystemExit(f"{channel} delivery was not confirmed. The reservation stays, to avoid duplicates.") from None
        return 1
