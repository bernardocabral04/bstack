import json
from pathlib import Path
import sys

from fixture import NativeFixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import native_plugins


class NativePlugins(NativeFixture):
    def test_launch_is_scoped_and_argument_is_literal(self):
        literal = "$(exit 1) 'x' `echo NO`"
        for harness in ("codex", "claude", "opencode"):
            result = self.cli("run", harness, literal)
            self.assertIn("design", result)
            self.assertEqual(json.loads(result)[0][-1], literal)
            self.assertNotIn("design", self.cli("run", harness, cwd=self.project / "private"))
            self.assertNotIn("design", self.cli("run", harness, cwd=self.home))
        self.assertEqual(list(self.project.iterdir()), [self.project / "private"])
        self.assertFalse((self.home / ".codex/config.toml").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertNotIn("design", self.cli("plugins", "load", cwd=self.home))

    def test_edited_native_cache_and_configuration_are_preserved(self):
        self.cli("install", "--apply")
        config = self.home / ".codex/config.toml"
        cache = self.home / ".codex/plugins/cache/agent-home-local/agent-home/1.0.0"
        (cache / "hooks").mkdir()
        self.assertIn("divergente", self.cli("install", "--apply", ok=False))
        self.assertTrue((cache / "hooks").is_dir())
        (cache / "hooks").rmdir()
        modified = config.read_text().replace("enabled = true\n", "enabled = true\nother = 1\n", 1)
        self.assertIn("other = 1", modified)
        config.write_text(modified)
        self.assertIn("Preservado", self.cli("install", "--apply", ok=False))
        self.assertEqual(config.read_text(), modified)

    def test_codex_interleaved_markets_and_missing_marker(self):
        root = self.root / "capabilities"
        other = ('[marketplaces.external]\nsource_type = "local"\nsource = "/other"\n'
                 '[plugins."external@external"]\nenabled = true\n')
        tail = '[projects."/my project"]\ntrust_level = "trusted"\n'
        old = native_plugins.codex_config("", root, {"old": True, "demo": True})
        config = "# agent-home-local begin\n" + old.replace('[plugins."old', other + '[plugins."old') + tail
        desired = {"demo": False, "new": True}
        result = native_plugins.codex_config(config, root, desired, {"old": {}})
        self.assertIn(other + '[plugins."demo@agent-home-local"]\nenabled = false\n' + tail, result)
        self.assertNotIn("old@", result)
        self.assertNotIn("# agent-home-local", result)
        self.assertEqual(result, native_plugins.codex_config(result, root, desired))
        self.assertEqual(other + tail, native_plugins.codex_config(result, root, {}, desired))

    def test_codex_rejects_foreign_tables_and_preserves_comments(self):
        root = self.root / "capabilities"
        update = native_plugins.codex_config
        data = update("", root, {"demo": True})
        for invalid in (data.replace(str(root), "/elsewhere"), data + "extra = 1\n",
                        data + data, data.replace("demo@", "unknown@"), data + "invalid"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                update(invalid, root, {"demo": False})
        decorated = data.replace("enabled = true", "enabled=true # keep").replace("\n", "\r\n")
        self.assertEqual(update(decorated, root, {"demo": False}), decorated.replace("true", "false"))
        with self.assertRaises(ValueError):
            update('note = """\n# agent-home-local begin\n"""\n' + data, root, {"demo": False})

    def test_plugin_name_does_not_force_global_selection(self):
        self.config["capabilities"]["plugins"] = []
        self.save()
        self.assertNotIn("agent-home:project-context", self.cli("plugins", "load"))
        self.cli("plugins", "enable", "agent-home", "--context", "work")
        self.assertIn("agent-home:project-context", self.cli("plugins", "load"))
        self.assertNotIn("agent-home:project-context", self.cli("plugins", "load", cwd=self.home))
