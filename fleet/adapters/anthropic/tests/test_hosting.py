"""The host ledger and the release proof, against the engine stand-in. No network and no containers."""

import json
import os
import subprocess
import sys
import threading
import unittest

from support import ROOT, load, make_home
from fake_cli import ACCOUNT, POOL, FakeClient
from fake_engine import FakeEngine
from fleet_anthropic import config, hosting
from fleet_anthropic.protocol import Stop

S1, S2 = "session_" + "A" * 24, "session_" + "B" * 24
TOKEN = "sk-ant-work-order-secret"


class Case(unittest.TestCase):
    def setUp(self):
        import shutil
        self.home = make_home()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.engine = FakeEngine(self.home)
        self.client = FakeClient(self.home)
        self.write()
        self.now = 1000.0
        self.host = self.open()
        self.order = self.home / "order"
        self.order.write_text(TOKEN + "\n")

    def write(self, **changes):
        target = self.client.target()
        target["cli"].update(receiver=18990, machines=self.engine.settings(**changes))
        path = self.home / ".config/fleet/anthropic.json"
        path.write_text(json.dumps({"version": 1, "targets": {"default": target}}))

    def open(self):
        cfg = load(self.home)
        return hosting.Hosting(cfg.target("").cli, cfg.stateDir, clock=lambda: self.now, sleep=lambda _: None)

    def env(self, order, session, **changes):
        return {"CLAUDE_RUNNER_ORDER_ID": order, "CLAUDE_RUNNER_SESSION_ID": session, "CLAUDE_RUNNER_POOL_ID": POOL,
                "CLAUDE_RUNNER_ACCOUNT_EMAIL": ACCOUNT, "CLAUDE_RUNNER_WORK_ORDER_FILE": str(self.order), **changes}

    def spawn(self, order="o-1", session=S1, **changes):
        self.host.spawn(self.env(order, session, **changes))
        return self.machine(order)

    @staticmethod
    def machine(order):
        import hashlib
        return "fleet-m-" + hashlib.sha256(order.encode()).hexdigest()[:32]

    def stops(self, call, *args):
        with self.assertRaises(Stop) as caught:
            call(*args)
        return caught.exception.status, caught.exception.reason

    @property
    def containers(self):
        return set(self.engine.state["containers"])


class SpawnTests(Case):
    def test_one_order_one_container(self):
        name = self.spawn()
        self.spawn()  # delivered again
        self.engine.save(containers={})
        self.spawn()  # and again after its runner ended
        runs = [c for c in self.engine.state["calls"] if c[0] == "run"]
        self.assertEqual(len(runs), 1)
        self.assertNotIn(TOKEN, json.dumps(runs))
        self.assertNotIn(TOKEN, self.host.path.read_text())
        self.assertEqual(self.host.path.stat().st_mode & 0o777, 0o600)
        for flag, value in (("--name", name), ("--pull", "never"), ("--capacity", "1"), ("--drain-grace-sec", "0"),
                            ("--cap-drop", "ALL"), ("--release-idle-session-min", "0"), ("--kill-session-after-min", "120"),
                            ("--nested-model-access", "false"), ("--confine-repo-settings", "enforce")):
            self.assertEqual(runs[0].count(flag), 1)
            self.assertEqual(runs[0][runs[0].index(flag) + 1], value)
        self.assertNotIn("--privileged", runs[0])
        self.assertNotIn("--trust-workspace", runs[0])

    def test_refused_orders(self):
        for reason, change in {"order_environment": {"CLAUDE_RUNNER_POOL_ID": "ccpool_other001"},
                               "order_unbound": {"CLAUDE_RUNNER_SESSION_ID": ""},
                               "order_account": {"CLAUDE_RUNNER_ACCOUNT_EMAIL": "other@example.invalid"}}.items():
            self.assertEqual(self.stops(lambda: self.spawn(**change)), ("failed", reason))
        self.assertEqual(self.stops(lambda: self.spawn(CLAUDE_RUNNER_WORK_ORDER_FILE="/nonexistent")),
                         ("blocked", "order_unreadable"))
        self.spawn()
        self.assertEqual(self.stops(lambda: self.spawn(session=S2)), ("failed", "order_reused"))
        self.assertEqual(len(self.containers), 1)

    def test_preexisting_id_file_does_not_authorize_a_start_or_removal(self):
        name = self.machine("o-1")
        self.host.check()
        (self.host.folder / (name + ".cid")).write_text("a" * 64)
        self.assertEqual(self.stops(self.spawn), ("blocked", "machine_identity_changed"))
        self.assertFalse(any(c[0] in ("run", "stop", "rm") for c in self.engine.state["calls"]))

    def test_renamed_runner_still_counts_toward_limit(self):
        self.write(limit=1)
        self.host = self.open()
        name = self.spawn()
        self.engine.save(containers={"renamed": self.engine.state["containers"][name]})
        self.assertEqual(self.stops(self.host.check), ("blocked", "machine_limit"))
        self.assertEqual(self.stops(self.spawn, "o-2", S2), ("blocked", "machine_limit"))

    def test_limit_counts_unknown_machines(self):
        self.write(limit=2)
        self.host = self.open()
        self.engine.save(containers={"fleet-m-" + "0" * 32: {"id": "a" * 64, "env": {}}, "web": {"id": "b" * 64, "env": {}}})
        self.spawn("o-1")
        self.assertEqual(self.stops(lambda: self.spawn("o-2", S2)), ("blocked", "machine_limit"))
        self.assertEqual(self.stops(self.host.check), ("blocked", "machine_limit"))
        self.assertIn("web", self.containers)

    def test_a_failed_start_leaves_nothing_and_still_counts(self):
        self.engine.save(run_fails=True)
        self.assertEqual(self.stops(self.spawn), ("blocked", "machine_engine_unavailable"))
        self.assertEqual(self.containers, set())
        (self.host.folder / (self.machine("o-1") + ".cid")).unlink()
        self.engine.clear("run_fails")
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_unsettled"))
        self.now += hosting.SETTLE
        self.host.retire(S1)

    def test_the_hook_file(self):
        def tool(*args, **env):
            return subprocess.run(list(args), capture_output=True, text=True,
                                  env={"HOME": str(self.home), "PATH": "/usr/bin:/bin", **env})
        cli, kit = str(ROOT / "fleet-anthropic-cli"), self.home / "kit"
        self.assertEqual(json.loads(tool(sys.executable, "-IB", cli, "orchestrator-kit", str(kit)).stdout)["reason"], "kit_written")
        hook = str(kit / "spawn-runner")
        path = {"PATH": os.path.dirname(sys.executable) + ":/usr/bin:/bin"}
        done = tool(hook, **self.env("o-1", S1), **path)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.engine.save(down=True)
        self.assertEqual(tool(hook, **self.env("o-2", S2), **path).returncode, 1)
        self.engine.clear("down")
        self.assertEqual(json.loads(tool(sys.executable, "-IB", cli, "cancel", self.machine("o-1")).stdout)["reason"], "machine_removed")
        done = tool(hook, **self.env("o-3", S1), **path)
        self.assertEqual((done.returncode, done.stderr), (2, "session_retired\n"))
        self.assertEqual(self.containers, set())


