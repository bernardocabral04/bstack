from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import plugin_admin
import plugins
import discovery
import installation
import maintenance
import skill_sources


class Maintenance(unittest.TestCase):
    def setUp(self):
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / ".agents"
        self.repo = self.home / "author"
        self.repo.mkdir()
        discovery.git(self.repo, "init", "-q")
        self.config = {"active": ["sample"], "harnesses": {"sample": {"skills": ".agents/skills"}}, "capabilities": {"plugins": ["demo"]}}
        self.manifest = self.root / "capabilities/plugins/demo/agent-home.json"
        self.manifest.parent.mkdir(parents=True)
        self.lock = self.root / "skills-lock.json"
        (self.root / "contexts").mkdir()
        (self.root / "contexts/index.json").write_text("{}")
        (self.root / "config.json").write_text(json.dumps(self.config))
        self.names = ["changed", "drop", "old", "move", "same"]
        for name in self.names + ["unselected"]:
            self.skill(name, name)
        self.base = self.commit()
        self.selection(self.names)
        lock = {n: dict(source="test/example", sourceType="github", skillPath=n+"/SKILL.md",
                        computedHash="a"*64, commit=self.base) for n in self.names}
        self.lock.write_text(json.dumps({"version": 2, "skills": lock}))
        fake = patch.object(skill_sources, "run_cli", self.restore)
        fake.start()
        self.addCleanup(fake.stop)
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        self.skill("changed", "changed", "changed content")
        shutil.rmtree(self.repo / "drop")
        (self.repo / "move").rename(self.repo / "moved")
        shutil.rmtree(self.repo / "old")
        self.skill("new", "new", "body old")
        self.skill("added", "added")
        self.head = self.commit()
        scanner = patch.object(discovery, "scan", lambda groups, key:
                               discovery.compare(self.repo, groups, key, self.head))
        scanner.start()
        self.addCleanup(scanner.stop)

    def skill(self, path, name, body=None):
        folder = self.repo / path
        folder.mkdir(exist_ok=True)
        (folder / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body or 'body '+name}\n")

    def selection(self, include):
        self.manifest.write_text(json.dumps({"skills": dict(source="github", repo="test/example", include=include)}))

    def commit(self):
        discovery.git(self.repo, "add", ".")
        discovery.git(self.repo, "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                      "commit", "-qm", "test")
        return discovery.git(self.repo, "rev-parse", "HEAD").decode().strip()

    def catalog(self):
        return plugins.Catalog(self.root, self.config, {}, json.loads(self.lock.read_bytes()))

    def restore(self, stage, *args):
        self.assertIn("--frozen-lockfile", args)
        entries = json.loads((stage / self.lock.name).read_text())["skills"]
        for name, spec in entries.items():
            dest = stage / ".agents/skills" / name
            dest.mkdir(parents=True)
            data = discovery.git(self.repo, "show", spec["commit"]+":"+spec["skillPath"])
            (dest / "SKILL.md").write_bytes(data)

    def report(self):
        code, report = maintenance.discover(self.catalog())
        self.assertFalse(report["errors"])
        return code, {c["kind"]: c["id"] for c in report["changes"]}

    def approve(self, code, ids, apply=True):
        maintenance.approve(self.catalog(), self.home, code, ids, apply)

    def test_private_add_restore_and_hash_are_independent_of_public_cli(self):
        def fetch(dest, source, rev, private=False):
            self.assertTrue(private)
            self.assertEqual(source, "team/private")
            discovery.git(dest, "init", "--bare", "-q")
            discovery.git(dest, "fetch", "-q", str(self.repo), rev)

        (self.repo / "added/notes.md").write_bytes(b"private\r\n")
        commit = self.commit()
        with patch.object(skill_sources, "fetch_resources", fetch), patch.object(
                skill_sources, "run_cli", side_effect=AssertionError("private source sent to npx")):
            plugin_admin.add(self.catalog(), "team/private", "internal", ["added"], private=True)
            groups = self.catalog()
            self.assertEqual(groups.private_sources, {"team/private"})
            self.assertEqual(groups.entries["added"]["commit"], commit)
            installation.install(groups, self.config, self.home, (), True, False)
            self.assertEqual((groups.folder("added") / "notes.md").read_bytes(), b"private\r\n")
            wrong = dict(groups.entries["added"], computedHash="0"*64)
            with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "approved version"):
                skill_sources.download(Path(tmp).resolve(), {"added": wrong}, groups.private_sources)

    def test_namespaced_add_restore_update_and_remove(self):
        first = self.catalog().entries["changed"]
        second = dict(first, source="other/collection", commit=self.head)

        def add(stage, *args):
            self.assertEqual(args[0], "add")
            (stage / self.lock.name).write_text(json.dumps({"version": 2, "skills": {"changed": second}}))
            self.restore(stage, "--frozen-lockfile")

        with patch.object(skill_sources, "run_cli", add):
            plugin_admin.add(self.catalog(), second["source"], "other", [])
        self.config["capabilities"]["plugins"].append("other")
        (self.root / "config.json").write_text(json.dumps(self.config))
        groups = self.catalog()
        self.assertEqual(groups.entries["ns__other__changed"], second)
        self.assertEqual(groups.entries["changed"], first)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            skill_sources.download(path, {"changed": first, "ns__other__changed": second})
            self.assertNotEqual((path / ".agents/skills/changed/SKILL.md").read_bytes(),
                                (path / ".agents/skills/ns__other__changed/SKILL.md").read_bytes())
        installation.install(groups, self.config, self.home, (), True, False)
        installation.install(groups, self.config, self.home, (), False, True)
        before = skill_sources.recorded(self.root)["changed"]
        self.assertIn("other:changed", groups.global_ids)

        def update(stage, *args):
            lock = stage / self.lock.name
            data = json.loads(lock.read_bytes())
            self.assertEqual(data["skills"], {"changed": second})
            self.assertTrue((stage / ".agents/skills/changed/SKILL.md").is_file())
            data["skills"]["changed"]["commit"] = "b" * 40
            lock.write_text(json.dumps(data))

        with patch.object(skill_sources, "run_cli", update):
            changes = skill_sources.conventional(groups, "update", {"ns__other__changed": second})
        self.assertEqual(changes, {"ns__other__changed": dict(second, commit="b" * 40)})
        self.assertIn("demo:changed", groups.global_ids)
        self.assertIn("other/skills/changed/SKILL.md", groups.load(None, details=True))
        self.assertEqual((self.root / "skills/other/changed").resolve(), groups.folder("ns__other__changed"))
        self.skill("changed", "changed", "other revision")
        self.head = self.commit()
        code, report = maintenance.discover(groups, "other")
        change, = report["changes"]
        self.assertEqual((change["kind"], change["name"]), ("update", "changed"))
        self.approve(code, [change["id"]])
        groups = self.catalog()
        self.assertEqual(groups.entries["ns__other__changed"]["commit"], self.head)
        self.assertEqual(groups.entries["changed"], first)
        self.assertFalse(maintenance.discover(groups, "other")[1]["changes"])
        self.assertEqual(skill_sources.recorded(self.root)["changed"], before)
        plugin_admin.remove(groups, "other", self.home)
        self.config = json.loads((self.root / "config.json").read_bytes())
        groups = self.catalog()
        self.assertEqual(groups.entries["changed"], first)
        self.assertNotIn("ns__other__changed", groups.entries)
        self.assertEqual(skill_sources.recorded(self.root)["changed"], before)
        installation.install(groups, self.config, self.home, (), False, True)

    def test_only_private_fetch_gets_github_helper(self):
        with patch.object(subprocess, "run") as run:
            skill_sources.git(self.home, "fetch", private=True)
            self.assertIn("credential.https://github.com.helper=!gh auth git-credential", run.call_args.args[0])
            self.assertIn("GH_CONFIG_DIR", run.call_args.kwargs["env"])
            skill_sources.git(self.home, "fetch")
            self.assertEqual(run.call_args.args[0], ["git", "fetch"])
            self.assertNotIn("GH_CONFIG_DIR", run.call_args.kwargs["env"])

    def test_selective_pinned_approval_and_archive(self):
        before = self.lock.read_bytes(), self.manifest.read_bytes()
        code, ids = self.report()
        self.assertEqual(set(ids), {"add", "remove", "rename", "move", "update"})
        self.assertEqual(len(maintenance.load(self.catalog(), code)["changes"]), 5)
        self.assertEqual(code, self.report()[0])
        selection = [ids[k] for k in ("add", "rename", "remove", "move")]
        self.approve(code, selection, False)
        self.assertEqual(before, (self.lock.read_bytes(), self.manifest.read_bytes()))
        self.skill("added", "added", "not approved")
        self.commit()
        self.approve(code, selection)
        groups = self.catalog()
        self.assertEqual(set(groups.owners), {"new", "move", "added", "changed", "same"})
        self.assertEqual(groups.entries["changed"]["commit"], self.base)
        self.assertEqual(groups.entries["move"]["skillPath"], "moved/SKILL.md")
        self.assertEqual(groups.entries["added"]["commit"], self.head)
        self.assertNotIn("not approved", (self.root / "skills/demo/added/SKILL.md").read_text())
        self.assertFalse((self.root / "skills/demo/old").is_symlink())
        self.assertTrue(list((self.root / ".local/removed").glob("*/drop/SKILL.md")))
        installation.install(groups, self.config, self.home, (), False, True)
        with self.assertRaisesRegex(ValueError, "catalog changed"):
            self.approve(code, [ids["update"]])

    def test_reject_invalid_or_tampered_selection(self):
        code, ids = self.report()
        for choice in (None, [], [0], [1, 1], [1, 900]):
            with self.assertRaises(ValueError):
                self.approve(code, choice)
        path = self.root / ".local/reviews" / (code+".json")
        path.write_text(path.read_text()+" ")
        with self.assertRaisesRegex(ValueError, "modified"):
            self.approve(code, [ids["add"]])

    def test_excluded_plugin_not_scanned_or_approved(self):
        code, ids = self.report()
        groups = self.catalog()
        groups.excluded.add("demo")
        self.assertFalse(maintenance.discover(groups)[1]["sources"])
        with self.assertRaisesRegex(ValueError, "excluded"):
            maintenance.approve(groups, self.home, code, [ids["update"]], True)

    def test_wildcard_keeps_selection_and_ignores_commit_only_changes(self):
        self.selection("*")
        code, ids = self.report()
        self.approve(code, [ids["update"]])
        self.assertEqual(json.loads(self.manifest.read_bytes())["skills"]["include"], "*")
        self.assertEqual(self.catalog().entries["same"]["commit"], self.base)
        self.assertEqual(self.catalog().entries["changed"]["commit"], self.head)
        remaining = self.report()[1]
        self.assertNotIn("update", remaining)
        self.assertIn("add", remaining)

    def test_rollback_on_modified_download_or_conflicting_link(self):
        code, ids = self.report()
        before = self.lock.read_bytes(), self.manifest.read_bytes()
        with patch.object(skill_sources, "download", return_value={}):
            with self.assertRaisesRegex(ValueError, "content"):
                self.approve(code, [ids["add"]])
        occupied = self.root / "skills/demo/added"
        occupied.write_text("private")
        with self.assertRaises(ValueError):
            self.approve(code, [ids["add"]])
        self.assertEqual(before, (self.lock.read_bytes(), self.manifest.read_bytes()))
        self.assertEqual(occupied.read_text(), "private")

    def test_missing_source_and_ambiguous_names(self):
        self.skill("duplicate", "added")
        self.skill("same", "renamed")
        self.head = self.commit()
        _, report = maintenance.discover(self.catalog())
        self.assertTrue(report["sources"]["demo"]["warnings"])
        self.assertTrue(any(c["old"] == "same" and c["kind"] == "rename" for c in report["changes"]))
        self.assertFalse(any(c["name"] == "added" for c in report["changes"]))
        with patch.object(discovery, "scan", side_effect=subprocess.TimeoutExpired("git", 2)):
            _, failed = maintenance.discover(self.catalog())
        self.assertIn("demo", failed["errors"])
        self.assertFalse(failed["changes"])

    def test_local_changes_and_changed_scope_block_approval(self):
        code, ids = self.report()
        skill = self.root / "skills/demo/changed/SKILL.md"
        skill.write_text("local")
        with self.assertRaisesRegex(ValueError, "Kept"):
            self.approve(code, [ids["update"]])
        self.assertEqual(skill.read_text(), "local")
        self.config["capabilities"]["plugins"] = []
        with self.assertRaisesRegex(ValueError, "catalog changed"):
            self.approve(code, [ids["update"]])

    def test_incomplete_catalog_cannot_retire_everything(self):
        for path in self.repo.glob("*/SKILL.md"):
            path.unlink()
        self.head = self.commit()
        _, report = maintenance.discover(self.catalog())
        self.assertFalse(report["changes"])
        self.assertIn("Empty catalog", report["errors"]["demo"])

    def test_partial_approval_after_last_old_pin(self):
        self.selection(["changed"])
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        code, ids = self.report()
        self.approve(code, [ids["update"]])
        code, ids = self.report()
        self.assertIn("add", ids)
        self.assertNotIn("update", ids)
        self.approve(code, [ids["add"]])
        self.assertIn("add", self.report()[1])

    def test_excluded_pins_do_not_keep_empty_plugin_alive(self):
        spec = json.loads(self.manifest.read_text())
        spec["skills"]["exclude"] = [s for s in self.names if s != "drop"]
        self.manifest.write_text(json.dumps(spec))
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        code, ids = self.report()
        with self.assertRaisesRegex(ValueError, "Last skill"):
            self.approve(code, [ids["remove"]])
        plugin_admin.remove(self.catalog(), "demo", self.home)
        self.assertFalse(json.loads(self.lock.read_bytes())["skills"])

    def test_pull_retires_empty_directories(self):
        self.manifest.unlink()
        self.config["capabilities"]["plugins"] = []
        (self.root / "config.json").write_text(json.dumps(self.config))
        self.lock.write_text('{"skills":{},"version":2}')
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        self.assertFalse(self.manifest.parent.exists())

    def test_duplicate_becomes_available_after_partial_approval(self):
        self.selection(["changed"])
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        self.skill("duplicate", "added")
        self.head = self.commit()
        code, ids = self.report()
        self.approve(code, [ids["update"]])
        shutil.rmtree(self.repo / "duplicate")
        self.head = self.commit()
        report = maintenance.discover(self.catalog())[1]
        self.assertIn("added", [c["name"] for c in report["changes"]])

    def shared_plugin(self, profiles=None):
        plugin = self.repo / "plugins/kit"
        (plugin / "skills").mkdir(parents=True)
        for name in ("same", "changed"):
            (self.repo / name).rename(plugin / "skills" / name)
        (plugin / "references").mkdir()
        (plugin / "references/index.md").write_text("v1")
        (plugin / "scripts").mkdir()
        script = plugin / "scripts/test"
        script.write_text("#!/bin/sh\nexit 1\n")
        script.chmod(0o755)
        resources = ["references", "scripts"]
        manifest = {"skills": dict(source="github", repo="test/example",
            root="plugins/kit", resources=resources, include=["same", "changed"])}
        if profiles:
            resources.append("agents")
            manifest["delegations"] = profiles
            (plugin / "agents").mkdir()
            for name in [*profiles, "unlisted"]:
                (plugin / "agents" / (name + ".md")).write_text(
                    f"---\nname: {name}\ndescription: Some metadata\n---\nInstructions for {name}.\n")
        self.head = self.commit()
        self.manifest.write_text(json.dumps(manifest))
        lock = json.loads(self.lock.read_text())
        for name in ("same", "changed"):
            lock["skills"][name].update(skillPath=f"plugins/kit/skills/{name}/SKILL.md", commit=self.head)
        self.lock.write_text(json.dumps(lock))

        def fetch(dest, source, rev, private=False):
            self.assertEqual(source, "test/example")
            discovery.git(dest, "init", "--bare", "-q")
            discovery.git(dest, "fetch", "-q", str(self.repo), rev)

        remote = patch.object(skill_sources, "fetch_resources", fetch)
        remote.start()
        self.addCleanup(remote.stop)
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        return plugin

    def test_shared_resources_only_change_and_restore(self):
        plugin = self.shared_plugin()
        folder = self.manifest.parent
        ref = folder / "references/index.md"
        self.assertEqual((self.root / "skills/demo/same/../../references/index.md").read_text(), "v1")
        self.assertTrue((folder / "scripts/test").stat().st_mode & 0o111)
        self.assertFalse(self.report()[1])
        (plugin / "references/index.md").write_text("v2")
        self.skill("sibling", "other-plugin")
        self.head = self.commit()
        code, ids = self.report()
        self.assertEqual(set(ids), {"resources"})
        with self.assertRaisesRegex(ValueError, "discover"):
            skill_sources.upstream(self.catalog(), "check")
        skill_sources.upstream(self.catalog(), "update")
        self.assertEqual(ref.read_text(), "v1")
        self.approve(code, list(ids.values()))
        self.assertEqual(ref.read_text(), "v2")
        self.assertEqual({self.catalog().entries[n]["commit"] for n in self.catalog().owners}, {self.head})
        self.assertFalse(self.report()[1])
        shutil.rmtree(ref.parent)
        with self.assertRaisesRegex(ValueError, "need an update"):
            installation.install(self.catalog(), self.config, self.home, (), False, True)
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        self.assertEqual(ref.read_text(), "v2")
        ref.write_text("local")
        with self.assertRaisesRegex(ValueError, "Kept local resource"):
            installation.install(self.catalog(), self.config, self.home, (), True, False)
        self.assertEqual(ref.read_text(), "local")

    def test_shared_atomic_approval_and_rollback(self):
        plugin = self.shared_plugin()
        (plugin / "references/index.md").write_text("v2")
        self.skill("plugins/kit/skills/same", "same", "new body")
        self.skill("plugins/kit/skills/extra", "extra")
        self.head = self.commit()
        code, ids = self.report()
        before = self.lock.read_bytes()
        for kind in ("resources", "update", "add"):
            with self.assertRaisesRegex(ValueError, "together"):
                self.approve(code, [ids[kind]])
        selected = [ids["resources"], ids["update"]]
        with patch.object(installation, "apply_plan", side_effect=self.fail_after_install):
            with self.assertRaisesRegex(ValueError, "simulada"):
                self.approve(code, selected)
        self.assertEqual(before, self.lock.read_bytes())
        self.assertEqual((self.manifest.parent / "references/index.md").read_text(), "v1")
        installation.install(self.catalog(), self.config, self.home, (), False, True)
        self.approve(code, selected)
        self.assertEqual(set(self.report()[1]), {"add"})
        self.assertIn("new body", (self.root / "skills/demo/same/SKILL.md").read_text())
        code, ids = self.report()
        self.approve(code, [ids["add"]])
        self.assertIn("extra", self.catalog().owners)

    @staticmethod
    def fail_after_install(*args, original=installation.apply_plan):
        original(*args)
        raise ValueError("Falha simulada")

    def test_shared_resources_reject_links_and_mixed_revisions(self):
        plugin = self.shared_plugin()
        (plugin / "references/bad").symlink_to("../scripts/test")
        self.head = self.commit()
        code, ids = self.report()
        with self.assertRaisesRegex(ValueError, "Unsupported entry"):
            self.approve(code, [ids["resources"]])
        lock = json.loads(self.lock.read_text())
        lock["skills"]["changed"]["commit"] = self.head
        self.lock.write_text(json.dumps(lock))
        with self.assertRaisesRegex(ValueError, "same root"):
            self.catalog()

    def test_shared_resources_validate_paths_and_retire(self):
        self.shared_plugin()
        spec = json.loads(self.manifest.read_text())
        for bad in ("..", "../outside", "skills", ".git", "/tmp", "a/b", "references"):
            spec["skills"]["resources"] = ["references", bad]
            self.manifest.write_text(json.dumps(spec))
            with self.assertRaises(ValueError):
                self.catalog()
        self.test_pull_retires_empty_directories()
        self.assertFalse(skill_sources.resource_state(self.root))
        self.assertTrue(list((self.root / ".local/removed").glob("*/demo/references/index.md")))

    def test_delegation_cli_uses_current_scope_and_only_approved_profiles(self):
        roles = {"map": "research", "audit": "review", "plan": "design"}
        self.shared_plugin(roles)
        shutil.copytree(Path(__file__).resolve().parents[1] / "bin", self.root / "bin")
        project = self.home / "project"
        (project / "private").mkdir(parents=True)
        index = {"work/project": ["project"], "work/project/private": ["project/private"]}
        (self.root / "contexts/index.json").write_text(json.dumps(index))
        self.config["capabilities"] = {}
        (self.root / "contexts/work/project/private").mkdir(parents=True)
        (self.root / "contexts/work/config.json").write_text('{"capabilities":{"plugins":["demo"]}}')
        (self.root / "contexts/work/project/private/config.json").write_text(
            '{"capabilities":{"exclude":{"plugins":["demo"]}}}')
        (self.root / "config.json").write_text(json.dumps(self.config))

        def run(cwd, *args, ok=True):
            result = subprocess.run([self.root / "bin/agent-home", *args], cwd=cwd,
                env=dict(PATH=os.environ["PATH"], HOME=str(self.home)), capture_output=True, text=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            if not ok:
                self.assertFalse(result.stdout)
            return result.stdout

        load = run(project, "plugins", "load")
        self.assertNotIn("Instructions for", load)
        self.assertNotIn("unlisted", load)
        for profile, role in roles.items():
            self.assertIn(f"{profile} ({role}) · Some metadata", load)
            data = json.loads(run(project, "delegation", profile, "--task", "Check A"))
            self.assertEqual(set(data), {"role", "title", "task"})
            self.assertEqual((data["role"], data["title"]), (role, profile))
            self.assertIn(f"Instructions for {profile}.", data["task"])
            self.assertIn("read-only mode", data["task"])
            self.assertTrue(data["task"].endswith("Check A"))
            self.assertNotIn(str(self.home), data["task"])
            self.assertNotIn("metadata", data["task"])
        literal = "Check `echo TEXT` and $(echo TEXT)\n$HOME"
        result = subprocess.run([self.root / "bin/agent-home", "delegation", "audit", "--task", "-"],
                                input=literal, cwd=project, env=dict(HOME=str(self.home), PATH=os.environ["PATH"]),
                                capture_output=True, text=True, check=True)
        self.assertTrue(json.loads(result.stdout)["task"].endswith(literal))
        for cwd in [self.home, project / "private"]:
            self.assertNotIn("T3 delegation profiles", run(cwd, "plugins", "load"))
            run(cwd, "delegation", "audit", "--task", "Check A", ok=False)
        for profile, task in [("unlisted", "Test"), ("../map", "Test"), ("plan", "  ")]:
            run(project, "delegation", profile, "--task", task, ok=False)
        (self.manifest.parent / "agents/map.md").write_text("local")
        run(project, "delegation", "map", "--task", "Test", ok=False)
        self.assertNotIn("T3 delegation profiles", run(project, "plugins", "load"))

    def test_profile_update_checked_before_replacement(self):
        plugin = self.shared_plugin({"inspect": "research"})
        doc = plugin / "agents/inspect.md"
        doc.write_text("---\nname: wrong\n---\nBad name.\n")
        self.head = self.commit()
        code, ids = self.report()
        self.assertEqual(set(ids), {"resources"})
        report = maintenance.load(self.catalog(), code)
        self.assertIn("inspect", report["sources"]["demo"]["warnings"][0])
        with self.assertRaisesRegex(ValueError, "Invalid or missing profile"):
            self.approve(code, [ids["resources"]], False)
        with self.assertRaisesRegex(ValueError, "Invalid or missing profile"):
            self.approve(code, [ids["resources"]])
        self.assertIn("Instructions for inspect.", self.catalog().delegation(None, "inspect", "Read")["task"])
        doc.write_text("---\nname: inspect\n---\nUpdated.\n")
        self.head = self.commit()
        code, ids = self.report()
        self.approve(code, [ids["resources"]])
        groups = self.catalog()
        self.assertIn("Updated.", groups.delegation(None, "inspect", "Read")["task"])
        groups.excluded.add("demo")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            groups.delegation(None, "inspect", "Read")

    def test_delegations_require_agents_and_valid_roles(self):
        self.shared_plugin()
        manifest = json.loads(self.manifest.read_text())
        manifest["delegations"] = {"check": "review"}
        self.manifest.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "agents resource"):
            self.catalog()
        manifest["skills"]["resources"].append("agents")
        for bad in [{"../check": "review"}, {"check": "implementation"}]:
            manifest["delegations"] = bad
            self.manifest.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "Invalid or duplicate delegation profile"):
                self.catalog()

    def test_profile_header_syntax(self):
        for line in ['name: inspect', 'name: "inspect"  # review', "name: 'inspect'", "name: inspect # ok"]:
            data = f"---\r\n{line}\r\ndescription: >\r\n  a\r\n  b\r\n---\r\nRead."
            self.assertEqual(plugins.parse_profile(data.encode(), "demo", "inspect"), ("a b", "Read."))
        for line in ["name:inspect", "name: 'inspect\"", "name: inspect\nname: inspect",
                     "name: inspect#comment", "name: other", "name: inspect\nname:"]:
            with self.assertRaisesRegex(ValueError, "Invalid profile"):
                plugins.parse_profile(f"---\n{line}\n---\nRead.".encode(), "demo", "inspect")

    def test_missing_manifest_profile_is_isolated_on_install_and_sync(self):
        self.shared_plugin({"inspect": "research"})
        manifest = json.loads(self.manifest.read_text())
        manifest["delegations"]["absent"] = "design"
        self.manifest.write_text(json.dumps(manifest))
        groups = self.catalog()
        # Simula a perda de uma ligação e uma instalação com recursos por restaurar.
        (self.root / "skills/demo/same").unlink()
        shutil.rmtree(self.manifest.parent / "agents")
        with redirect_stderr(io.StringIO()) as warnings:
            installation.install(groups, self.config, self.home, (), True, False)
            installation.install(groups, self.config, self.home, (), False, True)
            load = groups.load(None)
        self.assertTrue((self.root / "skills/demo/same/SKILL.md").is_file())
        self.assertIn("absent", warnings.getvalue())
        self.assertNotIn("absent", load)
        self.assertIn("inspect (research)", load)
        self.assertIn("Instructions for inspect.", groups.delegation(None, "inspect", "Read")["task"])
        with self.assertRaisesRegex(ValueError, "absent"):
            groups.delegation(None, "absent", "Read")
        self.assertIn("absent", list(groups.profile_issues())[0])
        _, report = maintenance.discover(groups)
        self.assertIn("absent", report["sources"]["demo"]["warnings"][0])
        with self.assertRaisesRegex(ValueError, "discover demo"):
            skill_sources.upstream(groups, "check")

    def mixed_catalog(self):
        plugin = self.shared_plugin({"inspect": "research"})
        folder = self.root / "capabilities/plugins/other"
        folder.mkdir()
        (folder / "agent-home.json").write_text(json.dumps({"skills": dict(source="github", repo="other/repo")}))
        lock = json.loads(self.lock.read_text())
        lock["skills"]["other"] = dict(lock["skills"]["same"], source="other/repo")
        self.lock.write_text(json.dumps(lock))
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        (plugin / "references/index.md").write_text("v2")
        self.head = self.commit()

    def test_mixed_check_visits_both_sources_and_aggregates_errors(self):
        self.mixed_catalog()
        with patch.object(skill_sources, "run_cli") as cli:
            with self.assertRaisesRegex(ValueError, "discover demo"):
                skill_sources.upstream(self.catalog(), "check")
            self.assertEqual(cli.call_args.args[1:], ("check", "-p"))
        with patch.object(skill_sources, "run_cli", side_effect=ValueError("ordinary failed")):
            with self.assertRaises(ValueError) as failure:
                skill_sources.upstream(self.catalog(), "check")
            self.assertIn("ordinary failed", str(failure.exception))
            self.assertIn("discover demo", str(failure.exception))

    def test_mixed_update_prints_usable_report_and_isolates_failed_discovery(self):
        self.mixed_catalog()

        def update(stage, *args):
            candidate = stage / self.lock.name
            data = json.loads(candidate.read_bytes())
            self.assertEqual(set(data["skills"]), {"other"})
            data["skills"]["other"]["commit"] = self.head
            candidate.write_text(json.dumps(data))

        with patch.object(skill_sources, "run_cli", update), redirect_stdout(io.StringIO()) as log:
            skill_sources.upstream(self.catalog(), "update")
        code = re.search(r"plugins approve ([a-f0-9]{20})", log.getvalue())[1]
        groups = self.catalog()
        self.assertEqual(groups.entries["other"]["commit"], self.head)
        report = maintenance.load(groups, code)
        self.assertEqual([c["kind"] for c in report["changes"]], ["resources"])
        installation.install(groups, self.config, self.home, (), True, False)
        self.approve(code, [report["changes"][0]["id"]])
        self.assertEqual((self.manifest.parent / "references/index.md").read_text(), "v2")
        with patch.object(discovery, "scan", side_effect=ValueError("failed")), patch.object(skill_sources, "run_cli") as cli:
            with self.assertRaisesRegex(ValueError, "discover demo"):
                skill_sources.upstream(self.catalog(), "update")
            self.assertEqual(cli.call_args.args[1:], ("update", "-p", "-y"))

    def test_long_profile_header_keeps_specialization(self):
        header = "---\nname: inspect\n" + "# note\n" * 31 + "description: Read-only architecture audit\n---\nRead."
        summary, body = plugins.parse_profile(header.encode(), "demo", "inspect")
        self.assertEqual((summary, body), ("Read-only architecture audit", "Read."))

    def test_conventional_sources_independent_even_with_local_edit(self):
        self.mixed_catalog()
        other = self.root / "capabilities/plugins/other"
        lock = json.loads(self.lock.read_text())
        extra = self.root / "capabilities/plugins/extra"
        extra.mkdir()
        (extra / "agent-home.json").write_text(json.dumps({"skills": dict(source="github", repo="z/extra")}))
        lock["skills"]["extra"] = dict(lock["skills"]["other"], source="z/extra")
        self.lock.write_text(json.dumps(lock))
        installation.install(self.catalog(), self.config, self.home, (), True, False)
        local = other / "skills/other/SKILL.md"
        local.write_text("local edit")
        seen = []

        def run(stage, action, *args):
            path = stage / self.lock.name
            data = json.loads(path.read_bytes())
            self.assertEqual(set(data["skills"]), {"extra"})
            seen.append(action)
            if action == "update":
                data["skills"]["extra"]["commit"] = self.head
                path.write_text(json.dumps(data))

        with patch.object(skill_sources, "run_cli", run):
            for action in ("check", "update"):
                with self.assertRaisesRegex(ValueError, "other/repo"):
                    skill_sources.upstream(self.catalog(), action)
        self.assertEqual(seen, ["check", "update"])
        self.assertEqual(local.read_text(), "local edit")
        self.assertEqual(self.catalog().entries["other"], lock["skills"]["other"])
        self.assertEqual(self.catalog().entries["extra"]["commit"], self.head)

    def test_invalid_cli_result_still_checks_shared_sources(self):
        self.mixed_catalog()

        def invalid(stage, *args):
            (stage / self.lock.name).write_text("{}")

        before = self.lock.read_bytes()
        with patch.object(skill_sources, "run_cli", invalid), redirect_stdout(io.StringIO()) as log:
            with self.assertRaisesRegex(ValueError, "other/repo"):
                skill_sources.upstream(self.catalog(), "update")
        self.assertIn("plugins approve", log.getvalue())
        self.assertEqual(before, self.lock.read_bytes())
