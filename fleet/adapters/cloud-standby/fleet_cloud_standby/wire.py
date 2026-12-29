"""The provisioning wire of internal/control/protect.go (provisionRequest, provisionReply)."""

from .common import HEX64, NAME, REQUEST, Stop, strict_json

STAGES = ("create", "configure", "activate")
BASE = ("version", "action", "stage", "requestId", "target", "manager", "pair", "failoverSeconds", "epoch")
MAX_INPUT = 64 << 10


def _int(value, low, high):
    return type(value) is int and low <= value <= high


def parse(raw):
    """Exactly the fields protect.go marshals for each stage. Anything else is refused."""
    if len(raw) > MAX_INPUT:
        raise Stop("failed", "invalid_request")
    try:
        q = strict_json(raw)
    except ValueError:
        raise Stop("failed", "invalid_request")
    if not isinstance(q, dict):
        raise Stop("failed", "invalid_request")
    stage = q.get("stage")
    if stage not in STAGES:
        raise Stop("failed", "invalid_request")
    fields = set(BASE)
    if stage != "create":
        fields.add("bootId")
    if stage == "activate":
        fields.add("digest")
    ok = (
        set(q) == fields
        and q["version"] == 1 and type(q["version"]) is int
        and q["action"] in (stage, "lookup")
        and isinstance(q["requestId"], str) and REQUEST.fullmatch(q["requestId"])
        and all(isinstance(q[k], str) and NAME.fullmatch(q[k]) for k in ("target", "manager", "pair"))
        and _int(q["failoverSeconds"], 1, 86400)
        and _int(q["epoch"], 1, (1 << 64) - 1)
        and all(isinstance(q[k], str) and HEX64.fullmatch(q[k]) for k in ("bootId", "digest") if k in fields)
    )
    if not ok:
        raise Stop("failed", "invalid_request")
    return q


def core(q):
    """The request without the action: what must not change between the original and a lookup."""
    return {k: v for k, v in q.items() if k != "action"}


def reply(q, boot):
    """The only accepted reply. Digest and watching appear only for activation."""
    out = {"version": 1, "status": "ok", "stage": q["stage"], "requestId": q["requestId"],
           "manager": q["manager"], "pair": q["pair"], "bootId": boot}
    if q["stage"] == "activate":
        out["digest"] = q["digest"]
        out["watching"] = True
    return out


def fleet_accepts(q, raw):
    """Mirror of Engine.provision's checks, used by the tests and by --check."""
    try:
        a = strict_json(raw)
    except ValueError:
        return False
    allowed = {"version", "status", "stage", "requestId", "manager", "pair", "bootId", "digest", "watching"}
    if not isinstance(a, dict) or not set(a) <= allowed:
        return False
    return (a.get("version") == 1 and a.get("status") == "ok" and a.get("requestId") == q["requestId"]
            and a.get("stage") == q["stage"] and a.get("manager") == q["manager"] and a.get("pair") == q["pair"]
            and isinstance(a.get("bootId"), str) and bool(HEX64.fullmatch(a["bootId"]))
            and (q.get("bootId", "") == "" or q["bootId"] == a["bootId"])
            and a.get("digest", "") == q.get("digest", "")
            and a.get("watching", False) == (q["stage"] == "activate"))
