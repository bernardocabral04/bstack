"""Calls the pinned fleet-anthropic or fleet-openai executable. Their journals deduplicate by requestId."""

import json
import os
import re
import subprocess as sp

from .common import FLEET_ENV_PATH, HEX64, REASON, UUID, Stop, strict_json

EXTERNAL = {"anthropic": r"ant-[0-9a-f]{32}", "openai": UUID.pattern}
BOOT = {"anthropic": UUID, "openai": HEX64}
STATUSES = ("ok", "blocked", "failed", "uncertain")


def request(plan, action, request_id, external=""):
    return {"version": 1, "action": action, "requestId": request_id, "name": plan.name,
            "generation": plan.generation, "provider": plan.provider, "target": plan.provider_target,
            "externalId": external, "environmentId": "", "profile": plan.profile, "port": plan.port}


def call(plan, action, request_id, *, external="", timeout=240, runner=sp.run):
    """One call. A missing or malformed document is `uncertain`: the adapter may have acted."""
    path = plan.adapter_path()
    raw = json.dumps(request(plan, action, request_id, external)).encode()
    env = {"HOME": os.environ.get("HOME", ""), "PATH": FLEET_ENV_PATH, "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        done = runner([path], input=raw, stdout=sp.PIPE, stderr=sp.DEVNULL, env=env,
                      cwd=os.path.dirname(path), timeout=max(1, timeout))
    except sp.TimeoutExpired:
        raise Stop("uncertain", "provider_timeout")
    except OSError:
        raise Stop("blocked", "provider_unavailable")
    try:
        r = strict_json(done.stdout[: 64 << 10])
    except ValueError:
        raise Stop("uncertain", "provider_receipt_invalid")
    allowed = {"version", "status", "reason", "externalId", "environmentId", "bootId", "verified", "expiresAt"}
    ok = (isinstance(r, dict) and set(r) <= allowed and r.get("version") == 1 and r.get("status") in STATUSES
          and isinstance(r.get("reason", ""), str) and (not r.get("reason") or REASON.fullmatch(r["reason"]))
          and (not r.get("externalId") or re.fullmatch(EXTERNAL[plan.provider], str(r["externalId"])))
          and (not r.get("bootId") or BOOT[plan.provider].fullmatch(str(r["bootId"]))))
    if not ok or (done.returncode != 0 and r.get("status") == "ok"):
        raise Stop("uncertain", "provider_receipt_invalid")
    return r
