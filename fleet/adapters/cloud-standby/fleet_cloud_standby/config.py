"""Operator file on the promoted reserve. It lives outside any checkout and pins every program."""

import os
import re
from pathlib import Path

from . import integrity
from .common import HEX64, NAME, TAG, keys, load_object, pinned, private_file, require

PROVIDERS = ("anthropic", "openai")
# What a standby replacement may ask of each provider adapter. Everything else is refused
# here, before any external effect: transport, mesh, CPA, Agent Home and Desktop are not
# provided by fleet-anthropic or fleet-openai (see their READMEs).
PROFILE_KEYS = ("tools", "agents", "os")
LEVELS = ("required", "optional")
PROVIDER_TARGET = {"anthropic": r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,79}", "openai": r"[a-z0-9][a-z0-9-]{0,62}"}


def path():
    return Path(os.environ.get("HOME", "/nonexistent")) / ".config/fleet/cloud-standby.json"


class Plan:
    def __init__(self, target, raw):
        keys(raw, ("manager", "pair", "failoverSeconds", "provider", "adapter", "providerTarget", "name",
                   "generation", "port", "profile", "node", "guestPort"), ("bindSeconds", "sessionProof"))
        self.target = target
        self.manager, self.pair = raw["manager"], raw["pair"]
        self.seconds = raw["failoverSeconds"]
        self.provider = raw["provider"]
        require(all(isinstance(v, str) and NAME.fullmatch(v) for v in (target, self.manager, self.pair)),
                "blocked", "config_invalid")
        require(type(self.seconds) is int and 1 <= self.seconds <= 86400, "blocked", "config_invalid")
        require(self.provider in PROVIDERS, "blocked", "provider_unsupported")
        self.adapter = raw["adapter"]
        keys(self.adapter, ("path", "sha256"))
        require(os.path.basename(str(self.adapter["path"])) == "fleet-" + self.provider, "blocked",
                "adapter_provider_mismatch")
        self.provider_target = raw["providerTarget"]
        require(isinstance(self.provider_target, str)
                and re.fullmatch(PROVIDER_TARGET[self.provider], self.provider_target), "blocked", "config_invalid")
        self.name, self.generation, self.port = raw["name"], raw["generation"], raw["port"]
        require(isinstance(self.name, str) and NAME.fullmatch(self.name), "blocked", "config_invalid")
        require(type(self.generation) is int and 1 <= self.generation <= 1_000_000, "blocked", "config_invalid")
        require(type(self.port) is int and 1024 <= self.port <= 65535, "blocked", "config_invalid")
        self.profile = profile(raw["profile"])
        node = keys(raw["node"], ("hostname", "tags"))
        require(isinstance(node["hostname"], str) and NAME.fullmatch(node["hostname"]), "blocked", "config_invalid")
        require(isinstance(node["tags"], list) and 1 <= len(node["tags"]) <= 8
                and all(isinstance(t, str) and TAG.fullmatch(t) for t in node["tags"]), "blocked", "node_tag_required")
        self.hostname, self.tags = node["hostname"], sorted(set(node["tags"]))
        self.guest_port = raw["guestPort"]
        require(type(self.guest_port) is int and 1024 <= self.guest_port <= 65535, "blocked", "config_invalid")
        # Anthropic only: the guest also proves the hash of CLAUDE_CODE_REMOTE_SESSION_ID.
        self.session_proof = raw.get("sessionProof", self.provider == "anthropic")
        require(type(self.session_proof) is bool and (self.provider == "anthropic" or not self.session_proof),
                "blocked", "capability_unsupported")
        self.bind_seconds = raw.get("bindSeconds", 180)
        require(type(self.bind_seconds) is int and 5 <= self.bind_seconds <= 3600, "blocked", "config_invalid")

    def scope(self):
        return {"target": self.target, "manager": self.manager, "pair": self.pair, "failoverSeconds": self.seconds}

    def adapter_path(self):
        return pinned(self.adapter, adapter=True)


def profile(raw):
    """Only names from the provider adapters' fixed lists. No server, transport, mesh or sync."""
    require(isinstance(raw, dict) and set(raw) <= set(PROFILE_KEYS), "blocked", "capability_unsupported")
    out = {}
    for group in ("tools", "agents"):
        value = raw.get(group, {})
        require(isinstance(value, dict) and len(value) <= 32, "blocked", "config_invalid")
        for k, v in value.items():
            require(isinstance(k, str) and NAME.fullmatch(k) and v in LEVELS, "blocked", "config_invalid")
        out[group] = dict(sorted(value.items()))
    require(raw.get("os", "linux") == "linux", "blocked", "capability_unsupported")
    out["os"] = "linux"
    return out


class Config:
    def __init__(self, file=None, *, verify_package=True):
        self.file = private_file(file or path())
        raw = keys(load_object(self.file), ("version", "package", "tailscale", "identity", "plans"),
                   ("stateDir", "budgetSeconds"))
        require(raw["version"] == 1, "blocked", "config_version")
        require(isinstance(raw["package"], str) and HEX64.fullmatch(raw["package"]), "blocked", "config_invalid")
        if verify_package:
            require(integrity.package_digest() == raw["package"], "blocked", "package_digest_mismatch")
        self.package = raw["package"]
        self.tailscale = raw["tailscale"]
        ident = keys(raw["identity"], ("certificate", "key"))
        self.certificate = private_file(ident["certificate"])
        self.key = private_file(ident["key"])
        home = Path(os.environ.get("HOME", "/nonexistent"))
        self.state = Path(raw.get("stateDir", str(home / ".local/state/fleet/cloud-standby")))
        require(self.state.is_absolute(), "blocked", "config_invalid")
        self.budget = raw.get("budgetSeconds", 270)
        require(type(self.budget) is int and 30 <= self.budget <= 290, "blocked", "config_invalid")
        plans = raw["plans"]
        require(isinstance(plans, dict) and 1 <= len(plans) <= 16, "blocked", "config_invalid")
        self.plans = {t: Plan(t, p) for t, p in plans.items()}
        pairs = [(p.manager, p.pair) for p in self.plans.values()]
        hosts = [p.hostname for p in self.plans.values()]
        require(len(set(pairs)) == len(pairs) and len(set(hosts)) == len(hosts), "blocked", "config_ambiguous")

    def tailscale_path(self):
        return pinned(self.tailscale)

    def plan(self, q):
        """The request must name a configured target with exactly the configured scope."""
        p = self.plans.get(q["target"])
        require(p is not None, "failed", "target_unknown")
        require(p.scope() == {k: q[k] for k in ("target", "manager", "pair", "failoverSeconds")}, "failed",
                "scope_mismatch")
        return p

    def plan_for_pair(self, manager, pair, seconds):
        found = [p for p in self.plans.values() if (p.manager, p.pair, p.seconds) == (manager, pair, seconds)]
        require(len(found) == 1, "failed", "pair_unknown")
        return found[0]


def check(file=None):
    """Offline validation for the operator. Reads files and digests only. No network, no provider."""
    cfg = Config(file)
    cfg.tailscale_path()
    for p in cfg.plans.values():
        p.adapter_path()
    from . import channel
    channel.client_context(cfg)
    return {"version": 1, "status": "ok", "plans": sorted(cfg.plans), "package": cfg.package}
