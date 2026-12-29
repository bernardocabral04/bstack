"""Offline tests for the fleet-mesh renew action, with synthetic environments only.

Builds on the Lab in test_fleet_mesh: a private home in a temporary directory, the
synthetic T3 CLI (fake_t3.py) and synthetic MCP servers on loopback.
"""

import datetime as dt
import itertools
import json
import sys
import threading

from test_fleet_mesh import Lab, fm, iso

NAMES = ("A", "B", "C", "D")
DIRECTIONS = list(itertools.permutations(NAMES, 2))


def days_left(out):
    expires = dt.datetime.fromisoformat(out["expiresAt"].replace("Z", "+00:00"))
    return (expires - dt.datetime.now(dt.timezone.utc)) / dt.timedelta(days=1)


class RenewLab(Lab):
    def setUp(self):
        super().setUp()
        self.ids = {}

    def key(self, s, d):
        return fm.direction_key(fm.Identity(**self.ids[s]), fm.Identity(**self.ids[d]))

    def session_of(self, s, d):
        return self.state()["links"][self.key(s, d)]["sessionId"]

    def journal(self, s, d):
        return self.state().get("renewals", {}).get(self.key(s, d))

    def live(self, eid):
        return {x["sessionId"] for x in self.sessions(eid)}

    def renew(self, s, d, **extra):
        return self.call("renew", self.ids[s], self.ids[d], **extra)

    def flag(self, **values):
        self.world.edit(lambda w: w.update(values))

    def linked(self, names, link_days=1):
        """Creates the environments, one grant per direction and a verified link for each."""
        for n in names:
            self.ids[n] = self.env(n)
        dirs = list(itertools.permutations(names, 2))
        for s, d in dirs:
            self.grant(self.ids[s], self.ids[d], gid=f"g-{s}{d}")
        self.flag(linkDays=link_days)
        self.configure()
        for s, d in dirs:
            out = self.call("link", self.ids[s], self.ids[d], configure=False)
            self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "linked", True), (s, d))
        return dirs

    def assert_renewed(self, out, where=None):
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "renewed", True), where)
        self.assertIn("expiresAt", out)

    def assert_cut(self, s, d):
        """No session of s at d and no link from s to d."""
        world = self.world.load()["envs"]
        self.assertEqual([x for x in world[d]["sessions"] if x["client"] == s], [])
        self.assertEqual([x for x in world[s]["links"] if x["environmentId"] == d], [])


