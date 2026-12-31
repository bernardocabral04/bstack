"""Codex Cloud 0.180.0 versus 0.177.4. No account or real model turns."""
import hashlib
import json
import os
import platform
import unittest
from unittest.mock import Mock, patch

import test_cloudcli as cli
import test_eligibility as diagnostics
from fleet_openai import cloudcli, eligibility, eligibility_native as native, enroll, protocol

OLD = "0.177.4"
NEW = "0.180.0"
MODEL = "gpt-6-luna"
EFFORT = "cloud_effort_unconfirmed"
UNSUPPORTED = "cloud_effort_unsupported"
COMMON = ["--json", "--skip-git-repo-check", "-c", f'forced_chatgpt_workspace_id="{cli.WORKSPACE}"']
CREATE = ["exec", "--cloud", "--env", "cloudenv0001", *COMMON, "--model", MODEL, "--effort", "low", "-"]
RESUME = ["exec", "resume", "--cloud", *COMMON, "--effort", "low", cli.UUID, "-"]


class Requests(cli.CliCase):
    extra = {"preserveState": True}

    def setUp(self):
        super().setUp()
        self.cfg["codex"]["version"] = NEW
        self.scenario(version=NEW)

    def test_create_resume_and_stop_only_request_low_effort(self):
        with patch.dict(os.environ, {"CODEX_MODEL": "other", "CODEX_REASONING_EFFORT": "high"}):
            self.created()
            self.assertEqual(self.reason("bootstrap", externalId=cli.UUID), ("ok", "prepared"))
            ids = dict(externalId=cli.UUID, environmentId=cli.ENV_ID, requestId="recover")
            for _ in range(2):
                self.assertEqual(self.reason("recover", **ids), ("ok", "restarted"))
            self.assertEqual(self.reason("destroy", **dict(ids, requestId="stop")), ("blocked", "archive_manual"))
        self.assertEqual([call["args"] for call in self.calls()], [CREATE, RESUME, RESUME])

    def test_reread_keeps_saved_identity_and_requests_low(self):
        self.cfg["targets"]["cloud"].update(preserveState=False, recoverTurn=True, **cli.GIT)
        self.scenario(version=NEW, orphan=True)
        self.created()
        self.ended()
        (self.bin / "active").unlink()
        self.assertEqual(self.reason("bootstrap", externalId=cli.UUID), ("ok", "prepared"))
        self.assertEqual([call["args"] for call in self.calls()], [CREATE, RESUME])
        self.assertEqual(self.worked(), 1)

    def test_model_effort_or_version_drift_prevents_construction(self):
        client = dict(workspace=cli.WORKSPACE)
        for builder, identity in ((cloudcli.create_args, "cloudenv0001"), (cloudcli.resume_args, cli.UUID)):
            self.assertRaises(protocol.Outcome, builder, identity, client, version="0.180.1")
            for key, bad in (("MODEL", "other"), ("EFFORT", "high"), ("EFFORT", "light")):
                with patch.object(cloudcli, key, bad):
                    self.assertRaises(protocol.Outcome, builder, identity, client, version=NEW)
        self.assertFalse(self.calls())

    def test_mutated_command_refused_before_journal_or_client(self):
        mark, sender = Mock(), Mock()
        for argv in (CREATE[:-3] + ["-"], CREATE[:-2] + ["high", "-"], CREATE[:-1] + ["--model", MODEL, "-"],
                     CREATE[:-5] + ["--model", "other", "--effort", "low", "-"],
                     RESUME[:-4] + [cli.UUID, "-"], RESUME[:-2] + ["--model", MODEL, cli.UUID, "-"],
                     RESUME[:-2] + ["--env", "cloudenv0001", cli.UUID, "-"]):
            with self.subTest(argv=argv), self.assertRaises(protocol.Outcome) as error:
                self.adapter.runs.launch(self.cfg["codex"], argv, "synthetic", "token", 4, mark,
                                         emitter=sender)
            self.assertEqual(error.exception.reason, "provider_turn_unconfirmed")
        mark.assert_not_called()
        sender.launch.assert_not_called()
        self.assertFalse(self.adapter.runs.root.exists() or self.calls())

    def test_whoami_identifies_one_reviewed_version_without_guessing(self):
        home = self.tmp / "dedicated"
        home.mkdir(mode=0o700)
        for version in (OLD, NEW, "0.180.1"):
            self.scenario(version=version)
            with patch.object(cloudcli, "query", wraps=cloudcli.query) as query:
                code, line = enroll.main(["whoami", str(self.codex), str(home)])
                self.assertEqual((code, json.loads(line)["status"]), (1, "blocked") if version == "0.180.1"
                                 else (0, "ok"))
                self.assertEqual(query.call_count, 1)
        self.assertFalse(self.calls())


