"""Testes offline do fleet-integrations. Nada abre SSH, rede, Tailscale, CPA ou Desktop reais."""

import base64
import copy
import datetime as dt
import hashlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
_loader = SourceFileLoader("fleet_integrations", str(HERE / "fleet-integrations"))
_spec = spec_from_loader("fleet_integrations", _loader)
fi = module_from_spec(_spec)
_loader.exec_module(fi)

MACHINE = "0123456789abcdef0123456789abcdef"
BOOT = "11111111-2222-4333-8444-555555555555"
ENV = "env-target-0001"
DESKTOP_ENV = "env-desktop-0001"
REV = "a" * 40
NODEKEY = "nodekey:" + "c" * 64
TOKEN = "desktop-bearer-value-never-printed"
POOL_URL = "http://100.64.0.1:8318"
SID = hashlib.sha256(b"cse_session-123").hexdigest()


def b64(obj):
    return base64.b64encode(json.dumps(obj).encode()).decode()


def ids(provider):
    if provider in ("local", "ssh"):
        return fi.digest("h1-", "fleet-host-v1", MACHINE), fi.digest("b1-", "fleet-boot-v1", MACHINE, BOOT)
    if provider == "anthropic":
        return "ant-" + SID[:32], BOOT
    return "0f8fad5b-d9cb-469f-a165-70867728950e", hashlib.sha256((BOOT + "\n").encode()).hexdigest()


def profile(**kw):
    p = {"name": "default", "digest": "d" * 64, "os": "linux", "tools": {"git": "required"},
         "agents": {"claude": "required", "codex": "optional"}, "agentHomeSync": True, "revision": REV,
         "transport": "tailscale", "server": "required", "desktop": "required", "peers": "",
         "scope": "", "cpa": "work", "autoRecover": True, "replace": False}
    p.update(kw)
    return p


def request(provider="ssh", **kw):
    external, boot = ids(provider)
    r = {"version": 1, "action": "integrations", "requestId": "step-0001", "name": "worker-03",
         "generation": 2, "provider": provider, "externalId": external, "environmentId": ENV,
         "port": 3773, "target": "", "bootId": boot, "profile": profile()}
    r.update(kw)
    return r


class Target:
    """Estado observável do destino, convertido no formato de linhas da sonda."""

    def __init__(self, provider="ssh"):
        self.provider = provider
        self.machine, self.boot, self.boots = MACHINE, BOOT, []
        self.env = ENV
        external, _ = ids(provider)
        self.marker = "v1:worker-03:2:" + external if provider in ("local", "ssh") else ""
        self.session = SID if provider == "anthropic" else ""
        self.ah = {"ah_head": REV, "ah_branch": "main", "ah_clean": "yes"}
        self.ts_rc = "0"
        self.ts = {"BackendState": "Running", "MagicDNSSuffix": "tail0.ts.net",
                   "Self": {"DNSName": "worker-03.tail0.ts.net.", "TailscaleIPs": ["100.64.0.10"],
                            "Online": True, "PublicKey": NODEKEY}}
        self.plan = {"claude-work": {"pool": "work", "url": POOL_URL}, "codex-work": {"pool": "work", "url": POOL_URL},
                     "claude-personal": {"pool": "personal", "url": "http://100.64.0.1:8317"}}
        self.check_rc = "0"
        self.check = {"environmentId": ENV, "ok": ["claude-work", "codex-work"], "authUnknown": [], "issues": []}
        self.http = "401"
        self.calls = []
        self.apply_result = {"status": "ok", "environment": ENV, "head": REV}
        self.harness_rc = "0"
        self.timeout = set()

    def next_boot(self):
        return self.boots.pop(0) if self.boots else self.boot

    def run(self, args, timeout):
        self.calls.append(list(args))
        action = args[0]
        if action in self.timeout:
            return None, b""
        lines = ["fleet-integrations=1"]
        if action == "probe":
            boot = self.next_boot()
            lines += ["boot=" + boot, "os=Linux", "machine=" + self.machine, "environment=" + self.env,
                      "marker=" + self.marker]
            if self.session:
                lines.append("session=" + self.session)
            if "agenthome" in args:
                lines += ["%s=%s" % kv for kv in self.ah.items()]
            if "tailscale" in args:
                lines += ["ts_rc=" + self.ts_rc, "ts=" + b64(self.ts)]
            if "cpa" in args:
                lines += ["plan_rc=0", "plan=" + b64(self.plan), "check_rc=" + self.check_rc, "check=" + b64(self.check)]
            lines.append("boot_end=" + boot)
        elif action == "reach":
            assert args[1] == POOL_URL
            lines += ["boot=" + self.boot, "environment=" + self.env, "http=" + self.http, "boot_end=" + self.boot]
        elif action == "agenthome-apply":
            assert args[1:] == ["worker-03", ENV, REV]
            self.ah["ah_head"] = REV
            lines += ["rc=0", "result=" + b64(self.apply_result)]
        elif action == "harness-add":
            if self.harness_rc == "0":
                self.check["issues"] = []
                self.check["ok"] = ["claude-work", "codex-work"]
                self.plan["claude-work"] = {"pool": "work", "url": POOL_URL}
            lines += ["rc=" + self.harness_rc]
        lines.append("end=1")
        return 0, ("\n".join(lines) + "\n").encode()


class FakeMcp:
    def __init__(self, world):
        self.world = world

    def __enter__(self):
        if self.world.mcp_error == "enter":
            raise fi.Unreachable
        return self

    def __exit__(self, *exc):
        return False

    def call(self, name, args):
        assert name == "t3_environment_read"
        if "environmentId" not in args:
            return {"environmentId": self.world.desktop_self}
        if self.world.mcp_error:
            raise fi.McpError(self.world.mcp_error)
        return {"environmentId": self.world.desktop_sees}


