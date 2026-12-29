"""Release archives must work alone and in a repository with siblings."""
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path


class ReleaseTests(unittest.TestCase):
    def test_component_only(self):
        for nested in (False, True):
            with self.subTest(nested=nested), tempfile.TemporaryDirectory() as temp:
                repo = Path(temp) / "repo"
                root = repo / "tool" if nested else repo
                script = root / "scripts/release.py"
                script.parent.mkdir(parents=True)
                shutil.copyfile(Path(__file__).parents[1] / "release.py", script)
                script.with_name("smoke.py").write_text("assert __file__\n")
                script.with_name("install.sh").write_text('VERSION="1.0.0"\n')
                for harness in ("claude", "codex"):
                    folder = root / "plugins/cpa-management" / f".{harness}-plugin"
                    folder.mkdir(parents=True)
                    (folder / "plugin.json").write_text('{"version":"1.0.0"}')
                if nested:
                    (repo / "sibling").write_text("excluded")

                def git(*args):
                    subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=t@example.invalid",
                                    "-c", "commit.gpgsign=false", *args], cwd=repo, check=True)

                git("init", "-q")
                git("add", ".")
                git("commit", "-qm", "base")
                if nested:
                    (repo / "sibling").write_text("unrelated change")
                output = Path(temp) / "out"
                cmd = [sys.executable, "-B", str(script), "v1.0.0", str(output)]
                subprocess.run(cmd, check=True, capture_output=True)
                with tarfile.open(output / "cpa-management-1.0.0.tar.gz") as archive:
                    names = {m.name for m in archive if m.isfile()}
                self.assertEqual(names, {"cpa-management-1.0.0/" + str(p.relative_to(root))
                                         for folder in ("scripts", "plugins")
                                         for p in (root / folder).rglob("*") if p.is_file()})
                script.with_name("smoke.py").write_text("changed")
                result = subprocess.run(cmd, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"clean checkout", result.stderr)
