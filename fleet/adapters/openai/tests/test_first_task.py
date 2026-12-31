"""Optional first task `git-roundtrip-v1`. Offline: the Git block runs for real in a temporary
directory, the receipt is checked independently. No network, browser or real session."""
import copy
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_adapter import AdapterCase, CONFIG, PROFILE, UUID, ENV_ID, BOOT
from fleet_openai import config, profile as profiles, tasks

NONCE = "0123456789abcdef0123456789abcdef"
TASK = {"firstTask": "git-roundtrip-v1"}


def args(**kw):
    base = dict(nonce=NONCE, name="worker-1", generation=1, port=18900, t3_path="/usr/local/bin/t3",
                t3_version="0.1.16", profile=profiles.normalize(PROFILE))
    base.update(kw)
    return base


def run_block(base, env=None, nonce=NONCE):
    """Run only the first-task lines, as the probe would after T3 answered."""
    src = ('set -eu\numask 077\nfail() { echo "FLEET_FAIL %s $1"; exit 1; }\nbase=%s\n' % (nonce, base)
           + tasks.shell(tasks.GIT_ROUNDTRIP, nonce=nonce, name="worker-1", generation=1)
           + 'echo "OUT$firsttask"\n')
    return subprocess.run([shutil.which("bash"), "--noprofile", "--norc", "-s"], input=src, text=True,
                          capture_output=True, env=env or {"PATH": os.environ["PATH"]})


class ConfigTests(unittest.TestCase):
    def target(self, **extra):
        cfg = copy.deepcopy(CONFIG)
        cfg["targets"]["dev"].update(extra)
        return config.validate(cfg)["targets"]["dev"]

    def test_absent_is_unchanged(self):
        self.assertIsNone(self.target()["firstTask"])
        self.assertEqual(self.target(**TASK)["firstTask"], "git-roundtrip-v1")
        self.assertEqual(profiles.script(**args()), profiles.script(**args(first_task=None)))
        self.assertNotIn("git", profiles.prompt(profiles.script(**args())).split("```")[0].lower())

    def test_unknown_or_stateful_is_refused(self):
        for value in ("git-roundtrip-v2", "", True, ["git-roundtrip-v1"], "echo hi"):
            with self.assertRaises(Exception) as ctx:
                self.target(firstTask=value)
            self.assertEqual(ctx.exception.reason, "config_invalid")
        with self.assertRaises(Exception) as ctx:
            self.target(firstTask="git-roundtrip-v1", preserveState=True, archiveTask=True)
        self.assertEqual(ctx.exception.reason, "config_invalid")