class FakeWorld:
    def __init__(self, root, provider="ssh"):
        self.root = Path(root)
        self.config_home = self.root / "config"
        self.state_home = self.root / "state"
        self.config_home.mkdir(mode=0o700)
        self.target = Target(provider)
        self.local = {"BackendState": "Running", "MagicDNSSuffix": "tail0.ts.net",
                      "Peer": {"k1": {"PublicKey": NODEKEY, "TailscaleIPs": ["100.64.0.10"], "Online": True}}}
        self.ping_rc, self.token, self.tools = 0, TOKEN, []
        self.desktop_self, self.desktop_sees, self.mcp_error = DESKTOP_ENV, ENV, None
        self.tool_error = None

    def remote(self, route):
        return self.target

    def tool(self, spec, args, timeout=30):
        self.tools.append((spec["argv"][0], list(args)))
        if self.tool_error:
            raise fi.Stop("blocked", self.tool_error)
        if spec["argv"][0].endswith("tailscale"):
            if args[0] == "status":
                return 0, json.dumps(self.local).encode()
            return self.ping_rc, (b"pong from worker-03 (100.64.0.10) via DERP in 20ms\n" if self.ping_rc == 0 else b"")
        return 0, (self.token + "\n").encode()

    def mcp(self, url, token):
        assert token == self.token
        return FakeMcp(self)

    def pinned(self, spec):
        self.tools.append((spec["argv"][0], "pinned"))
        if self.tool_error:
            raise fi.Stop("blocked", self.tool_error)
        return list(spec["argv"])

    def now(self):
        return dt.datetime(2026, 12, 21, 10, 0, tzinfo=dt.timezone.utc)


def config(provider="ssh", **kw):
    external, _ = ids(provider)
    route = {"kind": "ssh", "target": "fleet@100.64.0.10",
             "hostKey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyNotARealHostKey000000000000000"}
    cfg = {"version": 1,
           "controller": {"tailscale": {"path": "/opt/homebrew/bin/tailscale", "sha256": "e" * 64}},
           "desktop": {"environmentId": DESKTOP_ENV, "mcpUrl": "http://127.0.0.1:3773/mcp",
                       "tokenCommand": {"argv": ["/usr/local/bin/fleet-token", "desktop"], "sha256": "f" * 64}},
           "pools": {"work": {"url": POOL_URL}},
           "machines": {"worker-03": {"provider": provider, "generation": 2, "externalId": external,
                                      "environmentId": ENV, "route": route,
                                      "machine": fi.digest("m1-", "fleet-integrations-v1", MACHINE),
                                      "transport": {"tailnet": "tail0.ts.net", "dnsName": "worker-03.tail0.ts.net",
                                                    "address": "100.64.0.10"}}}}
    for k, v in kw.items():
        cfg[k] = v
    return cfg


class Base(unittest.TestCase):
    provider = "ssh"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.world = FakeWorld(self.tmp.name, self.provider)
        self.write_config(config(self.provider))

    def tearDown(self):
        self.tmp.cleanup()

    def write_config(self, cfg, mode=0o600):
        path = self.world.config_home / "config.json"
        path.write_text(json.dumps(cfg))
        os.chmod(path, mode)

    def call(self, req=None, raw=None):
        out = io.StringIO()
        raw = raw if raw is not None else json.dumps(req or request(self.provider)).encode()
        code = fi.main(stdin=io.BytesIO(raw), stdout=out, world=self.world)
        text = out.getvalue()
        self.assertEqual(text.count("\n"), 1)
        reply = json.loads(text)
        self.assertRegex(reply["reason"], r"^[a-z][a-z0-9_]{0,62}$")
        self.assertLessEqual(set(reply), {"version", "status", "reason", "externalId", "environmentId", "bootId", "verified"})
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(MACHINE, text)
        return code, reply

    def receipt(self, rid="step-0001"):
        path = self.world.state_home / "receipts" / (rid + ".json")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        text = path.read_text()
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(MACHINE, text)
        return json.loads(text)


class Success(Base):
    def test_all_requirements_verified_with_separate_proofs(self):
        code, reply = self.call()
        req = request()
        self.assertEqual(code, 0)
        self.assertEqual(reply, {"version": 1, "status": "ok", "reason": "verified", "verified": True,
                                 "externalId": req["externalId"], "environmentId": ENV, "bootId": req["bootId"]})
        r = self.receipt()["requirements"]
        self.assertEqual(set(r), {"identity", "agentHome", "transport", "cpa", "desktop"})
        self.assertTrue(all(v["status"] == "ok" for v in r.values()))
        self.assertEqual(r["transport"]["evidence"]["path"], "ping")
        self.assertIn(["ping", "--until-direct=false", "--c=1", "--timeout=5s", "100.64.0.10"],
                      [args for _, args in self.world.tools])
        self.assertEqual(r["cpa"]["evidence"]["http"], "401")
        self.assertEqual(r["desktop"]["reason"], "desktop_linked")
        self.assertEqual(r["identity"]["evidence"]["generation"], "marker")
        # A última sonda confirma o mesmo arranque depois das verificações.
        self.assertEqual(self.world.target.calls[-1], ["probe"])

    def test_repeated_request_is_idempotent_and_conflict_is_refused(self):
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.receipt()["attempt"], 2)
        changed = request()
        changed["profile"]["desktop"] = "optional"
        code, reply = self.call(changed)
        self.assertEqual((code, reply["status"], reply["reason"]), (4, "failed", "request_conflict"))

    def test_desktop_optional_is_not_checked(self):
        req = request(profile=profile(desktop="optional"))
        self.assertEqual(self.call(req)[1]["status"], "ok")
        self.assertNotIn("desktop", self.receipt()["requirements"])


