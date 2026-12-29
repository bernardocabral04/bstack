"""Verificação externa pontual do gestor titular e da vigilância, sem efeitos na fila."""
import argparse
import datetime as dt
import json
import re
import subprocess
import sys

# Os nomes do destino e do gestor nunca entram no comando da shell remota.
REMOTE = """unset CPA_POOL_KEY; umask 077
cd "$HOME/.local/opt/fleet" || exit 1
python3 -IB service/fleet_service.py health --json && current/bin/fleet daemon status --json
"""


def fresh(stamp, now, limit):
    if not isinstance(stamp, str) or not stamp.endswith("Z"):
        return False
    try:
        when = dt.datetime.fromisoformat(stamp[:-1] + "+00:00")
        return -5 <= (now - when).total_seconds() <= limit
    except (ValueError, OverflowError):
        return False


def assess(raw, manager, now, *, queue=False, idle=False):
    decoder = json.JSONDecoder()
    raw = raw.lstrip()
    health, end = decoder.raw_decode(raw)
    status = json.loads(raw[end:])
    if not isinstance(health, dict) or not isinstance(status, dict):
        return "invalid_response"
    info = status.get("data")
    if status.get("status") != "ok" or status.get("command") != "daemon" or not isinstance(info, dict):
        return "invalid_response"
    if not manager or info.get("id") != manager:
        return "identity_mismatch"
    if (health.get("state") != "holding" or health.get("problems") != [] or health.get("loaded") is not True
            or any(r.get("active") is not True or r.get("role") != "primary" for r in (health, info))):
        return "not_holding"
    if idle and health.get("idle") is not True:
        return "idle_missing"
    if any(type(r.get("epoch")) is not int or r["epoch"] < 1 for r in (health, info)) or info["epoch"] != health["epoch"]:
        return "epoch_unconfirmed"
    if any(not fresh(r.get("lastTick"), now, 60) for r in (health, info)):
        return "stale_manager"
    watch = health.get("monitor")
    if not isinstance(watch, dict) or not fresh(watch.get("checkedAt"), now, 300):
        return "stale_monitor"
    coverage = watch.get("coverage")
    if coverage != "service+cli" and (queue or coverage != "service"):
        return "coverage_missing"
    if any(type(watch.get(k)) is not int or watch[k] != 0 for k in ("open", "pending")):
        return "alerts"
    return "ok"


def observe(host, manager, *, queue=False, idle=False):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host):
        return "invalid_host"
    try:
        result = subprocess.run(
            ["ssh", "-T", "-S", "none", "-oBatchMode=yes", "-oConnectTimeout=6", "-oStrictHostKeyChecking=yes",
             "-oForwardAgent=no", "-oClearAllForwardings=yes", "--", host, REMOTE],
            timeout=25, capture_output=True, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "unreachable"
    if result.returncode:
        return "unreachable" if result.returncode == 255 else "remote_check_failed"
    try:
        return assess(result.stdout.decode(), manager, dt.datetime.now(dt.timezone.utc), queue=queue, idle=idle)
    except (UnicodeError, ValueError, RecursionError):
        return "invalid_response"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="nome SSH já verificado")
    parser.add_argument("manager", help="ID esperado do gestor")
    parser.add_argument("--queue", action="store_true", help="exigir também vigilância da fila")
    parser.add_argument("--idle", action="store_true", help="exigir proteção da política mínima")
    reason = observe(**vars(parser.parse_args()))
    print(json.dumps({"ok": reason == "ok", "reason": reason}))
    return 0 if reason == "ok" else 3


if __name__ == "__main__":
    sys.exit(main())
