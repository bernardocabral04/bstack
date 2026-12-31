"""Offline tests: no network beyond loopback, no provider, no credentials, no cloud."""

import json
import os
import socket
import ssl
import subprocess as sp
import time
import unittest
from pathlib import Path

from support import (BOOT, IP, NODE, ROOT, SESSION_HASH, Lab, channel, common, config, integrity, make_cert,
                     provision, transport, wire, write_json)


class Wire(unittest.TestCase):
    def q(self, **change):
        q = {"version": 1, "action": "configure", "stage": "configure", "requestId": "a" * 24, "target": "fresh",
             "manager": "pool", "pair": "pair-bc", "failoverSeconds": 8, "epoch": 2, "bootId": "b" * 64}
        q.update(change)
        return json.dumps(q).encode()

    def test_exact_fields(self):
        self.assertEqual(wire.parse(self.q())["stage"], "configure")
        bad = [self.q(extra=1), self.q(requestId="A" * 24), self.q(epoch=0), self.q(bootId="x"),
               self.q(action="create"), self.q(failoverSeconds=True), self.q(version=2),
               b'{"version":1,"version":1}', self.q(stage="create")]
        for raw in bad:
            with self.assertRaises(common.Stop):
                wire.parse(raw)

    def test_reply_matches_fleet(self):
        for stage in ("create", "configure", "activate"):
            q = {"version": 1, "action": "lookup", "stage": stage, "requestId": "a" * 24, "target": "fresh",
                 "manager": "pool", "pair": "pair-bc", "failoverSeconds": 8, "epoch": 2}
            if stage != "create":
                q["bootId"] = "b" * 64
            if stage == "activate":
                q["digest"] = "c" * 64
            out = wire.reply(q, "b" * 64)
            self.assertTrue(wire.fleet_accepts(q, json.dumps(out).encode()))
            out["reason"] = "x"
            self.assertFalse(wire.fleet_accepts(q, json.dumps(out).encode()))


class Config(Lab):
    def test_valid_and_check(self):
        os.environ["HOME"] = str(self.home_b)
        self.assertEqual(config.check(self.b_config)["plans"], ["fresh"])

    def test_insecure_file(self):
        self.b_config.chmod(0o640)
        self.assertEqual(self.stop_reason(self.b), ("blocked", "config_insecure"))

    def test_inside_git(self):
        (self.home_b / ".git").mkdir()
        self.assertEqual(self.stop_reason(self.b), ("blocked", "config_insecure"))

    def test_package_pin(self):
        self.b_raw["package"] = "0" * 64
        write_json(self.b_config, self.b_raw)
        self.assertEqual(self.stop_reason(self.b), ("blocked", "package_digest_mismatch"))

    def test_capabilities_refused(self):
        for change, reason in (({"profile": {"transport": "tailscale"}}, "capability_unsupported"),
                               ({"profile": {"os": "macos"}}, "capability_unsupported"),
                               ({"provider": "google"}, "provider_unsupported"),
                               ({"node": {"hostname": "x", "tags": []}}, "node_tag_required")):
            raw = json.loads(json.dumps(self.b_raw))
            raw["plans"]["fresh"].update(change)
            write_json(self.b_config, raw)
            self.assertEqual(self.stop_reason(self.b)[1], reason, change)

    def test_adapter_pin_before_effect(self):
        self.b_raw["plans"]["fresh"]["adapter"]["sha256"] = "0" * 64
        write_json(self.b_config, self.b_raw)
        self.guest()
        self.assertEqual(self.stop_reason(self.provision, self.request("create")),
                         ("blocked", "program_digest_mismatch"))
        self.assertEqual(self.provider_calls(), [])

    def test_unapproved_neighbours_stop_before_effect(self):
        exe = Path(self.b_raw["plans"]["fresh"]["adapter"]["path"])
        pkg = exe.with_name(exe.name.replace("-", "_"))
        clean = common.adapter_digest(exe)
        for rel in ("notes.txt", "other.lock", "tests/test_x.py", "__pycache__/x.pyc", ".venv/x.py"):
            (exe.parent / rel).parent.mkdir(exist_ok=True)
            (exe.parent / rel).write_text("")
        self.assertEqual(common.adapter_digest(exe), clean)
        for plant in (Path(f"{exe}.lock"), exe.with_name("extra.py"), exe.parent / "extra/__init__.py",
                      exe.parent / "extra/deep/module.py", pkg / "x.abi3.so", pkg / "x/__init__.py"):
            with self.subTest(plant=plant.name):
                plant.parent.mkdir(parents=True, exist_ok=True)
                plant.write_text("")
                self.assertEqual(self.stop_reason(self.provision, self.request("create")), ("blocked", "adapter_unsafe"))
                plant.unlink()
        self.assertEqual(self.provider_calls(), [])
        self.assertEqual(common.adapter_digest(exe), clean)

    def test_fleet_adapter_digest_matches_go(self):
        fleet = ROOT.parents[1] / "bin/fleet"
        if not fleet.exists():
            self.skipTest("bin/fleet not built")
        path = self.b_raw["plans"]["fresh"]["adapter"]["path"]
        for p in (path, str(ROOT / "provision")):
            out = sp.run([str(fleet), "adapter", "digest", p], stdout=sp.PIPE, stderr=sp.DEVNULL)
            if out.returncode != 0:
                self.skipTest("fleet adapter digest unavailable")
            text = out.stdout.decode()
            want = common.adapter_digest(p)
            self.assertIn(want, text)