class Request(Base):
    def test_rejects_bad_requests(self):
        good = request()
        cases = []
        for mutate in (
            lambda r: r.update(extra=1),
            lambda r: r.pop("bootId"),
            lambda r: r.update(generation=True),
            lambda r: r.update(action="verify"),
            lambda r: r.update(source={}),
            lambda r: r.update(bootId="bad id"),
        ):
            r = copy.deepcopy(good)
            mutate(r)
            cases.append(r)
        for r in cases:
            code, reply = self.call(r)
            self.assertEqual((code, reply["reason"]), (2, "invalid_request"), r)
        bad_profile = copy.deepcopy(good)
        bad_profile["profile"]["cpa"] = "work-token"
        self.assertEqual(self.call(bad_profile)[1]["reason"], "invalid_profile")
        partial = copy.deepcopy(good)
        del partial["profile"]["replace"]
        self.assertEqual(self.call(partial)[1]["reason"], "invalid_profile")
        dup = b'{"version":1,"version":1}'
        self.assertEqual(self.call(raw=dup)[1]["reason"], "invalid_request")

    def test_null_maps_from_go_are_accepted(self):
        r = request(profile=profile(tools=None, agents={"claude": "required"}))
        self.assertEqual(self.call(r)[1]["status"], "ok")

    def test_profile_without_integrations_is_refused(self):
        r = request(profile=profile(agentHomeSync=False, revision="", transport="", cpa="", desktop="optional"))
        self.assertEqual(self.call(r)[1]["reason"], "no_requirements")


class Policy(Base):
    def test_missing_and_insecure_config(self):
        (self.world.config_home / "config.json").unlink()
        self.assertEqual(self.call()[1]["reason"], "not_configured")
        self.write_config(config(), mode=0o644)
        self.assertEqual(self.call()[1]["reason"], "config_insecure")

    def test_unknown_keys_and_public_pool_are_refused(self):
        cfg = config()
        cfg["machines"]["worker-03"]["notes"] = "x"
        self.write_config(cfg)
        self.assertEqual(self.call()[1]["reason"], "config_invalid")
        cfg = config(pools={"work": {"url": "https://cpa.example.com:443"}})
        self.write_config(cfg)
        self.assertEqual(self.call()[1]["reason"], "cpa_route_public")

    def test_example_config_is_valid(self):
        cfg = json.loads((HERE / "integrations.example.json").read_text())
        self.write_config(cfg)
        loaded = fi.load_config(self.world.config_home)
        self.assertEqual(sorted(loaded["machines"]), ["anthropic-a", "worker-03"])
        self.assertEqual(loaded["apply"], {"agentHome": False, "cpa": False, "agentHomeInstall": False, "cpaGrant": False, "cpaRenew": False})

    def test_secret_in_token_command_is_refused(self):
        cfg = config()
        cfg["desktop"]["tokenCommand"]["argv"].append("tskey-auth-abc123")
        self.write_config(cfg)
        self.assertEqual(self.call()[1]["reason"], "config_secret")

    def test_unapproved_machine_and_unpinned_identity(self):
        self.assertEqual(self.call(request(name="other"))[1]["reason"], "machine_unapproved")
        cfg = config()
        del cfg["machines"]["worker-03"]["machine"]
        self.write_config(cfg)
        self.assertEqual(self.call()[1]["reason"], "identity_unpinned")

    def test_pinned_tool_digest_is_enforced(self):
        tool = Path(self.tmp.name) / "tailscale"
        tool.write_bytes(b"#!/bin/sh\necho pong\n")
        os.chmod(tool, 0o700)
        spec = {"argv": [str(tool)], "sha256": "0" * 64}
        with self.assertRaises(fi.Stop) as cm:
            fi.verify_pinned(spec)
        self.assertEqual(cm.exception.reason, "tool_digest_mismatch")
        spec["sha256"] = hashlib.sha256(tool.read_bytes()).hexdigest()
        self.assertEqual(fi.verify_pinned(spec), [str(tool.resolve())])
        os.chmod(tool, 0o722)
        with self.assertRaises(fi.Stop) as cm:
            fi.verify_pinned(spec)
        self.assertEqual(cm.exception.reason, "tool_insecure")


class Identity(Base):
    def assertBlocked(self, reason, req=None):
        code, reply = self.call(req)
        self.assertEqual((code, reply["status"], reply["reason"], reply["verified"]), (3, "blocked", reason, False))
        self.assertNotIn("externalId", reply)
        return reply

    def test_environment_mismatch(self):
        self.world.target.env = "env-other"
        self.assertBlocked("environment_mismatch")
        self.assertEqual(self.receipt()["requirements"]["identity"]["reason"], "environment_mismatch")
        self.assertEqual(len(self.world.tools), 0)

    def test_machine_swap(self):
        self.world.target.machine = "f" * 32
        self.assertBlocked("identity_mismatch")

    def test_boot_mismatch_and_change(self):
        self.assertBlocked("boot_mismatch", request(bootId="b1-" + "0" * 32))
        self.world.target.boots = [BOOT, "99999999-2222-4333-8444-555555555555"]
        self.assertBlocked("boot_changed", request(requestId="step-0002"))
        r = self.receipt("step-0002")["requirements"]
        self.assertEqual(r["identity"]["status"], "ok")
        self.assertEqual(r["continuity"]["reason"], "boot_changed")

    def test_generation_fences(self):
        self.assertBlocked("generation_mismatch", request(generation=3))
        self.world.target.marker = "v1:worker-03:1:" + ids("ssh")[0]
        self.assertBlocked("generation_mismatch", request(requestId="step-0002"))
        self.world.target.marker = ""
        self.assertBlocked("not_adopted", request(requestId="step-0003"))

    def test_state_refuses_older_generation(self):
        gens = self.world.state_home
        gens.mkdir(mode=0o700)
        path = gens / "generations.json"
        path.write_text(json.dumps({"worker-03": 5}))
        os.chmod(path, 0o600)
        self.assertBlocked("stale_generation")

    def test_unreachable_target_times_out_without_effects(self):
        self.world.target.timeout.add("probe")
        self.assertBlocked("timeout")


