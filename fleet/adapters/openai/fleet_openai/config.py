"""Operator-private configuration, kept outside any checkout."""
import json
import os
import re
import stat
from pathlib import Path

from . import cloudcli, tasks
from .protocol import TARGET, blocked

CONFIG_KEYS = {"version", "operator", "chromeProfile", "mac", "chromeMcp", "defaultTarget", "targets", "modelLabel", "codex"}
TARGET_KEYS = {"environment", "t3Path", "t3Version"}
# A target that opts in to the official CLI instead of the operator's Chrome.
CLIENT_KEYS = {"client", "envId", "workspace"}
# How long one client may hold a turn before it is interrupted, in seconds.
TURN_LIMIT = (300, 1800, 7200)
# The catalog of the CLI names a saved environment as OWNER~asenvcfg_…. The owner part is optional here.
ENV_ID = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_-]{0,63}~(?=asenvcfg_[A-Za-z0-9_-]))?[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{7,63}")
USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,127}")
# The CLI's own name for the shared default environment. It never identifies the private one.
DEFAULT_ENV_IDS = {"asenvcfg_base"}
# Earlier cloud trials. The adapter never runs in their environment or with their tooling.
LAB_ENVIRONMENTS = {"codex-cloud-lifetime-lab"}
LAB_MARKERS = (".lab-tools", "t3-mesh", "p02")
# A Fleet CLI preinstalled in the private Codex image. All three keys or none.
CLI_KEYS = ("fleetPath", "fleetSha256", "fleetProfile")
HEX64 = re.compile(r"[0-9a-f]{64}")
PROFILE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,79}")
PATH = re.compile(r"/[A-Za-z0-9._/-]{1,255}")
REPO = Path(__file__).resolve().parents[3]


def home():
    return Path(os.environ.get("HOME") or Path.home())


def config_path():
    base = os.environ.get("XDG_CONFIG_HOME") or str(home() / ".config")
    return Path(os.environ.get("FLEET_OPENAI_CONFIG") or Path(base) / "fleet" / "openai.json")


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or str(home() / ".local" / "state")
    return Path(base) / "fleet" / "openai"


def private_location(path):
    """True for a path in HOME that is not inside a Git checkout, including this one."""
    path = Path(path).expanduser().resolve()
    root = home().resolve()
    if root not in path.parents or path == REPO or REPO in path.parents:
        return False
    return not any((parent / ".git").exists() for parent in path.parents if parent != root and root in parent.parents)


def load(path=None):
    path = Path(path or config_path()).expanduser()
    if not private_location(path):
        raise blocked("config_location")
    try:
        info = path.stat()
        raw = path.read_text()
    except FileNotFoundError:
        raise blocked("config_missing") from None
    except OSError:
        raise blocked("config_unreadable") from None
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or info.st_uid != os.getuid():
        raise blocked("config_insecure")
    try:
        cfg = json.loads(raw)
    except ValueError:
        raise blocked("config_invalid") from None
    return validate(cfg)