class Flow(Lab):
    def test_full_replacement(self):
        boot = self.full()
        calls = [c[0] for c in self.provider_calls()]
        self.assertEqual(calls, ["create", "observe"])  # read-only page read for the boot
        self.assertEqual(self.fleet_calls(), ["providers --json", "replica status --json",
                                              "daemon watch --json --notify-ready"])
        rec = self.journal()
        self.assertEqual({k: v["phase"] for k, v in rec["stages"].items()},
                         {"create": "bound", "configure": "done", "activate": "done"})
        self.assertEqual(rec["stages"]["create"]["bootId"], boot)
        policy = json.loads((self.home_c / ".config/fleet/policy.json").read_text())
        self.assertEqual(policy["replica"], {"id": "pair-bc", "site": "reserve"})
        # Lookups re-prove identity and never repeat an effect.
        for stage in ("create", "configure", "activate"):
            self.provision(self.request(stage, action="lookup", boot=boot))
        self.assertEqual([c[0] for c in self.provider_calls()], ["create", "observe"])
        self.assertEqual(self.fleet_calls().count("daemon watch --json --notify-ready"), 1)

    def test_lost_create_reply_is_reconciled_by_lookup(self):
        self.guest()
        self.provider_state({"boot": BOOT, "external": "ant-" + SESSION_HASH[:32],
                             "create": "lose"})
        self.assertEqual(self.stop_reason(self.provision, self.request("create"))[0], "uncertain")
        self.assertEqual(self.journal()["stages"]["create"]["phase"], "provider_uncertain")
        boot = self.provision(self.request("create", action="lookup"))["bootId"]
        self.assertEqual([c[0] for c in self.provider_calls()], ["create", "lookup", "observe"])
        self.assertEqual(self.provider_calls()[0][1], self.provider_calls()[1][1])
        self.provision(self.request("configure", boot=boot))

    def test_blocked_provider_resumes_same_provider_request(self):
        self.guest()
        state = json.loads((self.provider_ctl / "state.json").read_text())
        self.provider_state(dict(state, create="blocked"))
        self.assertEqual(self.stop_reason(self.provision, self.request("create")), ("blocked", "provider_blocked"))
        self.provider_state(state)
        self.provision(self.request("create", action="lookup"))
        ids = [c[1] for c in self.provider_calls() if c[0] == "create"]
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[0], ids[1])  # the provider journal deduplicates by this id

    def test_one_vm_per_plan(self):
        self.full()
        self.assertEqual(self.stop_reason(self.provision, self.request("create", rid="e" * 24)),
                         ("failed", "plan_already_used"))
        self.assertEqual(self.stop_reason(self.provision, self.request("configure", action="lookup",
                                                                       rid="f" * 24, boot="0" * 64)),
                         ("failed", "stage_already_requested"))
        self.assertEqual([c[0] for c in self.provider_calls()], ["create", "observe"])

    def test_boot_mismatch_never_binds(self):
        self.boot_file.write_text("11111111-2222-4333-8444-555555555555\n")
        self.guest()
        self.assertEqual(self.stop_reason(self.provision, self.request("create")), ("failed", "boot_mismatch"))
        self.assertEqual(self.journal()["stages"]["create"]["phase"], "provider_ok")

    def test_session_mismatch(self):
        self.guest(env={"CLAUDE_CODE_REMOTE_SESSION_ID": "cse_other"})
        self.assertEqual(self.stop_reason(self.provision, self.request("create")), ("failed", "session_mismatch"))

    def test_node_must_be_unique_and_tagged(self):
        self.guest()
        peer = {"host": "fleet-standby-c", "ip": IP, "id": NODE, "tags": ["tag:fleet-standby"]}
        self.tailnet([peer, dict(peer, ip="100.64.0.8", id="nOther")], {IP: NODE})
        self.assertEqual(self.stop_reason(self.provision, self.request("create")), ("uncertain", "node_ambiguous"))
        self.tailnet([dict(peer, tags=[])], {IP: NODE})
        self.assertEqual(self.stop_reason(self.provision, self.request("create", action="lookup")),
                         ("failed", "node_untagged"))
        self.tailnet([peer], {IP: "nImpostor"})
        self.assertEqual(self.stop_reason(self.provision, self.request("create", action="lookup")),
                         ("failed", "node_mismatch"))

    def test_node_swap_blocks_configure(self):
        self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        self.tailnet([{"host": "fleet-standby-c", "ip": IP, "id": "nNew", "tags": ["tag:fleet-standby"]}],
                     {IP: "nNew"})
        self.assertEqual(self.stop_reason(self.provision, self.request("configure", boot=boot)),
                         ("failed", "node_mismatch"))
        self.assertFalse((self.home_c / ".config/fleet/policy.json").exists())

    def test_new_guest_key_is_rejected(self):
        self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        self.stop_guests()
        for name in ("key.pem", "cert.pem"):
            (self.home_c / ".local/state/fleet/cloud-standby-guest" / name).unlink()
        self.guest()
        self.assertEqual(self.stop_reason(self.provision, self.request("configure", boot=boot)),
                         ("failed", "guest_certificate_changed"))

    def test_foreign_client_is_refused(self):
        g = self.guest()
        other, key = make_cert(self.tmp, "intruder")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        ctx.load_cert_chain(str(other), str(key))
        with self.assertRaises((OSError, ssl.SSLError, common.Stop)):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as raw:
                with ctx.wrap_socket(raw) as s:
                    channel.send(s, {"op": "hello"})
                    channel.receive(s)
        self.assertNotIn("config", g.st)

    def test_lost_configure_reply_is_deduplicated(self):
        g = self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        q = self.request("configure", boot=boot)
        # B recorded its intent and the guest applied it, but the reply was lost.
        os.environ["HOME"] = str(self.home_b)
        run = provision.Run(self.b(), q)
        with run.journal.locked():
            run.rec = run.journal.load()
            run.admit()
        self.assertTrue(g.handle({"op": "configure", "request": q})["ok"])
        inode = (self.home_c / ".config/fleet/policy.json").stat().st_ino
        self.provision(dict(q, action="lookup"))
        self.assertEqual((self.home_c / ".config/fleet/policy.json").stat().st_ino, inode)
        self.assertEqual(self.journal()["stages"]["configure"]["phase"], "done")

    def test_existing_state_is_refused(self):
        self.guest()
        (self.home_c / ".config/fleet/policy.json").write_text("{}")
        boot = self.provision(self.request("create"))["bootId"]
        self.assertEqual(self.stop_reason(self.provision, self.request("configure", boot=boot)),
                         ("failed", "guest_existing_state"))

    def test_observer_stopped_is_never_relaunched(self):
        boot = self.full()
        (self.home_c / "ctl/stop-watch").touch()
        time.sleep(0.5)
        self.assertEqual(self.stop_reason(self.provision, self.request("activate", action="lookup", boot=boot)),
                         ("failed", "guest_observer_stopped"))
        self.assertEqual(self.fleet_calls().count("daemon watch --json --notify-ready"), 1)

    def test_revision_mismatch_starts_nothing(self):
        self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        self.provision(self.request("configure", boot=boot))
        self.assertEqual(self.stop_reason(self.provision, self.request("activate", boot=boot, digest="e" * 64)),
                         ("failed", "guest_replica_mismatch"))
        self.assertNotIn("daemon watch --json --notify-ready", self.fleet_calls())

    def test_observer_not_ready_stays_uncertain(self):
        self.guest()
        (self.home_c / "ctl/never-ready").touch()
        boot = self.provision(self.request("create"))["bootId"]
        self.provision(self.request("configure", boot=boot))
        self.assertEqual(self.stop_reason(self.provision, self.request("activate", boot=boot)),
                         ("uncertain", "guest_observer_not_ready"))
        self.assertEqual(self.stop_reason(self.provision, self.request("activate", action="lookup", boot=boot)),
                         ("uncertain", "guest_observer_not_ready"))
        self.assertEqual(self.fleet_calls().count("daemon watch --json --notify-ready"), 1)