class MeshOfFour(RenewLab):
    def test_renews_all_twelve_directions(self):
        dirs = self.linked(NAMES, link_days=1)
        self.assertEqual(len(dirs), 12)
        old = {x: self.session_of(*x) for x in dirs}
        policy = (self.home / "policy.json").read_bytes()
        # A T3 that keeps the remote session on unlink: the adapter must cut the old one itself.
        self.flag(linkDays=5, unlinkKeepsSession=True)
        for s, d in dirs:
            out = self.renew(s, d, configure=False)
            self.assert_renewed(out, (s, d))
            self.assertGreater(days_left(out), 4.9)
            self.assertLess(days_left(out), 5.01)
        world = self.world.load()["envs"]
        for s, d in dirs:
            new = self.session_of(s, d)
            self.assertNotEqual(new, old[(s, d)])
            self.assertNotIn(old[(s, d)], self.live(d), (s, d))
            self.assertEqual(self.journal(s, d)["phase"], "done")
        for n in NAMES:
            by_client = {x["client"]: x["sessionId"] for x in world[n]["sessions"]}
            self.assertEqual(len(world[n]["sessions"]), 3, n)
            self.assertEqual(set(by_client), set(NAMES) - {n})
            for client, sid in by_client.items():
                self.assertEqual(self.session_of(client, n), sid)
            self.assertEqual(sorted(x["environmentId"] for x in world[n]["links"]), sorted(set(NAMES) - {n}))
            self.assertTrue(all(x["access"] == "full-access" for x in world[n]["links"]))
            self.assertEqual(world[n]["pairings"], [])
            self.assertEqual(world[n]["projects"], {})
        self.assertEqual((self.home / "policy.json").read_bytes(), policy, "renew never writes grants")
        out = self.call("verify", self.ids["B"], self.ids["A"], configure=False)
        self.assertEqual((out["reason"], out["verified"]), ("verified", True))

    def test_expiry_revocation_and_removal_in_the_mesh(self):
        self.linked(NAMES, link_days=1)
        self.flag(linkDays=5)
        before = {x: self.session_of(*x) for x in DIRECTIONS}

        # The T3 link expired before the renewal: renew does not bring it back.
        def expire(w):
            for link in w["envs"]["A"]["links"]:
                if link["environmentId"] == "B":
                    link["expiresAt"] = iso(-0.01)
        self.world.edit(expire)
        self.assertEqual(self.renew("A", "B", configure=False)["reason"], "link_expired")

        # The grant ends before the current link: renewing would not extend anything.
        g = {x["id"]: x for x in self.grants}
        g["g-AC"]["expiresAt"] = iso(0.5)
        out = self.renew("A", "C")
        self.assertEqual((out["status"], out["reason"]), ("blocked", "grant_limits_renewal"))
        g["g-AD"].update(issuedAt=iso(-2), expiresAt=iso(-0.001))
        self.assertEqual(self.renew("A", "D")["reason"], "grant_expired")

        # Revocation of one direction keeps the reverse one renewable.
        self.assertEqual(self.call("revoke", self.ids["C"], self.ids["D"])["reason"], "revoked")
        self.assertEqual(self.renew("C", "D")["reason"], "direction_revoked")
        self.assert_renewed(self.renew("D", "C"))

        # Removal: B leaves environments.json, D comes back as generation 2.
        del self.envs["B"]
        self.envs["D"]["identity"] = {**self.ids["D"], "generation": 2}
        self.assertEqual(self.renew("B", "C")["reason"], "unknown_environment")
        self.assertEqual(self.renew("C", "B")["reason"], "unknown_environment")
        self.assertEqual(self.renew("D", "A")["reason"], "generation_mismatch")
        out = self.call("renew", {**self.ids["D"], "generation": 2}, self.ids["A"])
        self.assertEqual(out["reason"], "generation_mismatch")

        # The one direction untouched by any of the above still renews.
        self.assert_renewed(self.renew("C", "A"))
        self.assertNotEqual(self.session_of("C", "A"), before[("C", "A")])

        for x in (("A", "B"), ("A", "C"), ("A", "D"), ("B", "C"), ("C", "B"), ("D", "A")):
            self.assertEqual(self.session_of(*x), before[x], x)
            self.assertIn(before[x], self.live(x[1]), x)
        self.assert_cut("C", "D")
        self.assertNotEqual(self.session_of("D", "C"), before[("D", "C")])