def validate(cfg):
    if not isinstance(cfg, dict) or set(cfg) - CONFIG_KEYS or cfg.get("version") != 1:
        raise blocked("config_invalid")
    out = {
        "operator": cfg.get("operator"),
        "chromeProfile": cfg.get("chromeProfile", "Main"),
        "mac": cfg.get("mac", "mac"),
        "chromeMcp": cfg.get("chromeMcp", "~/.local/bin/mac-chrome-mcp"),
        "defaultTarget": cfg.get("defaultTarget", ""),
    }
    if "modelLabel" in cfg:
        label = cfg["modelLabel"]
        if not isinstance(label, str) or not re.fullmatch(r"GPT-[0-9.]+ [A-Za-z]+ (Low|Medium|High|Extra High)", label):
            raise blocked("config_invalid")
        out["modelLabel"] = label
    targets = cfg.get("targets")
    if not isinstance(targets, dict) or not targets or not all(isinstance(t, dict) for t in targets.values()):
        raise blocked("config_invalid")
    with_cli = [t for t in targets.values() if "client" in t]
    if os.environ.get("FLEET_CLI_ONLY") == "1" and len(with_cli) != len(targets):
        raise blocked("cli_target_required")
    if with_cli or "codex" in cfg:
        out["codex"] = codex(cfg.get("codex"))
        # Without a home of its own the client would find the operator's daily login. Never send with it,
        # nor ask whose it is, because that may renew the credential.
        daily = os.environ.get("CODEX_HOME") or (home() / ".codex").exists()
        if with_cli and not out["codex"].get("home") and (daily or any("user" in t for t in with_cli)):
            raise blocked("codex_home_required")
    labels = ("operator", "chromeProfile", "mac")
    if (len(with_cli) == len(targets) and out["operator"] is None
            and not any("toolEnvironment" in t for t in with_cli)):
        labels = labels[1:]  # Nothing here can open Chrome.
    for key in labels:
        if not isinstance(out[key], str) or not LABEL.fullmatch(out[key]):
            raise blocked("config_invalid")
    mcp = out["chromeMcp"]
    if not isinstance(mcp, str) or not PATH.fullmatch(str(Path(mcp).expanduser())):
        raise blocked("config_invalid")
    out["chromeMcp"] = str(Path(mcp).expanduser())
    out["targets"] = {}
    for key, t in targets.items():
        client, turn = None, {}
        if "client" in t:
            client, turn, t = cloud_client(t)
        if not TARGET.fullmatch(key) or not isinstance(t, dict) or set(t) - {"fetchT3", "archiveTask", "sampleHTTP", "preserveState", "resumeInterrupted", "firstTask", *CLI_KEYS} != TARGET_KEYS:
            raise blocked("config_invalid")
        env, t3, version = t["environment"], t["t3Path"], t["t3Version"]
        if not (isinstance(env, str) and (client or LABEL.fullmatch(env)) and isinstance(t3, str)
                and PATH.fullmatch(t3) and ".." not in t3 and isinstance(version, str)
                and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)):
            raise blocked("config_invalid")
        if env.lower() in LAB_ENVIRONMENTS or any(m in t3.lower() for m in LAB_MARKERS):
            raise blocked("lab_environment")
        fetch = t.get("fetchT3", False)
        archive = t.get("archiveTask", False)
        sample = t.get("sampleHTTP", False)
        keep = t.get("preserveState", False)
        resume = t.get("resumeInterrupted", False)
        if type(resume) is not bool or resume and not keep:
            raise blocked("config_invalid")
        if type(keep) is not bool or keep and (sample or not (archive or client) or version != "0.1.16"):
            raise blocked("config_invalid")
        if type(sample) is not bool:
            raise blocked("config_invalid")
        first = t.get("firstTask")
        # Only the ephemeral preparation runs a first task. Absent means no change.
        if first is not None and (first not in tasks.TASKS or keep):
            raise blocked("config_invalid")
        if type(archive) is not bool or type(fetch) is not bool or fetch and version != "0.1.16":
            raise blocked("config_invalid")
        out["targets"][key] = {"environment": env, "t3Path": t3, "t3Version": version, "fetchT3": fetch,
                                 "archiveTask": archive, "sampleHTTP": sample, "preserveState": keep, "resumeInterrupted": resume,
                                 "cli": cli(t), "firstTask": first}
        if client:
            out["targets"][key].update(turn, client=client)
    if out["defaultTarget"] and out["defaultTarget"] not in out["targets"]:
        raise blocked("config_invalid")
    return out


def codex(value):
    """The operator's Codex CLI, by absolute path and exact version, and the home with its own login."""
    if not isinstance(value, dict) or set(value) - {"home"} != {"path", "version"}:
        raise blocked("config_invalid")
    path, version = value["path"], value["version"]
    if not (isinstance(path, str) and isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)):
        raise blocked("config_invalid")
    path = str(Path(path).expanduser())
    if not PATH.fullmatch(path) or ".." in path:
        raise blocked("config_invalid")
    out = {"path": path, "version": version}
    if "home" in value:
        out["home"] = codex_home(value["home"])
    return out