class Cloud(Base):
    provider = "anthropic"

    def test_session_derived_identity_and_raw_boot(self):
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.receipt()["requirements"]["identity"]["evidence"]["externalId"], "derived")

    def test_agent_home_blocks_without_apply(self):
        self.world.target.ah["ah_head"] = "b" * 40
        code, reply = self.call()
        self.assertEqual(reply["reason"], "revision_mismatch")
        self.assertNotIn("agenthome-apply", [c[0] for c in self.world.target.calls])
        r = self.receipt()["requirements"]
        self.assertEqual(r["transport"]["status"], "ok")
        self.assertEqual(r["cpa"]["status"], "ok")

    def test_agent_home_apply_when_allowed(self):
        self.write_config(config("anthropic", apply={"agentHome": True}))
        self.world.target.ah["ah_head"] = "b" * 40
        self.assertEqual(self.call()[1]["status"], "ok")
        calls = [c[0] for c in self.world.target.calls]
        self.assertEqual(calls.count("agenthome-apply"), 1)
        self.assertEqual(self.receipt()["applied"][0]["requirement"], "agentHome")
        # Repetir o mesmo pedido já não volta a aplicar.
        self.world.target.calls.clear()
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertNotIn("agenthome-apply", [c[0] for c in self.world.target.calls])

    def test_agent_home_apply_timeout_is_uncertain(self):
        self.write_config(config("anthropic", apply={"agentHome": True}))
        self.world.target.ah["ah_head"] = "b" * 40
        self.world.target.timeout.add("agenthome-apply")
        code, reply = self.call()
        self.assertEqual((code, reply["status"], reply["reason"]), (5, "uncertain", "agent_home_unconfirmed"))

    def test_dirty_agent_home_is_never_applied(self):
        self.write_config(config("anthropic", apply={"agentHome": True}))
        self.world.target.ah.update(ah_head="b" * 40, ah_clean="no")
        self.assertEqual(self.call()[1]["reason"], "agent_home_dirty")
        self.assertNotIn("agenthome-apply", [c[0] for c in self.world.target.calls])

    def test_external_id_must_match_session(self):
        self.world.target.session = "0" * 64
        self.assertEqual(self.call()[1]["reason"], "identity_mismatch")


class OpenAI(Base):
    provider = "openai"

    def test_hashed_boot_and_pinned_identity(self):
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.receipt()["requirements"]["identity"]["evidence"]["externalId"], "pinned")


class Transport(Base):
    def test_target_login_required(self):
        self.world.target.ts["BackendState"] = "NeedsLogin"
        self.assertEqual(self.call()[1]["reason"], "transport_login_required")

    def test_wrong_tailnet_and_node(self):
        self.world.target.ts["MagicDNSSuffix"] = "other.ts.net"
        self.assertEqual(self.call()[1]["reason"], "tailnet_mismatch")
        self.world.target.ts["MagicDNSSuffix"] = "tail0.ts.net"
        self.world.local["Peer"]["k1"]["PublicKey"] = "nodekey:" + "d" * 64
        self.assertEqual(self.call(request(requestId="s2"))[1]["reason"], "transport_peer_missing")

    def test_ping_must_answer(self):
        self.world.ping_rc = 1
        self.assertEqual(self.call()[1]["reason"], "transport_unreachable")

    def test_missing_policy(self):
        cfg = config()
        del cfg["controller"]
        self.write_config(cfg)
        self.assertEqual(self.call()[1]["reason"], "transport_tool_unapproved")
        cfg = config()
        del cfg["machines"]["worker-03"]["transport"]
        self.write_config(cfg)
        self.assertEqual(self.call(request(requestId="s2"))[1]["reason"], "transport_unapproved")

    def test_public_address_is_refused(self):
        cfg = config()
        cfg["machines"]["worker-03"]["transport"]["address"] = "203.0.113.10"
        self.write_config(cfg)
        self.assertEqual(self.call()[1]["reason"], "transport_not_private")


class Cpa(Base):
    def test_route_to_other_pool(self):
        self.world.target.plan["claude-work"]["url"] = "http://100.64.0.1:8317"
        self.assertEqual(self.call()[1]["reason"], "cpa_route_mismatch")

    def test_auth_unknown_blocks_required_client(self):
        self.world.target.check["authUnknown"] = ["claude-work"]
        self.assertEqual(self.call()[1]["reason"], "cpa_auth_unconfirmed")

    def test_optional_client_issue_is_recorded_not_blocking(self):
        self.world.target.check["issues"] = [{"id": "codex-work", "reasons": ["autenticação"]}]
        self.world.target.check["ok"] = ["claude-work"]
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.receipt()["requirements"]["cpa"]["evidence"]["clients"]["codex-work"], "profile_mismatch")

    def test_check_for_other_environment(self):
        self.world.target.check["environmentId"] = "env-other"
        self.assertEqual(self.call()[1]["reason"], "environment_mismatch")

    def test_unreachable_pool(self):
        self.world.target.http = "000"
        self.assertEqual(self.call()[1]["reason"], "cpa_unreachable")

    def test_unapproved_pool_and_no_clients(self):
        self.assertEqual(self.call(request(profile=profile(cpa="personal")))[1]["reason"], "cpa_pool_unapproved")
        r = request(requestId="s2", profile=profile(agents={"agy": "required"}))
        self.assertEqual(self.call(r)[1]["reason"], "cpa_no_clients")

    def test_apply_missing_profile_when_allowed(self):
        self.world.target.check["issues"] = [{"id": "claude-work", "reasons": ["perfil em falta"]}]
        self.world.target.check["ok"] = ["codex-work"]
        self.assertEqual(self.call()[1]["reason"], "cpa_profile_mismatch")
        self.write_config(config(apply={"cpa": True}))
        self.assertEqual(self.call(request(requestId="s2"))[1]["status"], "ok")
        self.assertIn(["harness-add", "claude"], self.world.target.calls)


