"""Testes offline. Nenhum teste abre SSH nem executa a sonda numa máquina real."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import fleet_host as fh

ENV = "11111111-2222-4333-8444-555555555555"
OTHER_ENV = "99999999-2222-4333-8444-555555555555"
MACHINE = "0123456789abcdef0123456789abcdef"
REVISION = "a" * 40
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyForTestsOnly0000000000000000000"
EXTERNAL = fh.digest("h1-", "fleet-host-v1", MACHINE)


class Fake:
    """Simula o destino. Regista cada passo para provar que leituras não alteram nada."""

    ssh = False

    def __init__(self):
        self.calls = []
        self.marker = "-"
        self.facts = {
            "os": "Linux",
            "arch": "x86_64",
            "hostname": "worker-03.lan",
            "machine": MACHINE,
            "boot": "boot-1",
            "environment": ENV,
            "runtime": json.dumps({"pid": 10, "port": 3773, "ownerId": "secret-owner"}),
            "alive": "yes",
            "http": "200",
            "t3cli": "yes",
            "agents": REVISION,
        }
        self.bins = {"git", "node", "bun", "claude", "python3"}
        self.restart = "done"
        self.after_restart = None
        self.worker = None
        self.fail = None

    def run(self, argv, stdin, timeout):
        self.calls.append(argv)
        if self.fail:
            raise self.fail
        if argv[:2] == ["sh", "-c"]:
            return self.worker
        assert argv[:3] == ["sh", "-s", "--"] and stdin == fh.script()
        action, args = argv[3], argv[4:]
        lines = ["fleet-host=1"]
        if action == "probe":
            facts = dict(self.facts, marker=self.marker)
            if args[0] == "0":
                facts.pop("http")
            lines += [f"{k}={v}" for k, v in facts.items()]
            lines += [f"bin.{b}={'yes' if b in self.bins else 'no'}" for b in args[1:]]
        elif action == "mark":
            if self.marker != args[0]:
                lines.append("result=conflict")
            else:
                self.marker = args[1]
                lines.append("result=done")
        elif action == "service":
            lines.append("service=" + getattr(self, "service", "unknown"))
        elif action == "restart":
            lines.append(f"result={self.restart}")
            if self.after_restart:
                self.facts.update(self.after_restart)
        return 0, "\n".join([*lines, "end=1"]) + "\n", ""

    def actions(self):
        return [c[3] if c[:2] == ["sh", "-s"] else "worker" for c in self.calls]


def profile(**extra):
    base = {
        "tools": {"git": "required", "node": "required", "gh": "optional"},
        "agents": {"claude": "required", "codex": "optional"},
        "revision": REVISION,
        "agentHomeSync": True,
        "server": "required",
        "desktop": "optional",
        "scope": "full-access",
        "peers": "approved-executors",
        "cpa": "work",
        "transport": "tailscale",
        "os": "linux",
    }
    base.update(extra)
    return base


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name) / "fleet"
        self.dir.mkdir(mode=0o700)
        self.config = self.dir / "hosts.json"
        self.entry = {
            "provider": "ssh",
            "target": "bernardo@worker-03",
            "hostname": "worker-03",
            "hostKey": KEY,
            "service": {"manager": "systemd", "unit": "t3.service"},
        }
        self.write()
        self.fake = Fake()
        self.sleeps = []

    def write(self, mode=0o600, **hosts):
        self.config.write_text(
            json.dumps({"version": 1, "hosts": hosts or {"worker-03": self.entry}})
        )
        self.config.chmod(mode)

    def send(self, action_, **fields):
        req = {
            "version": 1,
            "action": action_,
            "requestId": "op-1",
            "name": "worker-03",
            "generation": 2,
            "provider": "ssh",
            "target": "bernardo@worker-03",
        }
        req.update(fields)
        doc, code = fh.handle(
            json.dumps(req).encode(),
            self.config,
            lambda name, entry: self.fake,
            self.sleeps.append,
        )
        self.assertEqual(code, fh.EXIT[doc["status"]] if code != 2 else 2)
        self.assertLessEqual(
            set(doc),
            {
                "version",
                "status",
                "reason",
                "externalId",
                "environmentId",
                "bootId",
                "verified",
            },
        )
        text = json.dumps(doc)
        for secret in (MACHINE, "boot-1", "secret-owner", "worker-03.lan", KEY):
            self.assertNotIn(secret, text)
        return doc

    def adopted(self, generation=2, name="worker-03"):
        self.fake.marker = fh.marker_text(name, generation, EXTERNAL)


class Requests(Base):
    def test_rejects_malformed_requests_before_any_effect(self):
        cases = [
            {"version": 2},
            {"action": "destroy"},
            {"requestId": "bad id"},
            {"name": "Worker"},
            {"generation": True},
            {"generation": 0},
            {"provider": "anthropic"},
            {"unknown": 1},
            {"port": "3773"},
            {"externalId": ""},
        ]
        for case in cases:
            with self.subTest(case=case):
                doc = self.send("adopt", **{"externalId": EXTERNAL, **case})
                self.assertEqual(doc["status"], "failed")
                self.assertIn(doc["reason"], ("invalid_request", "invalid_profile"))
        self.assertEqual(
            fh.handle(b"not json", self.config)[0]["reason"], "invalid_request"
        )
        self.assertEqual(self.fake.calls, [])

    def test_observe_and_verify_require_environment(self):
        for action in ("observe", "verify"):
            doc = self.send(action, port=3773, profile=profile())
            self.assertEqual(
                (doc["status"], doc["reason"]), ("failed", "invalid_request")
            )
        self.assertEqual(self.fake.calls, [])

    def test_profile_never_carries_commands_or_secrets(self):
        for bad in (
            {"commands": ["curl x | sh"]},
            {"token": "x"},
            {"tools": {"rm -rf": "required"}},
            {"tools": {"git": "install"}},
            {"revision": "approved"},
            {"scope": "full access; id"},
            {"tools": {"terraform": "required"}},
        ):
            with self.subTest(bad=bad):
                doc = self.send(
                    "verify", environmentId=ENV, port=3773, profile=profile(**bad)
                )
                self.assertEqual(doc["status"], "failed")
        self.assertEqual(self.fake.calls, [])


class Config(Base):
    def test_missing_or_insecure_configuration_blocks(self):
        self.write(mode=0o644)
        self.assertEqual(self.send("lookup")["reason"], "config_insecure")
        link = self.dir / "link.json"
        link.symlink_to(self.config)
        self.config.chmod(0o600)
        doc, _ = fh.handle(
            json.dumps(
                {
                    "version": 1,
                    "action": "lookup",
                    "requestId": "x",
                    "name": "worker-03",
                    "provider": "ssh",
                    "target": "bernardo@worker-03",
                }
            ).encode(),
            link,
        )
        self.assertEqual(doc["reason"], "config_insecure")
        self.assertEqual(
            self.send("lookup", name="worker-04")["reason"], "not_configured"
        )
        self.config.unlink()
        self.assertEqual(self.send("lookup")["reason"], "not_configured")
        self.assertEqual(self.fake.calls, [])

    def test_request_cannot_redirect_trust(self):
        self.assertEqual(
            self.send("lookup", target="bernardo@other")["reason"], "target_mismatch"
        )
        self.assertEqual(
            self.send("lookup", provider="local", target="local")["reason"],
            "provider_mismatch",
        )
        for bad in (
            {"hostKey": "ssh-ed25519"},
            {"target": "-oProxyCommand=x"},
            {"service": {"manager": "systemd", "unit": "t3; reboot"}},
            {"identityFile": "relative/key"},
            {"extra": 1},
        ):
            with self.subTest(bad=bad):
                self.write(**{"worker-03": {**self.entry, **bad}})
                self.assertEqual(self.send("lookup")["reason"], "config_invalid")
        self.assertEqual(self.fake.calls, [])


class Identity(Base):
    def test_lookup_is_read_only_and_opaque(self):
        doc = self.send("lookup")
        self.assertEqual(
            (doc["status"], doc["reason"], doc["verified"]), ("ok", "found", False)
        )
        self.assertEqual(doc["externalId"], EXTERNAL)
        self.assertEqual(doc["environmentId"], ENV)
        self.assertTrue(doc["bootId"].startswith("b1-"))
        self.assertEqual(self.fake.actions(), ["probe"])

    def test_hostname_and_identity_pins(self):
        self.fake.facts["hostname"] = "intruder"
        self.assertEqual(self.send("lookup")["reason"], "hostname_mismatch")
        self.fake.facts["hostname"] = "worker-03"
        doc = self.send("lookup", externalId="h1-" + "0" * 32)
        self.assertEqual(
            (doc["status"], doc["reason"]), ("blocked", "identity_mismatch")
        )
        self.write(**{"worker-03": {**self.entry, "environmentId": OTHER_ENV}})
        self.assertEqual(self.send("lookup")["reason"], "environment_mismatch")
        self.fake.facts["machine"] = ""
        self.assertEqual(self.send("lookup")["reason"], "identity_unavailable")

    def test_copied_marker_on_another_machine_is_rejected(self):
        self.fake.marker = fh.marker_text("worker-03", 2, "h1-" + "f" * 32)
        self.assertEqual(self.send("lookup")["reason"], "marker_mismatch")


class Adopt(Base):
    def test_adopt_writes_marker_once(self):
        doc = self.send("adopt", externalId=EXTERNAL)
        self.assertEqual((doc["status"], doc["reason"]), ("ok", "adopted"))
        self.assertEqual(self.fake.marker, fh.marker_text("worker-03", 2, EXTERNAL))
        self.assertEqual(self.send("adopt", externalId=EXTERNAL)["status"], "ok")
        self.assertEqual(self.fake.actions(), ["probe", "mark", "probe"])

    def test_adopt_respects_generations_and_other_names(self):
        self.adopted(generation=5)
        self.assertEqual(
            self.send("adopt", externalId=EXTERNAL)["reason"], "stale_generation"
        )
        self.adopted(name="worker-09")
        self.assertEqual(
            self.send("adopt", externalId=EXTERNAL)["reason"], "adopted_elsewhere"
        )
        self.adopted(generation=1)
        self.assertEqual(self.send("adopt", externalId=EXTERNAL)["status"], "ok")
        self.assertEqual(self.fake.marker, fh.marker_text("worker-03", 2, EXTERNAL))

    def test_lost_reply_during_write_is_uncertain(self):
        original = self.fake.run

        def flaky(argv, stdin, timeout):
            if argv[3] == "mark":
                raise subprocess.TimeoutExpired(argv, timeout)
            return original(argv, stdin, timeout)

        self.fake.run = flaky
        doc = self.send("adopt", externalId=EXTERNAL)
        self.assertEqual((doc["status"], doc["reason"]), ("uncertain", "timeout"))


class Observe(Base):
    def test_service_must_confirm_stop(self):
        self.adopted()
        self.fake.facts.update(alive="no", http="000")
        self.assertEqual(self.send("observe", environmentId=ENV, port=3773)["reason"], "t3_unavailable")
        self.fake.service = "stopped"
        self.assertEqual(self.send("observe", environmentId=ENV, port=3773)["reason"], "t3_stopped")
        self.fake.facts["http"] = "502"
        self.assertEqual(self.send("observe", environmentId=ENV, port=3773)["reason"], "t3_unavailable")
        self.assertNotIn("restart", self.fake.actions())


    def test_ready_requires_identity_generation_and_t3(self):
        self.adopted()
        doc = self.send("observe", environmentId=ENV, port=3773)
        self.assertEqual(
            (doc["status"], doc["reason"], doc["verified"]), ("ok", "ready", True)
        )
        self.fake.facts["http"] = "502"
        doc = self.send("observe", environmentId=ENV, port=3773)
        self.assertEqual(
            (doc["status"], doc["reason"], doc["verified"]),
            ("blocked", "t3_unavailable", False),
        )
        self.assertEqual(
            self.send("observe", environmentId=ENV, port=4000)["reason"],
            "t3_port_mismatch",
        )
        self.assertEqual(
            self.send("observe", environmentId=OTHER_ENV, port=3773)["reason"],
            "environment_mismatch",
        )
        self.assertEqual(
            self.send("observe", environmentId=ENV, port=3773, generation=3)["reason"],
            "generation_mismatch",
        )
        self.fake.marker = "-"
        self.assertEqual(
            self.send("observe", environmentId=ENV, port=3773)["reason"], "not_adopted"
        )
        self.assertNotIn("mark", self.fake.actions())


class Verify(Base):
    def test_full_profile(self):
        self.adopted()
        doc = self.send("verify", environmentId=ENV, port=3773, profile=profile())
        self.assertEqual((doc["status"], doc["verified"]), ("ok", True))
        probe = self.fake.calls[-1]
        self.assertEqual(probe[3:5], ["probe", "3773"])
        self.assertEqual(set(probe[5:]), {"git", "node", "gh", "claude", "codex"})

    def test_first_missing_requirement_blocks(self):
        self.adopted()
        cases = [
            ({"os": "darwin"}, {}, "os_mismatch"),
            ({}, {"alive": "no"}, "t3_unavailable"),
            ({}, {"agents": "b" * 40}, "revision_mismatch"),
            ({"tools": {"docker": "required"}}, {}, "missing_tool"),
            ({"agents": {"codex": "required"}}, {}, "missing_agent"),
            (
                {"tools": {"xcode": "required"}},
                {"xcode": "/Library/Developer/CommandLineTools"},
                "missing_tool",
            ),
        ]
        for extra, facts, reason in cases:
            with self.subTest(reason=reason):
                fake = Fake()
                fake.marker, self.fake = self.fake.marker, fake
                fake.facts.update(facts)
                doc = self.send(
                    "verify", environmentId=ENV, port=3773, profile=profile(**extra)
                )
                self.assertEqual(
                    (doc["status"], doc["reason"], doc["verified"]),
                    ("blocked", reason, False),
                )

    def test_optional_and_external_items_do_not_block(self):
        self.adopted()
        self.fake.facts["xcode"] = "/Applications/Xcode.app/Contents/Developer"
        doc = self.send(
            "verify",
            environmentId=ENV,
            port=3773,
            profile=profile(
                server="optional",
                tools={"xcode": "required"},
                agentHomeSync=False,
                revision="",
            ),
        )
        self.assertEqual(doc["status"], "ok")


class Bootstrap(Base):
    def test_applies_agent_home_then_verifies(self):
        self.adopted()
        self.fake.facts["agents"] = "b" * 40
        original = self.fake.run

        def worker(argv, stdin, timeout):
            if argv[:2] == ["sh", "-c"]:
                self.fake.calls.append(argv)
                request = json.loads(stdin)
                self.assertEqual(
                    request,
                    {
                        "machine": "worker-03",
                        "op": "apply",
                        "data": {
                            "environment": ENV,
                            "revision": REVISION,
                            "mode": "apply",
                        },
                    },
                )
                self.assertIn("fleet/tool.py", argv[2])
                self.fake.facts["agents"] = REVISION
                return (
                    0,
                    json.dumps(
                        {
                            "machine": "worker-03",
                            "environment": ENV,
                            "status": "ok",
                            "head": REVISION,
                        }
                    ),
                    "",
                )
            return original(argv, stdin, timeout)

        self.fake.run = worker
        doc = self.send("bootstrap", environmentId=ENV, port=3773, profile=profile())
        self.assertEqual((doc["status"], doc["verified"]), ("ok", True))
        self.assertEqual(self.fake.actions(), ["probe", "worker", "probe"])

    def test_agent_home_results(self):
        self.adopted()
        self.fake.facts["agents"] = "b" * 40
        for worker, expected in (
            (
                (0, json.dumps({"environment": ENV, "status": "blocked"}), ""),
                ("blocked", "agent_home_blocked"),
            ),
            (
                (
                    0,
                    json.dumps(
                        {"environment": ENV, "status": "attention", "head": REVISION}
                    ),
                    "",
                ),
                ("blocked", "agent_home_attention"),
            ),
            ((1, "", "Traceback"), ("uncertain", "agent_home_unconfirmed")),
            (
                (0, json.dumps({"environment": OTHER_ENV, "status": "ok"}), ""),
                ("uncertain", "agent_home_unconfirmed"),
            ),
        ):
            with self.subTest(expected=expected):
                self.fake.worker = worker
                doc = self.send(
                    "bootstrap", environmentId=ENV, port=3773, profile=profile()
                )
                self.assertEqual((doc["status"], doc["reason"]), expected)

    def test_no_installation_or_clone_on_behalf_of_operator(self):
        self.adopted()
        self.fake.facts.pop("agents")
        doc = self.send("bootstrap", environmentId=ENV, port=3773, profile=profile())
        self.assertEqual(doc["reason"], "agent_home_missing")
        self.fake.facts["agents"] = REVISION
        self.fake.bins.discard("node")
        doc = self.send("bootstrap", environmentId=ENV, port=3773, profile=profile())
        self.assertEqual((doc["status"], doc["reason"]), ("blocked", "missing_tool"))
        self.assertNotIn("worker", self.fake.actions())

    def test_stale_generation_has_no_effect(self):
        self.adopted(generation=3)
        self.fake.facts["agents"] = "b" * 40
        doc = self.send("bootstrap", environmentId=ENV, port=3773, profile=profile())
        self.assertEqual(doc["reason"], "stale_generation")
        self.assertEqual(self.fake.actions(), ["probe"])


class Recover(Base):
    def test_healthy_needs_no_action(self):
        self.adopted()
        doc = self.send("recover", environmentId=ENV, port=3773)
        self.assertEqual(
            (doc["status"], doc["reason"], doc["verified"]), ("ok", "healthy", True)
        )
        self.assertEqual(self.fake.actions(), ["probe"])

    def test_restarts_configured_service_only(self):
        self.adopted()
        self.fake.facts["alive"] = "no"
        self.fake.after_restart = {"alive": "yes"}
        doc = self.send("recover", environmentId=ENV, port=3773)
        self.assertEqual(
            (doc["status"], doc["reason"], doc["verified"]), ("ok", "restarted", True)
        )
        self.assertIn(
            ["sh", "-s", "--", "restart", "systemd", "t3.service"], self.fake.calls
        )

    def test_never_replaces_identity_or_guesses_service(self):
        self.adopted()
        self.fake.facts.update(alive="no", environment="")
        self.assertEqual(
            self.send("recover", environmentId=ENV, port=3773)["reason"],
            "t3_identity_missing",
        )
        self.fake.facts["environment"] = ENV
        self.write(
            **{"worker-03": {k: v for k, v in self.entry.items() if k != "service"}}
        )
        self.assertEqual(
            self.send("recover", environmentId=ENV, port=3773)["reason"],
            "recovery_unconfigured",
        )
        self.assertNotIn("restart", self.fake.actions())

    def test_unproven_restart_is_not_success(self):
        self.adopted()
        self.fake.facts["alive"] = "no"
        doc = self.send("recover", environmentId=ENV, port=3773)
        self.assertEqual((doc["status"], doc["reason"]), ("failed", "t3_not_ready"))
        self.assertEqual(len(self.sleeps), 15)
        self.fake.restart = "failed"
        self.assertEqual(
            self.send("recover", environmentId=ENV, port=3773)["reason"],
            "restart_failed",
        )


class Remove(Base):
    def test_disassociates_without_touching_the_machine(self):
        self.adopted()
        doc = self.send("remove")
        self.assertEqual((doc["status"], doc["reason"]), ("ok", "removed"))
        self.assertEqual(self.fake.marker, "-")
        self.assertIn(
            ["sh", "-s", "--", "mark", fh.marker_text("worker-03", 2, EXTERNAL), "-"],
            self.fake.calls,
        )
        self.assertEqual(self.send("remove")["reason"], "not_adopted")

    def test_refuses_other_generation(self):
        self.adopted(generation=3)
        self.assertEqual(self.send("remove")["reason"], "stale_generation")
        self.assertNotIn("mark", self.fake.actions())


class Wake(Base):
    def test_hosts_cannot_be_powered_on(self):
        self.assertEqual(self.send("wake")["reason"], "reachable")
        self.fake.fail = subprocess.TimeoutExpired("ssh", 30)
        doc = self.send("wake")
        self.assertEqual(
            (doc["status"], doc["reason"]), ("blocked", "wake_unsupported")
        )


class Ssh(unittest.TestCase):
    entry: ClassVar = {
        "provider": "ssh",
        "target": "bernardo@worker-03",
        "hostname": "worker-03",
        "hostKey": KEY,
        "sshPort": 2222,
        "identityFile": "/keys/fleet",
    }

    def test_pinned_key_and_no_user_configuration(self):
        runner = fh.SshRunner("worker-03", self.entry)
        argv = runner.argv("/tmp/kh", ["sh", "-s", "--", "probe", "0", "git"])
        joined = " ".join(argv)
        for option in (
            "-F /dev/null",
            "StrictHostKeyChecking=yes",
            "UserKnownHostsFile=/tmp/kh",
            "GlobalKnownHostsFile=/dev/null",
            "HostKeyAlias=fleet-host-worker-03",
            "HostKeyAlgorithms=ssh-ed25519",
            "UpdateHostKeys=no",
            "BatchMode=yes",
            "ForwardAgent=no",
            "IdentitiesOnly=yes",
            "-p 2222",
        ):
            self.assertIn(option, joined)
        self.assertNotIn("accept-new", joined)
        self.assertEqual(
            argv[-3:], ["--", "bernardo@worker-03", "sh -s -- probe 0 git"]
        )

    def test_known_hosts_is_temporary_and_pinned(self):
        seen = {}

        def fake_run(argv, **kwargs):
            path = next(
                a.split("=", 1)[1] for a in argv if a.startswith("UserKnownHostsFile=")
            )
            seen["content"] = Path(path).read_text()
            seen["path"] = path
            return subprocess.CompletedProcess(argv, 0, "out", "")

        original = fh.subprocess.run
        fh.subprocess.run = fake_run
        try:
            fh.SshRunner("worker-03", self.entry).run(["true"], "", 5)
        finally:
            fh.subprocess.run = original
        self.assertEqual(seen["content"], f"fleet-host-worker-03 {KEY}\n")
        self.assertFalse(Path(seen["path"]).exists())

    def test_transport_errors(self):
        class Runner:
            ssh = True

            def __init__(self, err):
                self.err = err

            def run(self, argv, stdin, timeout):
                return 255, "", self.err

        cases = [
            ("Host key verification failed.", False, ("blocked", "host_key_mismatch")),
            ("Permission denied (publickey).", True, ("blocked", "ssh_auth_failed")),
            (
                "ssh: connect to host x port 22: Connection refused",
                True,
                ("failed", "unreachable"),
            ),
            (
                "client_loop: send disconnect: Broken pipe",
                True,
                ("uncertain", "transport_lost"),
            ),
            (
                "client_loop: send disconnect: Broken pipe",
                False,
                ("failed", "unreachable"),
            ),
        ]
        for err, mutating, expected in cases:
            with self.subTest(err=err, mutating=mutating):
                with self.assertRaises(fh.Stop) as caught:
                    fh.call(Runner(err), ["x"], "", 5, mutating)
                self.assertEqual(
                    (caught.exception.status, caught.exception.reason), expected
                )


class Executable(unittest.TestCase):
    def run_cli(self, stdin, env):
        return subprocess.run(
            [str(HERE / "fleet-host")],
            check=False,
            input=stdin,
            capture_output=True,
            env=env,
            timeout=30,
        )

    def test_stdout_is_one_json_document(self):
        with tempfile.TemporaryDirectory() as temp:
            env = dict(os.environ, FLEET_HOST_CONFIG=str(Path(temp) / "absent.json"))
            done = self.run_cli(b"{", env)
            self.assertEqual(done.returncode, 2)
            self.assertEqual(
                json.loads(done.stdout),
                {
                    "version": 1,
                    "status": "failed",
                    "reason": "invalid_request",
                    "verified": False,
                },
            )
            request = {
                "version": 1,
                "action": "lookup",
                "requestId": "r",
                "name": "worker-03",
                "provider": "ssh",
                "target": "bernardo@worker-03",
            }
            done = self.run_cli(json.dumps(request).encode(), env)
            self.assertEqual(done.returncode, 3)
            self.assertEqual(json.loads(done.stdout)["reason"], "not_configured")
            self.assertEqual(done.stderr, b"")

    def test_probe_script_parses(self):
        # `sh -n` só analisa a sintaxe. Não executa a sonda.
        subprocess.run(["sh", "-n", str(fh.PROBE)], check=True)

    def test_example_configuration_is_valid(self):
        data = json.loads((HERE / "hosts.example.json").read_text())
        for name, entry in data["hosts"].items():
            self.assertRegex(name, fh.NAME.pattern)
            self.assertIsNotNone(fh.parse_entry(entry), name)


if __name__ == "__main__":
    unittest.main()
