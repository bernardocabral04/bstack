"""Strict, private approval for the optional single-task Ardia controller."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import revision as revisions
from .ardia import canonical
from .protocol import blocked, failed, parse, GIT_OBJECT, MAX_INPUT

TRANSPORT = "ardia-owner-v1"
ATTACHMENT = "ardia-check-attachment-v1"
TASK = "git-roundtrip-v1"
MODEL = "GPT-6 Luna Light"
TARGET = dict(environment="Fleet RC97 T3 Lab", t3Version="0.1.16", archiveTask=True,
              sampleHTTP=True, firstTask=TASK, t3Path="/workspace/.fleet-t3-0.1.16/t3")
PROFILE = dict(tools={"git": "required"}, agents={}, agentHomeSync=False, os="", desktop="",
               scope="", transport="", cpa="", peers="", revision="", server="optional")
# Canonical digest from 'fleet profile show openai-task --file examples/pilot.yaml'.
PROFILE_DIGEST = "sha256:d5b65483c083bda9ecb747c486a2aa6d667704c8f33941daa821130169acb68e"
LAUNCHER = Path(__file__).resolve().parents[1] / "fleet-openai-ardia"
BROWSER = Path(".agents/bin/mac-usage/bin/mac-browser")
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
ACTIONS = {"preflight": "step", "create": "step", "lookup": "step", "verify": "step",
           "bootstrap": "ardia", "check_attachment": "ardia", "check_bootstrap": "ardia", "continue_bootstrap": "ardia",
           "continue_wait": "ardia", "destroy": "archive", "check_archive": "archive"}


def sha(body):
    return hashlib.sha256(body).hexdigest()


def strict(raw):
    def pairs(items):
        obj = dict(items)
        if len(items) != len(obj):
            raise ValueError()
        return obj

    def reject(_):
        raise ValueError()

    return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=reject)


def request(raw):
    if len(raw) > MAX_INPUT:
        raise failed("request_too_large")
    try:
        doc = strict(raw)
    except (ValueError, RecursionError):
        raise failed("invalid_json") from None
    req = parse(raw, task=True)
    action = req["action"]
    if action not in ACTIONS:
        raise blocked("terminal_action_unsupported")
    if (set(doc) - {"task"} != {"version", "provider", "action", "requestId", "name", "generation",
                     "port", "externalId", "environmentId", "profile"} or type(doc["version"]) is not int
            or not re.fullmatch(ACTIONS[action] + r"-[a-f0-9]{64}", req["requestId"])
            or not re.fullmatch(r"cloud-[a-f0-9]{12}", req["name"]) or not req["port"]
            or bool(req["externalId"]) != (action not in ("preflight", "create", "lookup"))
            or bool(req["environmentId"]) != (action in ("verify", "destroy", "check_archive"))):
        raise failed("invalid_request")
    if canonical(req["profile"]) != canonical(PROFILE):
        raise blocked("profile_changed")
    return req


def require(ok, reason="configuration_invalid"):
    if not ok:
        raise blocked(reason)


def private_bytes(path):
    require(path.resolve() == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        st = os.fstat(source.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
                and stat.S_IMODE(st.st_mode) == 0o600 and 0 < st.st_size <= 65536)
        data = source.read(65537)
        require(len(data) == st.st_size)
        return data


def package_digest():
    digest = hashlib.sha256()
    for path in (LAUNCHER, *sorted((LAUNCHER.parent / "fleet_openai").glob("*.py"))):
        require(path.resolve() == path and path.is_file() and not path.stat().st_mode & 0o022,
                "adapter_not_approved")
        body = path.read_bytes()
        digest.update(f"{path.name}\0{len(body)}\0".encode() + body)
    return digest.hexdigest()


def config(data):
    doc = strict(data)
    require(isinstance(doc, dict) and set(doc) == {"version", "browserSha256", "profile", "groupId",
            "anchorTabId", "groupTitle", "modelLabel", "accountRef", "projectRef", "target"})
    target = doc["target"]
    if isinstance(target, dict) and "revisionCheck" in target:
        require(revisions.valid(target["revisionCheck"]))
        target = {k: v for k, v in target.items() if k != "revisionCheck"}
    require(type(doc["version"]) is int and doc["version"] == 1 and doc["groupTitle"] == "Fleet"
            and doc["modelLabel"] == MODEL and canonical(target) == canonical(TARGET))
    require(all(isinstance(doc[k], str) and KEY.fullmatch(doc[k]) for k in ("profile", "groupId", "anchorTabId"))
            and doc["groupId"] != doc["anchorTabId"] and re.fullmatch("[a-f0-9]{64}", doc["browserSha256"])
            and re.fullmatch("acct-[a-f0-9]{24}", doc["accountRef"])
            and re.fullmatch("proj-[a-f0-9]{24}", doc["projectRef"]))
    return doc


def approved(data, settings, pin):
    policy = strict(data)
    reason = "adapter_not_approved"
    caps = {"tool:git", "t3", TASK, "ardia-check-bootstrap-v1", "ardia-check-archive-v1", TRANSPORT,
            "ardia-config-sha256:" + pin, "account:" + settings["accountRef"], "project:" + settings["projectRef"]}
    driver = policy["providers"]["openai"]
    attachment = ATTACHMENT in driver["supports"]
    if attachment:
        caps.add(ATTACHMENT)
    pool = dict(profile="openai-task", provision="openai", commands=[[TASK]])
    check = settings["target"].get("revisionCheck")
    if check:
        # The tree is only validated here. The coordinator compares it with the terminal's reading.
        tree = policy["cloudPool"]["revisionCheck"]["tree"]
        require(isinstance(tree, str) and GIT_OBJECT.fullmatch(tree), reason)
        pool["revisionCheck"] = dict(revisions.selected(check), profileSha256=PROFILE_DIGEST, tree=tree)
        caps.add(revisions.OPERATION)
    require(isinstance(driver["supports"], list) and len(driver["supports"]) == len(caps)
            and set(driver["supports"]) == caps, reason)
    pilot = policy["cloudPool"]["file"]
    require(isinstance(pilot, str) and Path(pilot).is_absolute() and Path(pilot).resolve() == Path(pilot)
            and Path(pilot).is_file() and not Path(pilot).stat().st_mode & 0o022, reason)
    expected = dict(path=str(LAUNCHER), mode="automatic", limit=1, costCents=0,
                    sha256=package_digest(), supports=driver["supports"])
    pool["file"] = pilot
    require(canonical(policy) == canonical(dict(version=1, budgetCents=0, providers={"openai": expected},
            profiles={"openai-task": PROFILE_DIGEST}, cloudPool=pool)), reason)
    return sha(data), attachment


class Approval:
    """An action uses exactly the approvals present at entry, including each browser call."""
    def __init__(self):
        self.home = Path.home()
        self.browser = self.home / BROWSER
        self.settings, self.pin, self.policy, self.attachment = self.read()
        self.revision = self.settings["target"].get("revisionCheck")

    def read(self):
        try:
            require(self.home.is_absolute() and self.home.resolve() == self.home)
            root = self.home / ".config/fleet"
            raw = private_bytes(root / "openai-ardia.json")
            settings = config(raw)
        except (OSError, RuntimeError, TypeError, KeyError, ValueError):
            raise blocked("configuration_invalid") from None
        try:
            policy, attachment = approved(private_bytes(root / "policy.json"), settings, sha(raw))
        except (OSError, RuntimeError, TypeError, KeyError, ValueError):
            raise blocked("adapter_not_approved") from None
        try:
            # The official launcher is a sibling symlink. Resolve it for hashing only.
            path = self.browser.resolve(strict=True)
            reason = "browser_unavailable"
            require(self.browser.parent.resolve() == self.browser.parent and
                    (not self.browser.is_symlink() or os.readlink(self.browser) == "verified.py")
                    and path in (self.browser, self.browser.with_name("verified.py"))
                    and self.browser.lstat().st_uid == os.getuid(), reason)
            st = path.stat()
            require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022
                    and st.st_size <= 1024 * 1024 and os.access(self.browser, os.X_OK)
                    and sha(path.read_bytes()) == settings["browserSha256"], reason)
        except (OSError, RuntimeError):
            raise blocked("browser_unavailable") from None
        return settings, sha(raw), policy, attachment

    def check(self):
        require(self.read() == (self.settings, self.pin, self.policy, self.attachment), "adapter_not_approved")
