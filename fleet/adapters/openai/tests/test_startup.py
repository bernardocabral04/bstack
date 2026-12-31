"""Regression cases for the ephemeral T3 probe and prompt pinning."""
import hashlib
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_adapter import ENV_ID, PROFILE
from fleet_openai import profile, startup, tasks, toolproof
from fleet_openai.protocol import Outcome


class StartupTests(unittest.TestCase):
    def test_pre_rc120_hybrid_prompt_is_byte_identical(self):
        # Recorded from the private RC118.1 release, before the startup protocol changed.
        rec = dict(nonce="1" * 32, name="demo", generation=1, args=dict(port=18900),
                   profile=profile.normalize({"tools": {"git": "required"}}), firstTask=tasks.GIT_ROUNDTRIP)
        target = dict(t3Path="/usr/local/bin/t3", t3Version="0.1.16", fetchT3=True, sampleHTTP=True)
        text = profile.prompt(toolproof.command(rec, target))
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(),
                         "25f4bc986fe9e48124cb6987ba0c528e39a767a07a618f2d01e12b10d7fb7487")

    def test_child_exit_is_observed_and_reaped(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, T3CODE_HOME=root):
            with patch.object(startup, "health", side_effect=AssertionError):
                value = startup.probe("/usr/bin/false", 18900, False)
            self.assertRegex(value, r"^early_exit startup=-1,[0-9]+,0,1$")

    def test_identity_change_during_sampling_stops_the_probe(self):
        child = Mock()
        child.poll.return_value = None
        with patch.dict(os.environ, T3CODE_HOME="/tmp"), \
                patch.object(startup.subprocess, "Popen", return_value=child), \
                patch.object(startup, "ready", return_value=f"ready {ENV_ID} 10,20"), \
                patch.object(startup, "health", return_value=200), \
                patch.object(startup, "identity", return_value="other_environment"), \
                patch.object(startup.time, "sleep"):
            self.assertEqual(startup.probe("/usr/local/bin/t3", 18900, True), "identity")
        child.terminate.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=5)

    def test_receipt_requires_the_selected_http_window(self):
        receipt = f"FLEET_PREP {'b'*32} {'d'*64} 1000 t3=1 env={ENV_ID} tools=claude:1,codex:0,git:1 startup=1,2"
        def read(suffix, sample):
            return profile.result(receipt + suffix, "b"*32, profile.normalize(PROFILE),
                                  diagnostics=True, sample=sample)

        valid = " window=1797700000000-1797700010000"
        self.assertEqual(read(valid, True)["startup"]["elapsedMs"], 2)
        for suffix, sample in [("", True), (valid, False), (" window=1797700000000-1797700009999", True)]:
            with self.subTest(suffix=suffix), self.assertRaises(Outcome) as error:
                read(suffix, sample)
            self.assertEqual(error.exception.reason, "invalid_window")
