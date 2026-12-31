"""Made-up projects and results in temporary Git repositories. No account, browser or network."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import support

RUN = "import sys; sys.path.insert(0, sys.argv[1]); from fleet_anthropic import commands; sys.exit(commands.run(['session-copy']))"
PROJECT = {"src/app.py": "value = 1\n", "src/util.py": "x = 1\n", "tests/test_app.py": "assert True\n", "README.md": "# Demo\n",
           ".env": "KEY=1\n", ".github/workflows/deploy.yml": "on: push\n", "CLAUDE.md": "x\n", "notes/private.txt": "do not send\n"}


class Copy(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="fleet-copy-test-")
        self.addCleanup(box.cleanup)
        self.root = Path(box.name).resolve()
        self.repo = self.root / "project"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.root)
        self.write(self.repo, {"src/app.py": "old_private_history = 1\n"})
        self.commit(self.repo, "secret plan")
        self.write(self.repo, PROJECT)
        self.revision = self.commit(self.repo, "second")

    def git(self, *args, cwd):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
               **{f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in (("NAME", "Real Person"), ("EMAIL", "real@example.invalid"))}}
        return subprocess.run(["/usr/bin/git", *args], env=env, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, repo, files):
        for name, text in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if type(text) is bytes else text.encode())

    def commit(self, repo, message):
        self.git("add", "-A", "-f", cwd=repo)
        self.git("commit", "-q", "--allow-empty", "-m", message, cwd=repo)
        return self.git("rev-parse", "HEAD", cwd=repo)

    def ask(self, **q):
        done = subprocess.run([sys.executable, "-B", "-c", RUN, str(support.ROOT)], input=json.dumps({"version": 1, **q}), text=True,
                              capture_output=True, env={"HOME": str(self.root), "PATH": os.environ["PATH"]})
        self.last = json.loads(done.stdout)
        self.assertIs(self.last["canSend"], False)
        return self.last["status"], self.last["reason"]

    def prepare(self, *paths, out="copy", **changes):
        return self.ask(**{"action": "prepare", "repo": str(self.repo), "revision": self.revision, "paths": list(paths or ["src/", "tests/"]),
                           "out": str(self.root / out), **changes})

    def result(self, files, remove=()):
        """What a session would leave: a clone of the copy with one more commit."""
        clone = Path(tempfile.mkdtemp(dir=self.root)) / "clone"
        self.git("clone", "-q", str(self.root / "copy/repository"), str(clone), cwd=self.root)
        self.write(clone, files)
        for name in remove:
            (clone / name).unlink()
        return clone, self.commit(clone, "work")

    def collect(self, clone, commit, out="result"):
        return self.ask(action="collect", copy=str(self.root / "copy"), returned=str(clone), commit=commit, out=str(self.root / out))

    def test_only_the_chosen_content_goes(self):
        # Work that is not committed never goes either.
        self.write(self.repo, {"src/app.py": "uncommitted = 1\n", "src/new.py": "x\n"})
        self.assertEqual(self.prepare(), ("ok", "copy_ready"))
        copy = self.root / "copy/repository"
        self.assertEqual(self.last["commit"], self.git("rev-parse", "HEAD", cwd=copy))
        self.assertEqual(self.git("ls-files", cwd=copy).split(), ["src/app.py", "src/util.py", "tests/test_app.py"])
        self.assertEqual((copy / "src/app.py").read_text(), PROJECT["src/app.py"])
        self.assertEqual(self.git("status", "--porcelain", cwd=copy), "")
        objects = self.git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)", cwd=copy).split()
        text = "\n".join(self.git("cat-file", "-p", oid, cwd=copy) for oid in objects)
        for private in ("old_private_history", "secret plan", "Real Person", "real@example", "do not send", "KEY=1", "uncommitted", self.revision):
            self.assertNotIn(private, text)
        self.assertEqual(len(objects), 7)  # Three files, three folders and one commit.
        self.assertEqual(self.git("remote", cwd=copy), "")
        self.assertFalse(any(self.revision in path.read_text(errors="replace") for path in copy.rglob("*") if path.is_file()))

    def test_same_input_gives_the_same_commit(self):
        self.prepare()
        first = self.last["commit"]
        self.prepare("tests/test_app.py", "src/util.py", "src/app.py", out="again")
        self.assertEqual(self.last["commit"], first)

    def test_refused_paths(self):
        for path, reason in ((".env", "path_refused"), (".github/", "path_refused"), ("CLAUDE.md", "path_refused"), ("missing.py", "path_missing"),
                             ("src", "path_missing"), ("../project/README.md", "path_missing")):
            self.assertEqual(self.prepare("README.md", path), ("blocked", reason), path)
            self.assertFalse((self.root / "copy").exists())

    def test_refused_content(self):
        cases = {"key.py": ('token = "abcdefghijklmnopqrstuvwxyz"\n', "secret_suspected"), "bin.py": (b"\xff\xfe\0", "file_not_text"),
                 "zero.py": ("a\0b", "file_not_text"), "big.py": ("x" * ((1 << 20) + 1), "copy_too_large"),
                 "id_rsa": ("x", "path_refused"), "server.pem": ("x", "path_refused"), "Jenkinsfile": ("x", "path_refused")}
        self.write(self.repo, {"case/" + name: text for name, (text, _) in cases.items()})
        (self.repo / "case/link.py").symlink_to("/etc/hosts")
        self.revision = self.commit(self.repo, "cases")
        for name, (_, reason) in {**cases, "link.py": ("", "file_not_regular")}.items():
            self.assertEqual(self.prepare("src/", "case/" + name), ("blocked", reason), name)
            self.assertEqual(self.last["where"], "case/" + name)
        self.assertFalse((self.root / "copy").exists())

    def test_refused_places(self):
        self.assertEqual(self.prepare(out="project/copy"), ("blocked", "destination_refused"))
        (self.root / "taken").mkdir()
        self.assertEqual(self.prepare(out="taken"), ("blocked", "destination_refused"))
        self.assertEqual(self.prepare(revision="0" * 40), ("blocked", "commit_missing"))
        self.assertEqual(self.prepare(revision="main"), ("failed", "invalid_request"))
        self.assertEqual(self.prepare(repo=str(self.root)), ("blocked", "repository_refused"))
        self.git("tag", "-a", "v1", "-m", "x", cwd=self.repo)
        self.assertEqual(self.prepare(revision=self.git("rev-parse", "v1", cwd=self.repo)), ("blocked", "commit_missing"))

    def test_result_becomes_a_diff(self):
        self.prepare()
        clone, commit = self.result({"src/app.py": "value = 2\n", "src/more.py": "y = 1\n"})
        # The configuration and hooks of the returned repository are never loaded.
        self.git("config", "diff.external", "touch " + str(self.root / "ran"), cwd=clone)
        self.assertEqual(self.collect(clone, commit), ("ok", "review_required"))
        self.assertEqual((self.last["changed"], self.last["created"], self.last["revision"]), (["src/app.py"], ["src/more.py"], self.revision))
        self.assertIs(self.last["approved"] or self.last["executed"], False)
        self.assertIn("+value = 2", (self.root / "result/proposal.diff").read_text())
        self.assertFalse((self.root / "ran").exists())
        self.assertEqual(self.collect(clone, commit), ("blocked", "destination_refused"))

    def test_refused_results(self):
        self.prepare()
        for files, reason in (({".github/workflows/x.yml": "x"}, "path_refused"), ({"src/.env": "x"}, "path_refused"), ({"other/a.py": "x"}, "path_refused"),
                              ({"CLAUDE.md": "x"}, "path_refused"), ({}, "no_change"), ({"src/big.py": "x\n" * (1 << 20)}, "copy_too_large")):
            self.assertEqual(self.collect(*self.result(files)), ("blocked", reason), list(files))
        self.assertEqual(self.collect(*self.result({}, remove=["src/util.py"])), ("blocked", "file_removed"))
        clone, _ = self.result({"src/app.py": "value = 2\n"})
        second = self.commit(clone, "second")
        self.assertEqual(self.collect(clone, second), ("blocked", "history_unexpected"))
        self.git("checkout", "-q", "--orphan", "other", cwd=clone)
        self.assertEqual(self.collect(clone, self.commit(clone, "no parent")), ("blocked", "history_unexpected"))
        clone, _ = self.result({"src/app.py": "value = 3\n"})
        self.git("reset", "-q", "--soft", "HEAD~1", cwd=clone)
        (clone / "src/util.py").chmod(0o755)
        self.assertEqual(self.collect(clone, self.commit(clone, "mode")), ("blocked", "mode_refused"))
        clone, _ = self.result({})
        (clone / "src/link.py").symlink_to("/etc/hosts")
        self.git("reset", "-q", "--soft", "HEAD~1", cwd=clone)
        self.assertEqual(self.collect(clone, self.commit(clone, "link")), ("blocked", "mode_refused"))
        self.assertFalse((self.root / "result").exists())

    def test_invalid_requests(self):
        for q in ({"action": "apply"}, {"action": "prepare"}, {"action": "collect", "copy": "x"}):
            self.assertEqual(self.ask(**q), ("failed", "invalid_request"))
        self.assertEqual(self.prepare(paths=[]), ("failed", "invalid_request"))
        self.assertEqual(self.prepare(paths=["/"]), ("failed", "invalid_request"))


if __name__ == "__main__":
    unittest.main()