class Desktop(Base):
    def test_link_missing(self):
        self.world.mcp_error = "link_missing"
        self.assertEqual(self.call()[1]["reason"], "desktop_link_missing")

    def test_wrong_desktop(self):
        self.world.desktop_self = "env-somewhere-else"
        self.assertEqual(self.call()[1]["reason"], "desktop_identity_mismatch")

    def test_unreachable_desktop(self):
        self.world.mcp_error = "enter"
        self.assertEqual(self.call()[1]["reason"], "desktop_unreachable")

    def test_wrong_environment_read(self):
        self.world.desktop_sees = "env-other"
        self.assertEqual(self.call()[1]["reason"], "desktop_link_mismatch")

    def test_empty_token(self):
        self.world.token = ""
        self.assertEqual(self.call()[1]["reason"], "desktop_token_unavailable")


EXEC = {"kind": "exec", "argv": ["/usr/local/bin/fleet-cloud-shell", "worker-03"], "sha256": "9" * 64}


def template(provider="anthropic", **kw):
    t = {"provider": provider, "route": EXEC,
         "transport": {"tailnet": "tail0.ts.net", "dnsName": "worker-03.tail0.ts.net"}, "desktopPairing": "operator"}
    t.update(kw)
    return t


def preflight_request(provider="anthropic", **kw):
    r = {"version": 1, "action": "preflight", "requestId": "step-pre", "name": "worker-03", "generation": 2,
         "provider": provider, "externalId": "", "environmentId": "", "port": 3773, "profile": profile()}
    r.update(kw)
    return r


class Preflight(Base):
    """Antes de criar: só lê a política e fixações locais. Nunca contacta o destino."""
    provider = "anthropic"

    def setUp(self):
        super().setUp()
        self.write_config(config("anthropic", machines={}, provision={"worker-03": template()}))

    def assertPre(self, reason, req=None, status="blocked"):
        receipts = self.world.state_home / "receipts"
        before = sorted(receipts.iterdir()) if receipts.exists() else []
        code, reply = self.call(req or preflight_request())
        self.assertEqual((reply["status"], reply["reason"], reply["verified"]), (status, reason, False))
        self.assertNotIn("externalId", reply)
        self.assertEqual(self.world.target.calls, [])
        self.assertEqual(sorted(receipts.iterdir()) if receipts.exists() else [], before)
        return code

    def test_ready_without_effects(self):
        self.assertEqual(self.assertPre("preflight_ready", status="ok"), 0)
        pinned = [t for t, a in self.world.tools if a == "pinned"]
        self.assertEqual(pinned, [EXEC["argv"][0], "/opt/homebrew/bin/tailscale", "/usr/local/bin/fleet-token"])
        self.assertFalse(self.world.state_home.exists())

    def test_identities_are_refused_before_creation(self):
        for key in ("externalId", "environmentId", "bootId"):
            self.assertPre("invalid_request", preflight_request(**{key: "x-1"}), status="failed")

    def test_each_gap_blocks_before_creation(self):
        cases = [
            (dict(provision={}), "machine_unapproved"),
            (dict(provision={"worker-03": template("ssh", route={"kind": "ssh", "target": "fleet@100.64.0.10",
                  "hostKey": config()["machines"]["worker-03"]["route"]["hostKey"]})}), "provider_mismatch"),
            (dict(pools={}), "cpa_pool_unapproved"),
            (dict(provision={"worker-03": template(transport=None)}), None),
            (dict(controller={}), "transport_tool_unapproved"),
            (dict(provision={"worker-03": {k: v for k, v in template().items() if k != "desktopPairing"}}),
             "desktop_pairing_unavailable"),
        ]
        for change, reason in cases:
            with self.subTest(reason=reason):
                cfg = config("anthropic", machines={}, provision={"worker-03": template()})
                cfg.update(change)
                if reason is None:
                    cfg["provision"]["worker-03"].pop("transport")
                    reason = "transport_unapproved"
                self.write_config(cfg)
                self.assertPre(reason)
        self.write_config(config("anthropic", machines={}, provision={"worker-03": template()}, desktop=None))
        self.assertPre("config_invalid")

    def test_desktop_and_cpa_clients(self):
        req = preflight_request(profile=profile(agents={"git-lfs": "required"}, desktop="optional"))
        self.assertPre("cpa_no_clients", req)
        cfg = config("anthropic", machines={}, provision={"worker-03": template()})
        del cfg["desktop"]
        self.write_config(cfg)
        self.assertPre("desktop_unapproved")

    def test_turn_scoped_and_digest(self):
        self.assertPre("integration_turn_scoped", preflight_request("openai"))
        self.world.tool_error = "tool_digest_mismatch"
        self.assertPre("tool_digest_mismatch")

    def test_no_requirements(self):
        req = preflight_request(profile=profile(agentHomeSync=False, revision="", transport="", cpa="", desktop=""))
        self.assertEqual(self.assertPre("no_requirements", req, status="failed"), 2)

    def test_stale_generation_from_state(self):
        self.assertEqual(self.call(request("anthropic", generation=3))[1]["status"], "ok")
        self.world.target.calls.clear()
        self.assertPre("stale_generation")

    def test_explicit_entry_of_same_generation(self):
        self.write_config(config("anthropic"))
        self.assertPre("preflight_ready", status="ok")
        self.assertPre("generation_mismatch", preflight_request(generation=3))