def codex_home(value):
    """A private directory for one Codex login. Refuses ~/.codex, by whatever name it is reached."""
    if not isinstance(value, str) or not PATH.fullmatch(str(Path(value).expanduser())) or ".." in value:
        raise blocked("config_invalid")
    path = Path(value).expanduser().resolve()
    daily = (home() / ".codex").resolve()
    if path == daily or daily in path.parents or path in daily.parents:
        raise blocked("codex_home_shared")
    if not private_location(path):
        raise blocked("codex_home_location")
    try:
        info = path.stat()
    except OSError:
        raise blocked("codex_home_missing") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise blocked("codex_home_insecure")
    return str(path)


def cloud_client(t):
    """Split a CLI target into its client pin, its turn options and the fields shared with Chrome targets.

    The options stay out of the pin, so changing them does not disown a task that was already sent."""
    if (not CLIENT_KEYS <= set(t) or "environment" in t or t["client"] != cloudcli.NAME
            or not isinstance(t["envId"], str) or not ENV_ID.fullmatch(t["envId"])
            or t["envId"].rpartition("~")[2] in DEFAULT_ENV_IDS
            or not isinstance(t["workspace"], str) or not WORKSPACE.fullmatch(t["workspace"])
            or "user" in t and not (isinstance(t["user"], str) and USER.fullmatch(t["user"]))):
        raise blocked("config_invalid")
    low, default, high = TURN_LIMIT
    limit, again = t.get("turnLimit", default), t.get("recoverTurn", False)
    if type(limit) is not int or not low <= limit <= high or type(again) is not bool:
        raise blocked("config_invalid")
    turn = {"turnLimit": limit, "recoverTurn": again}
    if "toolEnvironment" in t:
        # Sending stays on the CLI. This target also requires the browser
        # for independent readings and one explicitly authorised archive.
        if os.environ.get("FLEET_CLI_ONLY") == "1":
            raise blocked("browser_target_required")
        label = t["toolEnvironment"]
        if (not isinstance(label, str) or not LABEL.fullmatch(label) or label != label.strip()
                or label.lower() in LAB_ENVIRONMENTS | {"default environment"}
                or not t.get("user") or t.get("firstTask") != tasks.GIT_ROUNDTRIP
                or t.get("archiveTask") is not True or again):
            raise blocked("config_invalid")
        turn["toolEnvironment"] = label
    elif t.get("archiveTask", False) is not False:
        # The CLI alone cannot archive a Cloud task.
        raise blocked("config_invalid")
    shared = {k: v for k, v in t.items() if k not in CLIENT_KEYS | {"user"} and k not in turn}
    client = {"name": t["client"], "workspace": t["workspace"], **({"user": t["user"]} if "user" in t else {})}
    return client, turn, {**shared, "environment": t["envId"]}


def cli(t):
    """The pinned Fleet CLI of the image, or None. Its path is documented, its content is pinned."""
    present = [k for k in CLI_KEYS if k in t]
    if not present:
        return None
    path, sha, digest = (t.get(k) for k in CLI_KEYS)
    if (len(present) != len(CLI_KEYS) or not isinstance(path, str) or not PATH.fullmatch(path) or ".." in path
            or path.endswith("/") or not isinstance(sha, str) or not HEX64.fullmatch(sha)
            or not isinstance(digest, str) or not PROFILE_DIGEST.fullmatch(digest)):
        raise blocked("config_invalid")
    # The image installs under .lab-tools. The earlier lab tooling stays refused.
    if any(m in path.lower() for m in LAB_MARKERS if m != ".lab-tools"):
        raise blocked("lab_environment")
    return {"path": path, "sha256": sha, "profile": digest}


def target(cfg, name):
    key = name or cfg["defaultTarget"]
    if not key:
        raise blocked("target_missing")
    if key not in cfg["targets"]:
        raise blocked("target_unknown")
    return key, cfg["targets"][key]
