"""Operator configuration. Private, outside the checkout, inside HOME. Never contains secrets."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat

from . import bun
from .protocol import TOKEN, blocked

CHECKOUT = Path(__file__).resolve().parents[3]
ENV_PATH = "FLEET_ANTHROPIC_CONFIG"
DEFAULT_PATH = ".config/fleet/anthropic.json"
DEFAULT_STATE = ".local/state/fleet/anthropic"
# Visible labels in Claude and Chrome. Quotes and control characters would break snapshot matching.
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._@+'()-]{0,63}")
TOP_KEYS = {"version", "mac", "chromeProfile", "macChromeMcp", "stateDir", "t3Version", "targets"}
TARGET_KEYS = {"operatorAccount", "environment", "model", "image", "firstTask", "bunProject", "channel", "cli"}
CLI_KEYS = {"path", "version", "configDir", "account", "organization", "replies"}
# Evidence from the runners of a self-hosted environment. Ports on this machine only.
CLI_OPTIONAL = {"create", "routine", "receiver", "runners", "machines", "delivery"}
CREATE_KEYS = {"environmentId", "checkout", "origin", "ref"}
# Containers that this host starts for the environment (hosting.py). Bounds are inclusive.
MACHINES_KEYS = {"engine", "image", "limit", "maxMinutes", "memoryMiB", "cpus"}
MACHINES_BOUNDS = {"limit": (1, 32), "maxMinutes": (10, 1440), "memoryMiB": (512, 262144), "cpus": (1, 64)}
PINNED_IMAGE = re.compile(r"(?:[a-z0-9][a-z0-9._:/-]{0,200}@)?sha256:[0-9a-f]{64}")
NETWORK = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
CHANNEL_KEYS = {"rpcPort", "catalogPort", "tailscale", "tailscaled", "archive"}
# Only an official static Tailscale release, pinned by the operator, may be downloaded by the VM.
ARCHIVE_URL = re.compile(r"https://pkgs\.tailscale\.com/stable/tailscale_[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}_"
                         r"(?:amd64|arm64)\.tgz")
IMAGE_KEYS = {"fleetPath", "fleetSha256", "profileDigest"}
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
# The pre-installed Fleet CLI, as written by scripts/images. Only a fixed absolute path is accepted.
FLEET_PATH = re.compile(r"(?:/[A-Za-z0-9_][A-Za-z0-9._-]{0,63}){1,8}")
BINARY_PATH = re.compile(r"(?:/[A-Za-z0-9_][A-Za-z0-9._-]{0,63}){1,16}")
SHA256 = re.compile(r"[0-9a-f]{64}")
PROFILE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# Official client. It refuses Anthropic-hosted env_ IDs outside an interactive terminal.
EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
POOL_ID = re.compile(r"ccpool_[A-Za-z0-9_-]{4,80}")
ORIGIN = re.compile(r"(?:https://[A-Za-z0-9.-]+/|git@[A-Za-z0-9.-]+:)[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# A saved routine of the account (routine.py), on any plan. The token file never leaves this machine.
ROUTINE_KEYS = {"id", "tokenFile"}
ROUTINE_ID = re.compile(r"trig_[A-Za-z0-9]{8,64}")
# Where a hosted session posts its signed results (delivery.py). Always HTTPS, never a path or a login.
DELIVERY_KEYS = {"url", "port"}
DELIVERY_URL = re.compile(r"https://[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::[1-9][0-9]{1,4})?")
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")


@dataclass(frozen=True)
class Image:
    """What the cloud environment must already contain. Checked in the VM, never installed."""
    fleetPath: str
    fleetSha256: str
    profileDigest: str
    launcherSha256: str = ""
    installerSha256: str = ""

    def params(self):
        pins = [self.launcherSha256, self.installerSha256] if self.launcherSha256 else []
        return [self.fleetPath, self.fleetSha256, self.profileDigest, *pins]


@dataclass(frozen=True)
class Channel:
    """The VM side of the private channel (RC32). Binaries are verified in the VM, never trusted by name.

    Without `archive`, `tailscale` and `tailscaled` are absolute paths in the image. With it, they are
    the members of that pinned release, and only their SHA-256 is given.
    """
    rpcPort: int
    catalogPort: int
    tailscale: tuple
    tailscaled: tuple
    archive: tuple = ()

    def params(self):
        return {"rpc": self.rpcPort, "catalog": self.catalogPort,
                "bins": [["tailscale", *self.tailscale], ["tailscaled", *self.tailscaled]],
                "archive": list(self.archive)}


@dataclass(frozen=True)
class BunProject:
    """The only local folder that bun-test-v1 may send, and the content the operator approved."""
    path: str
    sha256: str


@dataclass(frozen=True)
class CliCreate:
    """The self-hosted environment and the repository of new sessions."""
    environmentId: str
    checkout: Path
    origin: str
    ref: str


@dataclass(frozen=True)
class Routine:
    """A routine with an API trigger, created by a person. It fixes the environment and repository."""
    id: str
    tokenFile: Path


@dataclass(frozen=True)
class Delivery:
    """The operator's public HTTPS address and the port on 127.0.0.1 where its proxy ends."""
    url: str
    port: int
    presence: bool = False