class ScriptTests(unittest.TestCase):
    def test_script_is_valid_bash_and_fixed(self):
        body = profiles.script(**args(first_task="git-roundtrip-v1", sample=True))
        subprocess.run(["bash", "-n"], input=body, text=True, check=True)
        self.assertIn("--template=", body)
        self.assertIn("core.hooksPath=/dev/null", body)
        self.assertNotIn("commit ", body.replace("fail commit", ""))
        self.assertIn(tasks.content(NONCE, "worker-1", 1).rstrip(), body)
        # The task runs after T3 answered and before the checked cleanup.
        self.assertLess(body.index("read -r status env_id"), body.index("gitbin="))
        self.assertLess(body.index("firsttask="), body.index("\ncleanup\n"))
        self.assertIn('window=$first-$last${firsttask}"', body)
        self.assertIn("Git object round trip", profiles.prompt(body))

    def test_prompt_literal_does_not_parse(self):
        prof = profiles.normalize(PROFILE)
        body = profiles.prompt(profiles.script(**args(first_task="git-roundtrip-v1")))
        self.assertIsNone(profiles.result(body, NONCE, prof, first_task="git-roundtrip-v1"))

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_real_roundtrip_matches_independent_blob(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            base.mkdir()
            out = run_block(base)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            want = tasks.blob(NONCE, "worker-1", 1)
            self.assertEqual(out.stdout.strip(), "OUT task=git-roundtrip-v1:" + want)
            repo = base / "first" / "repo" / ".git"
            self.assertFalse((repo / "hooks").exists())
            self.assertTrue((repo / "objects" / want[:2] / want[2:]).is_file())
            self.assertEqual([p for p in (repo / "refs").rglob("*") if p.is_file()], [])
            self.assertFalse((repo / "config").read_text().count("hooksPath"))

    @unittest.skipUnless(shutil.which("git"), "git unavailable")
    def test_hostile_environment_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, base = Path(tmp) / "home", Path(tmp) / "base"
            hooks = home / "tpl" / "hooks"
            hooks.mkdir(parents=True)
            base.mkdir()
            (hooks / "post-checkout").write_text("#!/bin/sh\ntouch " + tmp + "/pwned\n")
            (home / ".gitconfig").write_text(f"[init]\n\ttemplateDir = {home}/tpl\n[core]\n\thooksPath = {hooks}\n")
            env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_DIR": str(home / "x"),
                   "GIT_TEMPLATE_DIR": str(home / "tpl"), "GIT_CONFIG_GLOBAL": str(home / ".gitconfig")}
            out = run_block(base, env)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertFalse((base / "first" / "repo" / ".git" / "hooks").exists())
            self.assertFalse((home / "x").exists())
            self.assertFalse((Path(tmp) / "pwned").exists())

    def test_missing_git_fails_explicitly(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = run_block(tmp, {"PATH": "/nonexistent"})
            self.assertNotEqual(out.returncode, 0)
            self.assertEqual(out.stdout.strip(), f"FLEET_FAIL {NONCE} git")


class LifecycleTests(AdapterCase):
    def setUp(self):
        super().setUp()
        self.cfg = copy.deepcopy(CONFIG)
        self.cfg["targets"]["dev"].update(TASK)
        self.adapter.load_config = lambda: config.validate(self.cfg)

    def receipt(self, blob=None, task="git-roundtrip-v1"):
        rec = self.journal.get("op-1")
        blob = blob or tasks.blob(rec["nonce"], rec["name"], rec["generation"])
        return self.line() + f" task={task}:{blob}"

    def outcome(self, out):
        return out["status"], out.get("reason", "")

    def test_streaming_partial_receipt_is_not_terminal_evidence(self):
        self.created()
        self.chrome.result = self.receipt() + "\n" + self.line()
        self.chrome.running = True
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("blocked", "turn_running"))
        self.chrome.running = False
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("failed", "ambiguous_result"))
        self.chrome.result = self.receipt()
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("ok", "prepared"))
        self.assertEqual(self.chrome.sent, 1)

    def test_ready_with_bound_receipt(self):
        self.created()
        rec = self.journal.get("op-1")
        self.assertEqual(rec["firstTask"], "git-roundtrip-v1")
        self.assertIn(tasks.content(rec["nonce"], "worker-1", 1).rstrip(), self.chrome.typed)
        self.chrome.result = self.receipt()
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("ok", "prepared"))
        prep = self.journal.get("op-1")["prep"]
        self.assertEqual(prep["firstTask"], {"id": "git-roundtrip-v1", "blob": tasks.blob(rec["nonce"], "worker-1", 1)})
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(out, {"version": 1, "status": "ok", "externalId": UUID,
                               "environmentId": ENV_ID, "bootId": BOOT, "verified": True})

    def test_missing_receipt_fails(self):
        self.created()
        self.chrome.result = self.line()
        out = self.run_req("bootstrap", externalId=UUID)
        self.assertEqual(self.outcome(out), ("failed", "first_task_missing"))
        self.assertEqual(out["externalId"], UUID)
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("failed", "first_task_missing"))
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(self.outcome(out), ("failed", "first_task_missing"))
        self.assertNotIn("verified", out)

    def test_divergent_receipts_fail(self):
        rec_nonce = None
        for blob, task in [("0" * 40, "git-roundtrip-v1"), (None, "git-roundtrip-v2")]:
            with self.subTest(task=task):
                self.tearDown()
                self.setUp()
                self.created()
                rec_nonce = self.journal.get("op-1")["nonce"]
                self.chrome.result = self.receipt(blob, task)
                self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)),
                                 ("failed", "first_task_mismatch"))
                self.assertEqual(self.outcome(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)),
                                 ("failed", "first_task_mismatch"))
        # A receipt bound to another worker identity does not satisfy this one.
        self.tearDown()
        self.setUp()
        self.created()
        rec = self.journal.get("op-1")
        self.chrome.result = self.receipt(tasks.blob(rec["nonce"], "worker-2", 1))
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("failed", "first_task_mismatch"))
        self.assertIsNotNone(rec_nonce)

    def test_guest_failure_is_reported(self):
        self.created()
        self.chrome.result = f"FLEET_FAIL {self.journal.get('op-1')['nonce']} roundtrip"
        self.assertEqual(self.outcome(self.run_req("bootstrap", externalId=UUID)), ("failed", "probe_roundtrip"))

    def test_changed_target_is_refused(self):
        self.created()
        self.chrome.result = self.receipt()
        self.run_req("bootstrap", externalId=UUID)
        del self.cfg["targets"]["dev"]["firstTask"]
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(self.outcome(out), ("failed", "target_changed"))

    def test_uncertain_create_never_resends_under_other_task(self):
        self.chrome.navigate = False
        self.assertEqual(self.run_req("create")["status"], "uncertain")
        del self.cfg["targets"]["dev"]["firstTask"]
        self.assertEqual(self.outcome(self.run_req("create", externalId=UUID)), ("blocked", "target_changed"))
        self.assertEqual(self.chrome.sent, 1)

    def test_failed_first_task_still_archives(self):
        self.cfg["targets"]["dev"]["archiveTask"] = True
        self.created()
        self.chrome.result = self.receipt("0" * 40)
        self.run_req("bootstrap", externalId=UUID)
        self.chrome.calls.clear()
        original = self.chrome.render

        def render():
            clicks = [a["target"] for tool, a in self.chrome.calls if tool == "browser_click"]
            if clicks == ["exact", "archive"]:
                return (f"Page URL: {self.chrome.url}\n- generic: Bernardo\n"
                        '- generic: This chat is archived\n- button "Unarchive and open"')
            menu = '- menuitem "Archive" [ref=archive]' if clicks == ["exact"] else ""
            return original() + f'\n- /url: /local/{UUID}\n- button "Chat actions" [ref=exact]\n' + menu

        self.chrome.render = render
        out = self.run_req("destroy", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(self.outcome(out), ("ok", "archived"))


class LegacyTests(AdapterCase):
    def test_records_without_first_task_ignore_receipt_field(self):
        self.created()
        self.assertNotIn("firstTask", self.journal.get("op-1"))
        self.chrome.result = self.line() + " task=git-roundtrip-v1:" + "0" * 40
        self.assertEqual(self.run_req("bootstrap", externalId=UUID)["status"], "ok")
        self.assertNotIn("firstTask", self.journal.get("op-1")["prep"])
        self.assertTrue(self.run_req("verify", externalId=UUID, environmentId=ENV_ID)["verified"])

    def test_enabling_later_refuses_old_record(self):
        self.created()
        self.chrome.result = self.line()
        self.run_req("bootstrap", externalId=UUID)
        cfg = copy.deepcopy(CONFIG)
        cfg["targets"]["dev"].update(TASK)
        self.adapter.load_config = lambda: config.validate(cfg)
        out = self.run_req("verify", externalId=UUID, environmentId=ENV_ID)
        self.assertEqual((out["status"], out["reason"]), ("failed", "target_changed"))


if __name__ == "__main__":
    unittest.main()
