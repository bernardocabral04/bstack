import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest

MODULE = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'stage.py'))
stage, installed, remove, intact = (MODULE[name] for name in ('stage', 'installed', 'remove', 'intact'))


class Package(unittest.TestCase):
    def test_preview_install_repeat_and_preserve_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            stage(home, False)
            self.assertEqual(list(home.iterdir()), [])
            stage(home, True)
            base = home / '.local/opt/cpa-management/current'
            cmd = home / '.local/bin/cpa-status'
            stamps = [p.lstat().st_ino for p in (base, cmd)]
            self.assertTrue(os.access(cmd, os.X_OK))
            self.assertTrue((base / 'plugin/scripts/cpa_notify.py').is_file())
            self.assertTrue((base / 'plugin/skills/status/SKILL.md').is_file())
            self.assertTrue((base / 'systemd/cpa-management-alerts.timer').is_file())
            stage(home, True)
            self.assertEqual(stamps, [p.lstat().st_ino for p in (base, cmd)])
            cmd.write_text('local edit')
            with self.assertRaises(ValueError):
                stage(home, True)
            self.assertEqual(cmd.read_text(), 'local edit')

    def test_refuse_foreign_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            link = home / '.local/bin/cpa-reauth'
            link.parent.mkdir(parents=True)
            link.symlink_to(home / 'elsewhere')
            with self.assertRaises(ValueError):
                stage(home, True)
            self.assertEqual(os.readlink(link), str(home / 'elsewhere'))
            self.assertFalse((link.parent / 'cpa-status').exists())

    def test_the_record_lists_every_file_and_tells_a_changed_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            self.assertIsNone(installed(home))
            version = stage(home, True)
            release = home / '.local/opt/cpa-management/versions' / version
            self.assertEqual(installed(home), version)
            files = {str(p.relative_to(release)) for p in release.rglob('*') if p.is_file()}
            self.assertEqual(set(json.loads((release / 'release.json').read_text())['files']), files - {'release.json'})
            self.assertTrue(intact(release))
            for change in (lambda: (release / 'note.txt').write_text('mine'),
                           lambda: (release / 'folder').symlink_to(home),
                           lambda: (release / 'plugin/README.md').unlink(),
                           lambda: (release / 'release.json').unlink()):
                shutil.copytree(release, home / 'saved', symlinks=True)
                change()
                self.assertFalse(intact(release))
                shutil.rmtree(release)
                (home / 'saved').rename(release)
                self.assertTrue(intact(release))

    def test_remove_takes_only_what_stage_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            self.assertEqual(remove(home, True), ([], []))
            version = stage(home, True)
            base, commands = home / '.local/opt/cpa-management', home / '.local/bin'
            # Uma versão anterior à 3.0 não tem registo, e um atalho passou a ser da pessoa.
            older = base / 'versions/2.2.0'
            shutil.copytree(base / 'versions' / version, older)
            (older / 'release.json').unlink()
            (commands / 'cpa-status').unlink()
            (commands / 'cpa-status').write_text('mine')
            (commands / 'other').write_text('mine')
            gone, kept = remove(home, False)
            self.assertEqual(set(kept), {older, commands / 'cpa-status'})
            self.assertTrue((base / 'current').is_symlink())
            self.assertEqual(remove(home, True), (gone, kept))
            self.assertEqual(sorted(p.name for p in commands.iterdir()), ['cpa-status', 'other'])
            self.assertEqual([p.name for p in base.iterdir()], ['versions'])
            self.assertEqual(list((base / 'versions').iterdir()), [older])
            self.assertIsNone(installed(home))