@dataclass(frozen=True)
class Machines:
    """The container engine of this host and the limits of each session's container."""
    engine: Path
    image: str
    limit: int
    maxMinutes: int
    memoryMiB: int
    cpus: int
    network: str = ""


@dataclass(frozen=True)
class Cli:
    """The official client and the account it must be signed in to. A target with it never uses Chrome."""
    path: Path
    version: str
    configDir: Path
    account: str
    organization: str
    replies: Path
    home: Path
    create: CliCreate | None = None
    receiver: int = 0
    runners: tuple = ()
    machines: Machines | None = None
    routine: Routine | None = None
    delivery: Delivery | None = None

    @property
    def hosted(self):
        """Sessions run on Anthropic's machines, so nothing here can read their results. They come from the
        session itself, with `delivery`, or from a person."""
        return self.create is None


@dataclass(frozen=True)
class Target:
    operatorAccount: str
    environment: str
    model: str
    image: Image | None = None
    firstTask: str = ""
    bunProject: BunProject | None = None
    channel: Channel | None = None
    cli: Cli | None = None


@dataclass(frozen=True)
class Config:
    targets: dict
    mac: str = "mac"
    chromeProfile: str = "Main"
    macChromeMcp: Path = Path("~/.local/bin/mac-chrome-mcp")
    stateDir: Path = Path("~") / DEFAULT_STATE
    t3Version: str = ""

    def target(self, name):
        found = self.targets.get(name or "default")
        if found is None:
            blocked("target_unknown")
        return found


def _private_path(value, home, *, must_exist):
    value = str(value)
    path = home / value[2:] if value.startswith("~/") else Path(value)
    if not path.is_absolute():
        path = home / path
    path = path.resolve(strict=False)
    if not path.is_relative_to(home) or path.is_relative_to(CHECKOUT):
        blocked("config_not_private")
    if must_exist and not path.exists():
        blocked("config_missing")
    return path


def _owned(path, *, directory=False):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        blocked("config_insecure")
    if directory != stat.S_ISDIR(info.st_mode):
        blocked("config_insecure")


def _label(value, default=None):
    value = default if value is None else value
    if not isinstance(value, str) or not LABEL.fullmatch(value):
        blocked("config_invalid")
    return value


def _image(raw):
    if raw is None:
        return None
    first_use = {"launcherSha256", "installerSha256"}
    if not isinstance(raw, dict) or set(raw) not in (IMAGE_KEYS, IMAGE_KEYS | first_use):
        blocked("config_invalid")
    path, sha, profile = raw["fleetPath"], raw["fleetSha256"], raw["profileDigest"]
    if not (isinstance(path, str) and FLEET_PATH.fullmatch(path) and ".." not in path.split("/")
            and isinstance(sha, str) and SHA256.fullmatch(sha)
            and isinstance(profile, str) and PROFILE_DIGEST.fullmatch(profile)):
        blocked("config_invalid")
    if "launcherSha256" in raw and (path != "/usr/local/bin/fleet" or any(
            not isinstance(raw[k], str) or not SHA256.fullmatch(raw[k]) for k in first_use)):
        blocked("config_invalid")
    return Image(**raw)


def _first_task(item):
    """A closed list. bunProject exists exactly when the task needs it. The folder is not read here."""
    task, raw = item.get("firstTask", ""), item.get("bunProject")
    if "firstTask" in item and (task not in ("git-roundtrip-v1", bun.TASK) or not item.get("image")):
        blocked("config_invalid")
    if (task == bun.TASK) != ("bunProject" in item):
        blocked("config_invalid")
    if task != bun.TASK:
        return task, None
    if not isinstance(raw, dict) or set(raw) != {"path", "sha256"}:
        blocked("config_invalid")
    path, sha = raw["path"], raw["sha256"]
    if not (isinstance(path, str) and os.path.isabs(path) and os.path.normpath(path) == path and path.isprintable()
            and len(path) <= 1024 and isinstance(sha, str) and SHA256.fullmatch(sha)):
        blocked("config_invalid")
    return task, BunProject(path, sha)


