"""The active inventory can require a transfer route even without a single pool receipt."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

import test_fleet_install as base

fi = base.fi


def definition(**changes):
    machine = dict(ssh="work.invalid", transferSsh="files.invalid", environment="lab-peer")
    return dict(dict(version=1, active=True, source={"kind": "fleet"}, machines={"peer": machine}), **changes)


class TransferReaderTests(base.Base):
    def setUp(self):
        super().setUp()
        self.lay = self.layout()
        self.doc = self.lay.pools.with_name("inventory.json")
        self.lock = self.doc.with_name(".lock")

    def inventory(self, doc):
        self.doc.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        base.write(self.doc, json.dumps(doc) if isinstance(doc, dict) else doc, 0o600)

    def test_only_active_owned_split_requires_a_probe(self):
        with mock.patch.object(fi, "verify_transfer_reader", return_value=False) as probe:
            def blocked():
                return fi.transfer_blockers(self.lay, self.lay.versions / "candidate", b"reader")

            self.assertFalse(blocked())
            self.assertFalse(self.doc.parent.exists())
            for doc in (definition(active=False), definition(source={"kind": "agent-home"}),
                        definition(machines={"peer": {"ssh": "one.invalid"}}),
                        definition(machines={"peer": {"extra": {"transferSsh": None}}})):
                self.inventory(doc)
                self.assertFalse(blocked())
            probe.assert_not_called()
            self.inventory(json.dumps(definition()).replace("transferSsh", r"transfer\u0053sh"))
            self.assertIn("transferSsh", " ".join(blocked()))
            probe.assert_called_once_with(b"reader")
            probe.return_value = True
            self.assertFalse(blocked())
            self.assertFalse(self.lock.exists())

    def test_bad_inventory_never_exposes_values_or_runs_a_candidate(self):
        def refused():
            reasons = fi.transfer_blockers(self.lay, self.lay.versions / "new", b"candidate")
            self.assertEqual(len(reasons), 1)
            self.assertIn("transferSsh", reasons[0])
            self.assertNotIn("private", reasons[0])

        with mock.patch.object(fi, "verify_transfer_reader") as probe:
            raw = json.dumps(definition()).replace("work.invalid", "private.invalid")
            for doc in ("{", '{"machines": "private.invalid"}', raw.replace('"active":', '"active": false, "active":'),
                        raw.replace('"source":', '"Source": {"kind":"agent-home"}, "source":'),
                        raw.replace('"machines":', '"Machines":'), raw.replace("transferSsh", "transferSSH"),
                        raw.replace("files.invalid", "PRIVATE.invalid"), raw.replace('"files.invalid"', 'null'),
                        raw.replace("files.invalid", "-invalid"), raw.replace('"ssh"', '"SSH"')):
                self.inventory(doc)
                refused()
            self.inventory(raw)
            self.doc.chmod(0o644)
            refused()
            self.doc.chmod(0o600)
            self.doc.parent.chmod(0o755)
            refused()
            self.doc.parent.chmod(0o700)
            other = self.doc.rename(self.doc.with_name("private"))
            self.doc.symlink_to(other)
            refused()
            self.doc.unlink()
            os.link(other, self.doc)
            refused()
            probe.assert_not_called()

    def test_an_install_is_refused_before_any_transaction(self):
        self.inventory(definition())
        candidate = self.bundle("future")
        before = base.tree(self.home)
        plan = fi.plan_install(self.lay, *candidate, {})[0]
        self.assertIn("transferSsh", " ".join(plan["blockers"]))
        with self.assertRaisesRegex(fi.Refused, "transferSsh"):
            fi.apply_install(self.lay, *candidate, {"launcher": True})
        self.assertEqual(base.tree(self.home), before)

    def test_late_inventory_change_restores_the_original_install(self):
        fi.apply_install(self.lay, *self.bundle("old"), {})
        before = self.lay.load_state()
        destination = self.bundle("next")

        def stage(step):
            if step.startswith("version:"):
                self.inventory(definition())

        with mock.patch.object(fi, "checkpoint", side_effect=stage), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(fi.Refused, "transferSsh"):
                fi.apply_install(self.lay, *destination, {})
        self.assertEqual(self.lay.load_state(), before)
        self.assertEqual(list(self.lay.versions.iterdir()), [self.lay.current.resolve()])
        self.assertFalse(self.lay.hold.exists())
        self.assertTrue(fi.split_inventory(self.lay))

    def test_forced_rollback_is_refused_until_the_split_is_removed(self):
        self.inventory(definition(active=False))
        for name in ("before", "after"):
            fi.apply_install(self.lay, *self.bundle(name), {"launcher": True})
        self.inventory(definition())
        before = base.tree(self.home)
        self.assertIn("transferSsh", " ".join(fi.plan_rollback(self.lay)[0]["blockers"]))
        for force in (False, True):
            with self.assertRaisesRegex(fi.Refused, "transferSsh"):
                fi.apply_rollback(self.lay, force=force)
            self.assertEqual(base.tree(self.home), before)
        self.inventory(definition(machines={"peer": {"ssh": "work.invalid"}}))
        fi.apply_rollback(self.lay)
        self.assertTrue(self.lay.current.resolve().name.startswith("before-"))

    def test_rollback_only_runs_an_intact_installed_destination(self):
        fi.apply_install(self.lay, *self.bundle("before"), {})
        binary = self.lay.current.resolve() / "bin/fleet"
        fi.apply_install(self.lay, *self.bundle("after"), {})
        self.inventory(definition())
        with mock.patch.object(fi, "verify_transfer_reader", return_value=True) as probe:
            self.assertFalse(fi.plan_rollback(self.lay)[0]["blockers"])
            probe.assert_called_once_with(binary.read_bytes())
            binary.chmod(0o700)
            binary.write_bytes(b"another reader")
            binary.chmod(0o500)
            with self.assertRaisesRegex(fi.Refused, "transferSsh"):
                fi.apply_rollback(self.lay, force=True)
            self.assertEqual(probe.call_count, 1)

    def test_lock_excludes_inventory_writers_and_refuses_a_replaced_lock(self):
        self.inventory(definition(active=False))
        base.write(self.lock, "", 0o600)
        with self.lock.open("rb") as f:
            with fi.Lock(self.lay):
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(fi.Refused, "inventário"):
                with fi.Lock(self.lay):
                    self.fail("writer was ignored")
        self.lock.unlink()
        self.lock.symlink_to(self.doc)
        with self.assertRaises(fi.Refused):
            with fi.Lock(self.lay):
                self.fail("symlink was accepted")

    def test_literal_and_success_status_alone_do_not_prove_routing(self):
        def invoke(cmd, **kwargs):
            env = kwargs["env"]
            tmp, home = Path(kwargs["cwd"]), Path(env["HOME"])
            self.assertNotEqual(home, self.home)
            self.assertEqual(env["PATH"], str(tmp))
            self.assertTrue((tmp / "ssh").is_file())
            self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
            if cmd[1:] == ["gc", "peer"]:
                (home / "target").write_bytes(target)
                (home / "request").write_text(json.dumps(request))
            return subprocess.CompletedProcess(cmd, 0, stdout=b"{}\n", stderr=b"")

        with mock.patch.object(fi, "binary_target", return_value=fi.host_target()), \
                mock.patch.object(subprocess, "run", side_effect=invoke):
            for target, apply, ok in ((b"exec.invalid\n", False, False), (b"files.invalid\n", True, False),
                                      (b"files.invalid\n", 0, False), (b"files.invalid\n", False, True)):
                request = dict(machine="peer", environment="test-peer", op="gc", data=dict(apply=apply))
                self.assertIs(fi.verify_transfer_reader(b"transferSsh"), ok)

    @unittest.skipUnless(os.environ.get("FLEET_TEST_BIN"), "requer a CLI da candidata")
    def test_candidate_chooses_transfer_destination_without_contacting_ssh(self):
        candidate = Path(os.environ["FLEET_TEST_BIN"]).read_bytes()
        self.inventory(definition())
        before = base.tree(self.home)
        self.assertEqual(fi.transfer_blockers(self.lay, self.lay.versions / "candidate", candidate), [])
        self.assertEqual(base.tree(self.home), before)