class Idempotency(RenewLab):
    def setUp(self):
        super().setUp()
        self.linked(("A", "B"), link_days=1)
        self.flag(linkDays=5)

    def test_same_request_replays_without_rotating(self):
        first = self.renew("A", "B", requestId="renew-1")
        self.assert_renewed(first)
        sid = self.session_of("A", "B")
        again = self.renew("A", "B", requestId="renew-1")
        self.assertEqual(again, first)
        self.assertEqual(self.session_of("A", "B"), sid)
        self.assert_renewed(self.renew("A", "B", requestId="renew-2"))
        self.assertNotEqual(self.session_of("A", "B"), sid)
        self.assertEqual(len(self.sessions("B")), 1)

    def test_lost_answer_is_settled_by_the_next_renew(self):
        old = self.session_of("A", "B")
        self.flag(dropAfterLink=True)
        out = self.renew("A", "B", requestId="renew-1")
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("uncertain", "link_unconfirmed", False))
        self.assertEqual(self.journal("A", "B")["phase"], "rotating")
        self.assertEqual(self.call("link", self.ids["A"], self.ids["B"])["reason"], "renewal_pending")
        self.assert_renewed(self.renew("A", "B", requestId="renew-2"))
        new = self.session_of("A", "B")
        self.assertEqual(self.live("B"), {new})
        self.assertNotEqual(new, old)
        self.assertEqual(self.world.load()["envs"]["B"]["pairings"], [])
        self.assertEqual(self.journal("A", "B")["requestIds"], ["renew-1", "renew-2"])
        self.assert_renewed(self.renew("A", "B", requestId="renew-1"))
        self.assertEqual(self.session_of("A", "B"), new, "a replay never rotates again")

    def test_interruption_before_unlink_restarts_cleanly(self):
        old = self.session_of("A", "B")
        self.world.edit(lambda w: w["envs"]["B"]["pairings"].append(
            {"id": "pair-stale", "credential": "PAIR-SECRET-stale0000"}))
        state = self.state()
        state["renewals"] = {self.key("A", "B"): {
            "requestId": "renew-0", "phase": "rotating", "grantId": "g-AB", "oldSessionId": old,
            "before": [old], "pairingId": "pair-stale", "startedAt": iso(0)}}
        self.write("state.json", state)
        self.assert_renewed(self.renew("A", "B"))
        self.assertEqual(self.world.load()["envs"]["B"]["pairings"], [])
        self.assertEqual(self.live("B"), {self.session_of("A", "B")})
        self.assertNotIn(old, self.live("B"))

    def test_transient_proof_failure_is_retried_without_rotating(self):
        good = self.envs["A"]["mcp"]["tokenCommand"]
        self.envs["A"]["mcp"]["tokenCommand"] = [sys.executable, "-I", "-c", "print('synthetic-token-wrong')"]
        out = self.renew("A", "B", requestId="renew-1")
        self.assertEqual((out["status"], out["reason"]), ("failed", "client_rejected"))
        self.assertEqual(self.journal("A", "B")["phase"], "proving")
        sid = self.session_of("A", "B")
        self.envs["A"]["mcp"]["tokenCommand"] = good
        self.assert_renewed(self.renew("A", "B", requestId="renew-2"))
        self.assertEqual(self.session_of("A", "B"), sid)
        self.assertEqual(self.live("B"), {sid})


    def test_fresh_link_supersedes_an_unfinished_proof(self):
        self.envs["A"]["mcp"]["tokenCommand"] = [sys.executable, "-I", "-c", "print('synthetic-token-wrong')"]
        self.assertEqual(self.renew("A", "B")["reason"], "client_rejected")
        self.envs["A"]["mcp"]["tokenCommand"] = [sys.executable, "-I", "-c", "print('synthetic-token-A')"]
        self.world.edit(lambda w: w["envs"]["A"].update(links=[l for l in w["envs"]["A"]["links"]
                                                               if l["environmentId"] != "B"]))
        self.world.edit(lambda w: w["envs"]["B"].update(sessions=[]))
        self.flag(linkDays=1)
        self.assertEqual(self.call("link", self.ids["A"], self.ids["B"])["reason"], "linked")
        self.assertIsNone(self.journal("A", "B"))
        self.flag(linkDays=5)
        self.assert_renewed(self.renew("A", "B"))


class RevocationDuringRenewal(RenewLab):
    def setUp(self):
        super().setUp()
        self.linked(("A", "B"), link_days=1)
        self.flag(linkDays=5)

    def test_revoke_settles_an_interrupted_renewal(self):
        self.flag(dropAfterLink=True)
        self.assertEqual(self.renew("A", "B")["status"], "uncertain")
        out = self.call("revoke", self.ids["A"], self.ids["B"])
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "revoked", True))
        self.assert_cut("A", "B")
        self.assertEqual(self.sessions("B"), [])
        self.assertEqual(self.state()["renewals"], {})
        self.assertEqual(self.renew("A", "B")["reason"], "direction_revoked")
        self.assertEqual(self.call("link", self.ids["A"], self.ids["B"])["reason"], "direction_revoked")

    def test_revoke_racing_renew_leaves_the_direction_cut(self):
        self.configure()
        results = {}

        def run(action):
            results[action] = self.call(action, self.ids["A"], self.ids["B"], configure=False)

        threads = [threading.Thread(target=run, args=(a,)) for a in ("renew", "revoke")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertIn(results["renew"]["reason"], ("renewed", "direction_revoked"))
        self.assertEqual((results["revoke"]["reason"], results["revoke"]["verified"]), ("revoked", True))
        self.assert_cut("A", "B")
        self.assertEqual(self.sessions("B"), [])
        self.assertEqual(self.renew("A", "B")["reason"], "direction_revoked")

    def test_denied_proof_after_rotation_cuts_and_revokes(self):
        self.flag(deny=True)
        out = self.renew("A", "B")
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("failed", "capability_denied", False))
        self.assert_cut("A", "B")
        self.assertEqual(self.call("link", self.ids["A"], self.ids["B"])["reason"], "direction_revoked")