def _port(value):
    if type(value) is not int or not 1024 <= value <= 65535:
        blocked("config_invalid")
    return value


def _channel(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict) or not {"rpcPort", "catalogPort", "tailscale", "tailscaled"} <= set(raw) \
            or not set(raw) <= CHANNEL_KEYS:
        blocked("config_invalid")
    archive = raw.get("archive")
    if archive is not None:
        if not (isinstance(archive, dict) and set(archive) == {"url", "sha256"}
                and isinstance(archive["url"], str) and ARCHIVE_URL.fullmatch(archive["url"])
                and isinstance(archive["sha256"], str) and SHA256.fullmatch(archive["sha256"])):
            blocked("config_invalid")
    bins = []
    for name in ("tailscale", "tailscaled"):
        item = raw[name]
        keys = {"sha256"} if archive else {"path", "sha256"}
        if not isinstance(item, dict) or set(item) != keys or not isinstance(item["sha256"], str) \
                or not SHA256.fullmatch(item["sha256"]):
            blocked("config_invalid")
        path = item.get("path", "")
        if not archive and not (isinstance(path, str) and BINARY_PATH.fullmatch(path)
                                and ".." not in path.split("/")):
            blocked("config_invalid")
        bins.append((path, item["sha256"]))
    rpc, catalog = _port(raw["rpcPort"]), _port(raw["catalogPort"])
    if rpc == catalog:
        blocked("config_invalid")
    return Channel(rpcPort=rpc, catalogPort=catalog, tailscale=bins[0], tailscaled=bins[1],
                   archive=(archive["url"], archive["sha256"]) if archive else ())


