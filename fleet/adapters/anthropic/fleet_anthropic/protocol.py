"""Wire protocol with the Go coordinator: one JSON request on stdin, one JSON response on stdout."""

from dataclasses import dataclass, field
import json
import re

VERSION = 1
ACTIONS = ("preflight", "create", "lookup", "observe", "bootstrap", "verify", "wake", "recover", "destroy",
           "check_archive", "check_release", "check_bootstrap", "check_verify", "check_wake", "check_recover", "channel")
STATUSES = ("ok", "blocked", "failed", "uncertain")
MAX_REQUEST = 64 * 1024

REQUEST_KEYS = {"version", "action", "requestId", "name", "generation", "provider", "target",
                "externalId", "environmentId", "profile", "port", "channel"}
PROFILE_KEYS = {"tools", "agents", "revision", "agentHomeSync", "server", "desktop", "scope",
                "peers", "cpa", "transport", "os"}
LEVELS = ("required", "optional")

REASON = re.compile(r"[a-z][a-z0-9_]{0,47}")
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
KEY = re.compile(r"[a-z][a-z0-9-]{0,31}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}")
EXTERNAL_ID = re.compile(r"ant-[0-9a-f]{32}")
ENVIRONMENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
BOOT_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# Private channel (RC32). The cipher is RSA-3072 OAEP output, the key a DER SubjectPublicKeyInfo.
CHANNEL_KEYS = {"stage", "cipher", "digest"}
CHANNEL_STAGES = ("key", "open", "discard", "check")
CIPHER = re.compile(r"[A-Za-z0-9+/]{512}")
SHA256 = re.compile(r"[0-9a-f]{64}")
PUBLIC_KEY = re.compile(r"[A-Za-z0-9+/]{540,600}={0,2}")
NODE_KEY = re.compile(r"nodekey:[0-9a-f]{64}")
TAILNET_IP = re.compile(r"100\.(?:6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}")


class Stop(Exception):
    """Ends an action with a protocol status. The reason is a short code, never free text."""

    def __init__(self, status, reason):
        assert status in STATUSES and REASON.fullmatch(reason), (status, reason)
        super().__init__(reason)
        self.status = status
        self.reason = reason


class Refused(Stop):
    """The provider gave a documented refusal after the intent was recorded. Nothing was queued."""


def blocked(reason):
    raise Stop("blocked", reason)


def failed(reason):
    raise Stop("failed", reason)


def uncertain(reason):
    raise Stop("uncertain", reason)


def require(ok, status, reason):
    if not ok:
        raise Stop(status, reason)


@dataclass(frozen=True)
class Profile:
    tools: dict = field(default_factory=dict)
    agents: dict = field(default_factory=dict)
    revision: str = ""
    agentHomeSync: bool = False
    server: str = ""
    desktop: str = ""
    scope: str = ""
    peers: tuple = ()
    cpa: str = ""
    transport: str = ""
    os: str = ""

    def canonical(self):
        return {"tools": dict(sorted(self.tools.items())), "agents": dict(sorted(self.agents.items())),
                "revision": self.revision, "agentHomeSync": self.agentHomeSync, "server": self.server,
                "desktop": self.desktop, "scope": self.scope, "peers": list(self.peers), "cpa": self.cpa,
                "transport": self.transport, "os": self.os}


@dataclass(frozen=True)
class Request:
    action: str
    requestId: str
    name: str
    generation: int
    target: str = ""
    externalId: str = ""
    environmentId: str = ""
    profile: Profile = field(default_factory=Profile)
    port: int = 0
    channel: dict = field(default_factory=dict)

    def digest_fields(self):
        """Arguments that must not change for the same requestId."""
        return {"action": self.action, "name": self.name, "generation": self.generation,
                "target": self.target, "externalId": self.externalId,
                "environmentId": self.environmentId, "profile": self.profile.canonical(),
                "port": self.port, **({"channel": self.channel} if self.channel else {})}


def _string(value, pattern, *, empty=True):
    if not isinstance(value, str) or (value == "" and not empty):
        failed("invalid_request")
    if value and not pattern.fullmatch(value):
        failed("invalid_request")
    return value


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        failed("invalid_request")
    return value


def _levels(value):
    if not isinstance(value, dict) or len(value) > 64:
        failed("invalid_profile")
    out = {}
    for key, level in value.items():
        if not isinstance(key, str) or not KEY.fullmatch(key) or level not in LEVELS:
            failed("invalid_profile")
        out[key] = level
    return out