class Diagnosis(unittest.TestCase):
    def setUp(self):
        self.fixture = case = diagnostics.Diagnostic()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.config["codex"]["version"] = NEW
        case.save()
        self.key = platform.system(), platform.machine()
        blob = case.binary.read_bytes()
        self.new = ("test-native", len(blob), hashlib.sha256(blob).hexdigest())
        native.REVIEWED[NEW, *self.key] = self.new
        self.model, = [entry for entry in case.rows if entry["model"] == MODEL]
        self.model["supportedReasoningEfforts"] = self.levels("low", "medium", "high")

    @staticmethod
    def levels(*names):
        return [dict(reasoningEffort=level, description="synthetic") for level in names]

    def test_explicit_option_is_still_unconfirmed_on_server(self):
        case = self.fixture
        doc = case.verdict()
        self.assertEqual(doc["checks"]["client"], "ok")
        self.assertEqual(doc["checks"]["catalog"], "ok")
        self.assertEqual(doc["checks"]["price"], "ok")
        self.assertEqual(doc["checks"]["effort"], EFFORT)
        self.assertEqual(doc["blockers"], [
            "cloud_environment_unconfirmed", "cloud_model_selection_unconfirmed", EFFORT,
            "cloud_speed_unconfirmed", "auto_reload_unconfirmed", "cloud_billing_unconfirmed", "archive_manual", "release_unconfirmed"])
        self.assertEqual(doc["model"], MODEL)
        case.read.assert_called_once_with(MODEL)

    def test_unsupported_missing_ambiguous_or_lower_effort_invalidates_catalogue(self):
        case = self.fixture
        sample = self.levels("low")
        for bad in (None, {}, [], self.levels("medium", "high"), self.levels("light"), sample * 2,
                    self.levels("minimal", "low"), self.levels("low", "unknown"), self.levels(0),
                    [dict(reasoningEffort="low")], [True], sample + [{"description": ""}]):
            self.model["supportedReasoningEfforts"] = bad
            with self.subTest(levels=bad):
                doc = case.verdict()
                self.assertEqual(doc["checks"]["catalog"], "model_catalog_unconfirmed")
                self.assertEqual(doc["checks"]["price"], "not_checked")
                self.assertEqual(doc["checks"]["effort"], EFFORT)
        del self.model["supportedReasoningEfforts"]
        case.rows.append(dict(model=MODEL, hidden=True, supportedReasoningEfforts=sample))
        self.assertEqual(case.verdict()["checks"]["catalog"], "model_catalog_unconfirmed")
        case.read.assert_not_called()

    def test_lost_account_cannot_prove_remote_effort(self):
        self.fixture.pair["account"] = None
        doc = self.fixture.verdict()
        self.assertEqual(doc["checks"]["account"], "codex_login_required")
        self.assertEqual(doc["checks"]["effort"], EFFORT)
        self.assertNotIn("price", doc)

    def test_new_release_never_uses_old_digest(self):
        case = self.fixture
        native.REVIEWED[NEW, *self.key] = (*self.new[:2], "0" * 64)
        doc = case.verdict()
        self.assertEqual(doc["checks"]["client"], "codex_digest_unconfirmed")
        self.assertEqual(doc["checks"]["effort"], UNSUPPORTED)
        cloudcli.check_version.assert_not_called()
        self.assertFalse(case.calls)

    def test_changed_profile_discards_version_dependent_claim(self):
        case = self.fixture
        def mutate(_):
            case.config["codex"]["version"] = OLD
            case.save()
            return case.quotes
        case.read.side_effect = mutate
        doc = case.verdict()
        self.assertEqual(doc["checks"]["config"], "config_changed")
        self.assertEqual(doc["checks"]["effort"], UNSUPPORTED)
        self.assertNotIn("price", doc)

    def test_recheck_refuses_cross_version_identity(self):
        codex = self.fixture.config["codex"]
        review = native.verify(codex)
        with self.assertRaises(protocol.Outcome):
            native.verify(dict(codex, version=OLD), review, rehash=False)