class Limits(RenewLab):
    def test_renew_never_creates_or_widens_access(self):
        for n in ("A", "B"):
            self.ids[n] = self.env(n)
        self.grant(self.ids["A"], self.ids["B"], gid="g-AB")
        out = self.renew("A", "B")
        self.assertEqual((out["status"], out["reason"]), ("failed", "not_linked"))
        self.assertEqual(self.sessions("B"), [])
        self.assertEqual(self.world.load()["envs"]["B"]["pairings"], [])
        self.assertEqual(self.renew("B", "A")["reason"], "no_grant")
        self.call("link", self.ids["A"], self.ids["B"])
        sid = self.session_of("A", "B")
        # Default synthetic link lasts 30 days, the grant 10: nothing to extend.
        self.assertEqual(self.renew("A", "B")["reason"], "grant_limits_renewal")
        out = self.call("renew", self.ids["A"], {**self.ids["B"], "generation": 2})
        self.assertEqual(out["reason"], "generation_mismatch")
        self.grants[0]["destination"]["port"] = 1
        self.assertEqual(self.renew("A", "B")["reason"], "identity_mismatch")
        self.grants.clear()
        self.assertEqual(self.renew("A", "B")["reason"], "no_grant")
        self.assertEqual(self.live("B"), {sid})

    def test_untracked_link_is_not_renewed(self):
        self.linked(("A", "B"), link_days=1)
        self.flag(linkDays=5)
        (self.home / "state.json").unlink()
        self.assertEqual(self.renew("A", "B")["reason"], "untracked_session")

    def test_source_that_cannot_unlink_keeps_the_old_link(self):
        self.linked(("A", "B"), link_days=1)
        self.flag(linkDays=5, unlinkIgnored=True)
        sid = self.session_of("A", "B")
        out = self.renew("A", "B")
        self.assertEqual((out["status"], out["reason"]), ("failed", "rotation_failed"))
        self.assertEqual(self.live("B"), {sid})
        self.assertEqual(self.world.load()["envs"]["B"]["pairings"], [])
        self.assertIsNone(self.journal("A", "B"))
        self.assertEqual(self.call("verify", self.ids["A"], self.ids["B"])["reason"], "verified")

    def test_failed_relink_leaves_the_direction_unlinked_not_revoked(self):
        self.linked(("A", "B"), link_days=1)
        self.flag(linkDays=5, breakLink=True)
        out = self.renew("A", "B")
        self.assertEqual((out["status"], out["reason"]), ("failed", "link_failed"))
        self.assert_cut("A", "B")
        self.assertEqual(self.sessions("B"), [])
        self.assertEqual(self.world.load()["envs"]["B"]["pairings"], [])
        self.assertNotIn(self.key("A", "B"), self.state()["links"])
        self.flag(breakLink=False)
        out = self.call("link", self.ids["A"], self.ids["B"])
        self.assertEqual((out["reason"], out["verified"]), ("linked", True))

    def test_renew_is_a_valid_action(self):
        a = {"name": "a", "generation": 1, "provider": "p", "externalId": "x", "environmentId": "A", "port": 1}
        req = {"version": 1, "action": "renew", "requestId": "r", "scope": "full-access",
               "source": a, "destination": {**a, "environmentId": "B", "name": "b"}}
        self.assertEqual(fm.parse_request(json.dumps(req)).action, "renew")


def minutes_left(out):
    expires = dt.datetime.fromisoformat(out["expiresAt"].replace("Z", "+00:00"))
    return (expires - dt.datetime.now(dt.timezone.utc)) / dt.timedelta(minutes=1)