def _choice(value, choices):
    if value not in choices:
        failed("invalid_profile")
    return value


def parse_profile(raw):
    """Accept only the resolved data shape. Commands, scripts or unknown keys are refused."""
    if raw is None:
        return Profile()
    if not isinstance(raw, dict) or not set(raw) <= PROFILE_KEYS:
        failed("invalid_profile")
    word = lambda v: v if isinstance(v, str) and (v == "" or KEY.fullmatch(v)) else failed("invalid_profile")
    peers = raw.get("peers", [])
    if isinstance(peers, str):
        peers = [peers] if peers else []
    if not isinstance(peers, list) or len(peers) > 64:
        failed("invalid_profile")
    revision = raw.get("revision", "")
    if not isinstance(revision, str) or (revision and not TOKEN.fullmatch(revision)):
        failed("invalid_profile")
    sync = raw.get("agentHomeSync", False)
    if type(sync) is not bool:
        failed("invalid_profile")
    return Profile(
        tools=_levels(raw.get("tools", {})),
        agents=_levels(raw.get("agents", {})),
        revision=revision,
        agentHomeSync=sync,
        server=_choice(raw.get("server", ""), ("",) + LEVELS),
        desktop=_choice(raw.get("desktop", ""), ("",) + LEVELS),
        scope=word(raw.get("scope", "")),
        peers=tuple(word(p) or failed("invalid_profile") for p in peers),
        cpa=word(raw.get("cpa", "")),
        transport=word(raw.get("transport", "")),
        os=word(raw.get("os", "")),
    )


def parse_channel(raw, action):
    """Only the channel action carries these fields, and only in their closed shapes."""
    if action != "channel":
        if raw is not None:
            failed("invalid_request")
        return {}
    if not isinstance(raw, dict) or not set(raw) <= CHANNEL_KEYS or raw.get("stage") not in CHANNEL_STAGES:
        failed("invalid_request")
    if raw["stage"] == "open":
        if set(raw) != CHANNEL_KEYS:
            failed("invalid_request")
        _string(raw["cipher"], CIPHER, empty=False)
        _string(raw["digest"], SHA256, empty=False)
    elif set(raw) != {"stage"}:
        failed("invalid_request")
    return dict(raw)


def parse_request(data):
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_REQUEST:
        failed("invalid_request")
    try:
        raw = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        failed("invalid_json")
    if not isinstance(raw, dict) or not set(raw) <= REQUEST_KEYS:
        failed("invalid_request")
    if raw.get("version") != VERSION or type(raw.get("version")) is not int:
        failed("unsupported_version")
    if raw.get("action") not in ACTIONS:
        failed("unsupported_action")
    if raw.get("provider") != "anthropic":
        failed("wrong_provider")
    return Request(
        action=raw["action"],
        requestId=_string(raw.get("requestId"), REQUEST_ID, empty=False),
        name=_string(raw.get("name"), NAME, empty=False),
        generation=_int(raw.get("generation"), 1, 1_000_000),
        target=_string(raw.get("target", ""), TOKEN),
        externalId=_string(raw.get("externalId", ""), EXTERNAL_ID),
        environmentId=_string(raw.get("environmentId", ""), ENVIRONMENT_ID),
        profile=parse_profile(raw.get("profile")),
        port=_int(raw.get("port", 0), 0, 65535),
        channel=parse_channel(raw.get("channel"), raw["action"]),
    )


def response(status, reason, *, externalId="", environmentId="", bootId="", verified=False,
             publicKey="", nodeKey="", address=""):
    """Build the only object written to stdout. Every value is checked against a closed pattern."""
    assert status in STATUSES and REASON.fullmatch(reason)
    assert not externalId or EXTERNAL_ID.fullmatch(externalId)
    assert not environmentId or ENVIRONMENT_ID.fullmatch(environmentId)
    assert not bootId or BOOT_ID.fullmatch(bootId)
    out = {"version": VERSION, "status": status, "reason": reason}
    if externalId:
        out["externalId"] = externalId
    if environmentId:
        out["environmentId"] = environmentId
    if bootId:
        out["bootId"] = bootId
    if verified:
        assert status == "ok" and externalId and environmentId
        out["verified"] = True
    for key, value, pattern in (("publicKey", publicKey, PUBLIC_KEY), ("nodeKey", nodeKey, NODE_KEY),
                                ("address", address, TAILNET_IP)):
        if value:
            assert status == "ok" and pattern.fullmatch(value)
            out[key] = value
    return out
