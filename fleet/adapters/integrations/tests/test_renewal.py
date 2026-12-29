"""Renovação automática da autorização CPA (`cpa-renew`). Offline: emissor, destino e pool simulados."""

import datetime as dt
import io
import json
import unittest

import test_integrations as t
import test_rc30 as r

fi = t.fi
ISSUER = r.ISSUER


class RenewTarget(r.Rc30Target):
    """Destino em que a entrega pode falhar sem substituir a chave."""

    def __init__(self, provider):
        super().__init__(provider)
        self.install_state = "ok"

    def run(self, args, timeout, secret=None):
        if args[0] == "cpa-grant-install" and self.install_state != "ok":
            self.calls.append(list(args))
            if secret is not None:
                self.secrets.append((args[0], secret))
            return 0, ("fleet-integrations=1\ngrant=%s\nend=1\n" % self.install_state).encode()
        return super().run(args, timeout, secret=secret)


class Renewal(r.Rc30Base):
    def setUp(self):
        super().setUp()
        self.world.target = RenewTarget("anthropic")
        self.world.target.install()
        self.renew_reply, self.renew_rc = None, 0
        self.status_reply, self.status_rc = {"state": "absent"}, 0
        self.renews, self.statuses = [], []
        issue = self.world.tool

        def tool(spec, args, timeout=30):
            if spec["argv"][0] != ISSUER or args[0] == "issue":
                return issue(spec, args, timeout)
            self.world.tools.append((ISSUER, list(args)))
            renewal = args[6]
            if args[0] == "status":
                self.statuses.append(list(args))
                if self.status_rc is None or self.status_rc:
                    return self.status_rc, b""
                return 0, (json.dumps(dict({"version": 1, "pool": "work", "renewal": renewal}, **self.status_reply)) + "\n").encode()
            self.assertEqual(args[0], "renew")
            self.renews.append(list(args))
            if self.renew_rc is None or self.renew_rc:
                return self.renew_rc, b""
            n = self.issued + 1
            reply = {"version": 1, "pool": "work", "renewal": renewal, "state": "issued", "grant": "g-%02d" % n,
                     "key": "wk-%02d-" % n + "a1b2c3d4e5f6a7b8c9d0e1f2",
                     "expiresAt": fi.stamp(self.world.now() + dt.timedelta(hours=12))}
            if self.renew_reply:
                reply.update(self.renew_reply)
                reply = {k: v for k, v in reply.items() if v is not None}
            if "key" in reply:
                self.issued = n
                self.world.target.accepted.add(reply["key"])
            return 0, (json.dumps(reply) + "\n").encode()

        self.world.tool = tool
        self.configure_renewal()
        # A primeira emissão pertence ao caminho `integrations`, nunca à renovação.
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.issued, 1)
        self.at(hours=0)

    def configure_renewal(self, apply=True, machine=True, cpa_auth="grant", before=None):
        tpl = t.template(cpaAuth=cpa_auth)
        if machine is not None:
            tpl["cpaRenew"] = machine
        pools = {"work": {"url": t.POOL_URL, "grant": {"argv": [ISSUER, "work"], "sha256": "7" * 64}}}
        if before is not None:
            pools["work"]["renewBeforeSeconds"] = before
        cfg = t.config("anthropic", machines={}, provision={"worker-03": tpl}, pools=pools,
                       apply={"agentHomeInstall": True, "cpaGrant": True, "cpaRenew": apply})
        cfg["distribution"] = {"url": r.DIST_URL, "revision": t.REV}
        self.write_config(cfg)

    def at(self, **delta):
        moment = t.FakeWorld.now(self.world) + dt.timedelta(**delta)
        self.world.now = lambda: moment

    def renew(self, rid="renew-0001", **kw):
        out = io.StringIO()
        req = dict(t.request("anthropic", action="cpa-renew", requestId=rid), **kw)
        code = fi.main(stdin=io.BytesIO(json.dumps(req).encode()), stdout=out, world=self.world)
        text = out.getvalue()
        self.assertEqual(text.count("\n"), 1)
        reply = json.loads(text)
        self.assertLessEqual(set(reply), {"version", "status", "reason", "externalId", "environmentId", "bootId",
                                          "verified", "expiresAt"})
        self.assertNoKeys(text)
        return code, reply

    def record(self):
        return json.loads((self.world.state_home / "grants.json").read_text())["worker-03"]

    # -- casos positivos

    def test_far_from_expiry_only_verifies(self):
        code, reply = self.renew()
        self.assertEqual((code, reply["status"], reply["reason"], reply["verified"]), (0, "ok", "cpa_grant_current", True))
        self.assertEqual(reply["expiresAt"], self.record()["expiresAt"])
        self.assertEqual(self.renews, [])
        self.assertNotIn("cpa-grant-install", self.actions()[-3:])

    def test_unavailable_catalog_after_install_preserves_pending_until_proof(self):
        self.at(hours=11)
        target = self.world.target
        run = target.run

        def drop_proof(args, timeout, secret=None):
            if args[0] == "cpa-grant" and self.issued == 2:
                return None, b""
            return run(args, timeout, secret)

        target.run = drop_proof
        self.assertEqual(self.renew()[1]["reason"], "cpa_unreachable")
        self.assertEqual(self.record()["grant"], "g-01")
        self.assertEqual(self.record()["pending"]["next"]["grant"], "g-02")
        target.run = run
        self.assertEqual(self.renew("renew-proof")[1]["reason"], "cpa_grant_renewed")
        self.assertEqual(self.record()["grant"], "g-02")
        self.assertEqual(len(self.renews), 1)

    def test_rejection_during_integration_survives_expiry(self):
        self.world.target.accepted.clear()
        self.assertEqual(self.call(t.request("anthropic", requestId="step-reject"))[1]["reason"], "cpa_grant_rejected")
        self.at(hours=13)
        self.assertEqual(self.call(t.request("anthropic", requestId="step-after"))[1]["reason"], "cpa_grant_revoked")
        self.assertEqual(self.issued, 1)

    def test_final_identity_change_never_promotes_installed_key(self):
        self.at(hours=11)
        target = self.world.target
        run = target.run

        def switch_environment(args, timeout, secret=None):
            if args[0] == "probe" and self.issued == 2:
                target.env = "different"
            return run(args, timeout, secret)

        target.run = switch_environment
        self.assertEqual(self.renew()[1]["reason"], "environment_mismatch")
        self.assertEqual(self.record()["grant"], "g-01")
        self.assertEqual(self.record()["pending"]["stage"], "install")
        self.assertEqual(len(self.renews), 1)

    def test_pool_refuses_the_replacement(self):
        self.at(hours=11)
        target = self.world.target
        run = target.run

        def reject_replacement(args, timeout, secret=None):
            if args[0] == "cpa-grant-install":
                target.accepted.discard(secret)
            return run(args, timeout, secret)

        target.run = reject_replacement
        self.assertEqual(self.renew()[1]["reason"], "cpa_grant_revoked")
        self.assertEqual(self.record()["revoked"]["by"], "pool")
        self.assertEqual(self.renew("renew-another")[1]["reason"], "cpa_grant_revoked")
        self.assertEqual(len(self.renews), 1)

    def test_renews_inside_the_window_delivers_and_proves_the_new_key(self):
        old = self.record()
        self.at(hours=11)
        self.world.target.secrets.clear()
        code, reply = self.renew()
        self.assertEqual((code, reply["reason"]), (0, "cpa_grant_renewed"), reply)
        new = self.record()
        self.assertEqual((new["grant"], new["renewedFrom"], new["renewals"]), ("g-02", "g-01", 1))
        self.assertNotIn("pending", new)
        self.assertEqual(reply["expiresAt"], new["expiresAt"])
        self.assertGreater(fi.parse_stamp(new["expiresAt"]), fi.parse_stamp(old["expiresAt"]))
        self.assertEqual(self.renews[0][:6], ["renew", "worker-03", "2", t.ENV, "work", "g-01"])
        self.assertRegex(self.renews[0][6], r"^rn-[0-9a-f]{32}$")
        # A chave nova substituiu a reconhecida e seguiu só no stdin da entrega.
        self.assertEqual([a for a, _ in self.world.target.secrets], ["cpa-grant-install"])
        self.assertEqual(self.world.target.file_key, self.world.target.secrets[0][1])
        receipt = json.loads((self.world.state_home / "receipts" / "renew-0001.json").read_text())
        self.assertEqual([a["requirement"] for a in receipt["applied"]], ["cpaRenew"])
        self.assertNoKeys()
        # Logo a seguir já não está na janela: não volta a pedir.
        self.assertEqual(self.renew("renew-0002")[1]["reason"], "cpa_grant_current")
        self.assertEqual(len(self.renews), 1)

    def test_window_is_configurable_and_bounded(self):
        self.configure_renewal(before=3 * 3600)
        self.at(hours=9, minutes=30)
        self.assertEqual(self.renew()[1]["reason"], "cpa_grant_renewed")
        for bad in (60, 50000, True, "7200"):
            self.configure_renewal(before=bad)
            self.assertEqual(self.renew("renew-%s" % bad)[1]["reason"], "config_invalid", bad)

    def test_same_request_never_runs_twice(self):
        self.at(hours=11)
        first = self.renew()
        calls = len(self.world.target.calls)
        self.assertEqual(self.renew(), first)
        self.assertEqual((len(self.renews), len(self.world.target.calls)), (1, calls))
        other = t.request("anthropic", action="cpa-renew", requestId="renew-0001", port=1)
        out = io.StringIO()
        fi.main(stdin=io.BytesIO(json.dumps(other).encode()), stdout=out, world=self.world)
        self.assertEqual(json.loads(out.getvalue())["reason"], "request_conflict")

    # -- opt-in e identificação

    def test_renewal_is_opt_in_in_policy_and_per_machine(self):
        self.at(hours=11)
        self.configure_renewal(apply=False)
        calls = len(self.world.target.calls)
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_renewal_not_allowed")
        self.configure_renewal(machine=None)
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_renewal_unapproved")
        self.configure_renewal(machine=False)
        self.assertEqual(self.renew("renew-c")[1]["reason"], "cpa_renewal_unapproved")
        self.configure_renewal(cpa_auth="harness")
        self.assertEqual(self.renew("renew-d")[1]["reason"], "config_invalid")
        self.configure_renewal(machine="yes")
        self.assertEqual(self.renew("renew-e")[1]["reason"], "config_invalid")
        self.assertEqual((self.renews, len(self.world.target.calls)), ([], calls))

    def test_identity_and_generation_are_fenced_before_any_issue(self):
        self.at(hours=11)
        # Sem registo para este ambiente nem se contacta o destino.
        for rid, kw, reason in (("renew-env", {"environmentId": "env-other-0001"}, "cpa_renewal_no_grant"),
                                ("renew-gen", {"generation": 3}, "not_adopted"),
                                ("renew-old", {"generation": 1}, "stale_generation"),
                                ("renew-boot", {"bootId": "99999999-2222-4333-8444-555555555555"}, "boot_mismatch"),
                                ("renew-prov", {"provider": "ssh"}, "provider_mismatch")):
            self.assertEqual(self.renew(rid, **kw)[1]["reason"], reason, rid)
        self.assertEqual(self.renews, [])
        self.world.target.machine = "fedcba9876543210fedcba9876543210"
        self.assertEqual(self.renew("renew-swap")[1]["reason"], "identity_mismatch")
        self.assertEqual(self.renews, [])

    def test_never_makes_the_first_issue(self):
        (self.world.state_home / "grants.json").write_text("{}\n")
        self.at(hours=11)
        self.assertEqual(self.renew()[1]["reason"], "cpa_renewal_no_grant")
        self.assertEqual((self.renews, self.issued), ([], 1))

    def test_foreign_or_missing_key_is_never_replaced(self):
        self.at(hours=11)
        self.world.target.file_key = r.PERSONAL
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_grant_unrecognized")
        self.world.target.file_key = None
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_grant_missing")
        self.assertEqual(self.renews, [])

    def test_expired_grant_is_not_renewed(self):
        self.at(hours=12, seconds=1)
        self.assertEqual(self.renew()[1]["reason"], "cpa_grant_expired")
        self.assertEqual(self.renews, [])

    # -- revogação

    def test_issuer_revocation_stops_renewal_and_reissue(self):
        self.at(hours=11)
        self.renew_reply = {"state": "revoked", "grant": None, "key": None, "expiresAt": None}
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_grant_revoked")
        self.assertIn("revoked", self.record())
        calls = len(self.world.target.calls)
        self.renew_reply = None
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_grant_revoked")
        self.assertEqual((len(self.renews), len(self.world.target.calls)), (1, calls))
        # Nem o caminho `integrations` volta a emitir para esta geração, mesmo depois do prazo.
        self.at(hours=13)
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0009"))[1]["reason"], "cpa_grant_revoked")
        self.assertEqual(self.issued, 1)

    def test_pool_refusing_a_valid_key_counts_as_revocation(self):
        self.at(hours=11)
        self.world.target.accepted.clear()
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_grant_revoked")
        self.assertEqual(self.renews, [])
        self.assertEqual(self.record()["revoked"]["by"], "pool")

    def test_refused_renewal_leaves_the_grant_and_can_retry(self):
        self.at(hours=11)
        self.renew_reply = {"state": "refused", "grant": None, "key": None, "expiresAt": None}
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_renewal_refused")
        self.assertNotIn("pending", self.record())
        self.renew_reply = None
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_grant_renewed")

    # -- incerteza e reconciliação

    def test_uncertain_issue_is_reconciled_never_repeated(self):
        self.at(hours=11)
        for rc in (None, 1):
            self.renew_rc = rc
            code, reply = self.renew("renew-%s" % rc)
            self.assertEqual((code, reply["status"], reply["reason"]), (5, "uncertain", "cpa_renewal_unconfirmed"))
            self.assertEqual(self.record()["pending"]["stage"], "issue")
            # A consulta falha: continua por confirmar e não há segunda emissão.
            self.status_rc = None
            self.assertEqual(self.renew("renew-q%s" % rc)[1]["reason"], "cpa_renewal_unconfirmed")
            self.assertEqual(len(self.renews), 1)
            self.status_rc = 0
            self.status_reply = {"state": "absent"}
            self.renew_rc = 0
            self.assertEqual(self.renew("renew-ok%s" % rc)[1]["reason"], "cpa_grant_renewed")
            self.assertEqual(len(self.renews), 2)
            self.assertNotEqual(self.renews[0][6], self.renews[1][6])
            self.assertEqual(self.statuses[-1][6], self.renews[0][6])
            self.renews.clear()
            self.at(hours=22)

    def test_issued_but_lost_key_is_orphaned_and_blocks_issue(self):
        self.at(hours=11)
        self.renew_rc = None
        self.renew("renew-a")
        self.status_reply = {"state": "issued", "grant": "g-77", "expiresAt": fi.stamp(self.world.now() + dt.timedelta(hours=12))}
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_renewal_orphaned")
        self.assertEqual(self.record()["orphan"]["grant"], "g-77")
        self.renew_rc = 0
        self.assertEqual(self.renew("renew-c")[1]["reason"], "cpa_renewal_orphaned")
        self.assertEqual(len(self.renews), 1)
        self.at(hours=12, seconds=1)
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0009"))[1]["reason"], "cpa_renewal_orphaned")
        self.assertEqual(self.issued, 1)
        # Depois do prazo da autorização perdida, deixa de bloquear. A atual também expirou.
        self.at(hours=23, minutes=1)
        self.assertEqual(self.renew("renew-d")[1]["reason"], "cpa_grant_expired")
        self.assertNotIn("orphan", self.record())

    def test_status_with_a_key_is_refused(self):
        self.at(hours=11)
        self.renew_rc = None
        self.renew("renew-a")
        self.status_reply = {"state": "issued", "grant": "g-77", "key": "wk-77-a1b2c3d4e5f6a7b8c9d0e1f2",
                             "expiresAt": fi.stamp(self.world.now() + dt.timedelta(hours=12))}
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_renewal_unconfirmed")
        self.assertEqual(self.record()["pending"]["stage"], "issue")
        self.assertNotIn("wk-77-a1b2c3d4e5f6a7b8c9d0e1f2", (self.world.state_home / "grants.json").read_text())

    def test_lost_delivery_is_confirmed_on_the_target_without_reissue(self):
        self.at(hours=11)
        self.world.target.lost.add("cpa-grant-install")
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_renewal_unconfirmed")
        self.assertEqual(self.record()["pending"]["stage"], "install")
        self.world.target.lost.clear()
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_grant_renewed")
        self.assertEqual((len(self.renews), self.record()["grant"]), (1, "g-02"))
        self.assertNoKeys()

    def test_failed_delivery_orphans_the_new_grant(self):
        self.at(hours=11)
        self.world.target.install_state = "conflict"
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_grant_install_failed")
        rec = self.record()
        self.assertEqual((rec["grant"], rec["orphan"]["grant"]), ("g-01", "g-02"))
        self.world.target.install_state = "ok"
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_renewal_orphaned")
        self.assertEqual(len(self.renews), 1)

    def test_delivery_lost_and_not_applied_orphans_without_reissue(self):
        self.at(hours=11)
        self.world.target.install_state = "failed"
        self.world.target.lost.add("cpa-grant-install")
        orig = self.world.target.run

        def lost(args, timeout, secret=None):
            if args[0] == "cpa-grant-install":
                orig(args, timeout, secret=secret)
                return None, b""
            return orig(args, timeout, secret=secret)

        self.world.target.run = lost
        self.assertEqual(self.renew("renew-a")[1]["reason"], "cpa_renewal_unconfirmed")
        self.world.target.run = orig
        self.assertEqual(self.renew("renew-b")[1]["reason"], "cpa_renewal_orphaned")
        self.assertEqual((len(self.renews), self.record()["grant"]), (1, "g-01"))

    def test_issuer_replies_outside_the_contract(self):
        self.at(hours=11)
        now = self.world.now()
        before = self.actions().count("cpa-grant-install")
        cases = ({"grant": "g-01"},
                 {"expiresAt": fi.stamp(now + dt.timedelta(minutes=30))},
                 {"expiresAt": fi.stamp(now + dt.timedelta(hours=25))})
        for i, case in enumerate(cases):
            rec = self.record()
            rec.pop("orphan", None)
            data = json.loads((self.world.state_home / "grants.json").read_text())
            data["worker-03"] = rec
            fi.write_private(self.world.state_home / "grants.json", data)
            self.renew_reply = case
            self.assertEqual(self.renew("renew-%d" % i)[1]["reason"], "cpa_renewal_invalid", case)
            self.assertIn("orphan", self.record())
        self.assertEqual(self.actions().count("cpa-grant-install"), before)
        for i, case in enumerate(({"pool": "personal"}, {"version": True}, {"extra": 1}, {"key": "short"},
                                  {"state": "absent"}, {"renewal": "rn-other"})):
            rec = self.record()
            rec.pop("orphan", None)
            rec.pop("pending", None)
            data = {"worker-03": rec}
            fi.write_private(self.world.state_home / "grants.json", data)
            self.renew_reply = case
            self.assertEqual(self.renew("renew-x%d" % i)[1]["reason"], "cpa_renewal_unconfirmed", case)
            self.assertEqual(self.record()["pending"]["stage"], "issue")


if __name__ == "__main__":
    unittest.main()