def _match(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        blocked("config_invalid")
    return value


def _folder(value, home):
    if not isinstance(value, str) or not value.startswith(("~/", "/")):
        blocked("config_invalid")
    return _private_path(value, home, must_exist=False)


def _machines(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict) or not MACHINES_KEYS <= set(raw) or not set(raw) <= MACHINES_KEYS | {"network"} \
            or any(type(raw[k]) is not int or not low <= raw[k] <= high for k, (low, high) in MACHINES_BOUNDS.items()):
        blocked("config_invalid")
    engine = raw["engine"]
    if not isinstance(engine, str) or not os.path.isabs(engine) or os.path.normpath(engine) != engine:
        blocked("config_invalid")
    # The host's network would open the receiver, the health port and every local service to a session.
    network = _match(raw["network"], NETWORK) if "network" in raw else ""
    if network == "host":
        blocked("config_invalid")
    return Machines(engine=Path(engine), image=_match(raw["image"], PINNED_IMAGE), network=network,
                    **{k: raw[k] for k in MACHINES_BOUNDS})


def _cli(item, home):
    """Values only. The client, the login and the folders are checked before each send."""
    raw = item.get("cli")
    if "cli" not in item:
        return None
    if not isinstance(raw, dict) or not CLI_KEYS <= set(raw) or not set(raw) <= CLI_KEYS | CLI_OPTIONAL:
        blocked("config_invalid")
    path = raw["path"]
    if not isinstance(path, str) or not path.startswith(("~/", "/")):
        blocked("config_invalid")
    new = None
    if "create" in raw:
        spec = raw["create"]
        # The model label belongs to the Chrome route and has no proven effect on a session created here.
        if not isinstance(spec, dict) or set(spec) != CREATE_KEYS or "model" in item:
            blocked("config_invalid")
        ref = _match(spec["ref"], REF)
        if ".." in ref or "//" in ref or ref.endswith(("/", ".lock")):
            blocked("config_invalid")
        new = CliCreate(_match(spec["environmentId"], POOL_ID), _folder(spec["checkout"], home),
                        _match(spec["origin"], ORIGIN), ref)
    routine = None
    if "routine" in raw:
        spec = raw["routine"]
        if new or not isinstance(spec, dict) or set(spec) != ROUTINE_KEYS:
            blocked("config_invalid")
        routine = Routine(_match(spec["id"], ROUTINE_ID), _folder(spec["tokenFile"], home))
    delivery = None
    if "delivery" in raw:
        spec = raw["delivery"]
        # A self-hosted environment has the stronger evidence of its own signed tokens.
        if (new or not isinstance(spec, dict) or set(spec) not in (DELIVERY_KEYS, DELIVERY_KEYS | {"presence"})
                or type(spec.get("presence", False)) is not bool):
            blocked("config_invalid")
        delivery = Delivery(_match(spec["url"], DELIVERY_URL), _port(spec["port"]), spec.get("presence", False))
    runners = raw.get("runners", [])
    # Both identify sessions by the environment, so neither exists without one.
    if (not isinstance(runners, list) or len(runners) > 16 or "runners" in raw and not runners
            or new is None and {"receiver", "runners"} & set(raw)
            # Without the receiver nothing would say on which machine each turn ran.
            or "machines" in raw and "receiver" not in raw):
        blocked("config_invalid")
    folder, daily = _folder(raw["configDir"], home), (home / ".claude").resolve()
    # The operator's daily login, by whatever name it is reached, never belongs to the laboratory.
    if folder == daily or daily in folder.parents or folder in daily.parents:
        blocked("cli_config_shared")
    return Cli(path=(home / path[2:] if path.startswith("~/") else Path(path)).resolve(strict=False),
               version=_match(raw["version"], VERSION), configDir=folder,
               account=_match(raw["account"], EMAIL), organization=_match(raw["organization"], UUID),
               replies=_folder(raw["replies"], home), home=home, create=new,
               receiver=_port(raw["receiver"]) if "receiver" in raw else 0,
               runners=tuple(_port(p) for p in runners), machines=_machines(raw.get("machines")),
               routine=routine, delivery=delivery)


def _ui_label(item, key):
    """The Chrome labels are optional, but never invalid, in a target that uses the official client."""
    return "" if "cli" in item and key not in item else _label(item.get(key, ""))


def load(environ=None, home=None):
    environ = os.environ if environ is None else environ
    home = Path(home or Path.home()).resolve()
    path = _private_path(environ.get(ENV_PATH) or home / DEFAULT_PATH, home, must_exist=True)
    _owned(path)
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        blocked("config_invalid")
    return parse(raw, home, environ)


def parse(raw, home, environ):
    """Validate a previously read configuration without reopening its pathname."""
    if not isinstance(raw, dict) or raw.get("version") != 1 or not set(raw) <= TOP_KEYS:
        blocked("config_invalid")
    targets = raw.get("targets")
    if not isinstance(targets, dict) or not targets:
        blocked("config_invalid")
    # The strict entry point refuses a file in which any target could still open Chrome.
    if environ.get("FLEET_CLI_ONLY") == "1" and not all(isinstance(t, dict) and "cli" in t for t in targets.values()):
        blocked("cli_target_required")
    parsed = {}
    for name, item in targets.items():
        if not isinstance(name, str) or not TOKEN.fullmatch(name) or not isinstance(item, dict) \
                or not set(item) <= TARGET_KEYS:
            blocked("config_invalid")
        task, project = _first_task(item)
        parsed[name] = Target(firstTask=task, bunProject=project,
                              operatorAccount=_ui_label(item, "operatorAccount"),
                              environment=_ui_label(item, "environment"),
                              model=_label(item.get("model"), "Haiku 5.5"),
                              image=_image(item.get("image")),
                              channel=_channel(item.get("channel")),
                              cli=_cli(item, home))
    if environ.get("FLEET_CLI_ONLY") == "1" and any(t.cli is None for t in parsed.values()):
        blocked("cli_target_required")
    version = raw.get("t3Version", "")
    if not isinstance(version, str) or (version and not VERSION.fullmatch(version)):
        blocked("config_invalid")
    mcp = raw.get("macChromeMcp", "~/.local/bin/mac-chrome-mcp")
    state = raw.get("stateDir", "~/" + DEFAULT_STATE)
    if not isinstance(mcp, str) or not isinstance(state, str):
        blocked("config_invalid")
    mcp_path = home / mcp[2:] if mcp.startswith("~/") else Path(mcp)
    if not mcp_path.is_absolute():
        blocked("config_invalid")
    return Config(targets=parsed, mac=_label(raw.get("mac"), "mac"),
                  chromeProfile=_label(raw.get("chromeProfile"), "Main"),
                  macChromeMcp=mcp_path,
                  stateDir=_private_path(state, home, must_exist=False),
                  t3Version=version)
