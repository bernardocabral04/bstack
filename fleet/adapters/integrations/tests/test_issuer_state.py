"""Estado CPA no emissor partilhado (`grantState: "issuer"`). Offline: dois coordenadores, um destino e o
núcleo real do `fleet-issuer` com um pool em memória."""

import base64
import datetime as dt
import hashlib
import io
import json
import os
import secrets
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import test_integrations as t
import test_rc30 as r

fi = t.fi
CLIENT = "/usr/local/bin/fleet-issuer"
_loader = SourceFileLoader("fleet_issuer", str(t.HERE.parent / "issuer" / "fleet-issuer"))
_spec = spec_from_loader("fleet_issuer", _loader)
fx = module_from_spec(_spec)
_loader.exec_module(fx)


class Pool:
    """Gestão do pool em memória ligada ao destino simulado: só uma chave no pool é aceite."""

    def __init__(self, target):
        self.target, self.keys, self.fail_add = target, {}, False

    def add(self, pool, grant, key, expires):
        if self.fail_add:
            return False
        self.keys[grant] = key
        self.target.accepted.add(key)
        return True

    def remove(self, pool, grant):
        key = self.keys.pop(grant, None)
        self.target.accepted.discard(key)
        return True


class Shared(r.Rc30Base):
    def setUp(self):
        super().setUp()
        self.world.target = r.Rc30Target("anthropic")
        self.world.target.install()
        self.clock = [t.FakeWorld.now(self.world)]
        self.pool = Pool(self.world.target)
        self.down, self.failing = set(), set()
        base = Path(self.tmp.name) / "issuer"
        base.mkdir(mode=0o700)
        (base / "issuer.secret").write_bytes(base64.b64encode(secrets.token_bytes(32)) + b"\n")
        os.chmod(base / "issuer.secret", 0o600)
        scope = {"pools": {"work"}, "machines": {"worker-03"}, "rate": 60, "sha256": "c" * 64, "pem": ""}
        self.issuer = fx.Issuer(base, cfg={"host": "127.0.0.1", "port": 1, "grace": 2000,
                                           "pools": {"work": {"ttl": 43200, "backend": None}},
                                           "clients": {"coord-a": dict(scope), "coord-b": dict(scope)}},
                                backend=self.pool, now=lambda: self.clock[0])
        self.ops = []
        self.a = self.world
        self.wire(self.a, "coord-a")
        root_b = Path(self.tmp.name) / "b"
        root_b.mkdir(mode=0o700)
        self.b = t.FakeWorld(root_b, "anthropic")
        self.b.target = self.a.target
        self.wire(self.b, "coord-b")
        self.configure_shared()
        code, reply = self.call_as(self.a, t.request("anthropic", requestId="boot-a"))
        self.assertEqual(reply["reason"], "verified")

    def wire(self, world, cid):
        fake = world.tool

        def tool(spec, args, timeout=30):
            if spec["argv"][0] != CLIENT:
                return fake(spec, args, timeout)
            world.tools.append((CLIENT, list(args)))
            self.ops.append((cid, args[0]))
            if cid in self.down or (cid, args[0]) in self.failing:
                return 4, b""
            try:
                code, reply = self.issuer.request(cid, args[0], list(args[1:]))
            except fx.Refuse as stop:
                return stop.code, b""
            return code, (json.dumps(reply) + "\n").encode()

        world.tool = tool
        world.now = lambda: self.clock[0]

    def configure_shared(self, **pool):
        tpl = t.template(cpaAuth="grant", cpaRenew=True)
        pools = {"work": dict({"url": t.POOL_URL, "grantState": "issuer",
                               "grant": {"argv": [CLIENT, "client", "/etc/fleet/client.json"], "sha256": "7" * 64}},
                              **pool)}
        cfg = t.config("anthropic", machines={}, provision={"worker-03": tpl}, pools=pools,
                       apply={"agentHomeInstall": True, "cpaGrant": True, "cpaRenew": True})
        cfg["distribution"] = {"url": r.DIST_URL, "revision": t.REV}
        for world in (self.a, self.b):
            path = world.config_home / "config.json"
            path.write_text(json.dumps(cfg))
            os.chmod(path, 0o600)

    def at(self, **delta):
        self.clock[0] = t.FakeWorld.now(self.world) + dt.timedelta(**delta)

    def call_as(self, world, req):
        out = io.StringIO()
        code = fi.main(stdin=io.BytesIO(json.dumps(req).encode()), stdout=out, world=world)
        text = out.getvalue()
        self.assertEqual(text.count("\n"), 1)
        for key in list(self.pool.keys.values()) + list(world.target.accepted):
            self.assertNotIn(key, text)
        return code, json.loads(text)

    def renew(self, world, rid):
        return self.call_as(world, t.request("anthropic", action="cpa-renew", requestId=rid))[1]

    def current(self):
        return self.issuer.show()[0]

    def target_key(self):
        return self.a.target.file_key

    def assertNoKeysAnywhere(self):
        keys = set(self.pool.keys.values()) | {self.target_key()}
        for world in (self.a, self.b):
            texts = [p.read_text() for p in world.state_home.rglob("*.json")] + [json.dumps(world.tools)]
            for key in keys:
                for text in texts:
                    self.assertNotIn(key, text)
        for path in self.issuer.base.rglob("*"):
            if path.is_file():
                for key in keys:
                    self.assertNotIn(key.encode(), path.read_bytes())

    # -- troca de coordenador

    def test_second_coordinator_without_state_resumes_and_adopts(self):
        self.assertFalse(self.b.state_home.exists())
        first = self.current()["current"]
        self.at(hours=11)
        reply = self.renew(self.b, "renew-b-1")
        self.assertEqual((reply["status"], reply["reason"]), ("ok", "cpa_grant_renewed"))
        now = self.current()
        self.assertNotEqual(now["current"], first)
        self.assertEqual(now["inPool"], [now["current"]])
        gens = json.loads((self.b.state_home / "generations.json").read_text())
        admitted = json.loads((self.b.state_home / "admitted.json").read_text())["worker-03"]
        self.assertEqual(gens, {"worker-03": 2})
        self.assertEqual(admitted["externalId"], t.request("anthropic")["externalId"])
        self.assertTrue(admitted["admittedBy"].startswith("issuer:"))
        # A, com o registo antigo, sincroniza com o emissor e continua a provar a chave atual.
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-2"))[1]["reason"], "verified")
        self.assertEqual(json.loads((self.a.state_home / "grants.json").read_text())["worker-03"]["grant"],
                         now["current"])
        self.assertNoKeysAnywhere()

    def test_far_from_expiry_the_new_coordinator_only_verifies(self):
        reply = self.renew(self.b, "renew-b-1")
        self.assertEqual(reply["reason"], "cpa_grant_current")
        self.assertNotIn(("coord-b", "renew"), self.ops)

    def test_resume_needs_the_same_machine(self):
        self.a.target.machine = "fedcba9876543210fedcba9876543210"
        self.at(hours=11)
        reply = self.renew(self.b, "renew-b-1")
        self.assertEqual(reply["reason"], "cpa_grant_state_mismatch")
        self.assertNotIn(("coord-b", "renew"), self.ops)
        self.assertFalse((self.b.state_home / "generations.json").exists())

    def test_stale_generation_at_the_issuer(self):
        ext = t.request("anthropic")["externalId"]
        rec = self.issuer.show()[0]
        self.assertEqual(rec["generation"], 2)
        fp = fi.digest("m1-", "fleet-integrations-v1", t.MACHINE)
        self.issuer.request("coord-a", "issue", ["worker-03", "3", t.ENV, "work", ext, fp])
        self.at(hours=11)
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "stale_generation")

    # -- dupla emissão e chave perdida

    def test_fresh_foreign_renewal_waits_then_the_lost_key_is_revoked(self):
        self.at(hours=11)
        cur = self.current()["current"]
        rn = "rn-" + secrets.token_hex(16)
        _, lost = self.issuer.request("coord-a", "renew", ["worker-03", "2", t.ENV, "work", cur, rn])
        self.assertIn(lost["key"], self.a.target.accepted)
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_renewal_pending")
        self.assertEqual(self.call_as(self.b, t.request("anthropic", requestId="boot-b"))[1]["reason"], "verified")
        self.at(hours=11, seconds=2001)
        self.assertEqual(self.renew(self.b, "renew-b-2")["reason"], "cpa_renewal_orphaned")
        self.assertNotIn(lost["key"], self.a.target.accepted)
        self.assertEqual(self.current()["current"], cur)
        self.assertEqual(self.renew(self.b, "renew-b-3")["reason"], "cpa_grant_renewed")
        self.assertEqual(len(self.pool.keys), 1)

    def test_delivered_foreign_renewal_is_promoted_without_new_issue(self):
        self.at(hours=11)
        cur = self.current()["current"]
        rn = "rn-" + secrets.token_hex(16)
        _, nxt = self.issuer.request("coord-a", "renew", ["worker-03", "2", t.ENV, "work", cur, rn])
        self.a.target.file_key = nxt["key"]
        # Antes de promover, a integração reconhece a renovação em curso em vez de a recusar.
        self.assertEqual(self.call_as(self.b, t.request("anthropic", requestId="boot-b"))[1]["reason"],
                         "cpa_renewal_pending")
        self.at(hours=11, seconds=2001)
        renews = self.ops.count(("coord-b", "renew"))
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_grant_renewed")
        self.assertEqual(self.ops.count(("coord-b", "renew")), renews)
        self.assertEqual(self.current()["current"], nxt["grant"])
        self.assertEqual(list(self.pool.keys), [nxt["grant"]])

    def test_lost_confirmation_keeps_the_new_key_pending(self):
        self.at(hours=11)
        self.failing.add(("coord-b", "confirm"))
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_renewal_unconfirmed")
        self.assertEqual(len(self.pool.keys), 2)
        self.failing.clear()
        self.assertEqual(self.renew(self.b, "renew-b-2")["reason"], "cpa_grant_renewed")
        self.assertEqual(self.ops.count(("coord-b", "renew")), 1)
        self.assertEqual(len(self.pool.keys), 1)

    def test_issue_through_another_coordinator_returns_the_same_grant(self):
        cur = self.current()["current"]
        self.a.target.file_key = None
        self.assertEqual(self.call_as(self.b, t.request("anthropic", requestId="boot-b"))[1]["reason"], "verified")
        self.assertEqual(self.current()["current"], cur)
        self.assertEqual(len(self.pool.keys), 1)

    # -- falhas e revogação

    def test_unreachable_issuer_blocks_effects_but_not_the_current_proof(self):
        self.down.add("coord-a")
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-2"))[1]["reason"], "verified")
        self.at(hours=11)
        self.assertEqual(self.renew(self.a, "renew-a-1")["reason"], "cpa_grant_state_unavailable")
        self.a.target.file_key = None
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-3"))[1]["reason"],
                         "cpa_grant_state_unavailable")
        self.down.add("coord-b")
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_grant_state_unavailable")
        self.assertEqual(len(self.pool.keys), 1)

    def test_operator_revocation_reaches_every_coordinator(self):
        key = self.target_key()
        self.issuer.revoke_machine("work", "worker-03")
        self.assertNotIn(key, self.a.target.accepted)
        self.at(hours=11)
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_grant_revoked")
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-2"))[1]["reason"],
                         "cpa_grant_revoked")
        self.at(hours=13)
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-3"))[1]["reason"],
                         "cpa_grant_revoked")
        self.assertEqual(self.pool.keys, {})

    def test_generation_retired_before_the_first_issue(self):
        """O gestor retirou a geração 3 antes de o verificador lhe pedir a primeira autorização."""
        self.assertEqual(self.issuer.retire_generation("work", "worker-03", 3, t.ENV)["state"], "retired")
        self.assertEqual(self.issuer.request("coord-a", "lookup", [
            "worker-03", "3", t.ENV, "work", t.request("anthropic")["externalId"],
            fi.digest("m1-", "fleet-integrations-v1", t.MACHINE)])[1]["state"], "retired")
        with self.issuer.locked() as state:
            state["records"].clear()
            state["retired"]["work/worker-03"]["generation"] = 2
            self.issuer.save(state)
        issues = self.ops.count(("coord-a", "issue"))
        self.a.target.file_key = None
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-2"))[1]["reason"],
                         "cpa_grant_revoked")
        self.at(hours=11)
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_grant_revoked")
        self.assertEqual(self.ops.count(("coord-a", "issue")), issues)

    def test_record_unknown_to_the_issuer_never_counts(self):
        with self.issuer.locked() as state:
            state["records"].clear()
            self.issuer.save(state)
        self.assertEqual(self.call_as(self.a, t.request("anthropic", requestId="boot-a-2"))[1]["reason"],
                         "cpa_grant_unrecognized")
        self.assertNotIn("worker-03", json.loads((self.a.state_home / "grants.json").read_text()))
        self.assertEqual(self.ops.count(("coord-a", "issue")), 1)

    def test_refused_backend_issues_nothing(self):
        self.at(hours=11)
        self.pool.fail_add = True
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_renewal_refused")
        self.assertEqual(len(self.pool.keys), 1)

    def test_local_mode_still_needs_local_state(self):
        self.configure_shared(grantState="local")
        self.at(hours=11)
        self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "cpa_renewal_no_grant")

    def test_grant_state_policy_is_strict(self):
        for bad in ({"grantState": "remote"},):
            self.configure_shared(**bad)
            self.assertEqual(self.renew(self.b, "renew-b-1")["reason"], "config_invalid")
        cfg = json.loads((self.b.config_home / "config.json").read_text())
        cfg["pools"]["work"] = {"url": t.POOL_URL, "grantState": "issuer"}
        (self.b.config_home / "config.json").write_text(json.dumps(cfg))
        self.assertEqual(self.renew(self.b, "renew-b-2")["reason"], "config_invalid")


if __name__ == "__main__":
    unittest.main()
