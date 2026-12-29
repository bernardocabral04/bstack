"""Cuts that do not need the machine being cut: T3 directions, control path and CPA grants."""

import hashlib
import json
import os
import sys

from test_fleet_mesh import ADAPTER, Lab

# Issuer stand-in. State in issuer.json: {"record": …, "generation": …, "revoked": …, "inPool": […]}.
# `old` answers like an issuer without revoke-generation. Plain `revoke` works, so a fallback would show.
ISSUER = r'''
import json, sys
from pathlib import Path
op, base, *rest = sys.argv[1:]
path = Path(base) / "issuer.json"
world = json.loads(path.read_text())
with (Path(base) / "calls").open("a") as f:
    f.write(op + "\n")
if world.get("old") and op in ("revoke-generation", "retire-generation"):
    sys.exit(2)
if world.get("down"):
    sys.exit(4)
if op == "show":
    print(json.dumps(world["rows"]))
elif op == "retire-generation":
    pool, name, generation, environment = rest
    print(json.dumps({"record": pool + "/" + name, "generation": int(generation), "state": "retired",
                      "stillInPool": ["g-1"] if world.get("stuck") else []}))
else:
    pool, name, *condition = rest
    row = next(r for r in world["rows"] if r["record"] == pool + "/" + name)
    if world.get("race"):
        row.update(generation=row["generation"] + 1, current="g-new", inPool=["g-new", *world.get("left", [])])
    if world.get("lost"):
        world["rows"] = []
    refused = op == "revoke-generation" and (
        int(condition[0]) != row["generation"] or condition[1] not in ("-", row["environmentId"]))
    if not refused:
        row["revoked"] = True
        if not world.get("stuck"):
            row["inPool"] = []
    if world.get("dies"):
        world["down"] = True
    path.write_text(json.dumps(world))
    sys.exit(3 if refused else 0)
'''


class SourceCannotPrevent(Lab):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.pair()
        self.assertTrue(self.call("link", self.a, self.b)["verified"])

    def assert_cut(self, reason):
        out = self.call("revoke", self.a, self.b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", reason, True))
        self.assertEqual(self.sessions("B"), [])
        self.assertNotIn(self.direction(self.a, self.b), self.state()["links"])

    def test_source_that_refuses_to_unlink(self):
        self.world.edit(lambda w: w.update(unlinkIgnored=True))
        self.assert_cut("revoked_source_unconfirmed")
        # Its own entry survives and opens nothing: the session is gone at the destination.
        self.assertTrue(self.world.load()["envs"]["A"]["links"])
        self.assertEqual(self.call("link", self.a, self.b)["reason"], "direction_revoked")

    def test_source_that_claims_another_identity(self):
        self.envs["A"].pop("environmentIdFile")
        self.servers["A"].claims["A"] = "alien"
        self.assert_cut("revoked_source_unconfirmed")

    def test_source_that_rejects_the_operator(self):
        self.envs["A"].pop("environmentIdFile")
        self.envs["A"]["mcp"]["tokenCommand"] = [sys.executable, "-I", "-c", "print('refused-token')"]
        self.assert_cut("revoked_source_unconfirmed")

    def test_broken_or_missing_policy_never_keeps_access(self):
        self.configure()
        self.write("policy.json", {"version": 1, "grants": "broken"})
        self.assertEqual(self.call("renew", self.a, self.b, configure=False)["reason"], "policy_invalid")
        out = self.call("revoke", self.a, self.b, configure=False)
        self.assertEqual((out["reason"], self.sessions("B")), ("revoked", []))

    def test_destination_returns_and_the_same_cut_finishes(self):
        self.set_online("B", False)
        for _ in range(2):
            out = self.call("revoke", self.a, self.b)
            self.assertEqual((out["status"], out["reason"]), ("blocked", "cancellation_unconfirmed"))
        self.grant(self.a, self.b, issued=0.0001, gid="newer")
        self.set_online("B", True)
        self.assertEqual(len(self.sessions("B")), 1)
        self.assertNotIn("linked", self.call("link", self.a, self.b)["reason"])
        self.assert_cut("revoked")

    def test_destination_that_lies_is_pending_with_its_reason(self):
        self.envs["B"].pop("environmentIdFile")
        self.servers["B"].claims["B"] = "alien"
        self.assertEqual(self.call("revoke", self.a, self.b)["reason"], "cancellation_unconfirmed")
        self.assertEqual(self.state()["revoked"][self.direction(self.a, self.b)]["unconfirmed"], "identity_mismatch")


class Preflight(Lab):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.pair()
        self.envs["B"]["controlVia"] = []

    def check(self, reason, status="blocked"):
        before = self.world.load()
        out = self.call("preflight", self.a, self.b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), (status, reason, False))
        self.assertEqual(self.world.load(), before)
        return out

    def test_reads_files_only(self):
        self.set_online("A", False)
        self.set_online("B", False)
        self.assertIn("expiresAt", self.check("preflight_ready", "ok"))
        self.assertFalse((self.home / "state.json").exists())

    def test_control_path(self):
        self.envs["B"]["controlVia"] = ["relay", "A"]
        self.check("control_path_through_source")
        self.envs["B"]["controlVia"] = ["relay"]
        self.check("preflight_ready", "ok")
        del self.envs["B"]["controlVia"]
        self.check("control_path_undeclared")
        for bad in ("A", [1], ["A", "A"], [""], None):
            self.envs["B"]["controlVia"] = bad
            self.check("environments_invalid")

    def test_missing_conditions(self):
        base = self.envs["B"]["t3"].pop("baseDir")
        self.check("cancellation_evidence_missing")
        self.envs["B"]["runIndexCommand"] = [sys.executable, "-I", str(ADAPTER), "--run-index", base]
        self.check("preflight_ready", "ok")
        mcp = self.envs["A"].pop("mcp")
        self.check("proof_interface_missing")
        self.envs["A"]["mcp"] = mcp
        self.grants[0]["source"] = {**self.a, "generation": 7}
        self.check("generation_mismatch")

    def test_revoked_direction_is_not_ready(self):
        self.assertTrue(self.call("link", self.a, self.b)["verified"])
        self.assertTrue(self.call("revoke", self.a, self.b)["verified"])
        before = self.state()
        self.assertEqual(self.call("preflight", self.a, self.b)["reason"], "direction_revoked")
        self.assertEqual(self.state(), before)