class Copy(Lab):
    def test_forwards_only_after_configure(self):
        self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        self.assertEqual(self.stop_reason(self.copy), ("failed", "pair_not_configured"))
        self.provision(self.request("configure", boot=boot))
        code, out = self.copy()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["revision"], 0)
        raw = json.dumps({"manager": "pool", "id": "pair-bc", "failoverSeconds": 8}).encode()
        self.assertEqual((self.home_c / "ctl/replica-in").read_bytes(), raw)

    def test_unknown_pair(self):
        self.assertEqual(self.stop_reason(lambda: transport.handle(
            self.b(), b'{"manager":"pool","id":"other","failoverSeconds":8}')), ("failed", "pair_unknown"))

    def test_node_swap_blocks_copy(self):
        self.guest()
        boot = self.provision(self.request("create"))["bootId"]
        self.provision(self.request("configure", boot=boot))
        self.tailnet([], {IP: "nNew"})
        self.assertEqual(self.stop_reason(self.copy), ("failed", "node_mismatch"))


class OpenAI(Lab):
    provider = "openai"

    def test_full_replacement_uses_bootstrap(self):
        self.full()
        self.assertEqual([c[0] for c in self.provider_calls()], ["create", "bootstrap"])

    def test_session_proof_is_anthropic_only(self):
        self.b_raw["plans"]["fresh"]["sessionProof"] = True
        write_json(self.b_config, self.b_raw)
        self.assertEqual(self.stop_reason(self.b), ("blocked", "capability_unsupported"))