class SessionLimit(RenewLab):
    """sessionSeconds: the operator caps each T3 session inside one long grant.

    Fleet then renews on its own, within the grant already issued, with no new grant.
    """

    def capped(self, names=("A", "B"), cap=3600, grant_days=10):
        for n in names:
            self.ids[n] = self.env(n)
        for s, d in itertools.permutations(names, 2):
            self.grant(self.ids[s], self.ids[d], gid=f"g-{s}{d}", expires=grant_days, sessionSeconds=cap)
        self.configure()

    def age(self, s, d, minutes):
        """Moves the recorded start of the tracked session into the past."""
        state = self.state()
        record = state["links"][self.key(s, d)]
        record["sessionStartedAt"] = iso(-minutes / 1440)
        self.write("state.json", state)

    def test_invalid_session_limits_fail_closed(self):
        for n in ("A", "B"):
            self.ids[n] = self.env(n)
        for bad in (True, 599, 90 * 86400 + 1, "3600", 3600.0, None):
            self.grants.clear()
            self.grant(self.ids["A"], self.ids["B"], sessionSeconds=bad)
            self.assertEqual(self.call("link", self.ids["A"], self.ids["B"])["reason"], "policy_invalid", bad)
        self.assertEqual(self.sessions("B"), [])
        self.grants.clear()
        self.grant(self.ids["A"], self.ids["B"], sessionSeconds=600)
        self.assertEqual(self.call("link", self.ids["A"], self.ids["B"])["reason"], "linked")

    def test_link_reports_the_session_limit(self):
        self.capped()
        out = self.call("link", self.ids["A"], self.ids["B"], configure=False)
        self.assertEqual((out["reason"], out["verified"]), ("linked", True))
        self.assertGreater(minutes_left(out), 58)
        self.assertLessEqual(minutes_left(out), 60)
        out = self.call("verify", self.ids["A"], self.ids["B"], configure=False)
        self.assertLessEqual(minutes_left(out), 60)
        out = self.call("lookup", self.ids["A"], self.ids["B"], configure=False)
        self.assertEqual(out["reason"], "linked_unverified")
        self.assertLessEqual(minutes_left(out), 60)

    def test_renews_within_the_same_grant_without_writing_policy(self):
        names = ("A", "B", "C", "D")
        self.capped(names)
        for s, d in DIRECTIONS:
            self.assertEqual(self.call("link", self.ids[s], self.ids[d], configure=False)["reason"], "linked")
        policy = (self.home / "policy.json").read_bytes()
        for round_ in range(2):
            for s, d in DIRECTIONS:
                old = self.session_of(s, d)
                self.age(s, d, 50)
                # The T3 link (30 days) outlives the grant (10 days): only the cap makes renewal useful.
                out = self.renew(s, d, configure=False, requestId=f"renew-{round_}-{s}{d}")
                self.assert_renewed(out, (round_, s, d))
                self.assertGreater(minutes_left(out), 58)
                self.assertNotEqual(self.session_of(s, d), old)
                self.assertNotIn(old, self.live(d))
        self.assertEqual((self.home / "policy.json").read_bytes(), policy)
        for n in names:
            self.assertEqual(len(self.sessions(n)), 3, n)

    def test_an_elapsed_session_is_never_revived(self):
        self.capped()
        self.call("link", self.ids["A"], self.ids["B"], configure=False)
        self.call("link", self.ids["B"], self.ids["A"], configure=False)
        self.age("A", "B", 61)
        self.assertEqual(self.call("verify", self.ids["A"], self.ids["B"], configure=False)["reason"], "link_expired")
        self.assertEqual(self.renew("A", "B", configure=False)["reason"], "link_expired")
        self.assertEqual(self.call("lookup", self.ids["A"], self.ids["B"], configure=False)["reason"], "link_expired")
        self.assertEqual(self.call("link", self.ids["A"], self.ids["B"], configure=False)["reason"],
                         "existing_link_stale")
        out = self.call("revoke", self.ids["A"], self.ids["B"], configure=False)
        self.assertEqual((out["reason"], out["verified"]), ("revoked", True))
        self.assertEqual(self.renew("A", "B", configure=False)["reason"], "direction_revoked")
        # The opposite direction is independent.
        self.assert_renewed(self.renew("B", "A", configure=False))

    def test_missing_start_counts_as_elapsed(self):
        self.capped()
        self.call("link", self.ids["A"], self.ids["B"], configure=False)
        state = self.state()
        for field in ("sessionStartedAt", "linkedAt", "renewedAt"):
            state["links"][self.key("A", "B")].pop(field, None)
        self.write("state.json", state)
        self.assertEqual(self.renew("A", "B", configure=False)["reason"], "link_expired")

    def test_grant_end_still_bounds_the_session(self):
        self.capped(grant_days=0.02)
        out = self.call("link", self.ids["A"], self.ids["B"], configure=False)
        self.assertLess(minutes_left(out), 29)
        self.assertEqual(self.renew("A", "B", configure=False)["reason"], "grant_limits_renewal")
