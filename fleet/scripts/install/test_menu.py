"""Verificações de conflito e retoma do menu do T3, sem acesso ao Agent Home real."""
import base64
import json
from pathlib import Path
import unittest
from unittest import mock

import test_fleet_install as base
import rollout


class MenuTests(base.Base):
    def setUp(self):
        super().setUp()
        self.machine = rollout.Machine()
        self.path = self.home / ".local/share/agent-home/claude-catalog/installed_plugins.json"
        self.native = self.home / ".claude/plugins/installed_plugins.json"
        self.old = rollout.menu_entry(self.home, "1.0")
        self.target = rollout.menu_entry(self.home, "2.0")
        (Path(self.target) / "skills").mkdir(parents=True)
        for name in ("agent-home", "native_plugins.py", "installation.py"):
            base.write(self.home / ".agents/bin" / name, "")
        self.row = dict(scope="user", installPath=self.old)
        self.write(self.path, [self.row])
        self.write(self.native, [dict(scope="user", version="2.0", installPath=self.target)])

    def write(self, path, rows):
        groups = {"x@inline": [dict(scope="project", projectPath="/sample", installPath="/view")]}
        if rows is not None:
            groups["fleet@fleet"] = rows
        base.write(path, json.dumps(dict(version=2, plugins=groups)), 0o600)

    def interrupt(self, when):
        """Substitui apenas a resposta do processo do Agent Home e o ponto do corte."""
        (self.machine.dir / "test").mkdir(parents=True, exist_ok=True)
        journal = dict(id="test", status="running", menu=dict(before=self.old, after=self.target))
        after = json.loads(self.path.read_bytes())
        after["plugins"]["fleet@fleet"] = [dict(scope="user", installPath=self.target)]
        self.reply = mock.Mock(returncode=0, stdout=base64.b64encode(json.dumps(after).encode()).decode())

        def stop(step):
            if step == when:
                raise KeyboardInterrupt
        with mock.patch.object(rollout, "call", return_value=self.reply), \
                mock.patch.object(rollout, "checkpoint", side_effect=stop), self.assertRaises(KeyboardInterrupt):
            rollout.refresh_menu(self.machine, self.old, self.target, journal)
        saved = self.machine.last()
        self.assertEqual(saved, journal)
        return saved, rollout.menu_stage(self.machine, saved["menuPending"])

    def test_interruption_never_removes_index_and_resume_clears_only_own_file(self):
        other = self.path.with_name(".fleet-" + "0"*32 + ".tmp")
        other.write_bytes(b"unrelated")
        for point in ("menu-intent", "menu-open", "menu-ready", "menu-published"):
            with self.subTest(point=point):
                self.write(self.path, [self.row])
                saved, stage = self.interrupt(point)
                self.assertEqual(stage.exists(), point in ("menu-open", "menu-ready"))
                expected = self.target if point == "menu-published" else self.old
                rollout.check_menu(self.machine, expected)
                if point == "menu-open":
                    stage.write_bytes(base64.b64decode(self.reply.stdout)[:19])
                before = base.tree(self.home)
                with mock.patch.object(rollout, "call", return_value=self.reply) as call:
                    rollout.pending_menu(self.machine, saved)
                    self.assertEqual(before, base.tree(self.home))
                    rollout.refresh_menu(self.machine, self.old, self.target, saved)
                    if point == "menu-published":
                        call.assert_not_called()
                rollout.check_menu(self.machine, self.target)
                self.assertFalse(stage.exists())
                self.assertNotIn("menuPending", self.machine.last())
                self.assertEqual(other.read_bytes(), b"unrelated")

    def test_conflicting_or_redirected_staging_file_is_preserved(self):
        saved, stage = self.interrupt("menu-ready")
        with mock.patch.object(rollout, "call", return_value=self.reply):
            stage.write_bytes(b"unknown")
            with self.assertRaises(rollout.Failed):
                rollout.refresh_menu(self.machine, self.old, self.target, saved)
            self.assertEqual(stage.read_bytes(), b"unknown")
            stage.unlink()
            stage.symlink_to(self.path)
            with self.assertRaises(rollout.Refused):
                rollout.refresh_menu(self.machine, self.old, self.target, saved)
            self.assertTrue(stage.is_symlink())
        self.assertEqual(self.machine.last(), saved)
        rollout.check_menu(self.machine, self.old)

    def test_refuses_foreign_changes_in_plan_or_index(self):
        altered = dict(version=2, plugins={"fleet@fleet": [dict(self.row, installPath=self.target)]})
        reply = mock.Mock(returncode=0, stdout=base64.b64encode(json.dumps(altered).encode()).decode())
        with mock.patch.object(rollout, "call", return_value=reply), self.assertRaisesRegex(rollout.Failed, "alheias"):
            rollout.refresh_menu(self.machine, self.old, self.target)
        saved, stage = self.interrupt("menu-ready")
        stage.unlink()
        def concurrent(step):
            if step == "menu-ready":
                self.write(self.path, [dict(self.row, installPath="/other")])
        with mock.patch.object(rollout, "call", return_value=self.reply), \
                mock.patch.object(rollout, "checkpoint", side_effect=concurrent), self.assertRaises(rollout.Failed):
            rollout.refresh_menu(self.machine, self.old, self.target, saved)
        rollout.check_menu(self.machine, "/other")

    def test_rejects_pending_record_outside_the_transaction(self):
        saved, stage = self.interrupt("menu-ready")
        for field, malicious in (("token", "../other"), ("input", "not-a-digest"), ("target", "/unrelated")):
            forged = dict(saved, menuPending=dict(saved["menuPending"], **{field: malicious}))
            with self.assertRaises(rollout.Failed):
                rollout.pending_menu(self.machine, forged, clear=True)
            self.assertTrue(stage.exists())
            self.assertEqual(self.machine.last(), saved)

    def test_rejects_redirects_shared_permissions_and_ambiguous_entries(self):
        for rows in ([], [self.row, self.row], [dict(self.row, scope="project")], [dict(self.row, projectPath="/")]):
            self.write(self.path, rows)
            with self.assertRaises(rollout.Refused):
                rollout.read_menu(self.machine)
        self.write(self.path, [self.row])
        self.path.chmod(0o644)
        with self.assertRaises(rollout.Refused):
            rollout.read_menu(self.machine)
        self.path.chmod(0o600)
        self.path.symlink_to(self.path.rename(self.path.with_suffix(".old")))
        with self.assertRaises(rollout.Refused):
            rollout.read_menu(self.machine)

    def test_already_applied_does_not_repeat_write(self):
        self.write(self.path, [dict(self.row, installPath=self.target)])
        with mock.patch.object(rollout, "call") as call:
            rollout.refresh_menu(self.machine, self.old, self.target)
            call.assert_not_called()

    def test_does_not_replace_an_unknown_version(self):
        with mock.patch.object(rollout, "call") as call, self.assertRaises(rollout.Failed):
            rollout.refresh_menu(self.machine, "/other", self.target)
        call.assert_not_called()
        rollout.check_menu(self.machine, self.old)

    def test_native_installation_must_have_one_known_owner(self):
        self.write(self.native, [dict(self.row, scope="project", installPath=self.target, version="2.0")])
        with self.assertRaises(rollout.Failed):
            rollout.refresh_menu(self.machine, self.old, self.target)
        rollout.check_menu(self.machine, self.old)

    def test_failed_or_false_confirmation_never_counts_as_success(self):
        for rc in (0, 1):
            with mock.patch.object(rollout, "call", return_value=mock.Mock(returncode=rc)), self.assertRaises(rollout.Failed):
                rollout.refresh_menu(self.machine, self.old, self.target)
            rollout.check_menu(self.machine, self.old)

    def test_rejects_duplicate_keys_and_invalid_paths(self):
        self.path.write_text('{"version":2,"plugins":{},"plugins":{}}')
        with self.assertRaises(rollout.Refused):
            rollout.read_menu(self.machine)
        with self.assertRaises(rollout.Failed):
            rollout.menu_entry(self.home, "../test")

    def test_absence_and_removal_are_distinct(self):
        self.write(self.native, None)
        self.write(self.path, None)
        rollout.refresh_menu(self.machine, self.old, None)
        self.path.unlink()
        with self.assertRaises(rollout.Refused):
            rollout.refresh_menu(self.machine, self.old, None)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
