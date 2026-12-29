import json
from fixture import NativeFixture


class Overview(NativeFixture):
    def test_scopes_and_metadata_without_instruction_bodies(self):
        (self.root / "contexts/work/context.md").write_text("private rule")
        result = self.cli("overview")
        self.assertNotIn("private rule", result)
        self.assertNotIn(str(self.home), result)
        data = json.loads(result)
        self.assertEqual(data["context"], "work")
        self.assertEqual(data["plugins"]["design"]["summaries"]["design:design"], "Test skill")
        self.assertEqual(data["plugins"]["design"]["version"], self.version)
        contexts = {row["context"]: row for row in data["contexts"]}
        self.assertEqual(set(contexts), {"global", "work", "work/private"})
        for key, row in contexts.items():
            self.assertEqual(row["enabled"], json.loads(self.cli("capabilities", "--context", key))["enabled"])
        self.assertEqual(contexts["work/private"]["projects"], ["work/private"])
        self.assertEqual(contexts["work/private"]["excluded"]["plugins"]["design"], "work/private")

    def test_instructions_only_in_chain_and_no_redirects(self):
        (self.root / "contexts/work/context.md").write_text("team rule")
        path = self.root / "contexts/work/private/context.md"
        path.write_text("client rule")
        args = ("overview", "--instructions")
        self.assertNotIn("client rule", self.cli(*args, "work"))
        blocks = json.loads(self.cli(*args, "private"))["blocks"]
        self.assertEqual([b["source"] for b in blocks], ["global", "work", "work/private"])
        self.assertEqual(blocks[-1]["text"], "client rule")
        path.unlink()
        path.symlink_to(self.root / "config.json")
        self.assertIsNone(json.loads(self.cli(*args, "private"))["blocks"][-1]["text"])
        self.cli(*args, "../outside", ok=False)
        self.cli(*args, "", ok=False)

    def test_checks_do_not_install(self):
        result = json.loads(self.cli("overview", "--check"))
        self.assertEqual(set(result["integrations"]), set(self.config["active"]))
        self.assertEqual(result["integrations"]["codex"], "review")
        self.assertFalse((self.home / ".codex").exists())

    def test_selected_agent_only(self):
        path = self.root / "capabilities/agents"
        path.mkdir(exist_ok=True)
        (path / "audit.md").write_text("---\nname: audit\nrole: review\ndescription: Check work\n---\nPrivate body")
        (self.root / "contexts/work/config.json").write_text('{"capabilities":{"agents":["audit"]}}')
        self.assertNotIn("Private body", self.cli("overview"))
        self.assertIn("Private body", self.cli("overview", "--agent", "audit", "--context", "work"))
        self.cli("overview", "--agent", "audit", "--context", "global", ok=False)
