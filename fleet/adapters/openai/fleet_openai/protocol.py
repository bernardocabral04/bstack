"""Versioned stdin/stdout contract shared with the Go coordinator."""
import json
import re

ACTIONS = ("preflight", "create", "lookup", "observe", "bootstrap", "verify", "wake", "recover", "check_recovery", "destroy", "check_archive",
           "cancel", "capabilities", "check_bootstrap", "check_attachment", "continue_bootstrap")
STATUSES = ("ok", "blocked", "failed", "uncertain")
REQUEST_KEYS = {"version", "action", "requestId", "name", "generation", "provider", "target",
                "externalId", "environmentId", "profile", "port"}
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TARGET = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
# The Codex task UUID. Opaque, stable and usable only with the operator's signed-in account.
EXTERNAL_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# T3 writes this into userdata/environment-id. Keep the accepted alphabet narrow.
ENVIRONMENT_ID = re.compile(r"[A-Za-z0-9_-]{8,128}")
REASON = re.compile(r"[a-z][a-z0-9_]{0,47}")
BOOT_ID = re.compile(r"[0-9a-f]{64}")
REFERENCE = re.compile(r"(acct|proj)-[0-9a-f]{24}")
LEVEL = re.compile(r"[a-z]{4,16}")
MAX_INPUT = 64 * 1024
# Selects one approved read-only operation. Only a launcher that asks for this field accepts it.
GIT_OBJECT = re.compile("(?!0{40})[0-9a-f]{40}")
REVISION_TASK = {"operation": re.compile("git-revision-v1"), "project": NAME, "revision": GIT_OBJECT}


class Outcome(Exception):
    """Ends an action with a contract status. The reason never carries free text."""

    def __init__(self, status, reason, **fields):
        assert status in STATUSES and REASON.fullmatch(reason), (status, reason)
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.fields = fields


def blocked(reason, **fields):
    return Outcome("blocked", reason, **fields)


def require_emitter(emitter):
    """No ordinary launcher currently has evidence sufficient to issue a Cloud turn."""
    if emitter is None:
        raise blocked("provider_turn_unconfirmed")
    return emitter


def failed(reason, **fields):
    return Outcome("failed", reason, **fields)


def uncertain(reason, **fields):
    return Outcome("uncertain", reason, **fields)


def revision_task(value):
    return (isinstance(value, dict) and set(value) == set(REVISION_TASK)
            and all(isinstance(value[k], str) and p.fullmatch(value[k]) for k, p in REVISION_TASK.items()))


def parse(raw, *, task=False):
    """Return a validated request dict, or raise a failed Outcome."""
    if len(raw) > MAX_INPUT:
        raise failed("request_too_large")
    try:
        req = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise failed("invalid_json") from None
    if not isinstance(req, dict):
        raise failed("invalid_request")
    unknown = set(req) - REQUEST_KEYS - ({"task"} if task else set())
    if unknown:
        raise failed("unknown_field")
    if req.get("version") != 1:
        raise failed("unsupported_version")
    if req.get("provider") != "openai":
        raise failed("wrong_provider")
    action = req.get("action")
    if task and action == "continue_wait" and "task" not in req:
        raise failed("request_conflict")
    if action not in ACTIONS and not (task and action == "continue_wait"):
        raise failed("unknown_action")
    out = {"action": action}
    for key, pattern, required in [
        ("requestId", REQUEST_ID, True),
        ("name", NAME, True),
        ("target", TARGET, False),
        ("externalId", EXTERNAL_ID, False),
        ("environmentId", ENVIRONMENT_ID, False),
    ]:
        value = req.get(key, "")
        if not isinstance(value, str):
            raise failed("invalid_" + snake(key))
        if value and not pattern.fullmatch(value):
            raise failed("invalid_" + snake(key))
        if required and not value:
            raise failed("missing_" + snake(key))
        out[key] = value
    generation = req.get("generation")
    if type(generation) is not int or not 1 <= generation <= 2**31:
        raise failed("invalid_generation")
    out["generation"] = generation
    port = req.get("port", 0)
    if type(port) is not int or not (port == 0 or 1024 <= port <= 65535):
        raise failed("invalid_port")
    out["port"] = port
    profile = req.get("profile", {})
    if not isinstance(profile, dict):
        raise failed("invalid_profile")
    out["profile"] = profile
    if "task" in req:
        if not revision_task(req["task"]):
            raise failed("invalid_task")
        out["task"] = req["task"]
    if action in ("observe", "bootstrap", "check_bootstrap", "check_attachment", "continue_bootstrap", "continue_wait", "verify", "wake", "recover",
                  "check_recovery", "destroy", "check_archive", "cancel") and not out["externalId"]:
        raise failed("missing_external_id")
    if action in ("preflight", "capabilities") and (out["externalId"] or out["environmentId"]):
        raise failed("invalid_request")
    if action in ("create", "preflight") and not port:
        raise failed("missing_port")
    if action == "verify" and not out["environmentId"]:
        raise failed("missing_environment_id")
    return out


def snake(name):
    return re.sub(r"(?<!^)([A-Z])", r"_\1", name).lower()


def response(status, reason="", **fields):
    """Serialize one response. Only contract fields with values survive."""
    assert status in STATUSES
    doc = {"version": 1, "status": status}
    if reason:
        assert REASON.fullmatch(reason)
        doc["reason"] = reason
    checks = {"externalId": EXTERNAL_ID, "environmentId": ENVIRONMENT_ID, "bootId": BOOT_ID}
    for key, pattern in checks.items():
        value = fields.get(key)
        if value:
            assert pattern.fullmatch(value), key
            doc[key] = value
    verified = fields.get("verified", False)
    assert isinstance(verified, bool)
    # `verified` means ready from the adapter's side. Only an ok verify may assert it.
    assert not verified or (status == "ok" and doc.get("externalId") and doc.get("environmentId"))
    if verified:
        doc["verified"] = True
    if fields.get("probeId"):
        if (status, reason) in (("uncertain", "attachment_unconfirmed"), ("uncertain", "turn_unfinished"),
                               ("ok", "terminal_armed")):
            assert doc.get("externalId") and not doc.get("environmentId") and not doc.get("bootId")
            assert re.fullmatch(r"ardia-[a-f0-9]{64}", fields["probeId"])
        else:
            assert status == "ok" and reason == "prepared" and all(doc.get(k) for k in checks)
        assert not verified
        assert REQUEST_ID.fullmatch(fields["probeId"])
        doc["probeId"] = fields["probeId"]
    # Only the `capabilities` action has these. The other answers keep the coordinator's exact fields.
    for key in ("accountRef", "projectRef"):
        if fields.get(key):
            assert REFERENCE.fullmatch(fields[key]), key
            doc[key] = fields[key]
    if fields.get("capabilities"):
        assert all(re.fullmatch(r"[a-zA-Z]{1,32}", k) and LEVEL.fullmatch(v) for k, v in fields["capabilities"].items())
        doc["capabilities"] = fields["capabilities"]
    return json.dumps(doc, separators=(",", ":"))