class CpaCut(Lab):
    def setUp(self):
        super().setUp()
        self.issuer = self.tmp / "issuer"
        self.issuer.mkdir()
        script = self.tmp / "fake-issuer"
        script.write_text(f"#!{sys.executable} -I\n" + ISSUER)
        script.chmod(0o700)
        self.pool = {"argv": [str(script)], "sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
                     "directory": str(self.issuer), "controlVia": ["env-hub"]}
        self.rows(self.row())

    def row(self, name="d", generation=1, **kw):
        return {"record": "work/" + name, "generation": generation, "current": "g-1", "pending": None,
                "revoked": False, "inPool": ["g-1"], "environmentId": "env-" + name, **kw}

    def rows(self, *rows, **flags):
        (self.issuer / "issuer.json").write_text(json.dumps({"rows": list(rows), **flags}))

    def seen(self):
        return json.loads((self.issuer / "issuer.json").read_text())["rows"]

    def calls(self):
        path = self.issuer / "calls"
        return path.read_text().split() if path.exists() else []

    def cut(self, expected, action="cpa-revoke", mode=0o600, **extra):
        self.write("cpa.json", {"version": 1, "pools": {"work": self.pool}}, mode)
        req = {"version": 1, "action": action, "requestId": "cut-" + os.urandom(3).hex(), "name": "d",
               "generation": 1, "environmentId": "env-d", "cpa": "work", **extra}
        out = self.raw(json.dumps(req))
        self.assertEqual((out["status"], out["reason"]), expected)
        self.assertEqual(out["verified"], expected[0] == "ok" and action == "cpa-revoke")
        return out

    def test_revokes_one_machine_and_repeats_without_effect(self):
        self.rows(self.row(), self.row("c", current="g-2", inPool=["g-2"]))
        self.cut(("ok", "cpa_revoked"))
        self.assertEqual([r["inPool"] for r in self.seen()], [[], ["g-2"]])
        self.cut(("ok", "cpa_revoked"))
        self.assertEqual(self.calls(), ["show", "revoke-generation", "show", "show"])

    def test_never_touches_a_newer_generation(self):
        self.rows(self.row(generation=2))
        self.cut(("ok", "cpa_superseded"))
        self.rows(self.row(generation=2, inPool=["g-0", "g-1"]))
        self.cut(("blocked", "cpa_keys_left"))
        self.assertEqual(set(self.calls()), {"show"})

    def test_generation_issued_during_the_cut_survives(self):
        self.rows(self.row(), race=True)
        self.cut(("ok", "cpa_superseded"))
        self.assertEqual((self.seen()[0]["revoked"], self.seen()[0]["inPool"]), (False, ["g-new"]))
        self.rows(self.row(), race=True, left=["g-1"])
        self.cut(("blocked", "cpa_keys_left"))
        self.assertFalse(self.seen()[0]["revoked"])

    def test_issuer_without_the_condition_is_never_asked_by_name(self):
        self.rows(self.row(), old=True)
        for _ in range(2):
            self.cut(("blocked", "cpa_issuer_unsupported"))
        self.assertEqual(self.seen(), [self.row()])
        self.assertNotIn("revoke", self.calls())

    def test_same_generation_of_another_environment_is_left_alone(self):
        self.rows(self.row(environmentId="env-other"))
        self.cut(("blocked", "cpa_identity_mismatch"))
        self.assertEqual(self.seen()[0]["inPool"], ["g-1"])
        # Once the operator has settled it, no key is left to withdraw.
        self.rows(self.row(environmentId="env-other", revoked=True, inPool=[]))
        self.cut(("ok", "cpa_revoked"))
        # A machine that left before its environment was seen is still cut by generation.
        self.rows(self.row())
        self.cut(("ok", "cpa_revoked"), environmentId="")

    def test_generation_without_a_grant(self):
        self.rows()
        self.cut(("ok", "cpa_retired"))
        self.rows(self.row())
        self.cut(("ok", "cpa_retired"), generation=2)
        self.assertEqual(self.calls(), ["show", "retire-generation"] * 2)
        self.assertEqual(self.seen(), [self.row()])

    def test_retirement_requires_positive_proof(self):
        self.rows(old=True)
        self.cut(("blocked", "cpa_issuer_unsupported"))
        self.rows(stuck=True)
        self.cut(("uncertain", "cpa_revoke_unconfirmed"))
        self.assertNotIn("revoke", self.calls())

    def test_only_the_issuer_confirms(self):
        self.rows(self.row(), down=True)
        self.cut(("blocked", "cpa_issuer_unreachable"))
        self.rows(self.row(), stuck=True)
        self.cut(("blocked", "cpa_keys_left"))
        self.rows(self.row(), dies=True)
        self.cut(("uncertain", "cpa_revoke_unconfirmed"))
        self.rows(self.row(), lost=True)
        self.cut(("uncertain", "cpa_revoke_unconfirmed"))

    def test_configuration_is_private_pinned_and_strict(self):
        self.cut(("blocked", "policy_insecure"), mode=0o644)
        good = self.pool
        for change, reason in (({"sha256": "0" * 64}, "cpa_issuer_not_approved"), ({"argv": ["fleet-issuer"]}, "cpa_config_invalid"),
                               ({"extra": 1}, "cpa_config_invalid"), ({"directory": "relative"}, "cpa_config_invalid"),
                               ({"controlVia": "hub"}, "cpa_config_invalid")):
            self.pool = {**good, **change}
            self.cut(("blocked", reason))
        self.pool = good
        self.cut(("blocked", "cpa_pool_unknown"), cpa="other")
        for bad in ({"generation": True}, {"generation": 0}, {"name": "../d"}, {"cpa": ""}, {"extra": 1}, {"environmentId": 3}):
            self.cut(("failed", "invalid_request"), **bad)
        self.assertEqual(self.calls(), [])

    def test_issuer_path_must_avoid_the_machine(self):
        self.cut(("ok", "preflight_ready"), "cpa-preflight")
        self.cut(("blocked", "control_path_through_source"), "cpa-preflight", environmentId="env-hub")
        self.cut(("blocked", "control_path_through_source"), "cpa-preflight", environmentId="")
        del self.pool["controlVia"]
        self.cut(("blocked", "control_path_undeclared"), "cpa-preflight")
        self.assertEqual(self.calls(), [])