class Admission(Base):
    """Uma geração criada pelo Fleet a partir do modelo: identidade derivada e fixada na primeira prova."""
    provider = "anthropic"

    def setUp(self):
        super().setUp()
        self.write_config(config("anthropic", machines={}, provision={"worker-03": template()}))

    def admitted(self):
        path = self.world.state_home / "admitted.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        text = path.read_text()
        self.assertNotIn(MACHINE, text)
        return json.loads(text)["worker-03"]

    def test_first_proof_pins_identity_and_address(self):
        code, reply = self.call()
        self.assertEqual((code, reply["status"]), (0, "ok"))
        ident = self.receipt()["requirements"]["identity"]["evidence"]
        self.assertEqual((ident["machine"], ident["externalId"]), ("admitted", "derived"))
        a = self.admitted()
        self.assertEqual((a["generation"], a["externalId"], a["environmentId"], a["address"], a["admittedBy"]),
                         (2, request("anthropic")["externalId"], ENV, "100.64.0.10", "step-0001"))
        self.assertEqual(a["machine"], fi.digest("m1-", "fleet-integrations-v1", MACHINE))
        # Repetir é idempotente. Outra identidade na mesma geração não é readmitida.
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.admitted(), a)
        other = request("anthropic", requestId="step-0002", externalId="ant-" + "1" * 32)
        self.world.target.session = "1" * 64
        self.assertEqual(self.call(other)[1]["reason"], "identity_mismatch")
        self.world.target.session = SID
        self.world.target.machine = "f" * 32
        self.assertEqual(self.call(request("anthropic", requestId="step-0003"))[1]["reason"], "identity_mismatch")
        self.assertEqual(self.admitted(), a)

    def test_admission_needs_independent_derivation(self):
        self.world.target.session = ""
        self.assertEqual(self.call()[1]["reason"], "admission_unproven")
        self.assertFalse((self.world.state_home / "admitted.json").exists())

    def test_blocked_requirement_still_pins_identity(self):
        self.world.target.ah["ah_head"] = "b" * 40
        self.assertEqual(self.call()[1]["reason"], "revision_mismatch")
        self.assertEqual(self.admitted()["generation"], 2)

    def test_transport_address_must_be_unique(self):
        self.world.target.ts["Self"]["TailscaleIPs"] = ["100.64.0.10", "100.64.0.11"]
        self.assertEqual(self.call()[1]["reason"], "transport_identity_mismatch")
        self.assertEqual(self.admitted()["address"], "")
        self.world.target.ts["Self"]["TailscaleIPs"] = ["100.64.0.10"]
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.admitted()["address"], "100.64.0.10")

    def test_controller_must_see_the_admitted_address(self):
        self.world.local["Peer"]["k1"]["TailscaleIPs"] = ["100.64.0.99"]
        self.assertEqual(self.call()[1]["reason"], "transport_identity_mismatch")

    def test_new_generation_is_admitted_and_old_one_fenced(self):
        self.assertEqual(self.call()[1]["status"], "ok")
        self.world.target.env = self.world.desktop_sees = self.world.target.check["environmentId"] = "env-target-0003"
        self.assertEqual(self.call(request("anthropic", requestId="step-g3", generation=3,
                                           environmentId="env-target-0003"))[1]["status"], "ok")
        self.assertEqual(self.admitted()["generation"], 3)
        self.assertEqual(self.call(request("anthropic", requestId="step-old"))[1]["reason"], "stale_generation")

    def test_openai_is_never_admitted(self):
        self.write_config(config("anthropic", machines={}, provision={"worker-03": template("openai")}))
        self.assertEqual(self.call(request("openai"))[1]["reason"], "integration_turn_scoped")


class Aggregate(unittest.TestCase):
    def test_worst_status_wins_and_missing_proof_blocks(self):
        ok = fi.result("ok", "x")
        results = {"identity": ok, "agentHome": fi.result("blocked", "a"), "cpa": fi.result("uncertain", "c")}
        self.assertEqual(fi.overall(["agentHome", "cpa"], results), ("uncertain", "c"))
        self.assertEqual(fi.overall(["desktop"], {"identity": ok}), ("blocked", "proof_missing"))
        self.assertEqual(fi.overall(["desktop"], {"identity": ok, "desktop": ok}), ("ok", "verified"))