class ReleaseTests(Case):
    def test_retirement_only_stops_the_original_container_after_rename(self):
        name = self.spawn()
        original = self.engine.state["containers"][name]
        foreign = {"id": "c" * 64, "env": {}}
        self.engine.save(containers={"renamed": original, name: foreign})
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_present"))
        self.assertEqual(self.engine.state["containers"], {name: foreign})
        self.assertEqual([a[-1] for a in self.engine.state["calls"] if a[0] in ("rm", "stop")],
                         [original["id"]])

    def test_truncated_listing_or_duplicate_name_does_not_prove_release(self):
        name = self.spawn()
        self.host.retire(S1)
        for line in ["a" * 12 + " renamed", "a" * 64 + " alias\n" + "b" * 64 + " alias"]:
            self.engine.save(garbage=line)
            self.assertEqual(self.stops(self.host.released, S1, [name]), ("blocked", "machine_engine_unexpected"))

    def test_lost_reply_uses_the_engine_id_file(self):
        name = self.spawn()
        doc = self.host.read()
        doc["machines"][name]["container"] = ""
        self.host.path.write_text(json.dumps(doc))
        self.spawn()
        self.assertEqual(self.host.read()["machines"][name]["container"],
                         self.engine.state["containers"][name]["id"])
        self.assertEqual(sum(call[0] == "run" for call in self.engine.state["calls"]), 1)

    def test_unknown_owner_never_gets_a_destructive_command(self):
        self.write(limit=1)
        self.host = self.open()
        name = self.spawn()
        doc = self.host.read()
        doc["machines"][name]["container"] = ""
        self.host.path.write_text(json.dumps(doc))
        (self.host.folder / (name + ".cid")).unlink()
        self.assertEqual(self.stops(self.spawn), ("blocked", "machine_unsettled"))
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_present"))
        self.engine.save(containers={"renamed": self.engine.state["containers"][name]})
        self.now += hosting.SETTLE
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_identity_changed"))
        self.assertEqual(self.stops(self.host.released, S1, [name]), ("blocked", "machine_identity_changed"))
        self.assertEqual(self.stops(self.spawn, "o-2", S2), ("blocked", "machine_limit"))
        self.assertFalse(any(c[0] in ("stop", "rm") for c in self.engine.state["calls"]))

    def test_podman_removes_cidfile_with_the_container(self):
        name = self.spawn()
        doc = self.host.read()
        cid = doc["machines"][name]["container"]
        doc["machines"][name]["container"] = ""
        self.host.path.write_text(json.dumps(doc))
        engine = self.host.engine

        def drop_file(*args, **kw):
            if args[0] in ("stop", "rm"):
                self.assertEqual(self.host.read()["machines"][name]["container"], cid)
                (self.host.folder / (name + ".cid")).unlink()
            return engine(*args, **kw)

        self.host.engine = drop_file
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_unsettled"))
        self.now += hosting.SETTLE
        self.host.retire(S1)
        self.host.released(S1, [name])

    def test_only_a_retired_and_absent_machine_is_released(self):
        name = self.spawn()
        released = lambda reported=(name,): self.host.released(S1, list(reported))
        self.assertEqual(self.stops(released), ("blocked", "machine_not_retired"))
        self.engine.save(containers={})  # the runner ended by itself. A message could start another
        self.assertEqual(self.stops(released), ("blocked", "machine_not_retired"))
        self.host.retire(S1)
        released()
        for reported in ((), (None,), (name, None), (name, "fleet-m-" + "f" * 32)):
            self.assertEqual(self.stops(released, reported), ("blocked", "machine_unreported"))
        self.assertEqual(self.stops(self.spawn, "o-2"), ("failed", "session_retired"))
        self.assertEqual(self.stops(self.host.released, S2, [name]), ("blocked", "machine_not_retired"))

    def test_an_engine_that_cannot_answer_proves_nothing(self):
        name = self.spawn()
        self.host.retire(S1)
        proof = lambda: self.host.released(S1, [name])
        proof()
        good = self.engine.state
        for reason, change in {"machine_engine_unavailable": {"down": True},
                               "machine_engine_unexpected": {"garbage": "WARNING: something else entirely"},
                               "machine_engine_changed": {"volumes": []},
                               "machine_present": {"containers": {"renamed": {"id": self.host.read()["machines"][name]["container"], "env": {}}}},
                               }.items():
            self.engine.write({**good, **change})
            self.assertEqual(self.stops(proof), ("blocked", reason))
        self.engine.write(good)
        self.engine.path.rename(self.engine.path.with_name("moved"))
        self.assertEqual(self.stops(proof), ("blocked", "machine_engine_unavailable"))

    def test_every_machine_of_the_session_must_go(self):
        first = self.spawn("o-1")
        self.engine.save(containers={})
        second = self.spawn("o-2")  # its runner was lost and Anthropic asked for another
        other = self.spawn("o-3", S2)
        self.host.retire(S1)
        self.assertEqual(self.containers, {other})
        self.host.released(S1, [first, second])

    def test_a_stuck_runner_is_killed_and_an_immortal_one_is_reported(self):
        self.spawn()
        self.engine.save(stuck=True, immortal=True)
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_present"))
        self.engine.clear("immortal")
        self.host.retire(S1)  # the same request again
        self.assertEqual(self.containers, set())

    def test_a_queued_session_can_no_longer_start(self):
        self.assertEqual(self.stops(self.host.retire, S1), ("blocked", "machine_unknown"))
        self.assertEqual(self.stops(self.spawn), ("failed", "session_retired"))
        self.assertEqual(self.stops(self.host.released, S1, []), ("blocked", "machine_unknown"))

    def test_starts_and_a_close_together_leave_nothing(self):
        def start(n):
            try:
                self.host.spawn(self.env(f"o-{n}", S1))
            except Stop:
                pass
        self.spawn("o-0")
        threads = [threading.Thread(target=start, args=(n,)) for n in range(1, 5)]
        close = threading.Thread(target=self.host.retire, args=(S1,))
        for t in (*threads[:2], close, *threads[2:]):
            t.start()
        for t in (*threads, close):
            t.join()
        self.assertEqual(self.containers, set())
        self.host.released(S1, [self.machine("o-0")])

    def test_summary_names_what_is_left_over(self):
        name, foreign = self.spawn(), "fleet-m-" + "0" * 32
        self.assertEqual([m["state"] for m in self.host.summary()], ["running"])
        doc = self.host.read()
        doc["retired"][S1] = 1
        self.host.path.write_text(json.dumps(doc))
        containers = self.engine.state["containers"]
        self.engine.save(containers={**containers, foreign: {"id": "a" * 64, "env": {}}})
        self.assertEqual({m["machine"]: m["state"] for m in self.host.summary()}, {name: "retired", foreign: "foreign"})
        self.assertNotIn("session_", json.dumps(self.host.summary()))


class ConfigTests(Case):
    def test_closed_shapes(self):
        for change in ({"network": "host"}, {"network": "container:x"}, {"image": "ubuntu:latest"}, {"engine": "podman"},
                       {"limit": 0}, {"limit": True}, {"maxMinutes": 5}, {"extra": 1}):
            self.write(**change)
            self.assertEqual(self.stops(load, self.home), ("blocked", "config_invalid"), change)
        self.write(network="pasta")
        self.assertIn("pasta:-T,18990", self.open().arguments("x"))
        target = self.client.target()
        target["cli"]["machines"] = self.engine.settings()  # no receiver
        (self.home / ".config/fleet/anthropic.json").write_text(json.dumps({"version": 1, "targets": {"default": target}}))
        self.assertEqual(self.stops(load, self.home), ("blocked", "config_invalid"))


if __name__ == "__main__":
    unittest.main()