class Entry(Lab):
    def run_entry(self, name, data=b"", args=(), loopback=False):
        env = {"HOME": str(self.home_b), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        cmd = [str(ROOT / name)] + list(args)
        if loopback:
            # Same interpreter and flags as the shebang. Only the dialled address is redirected
            # from the fake tailnet address to the loopback guest.
            code = ("import runpy,sys;sys.argv=[%r];sys.path.append(%r);import fleet_cloud_standby.channel as c;"
                    "c.dial=lambda ip,p:('127.0.0.1',p);runpy.run_path(%r,run_name='__main__')"
                    % (cmd[0], str(ROOT), cmd[0]))
            cmd = ["/usr/bin/python3", "-IB", "-c", code]
        return sp.run(cmd, input=data, stdout=sp.PIPE, stderr=sp.PIPE, env=env, timeout=60)

    def test_entries_identical_and_pinned(self):
        text = (ROOT / "provision").read_bytes()
        self.assertEqual(text, (ROOT / "copy").read_bytes())
        self.assertEqual(text, (ROOT / "guest").read_bytes())
        out = self.run_entry("provision", args=["--package-digest"])
        self.assertEqual(out.stdout.decode().strip(), integrity.package_digest())

    def test_wrong_package_pin_stops_before_import(self):
        self.b_raw["package"] = "0" * 64
        write_json(self.b_config, self.b_raw)
        out = self.run_entry("provision", b"{}")
        self.assertEqual((out.returncode, out.stdout), (3, b""))
        self.assertIn(b"package_digest_mismatch", out.stderr)

    def test_fleet_environment_end_to_end(self):
        """The executables as Fleet runs them: HOME, PATH=/usr/bin:/bin, /usr/bin/python3."""
        self.guest()
        q = self.request("create")
        out = self.run_entry("provision", json.dumps(q).encode(), loopback=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(wire.fleet_accepts(q, out.stdout))
        boot = json.loads(out.stdout)["bootId"]
        q = self.request("configure", boot=boot)
        out = self.run_entry("provision", json.dumps(q).encode(), loopback=True)
        self.assertTrue(wire.fleet_accepts(q, out.stdout), out.stderr)
        out = self.run_entry("copy", b'{"manager":"pool","id":"pair-bc","failoverSeconds":8}', loopback=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["id"], "pair-bc")
        out = self.run_entry("provision", b'{"version":1}')
        self.assertEqual((out.returncode, out.stdout), (3, b""))
        check = self.run_entry("provision", args=["--check"])
        self.assertEqual(json.loads(check.stdout)["status"], "ok", check.stderr)


if __name__ == "__main__":
    unittest.main()