class Probe(unittest.TestCase):
    """Executa a sonda real com `sh`, num HOME descartável e com ferramentas falsas."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        home = Path(self.tmp.name).resolve()
        self.home = home
        (home / ".t3" / "userdata").mkdir(parents=True)
        (home / ".t3" / "userdata" / "environment-id").write_text(ENV + "\n")
        bin_dir = home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        self.script(bin_dir / "tailscale", "printf '%s' '{\"BackendState\":\"Running\",\"Self\":{}}'")
        agents = home / ".agents"
        (agents / "bin").mkdir(parents=True)
        (agents / "fleet").mkdir()
        self.script(agents / "bin" / "agent-home",
                    'if [ "${1:-}" = harness ] && [ "${2:-}" = --check ]; then printf \'{"environmentId":"%s"}\' ' + ENV +
                    '; exit 1; elif [ "${1:-}" = harness ] && [ "${2:-}" = add ]; then exit 0; fi; printf \'{"claude-work":{}}\'')
        (agents / "fleet" / "tool.py").write_text(
            "import json, sys\nreq = json.load(sys.stdin)\n"
            "print(json.dumps({'status': 'ok', 'environment': req['data']['environment'], 'head': req['data']['revision']}))\n")
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        for argv in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"], ["git", "-c", "user.email=t@example.invalid", "-c",
                     "user.name=t", "commit", "-q", "-m", "x"]):
            subprocess.run(argv, cwd=agents, env=env, check=True, stdout=subprocess.DEVNULL)
        self.world = fi.World({"HOME": str(home)})

    def tearDown(self):
        self.tmp.cleanup()

    def script(self, path, body):
        path.write_text("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o700)

    def run_probe(self, *args):
        code, out = fi.Remote({"kind": "local"}, self.world).run(list(args), 60)
        self.assertEqual(code, 0)
        return fi.parse_facts(out)

    def test_probe_collects_facts(self):
        facts = self.run_probe("probe", "agenthome", "tailscale", "cpa")
        self.assertEqual(facts["environment"], ENV)
        self.assertEqual(facts["boot"], facts["boot_end"])
        self.assertRegex(facts["boot"].lower(), fi.RAW_ID)
        self.assertEqual(facts["ah_branch"], "main")
        self.assertEqual(facts["ah_clean"], "yes")
        self.assertRegex(facts["ah_head"], r"^[0-9a-f]{40}$")
        self.assertEqual(fi.decode_json(facts["ts"])["BackendState"], "Running")
        self.assertEqual(facts["check_rc"], "1")
        self.assertEqual(fi.decode_json(facts["check"]), {"environmentId": ENV})
        self.assertIn("claude-work", fi.decode_json(facts["plan"]))

    def test_isolated_anthropic_identity_never_uses_personal_fallback(self):
        route = {"kind": "local", "anthropicDir": "vm-a-g1"}
        remote = fi.Remote(route, self.world)

        def probe():
            code, out = remote.run(["probe"], 30)
            self.assertEqual(code, 0)
            return fi.parse_facts(out)["environment"]

        self.assertEqual(probe(), "")
        data = self.home / ".local/share/fleet/vm-a-g1/t3/userdata"
        data.mkdir(parents=True)
        path = data / "environment-id"
        path.write_text("env-isolated")
        self.assertEqual(probe(), "env-isolated")
        path.unlink()
        path.symlink_to(self.home / ".t3/userdata/environment-id")
        self.assertNotEqual(remote.run(["probe"], 30)[0], 0)
        route["anthropicDir"] = "../../.t3"
        with self.assertRaises(fi.Stop):
            remote.run(["probe"], 30)

    def test_apply_actions_use_existing_tools(self):
        facts = self.run_probe("agenthome-apply", "worker-03", ENV, REV)
        self.assertEqual(facts["rc"], "0")
        self.assertEqual(fi.decode_json(facts["result"]), {"status": "ok", "environment": ENV, "head": REV})
        self.assertEqual(self.run_probe("harness-add", "claude")["rc"], "0")

    def test_unsafe_argument_never_reaches_shell(self):
        with self.assertRaises(fi.Stop) as cm:
            fi.Remote({"kind": "local"}, self.world).run(["reach", "http://x/$(id)"], 5)
        self.assertEqual(cm.exception.reason, "unsafe_argument")

    def test_ssh_argv_pins_host_key(self):
        route = {"kind": "ssh", "target": "fleet@100.64.0.10", "port": 22, "identityFile": "",
                 "hostKey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyNotARealHostKey000000000000000"}
        argv = fi.Remote(route, self.world).argv(["probe"], "/tmp/kh")
        joined = " ".join(argv)
        for opt in ("StrictHostKeyChecking=yes", "UserKnownHostsFile=/tmp/kh", "ProxyCommand=none", "ForwardAgent=no"):
            self.assertIn(opt, joined)
        self.assertEqual(argv[-1], "sh -s -- probe")


class Identify(Base):
    def test_identify_prints_fingerprint_only(self):
        out = io.StringIO()
        self.assertEqual(fi.identify("worker-03", world=self.world, stdout=out), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["machine"], fi.digest("m1-", "fleet-integrations-v1", MACHINE))
        self.assertNotIn(MACHINE, out.getvalue())



class Audit(Base):
    """Diagnóstico de uma máquina própria antes da adoção: só leituras e nunca `verified`."""

    def setUp(self):
        super().setUp()
        self.world.target.marker = ""

    def audit(self, req=None, **kw):
        req = req or request(action="audit", **kw)
        out = io.StringIO()
        code = fi.main(stdin=io.BytesIO(json.dumps(req).encode()), stdout=out, world=self.world)
        text = out.getvalue()
        self.assertEqual(text.count("\n"), 1)
        reply = json.loads(text)
        self.assertIs(reply["verified"], False)
        # Nenhum ID nem detalhe privado: nem do pedido, nem observado.
        for secret in (TOKEN, MACHINE, ENV, DESKTOP_ENV, req["externalId"], req.get("bootId"), NODEKEY[8:], POOL_URL,
                       "100.64.0.10", "tail0.ts.net", REV, fi.digest("m1-", "fleet-integrations-v1", MACHINE)):
            if secret:
                self.assertNotIn(secret, text)
        if "checks" in reply:
            self.assertEqual(set(reply), {"version", "status", "reason", "verified", "checks"})
            self.assertEqual((code, reply["status"], reply["reason"]), (3, "blocked", "audit_only"))
            for check in reply["checks"].values():
                self.assertEqual(set(check), {"status", "reason"})
        else:
            self.assertEqual(set(reply), {"version", "status", "reason", "verified"})
        return code, reply

    def assertNoState(self):
        self.assertFalse(self.world.state_home.exists())
        effects = [c for c in self.world.target.calls if c[0] in ("agenthome-apply", "harness-add")]
        self.assertEqual(effects, [])

    def test_all_requirements_before_adoption(self):
        _, reply = self.audit()
        self.assertEqual(reply["checks"], {
            "identity": {"status": "ok", "reason": "identity_verified"},
            "marker": {"status": "blocked", "reason": "marker_missing"},
            "agentHome": {"status": "ok", "reason": "revision_applied"},
            "transport": {"status": "ok", "reason": "transport_verified"},
            "cpa": {"status": "ok", "reason": "cpa_profiles_verified"},
            "desktop": {"status": "ok", "reason": "desktop_linked"}})
        # Identidade sozinha primeiro, depois os requisitos, o pool sem credenciais e a prova final.
        self.assertEqual(self.world.target.calls,
                         [["probe"], ["probe", "agenthome", "tailscale", "cpa"], ["reach", POOL_URL], ["probe"]])
        self.assertNoState()

    def test_present_marker_is_verified_and_normal_path_unchanged(self):
        self.assertEqual(self.call()[1]["reason"], "not_adopted")
        self.world.state_home.joinpath("receipts", "step-0001.json").unlink()
        self.world.target.marker = "v1:worker-03:2:" + ids("ssh")[0]
        _, reply = self.audit(requestId="step-0002")
        self.assertEqual(reply["checks"]["marker"], {"status": "ok", "reason": "marker_verified"})

    def test_divergent_marker_is_refused_before_other_probes(self):
        for marker, reason in (("v1:other:2:" + ids("ssh")[0], "marker_mismatch"),
                               ("v1:worker-03:1:" + ids("ssh")[0], "generation_mismatch"),
                               ("v1:worker-03:3:" + ids("ssh")[0], "stale_generation"),
                               ("garbage", "marker_invalid")):
            with self.subTest(reason=reason):
                self.world.target.calls.clear()
                self.world.target.marker = marker
                code, reply = self.audit()
                self.assertEqual((code, reply["status"], reply["reason"]), (3, "blocked", reason))
                self.assertEqual(self.world.target.calls, [["probe"]])
        self.assertNoState()

    def test_observed_identity_divergence_is_refused_before_other_probes(self):
        for change, reason in ((dict(env="env-other"), "environment_mismatch"),
                               (dict(machine="f" * 32), "identity_mismatch"),
                               (dict(boot="99999999-2222-4333-8444-555555555555"), "boot_mismatch")):
            with self.subTest(reason=reason):
                self.world.target = Target("ssh")
                self.world.target.marker = ""
                for k, v in change.items():
                    setattr(self.world.target, k, v)
                self.assertEqual(self.audit()[1]["reason"], reason)
                self.assertEqual(self.world.target.calls, [["probe"]])
                self.assertEqual(self.world.tools, [])
        self.assertNoState()

    def test_incomplete_or_divergent_policy_is_refused_without_contact(self):
        cfg = config()
        del cfg["machines"]["worker-03"]["machine"]
        cases = [(cfg, request(action="audit"), "identity_unpinned"),
                 (config(), request(action="audit", name="other"), "machine_unapproved"),
                 (config(), request(action="audit", generation=3), "generation_mismatch"),
                 (config(), request(action="audit", externalId="h1-" + "0" * 32), "identity_mismatch"),
                 (config(), request(action="audit", environmentId="env-other"), "environment_mismatch"),
                 (config(), request(action="audit", target="other@100.64.0.11"), "target_mismatch"),
                 (config(machines={}, provision={"worker-03": {"provider": "ssh",
                                                                "route": config()["machines"]["worker-03"]["route"]}}),
                  request(action="audit"), "machine_unapproved")]
        for cfg, req, reason in cases:
            with self.subTest(reason=reason):
                self.write_config(cfg)
                code, reply = self.audit(req)
                self.assertEqual((code, reply["status"], reply["reason"]), (3, "blocked", reason))
        self.assertEqual(self.world.target.calls, [])
        self.assertNoState()

    def test_never_configures_even_when_apply_is_allowed(self):
        self.write_config(config(apply={"agentHome": True, "cpa": True}))
        self.world.target.ah["ah_head"] = "b" * 40
        del self.world.target.plan["claude-work"]
        _, reply = self.audit()
        self.assertEqual(reply["checks"]["agentHome"], {"status": "blocked", "reason": "revision_mismatch"})
        self.assertEqual(reply["checks"]["cpa"], {"status": "blocked", "reason": "cpa_profile_missing"})
        self.assertNoState()

    def test_failures_are_reported_per_requirement(self):
        self.world.target.ts["BackendState"] = "NeedsLogin"
        self.world.mcp_error = "link_missing"
        self.world.target.http = "000"
        _, reply = self.audit()
        self.assertEqual(reply["checks"]["transport"]["reason"], "transport_login_required")
        self.assertEqual(reply["checks"]["desktop"]["reason"], "desktop_link_missing")
        self.assertEqual(reply["checks"]["cpa"]["reason"], "cpa_unreachable")
        self.assertEqual(reply["checks"]["agentHome"]["status"], "ok")

    def test_only_requested_requirements_are_checked(self):
        req = request(action="audit", profile=profile(transport="", cpa="", desktop="optional"))
        _, reply = self.audit(req)
        self.assertEqual(set(reply["checks"]), {"identity", "marker", "agentHome"})
        self.assertEqual(self.world.tools, [])

    def test_existing_state_is_read_not_written(self):
        state = self.world.state_home
        state.mkdir(mode=0o700)
        path = state / "generations.json"
        path.write_text(json.dumps({"worker-03": 2}))
        os.chmod(path, 0o600)
        before = sorted((p.name, p.stat().st_mtime_ns, p.read_bytes()) for p in state.iterdir())
        self.assertEqual(self.audit()[1]["reason"], "audit_only")
        self.assertEqual(sorted((p.name, p.stat().st_mtime_ns, p.read_bytes()) for p in state.iterdir()), before)
        path.write_text(json.dumps({"worker-03": 5}))
        self.world.target.calls.clear()
        self.assertEqual(self.audit()[1]["reason"], "stale_generation")
        self.assertEqual(self.world.target.calls, [])

    def test_boot_change_discards_every_check(self):
        self.world.target.boots = [BOOT, BOOT, "99999999-2222-4333-8444-555555555555"]
        code, reply = self.audit()
        self.assertEqual((code, reply["reason"]), (3, "boot_changed"))
        self.assertNotIn("checks", reply)

    def test_cloud_and_bad_requests_are_refused(self):
        self.write_config(config("anthropic"))
        code, reply = self.audit(request("anthropic", action="audit"))
        self.assertEqual((code, reply["status"], reply["reason"]), (2, "failed", "audit_unsupported"))
        bad = request(action="audit")
        del bad["bootId"]
        self.assertEqual(self.audit(bad)[1]["reason"], "invalid_request")
        none = request(action="audit", profile=profile(agentHomeSync=False, revision="", transport="", cpa="",
                                                        desktop=""))
        self.assertEqual(self.audit(none)[1]["reason"], "no_requirements")
        self.assertEqual(self.world.target.calls, [])

    def test_local_route(self):
        cfg = config("local")
        cfg["machines"]["worker-03"]["route"] = {"kind": "local"}
        self.write_config(cfg)
        self.assertEqual(self.audit(request("local", action="audit"))[1]["reason"], "audit_only")

    def test_reply_without_valid_checks_is_never_emitted(self):
        out = io.StringIO()
        reply = {"version": 1, "status": "blocked", "reason": "audit_only", "verified": False,
                 "checks": {"identity": {"status": "ok", "reason": "x", "evidence": "m1-..."}}}
        self.assertEqual(fi.emit(out, reply), 4)
        self.assertEqual(json.loads(out.getvalue())["reason"], "internal_error")


if __name__ == "__main__":
    unittest.main()
