"""Locks, archives and unpacking with made-up packages. No network: Bun is replaced where it would download."""
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

import support  # noqa: F401
from fleet_anthropic import check_deps as deps, hosted_check as check

GOOD = ["ms@2.1.3", "", {}, "sha512-" + "A" * 86 + "=="]


def lock(entry=GOOD, **changes):
    return json.dumps({"lockfileVersion": 1, "workspaces": {"": {"name": "x"}}, "packages": {"ms": entry}, **changes})


class Deps(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="fleet178-")
        self.addCleanup(box.cleanup)
        self.root = Path(box.name).resolve()

    def modules(self):
        modules = self.root / "work/node_modules"
        for name, text in {"ms/index.js": "x\n", "tool/cli.js": "#!/usr/bin/env bun\n", ".cache/left": "x"}.items():
            (modules / name).parent.mkdir(parents=True, exist_ok=True)
            (modules / name).write_text(text)
        (modules / "tool/cli.js").chmod(0o755)
        (modules / ".bin").mkdir()
        (modules / ".bin/tool").symlink_to("../tool/cli.js")
        return modules.parent

    def test_lock_with_trailing_commas(self):
        text = '{"lockfileVersion": 2, "workspaces": {"": {"name": "a,]",},}, "packages": {"@a/b": ["@a/b@1.0.0-rc.1", "", {}, "' + GOOD[3] + '"],}, }'
        self.assertEqual(deps.locked(text), (1, []))

    def test_refused_locks(self):
        for entry in (["x@github:a/b#c", {}, "a-b"], ["x@git+ssh://a", {}, "c"], ["x@file:../x", {}], ["x@workspace:web"], ["x@https://a/b.tgz", {}, GOOD[3]],
                      ["ms@2.1.3", "https://registry.example.invalid/", {}, GOOD[3]], ["ms@^2.1.3", "", {}, GOOD[3]], ["ms@2.1.3", "", {}, "sha1-x"],
                      ["ms@2.1.3", "", {}, ""], ["../ms@2.1.3", "", {}, GOOD[3]]):
            with self.assertRaisesRegex(ValueError, "package_not_from_registry"):
                deps.locked(lock(entry))
        for text, reason in ((lock(lockfileVersion=9), "lock_unsupported"), (lock(workspaces={"": {}, "../web": {"name": "w"}}), "workspaces_unsupported"), (lock(workspaces={"web": {"name": "w"}}), "workspaces_unsupported"),
                             (lock(patchedDependencies={"ms@2.1.3": "p"}), "patches_unsupported"), (lock(packages={}), "no_dependencies"),
                             ("{", "lock_unreadable"), ("[]", "lock_unreadable"), (lock(None), "lock_unreadable")):
            with self.assertRaisesRegex(ValueError, reason):
                deps.locked(text)

    def test_pack_is_reproducible_and_opens_the_same(self):
        modules = self.modules()
        self.assertEqual(deps.pack(modules, self.root / "a.tar.gz")[0], 2)
        os.utime(modules / "node_modules/ms/index.js", (1, 1))
        deps.pack(modules, self.root / "b.tar.gz")
        self.assertEqual((self.root / "a.tar.gz").read_bytes(), (self.root / "b.tar.gz").read_bytes())
        project = self.root / "project"
        project.mkdir()
        check.unpack(self.root / "a.tar.gz", project)
        self.assertEqual(os.readlink(project / "node_modules/.bin/tool"), "../tool/cli.js")
        self.assertTrue(os.access(project / "node_modules/.bin/tool", os.X_OK))
        self.assertFalse(os.access(project / "node_modules/ms/index.js", os.X_OK))
        self.assertFalse((project / "node_modules/.cache").exists())
        with self.assertRaisesRegex(ValueError, "dependencies_unexpected"):
            check.unpack(self.root / "a.tar.gz", project)

    def test_links_that_leave(self):
        modules = self.modules()
        (self.root / "secret").write_text("x")
        for target in ("../../secret", str(self.root / "secret"), "/etc/hosts", "../missing"):
            link = modules / "node_modules/ms/link"
            link.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "link_outside"):
                deps.pack(modules, self.root / "out.tar.gz")
            link.unlink()
            (self.root / "out.tar.gz").unlink()

    def workspaces(self):
        """A root and one workspace, each with its own version of a package, as Bun leaves them."""
        work = self.modules()
        for name in ("web/package.json", "web/node_modules/ms/index.js", "node_modules/@scope/big/index.js", "node_modules/big-linux-x64-musl/bin"):
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(name)
        (work / "node_modules/@app").mkdir()
        (work / "node_modules/@app/web").symlink_to("../../web")
        (work / "node_modules/.bin/big").symlink_to("../@scope/big/index.js")
        return work

    def test_workspaces(self):
        packages = {"@app/web": ["@app/web@workspace:web"], "ms": GOOD}
        self.assertEqual(deps.locked(lock(workspaces={"": {"name": "x"}, "web": {"name": "@app/web"}}, packages=packages)), (1, ["web"]))
        for entry in ("@app/web@workspace:other", "@app/x@workspace:web"):
            with self.assertRaisesRegex(ValueError, "package_not_from_registry"):
                deps.locked(lock(workspaces={"": {"name": "x"}, "web": {"name": "@app/web"}}, packages={"w": [entry], "ms": GOOD}))
        work, project = self.workspaces(), self.root / "project"
        deps.pack(work, self.root / "a.tar.gz", ["web"])
        (project / "web").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "dependencies_unexpected"):
            check.unpack(self.root / "a.tar.gz", project)  # The workspace was not part of the approved copy.
        (project / "web/package.json").write_text("{}")
        check.unpack(self.root / "a.tar.gz", project)
        self.assertEqual((project / "node_modules/@app/web").resolve(), project / "web")
        self.assertEqual((project / "web/node_modules/ms/index.js").read_text(), "web/node_modules/ms/index.js")
        self.assertFalse((project / "node_modules/big-linux-x64-musl").exists())
        # Without the workspace in the lock, its link leads outside.
        with self.assertRaisesRegex(ValueError, "link_outside"):
            deps.pack(work, self.root / "b.tar.gz")

    def test_packages_left_out(self):
        work = self.workspaces()
        names = {title for title, _, _ in deps.rows(work, ["web"], ["@scope/*", "ms"])}
        self.assertFalse({name for name in names if "big" in name or "/ms" in name}, names)
        self.assertLessEqual({"node_modules/.bin/tool", "node_modules/tool/cli.js", "node_modules/@app/web"}, names)
        with self.assertRaisesRegex(ValueError, "without_unmatched"):
            list(deps.rows(work, ["web"], ["mss"]))
        for name in ("*", "../x", "a b", ""):
            with self.assertRaisesRegex(ValueError, "without_invalid"):
                deps.build(self.root, self.root / "x.tar.gz", [name])

    def test_limits(self):
        modules = self.modules()
        for name, value in (("MOST_FILES", 1), ("MOST_OPEN", 5), ("MOST_PACKED", 10)):
            with mock.patch.object(deps, name, value), self.assertRaisesRegex(ValueError, "dependencies_too_large"):
                deps.pack(modules, self.root / (name + ".tar.gz"))

    def test_archive_made_by_somebody_else(self):
        for name, link in (("../x", ""), ("/tmp/x", ""), ("src/app.js", ""), ("node_modules/../../x", ""), ("node_modules/x", "/etc/hosts"), ("node_modules/x", "../../../x")):
            path, project = self.root / "bad.tar.gz", Path(tempfile.mkdtemp(dir=self.root)) / "deep/project"
            project.mkdir(parents=True)
            with tarfile.open(path, "w:gz") as tar:
                info = tarfile.TarInfo(name)
                if link:
                    info.type, info.linkname = tarfile.SYMTYPE, link
                tar.addfile(info, io.BytesIO(b""))
            with self.assertRaises((ValueError, tarfile.TarError)):
                check.unpack(path, project)
            self.assertEqual([item for item in project.parents[1].rglob("*") if not item.is_dir()], [])

    def test_install_sees_two_files_and_no_login(self):
        copy = self.root / "copy"
        copy.mkdir()
        (copy / "package.json").write_text("{}")
        (copy / "bun.lock").write_text(lock())
        (copy / ".npmrc").write_text("x")
        seen = {}

        def run(argv, cwd, env, **_):
            seen.update(argv=argv, env=env, files=sorted(path.name for path in cwd.iterdir()))
            (cwd / "node_modules/ms").mkdir(parents=True)
            (cwd / "node_modules/ms/index.js").write_text("x")
            return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(deps.subprocess, "run", run), mock.patch.object(deps.shutil, "which", return_value="/x/bun"), \
                mock.patch.dict(os.environ, NPM_CONFIG_TOKEN="secret", BUN_AUTH_TOKEN="secret"):
            out = deps.build(copy, self.root / "out.tar.gz")
        self.assertEqual((out["packages"], out["files"], seen["files"]), (1, 1, ["bun.lock", "package.json"]))
        self.assertLessEqual({"--ignore-scripts", "--frozen-lockfile"}, set(seen["argv"]))
        self.assertNotIn("secret", json.dumps(seen["env"]))
        self.assertNotIn(str(Path.home()) + '"', json.dumps(seen["env"]))
        with mock.patch.object(deps.subprocess, "run", return_value=mock.Mock(returncode=1, stderr="error: lockfile had changes, but lockfile is frozen")), \
                mock.patch.object(deps.shutil, "which", return_value="/x/bun"), self.assertRaisesRegex(ValueError, "lock_outdated"):
            deps.build(copy, self.root / "two.tar.gz")
        self.assertFalse((self.root / "two.tar.gz").exists())


if __name__ == "__main__":
    unittest.main()
