"""Opt-in path through the official Codex CLI. A fake `codex` runs as a real detached process.
No network, account, browser or Cloud request."""
import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from test_adapter import CONFIG, HERE, OTHER, PROFILE, UUID, request
from fleet_openai import cloudcli, config, tasks
from test_adapter import Adapter, main
from fleet_openai.protocol import Outcome
from fleet_openai.state import Journal

ENV_ID = "env_3f1a9c0b2d"
BOOT = "ab" * 32
WORKSPACE = "11111111-1111-4111-8111-111111111111"
CLI_TARGET = {"client": "codex-cli", "envId": "cloudenv0001", "workspace": WORKSPACE,
              "t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16"}
GIT = {"firstTask": "git-roundtrip-v1"}


def cli_config(path, **extra):
    return {"version": 1, "defaultTarget": "cloud", "codex": {"path": str(path), "version": "0.177.4"},
            "targets": {"cloud": {**CLI_TARGET, **extra}}}


def no_browser(cfg):
    raise AssertionError("Chrome must never be a fallback")


class CliCase(unittest.TestCase):
    extra = GIT

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)  # Clients outlive the adapter by design.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        # An empty HOME: with a daily login in it, a target without a home of its own is refused.
        p = patch.dict(os.environ, {"HOME": str(self.tmp)})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("CODEX_HOME", None)
        self.addCleanup(self.release)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.codex = self.bin / "codex"
        self.codex.write_text(f"#!{sys.executable}\n" + (HERE / "fake_codex.py").read_text())
        self.codex.chmod(0o700)
        self.scenario()
        self.cfg = cli_config(self.codex, **self.extra)
        self.journal = Journal(self.tmp / "state")
        self.adapter = self.new_adapter()
        for name, value in [("POLL", 0.02), ("START_WAIT", 10)]:
            p = patch.object(cloudcli, name, value)
            p.start()
            self.addCleanup(p.stop)
        for name in ("PREP_WAIT", "VERIFY_WAIT", "FOLLOW_WAIT"):
            p = patch("fleet_openai.adapter." + name, 10)
            p.start()
            self.addCleanup(p.stop)

    def new_adapter(self):
        return Adapter(load_config=lambda: config.validate(self.cfg), journal=self.journal,
                       browser=no_browser, log=lambda *a: None)

    def scenario(self, **kw):
        (self.bin / "scenario.json").write_text(json.dumps(kw))

    def release(self):
        (self.bin / "release").touch()

    def calls(self):
        path = self.bin / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def ask(self, action, **kw):
        out = main(request(action, **kw), self.adapter)
        for private in ("private detail", WORKSPACE, "cloudenv0001", "http"):
            self.assertNotIn(private, out)
        return json.loads(out)

    def reason(self, action, **kw):
        out = self.ask(action, **kw)
        return out["status"], out.get("reason", "")

    def created(self):
        self.assertEqual(self.ask("create"), {"version": 1, "status": "ok", "externalId": UUID})

    def started(self, request_id="op-1"):
        """Wait until Cloud has admitted the turn."""
        log = self.adapter.runs.events(self.journal.get(request_id)["nonce"])
        deadline = time.monotonic() + 10
        while b"turn.started" not in log.read_bytes():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def worked(self):
        path = self.bin / "work.jsonl"
        return len(path.read_text().splitlines()) if path.exists() else 0

    def ended(self, token=None):
        """Wait for the detached client to finish."""
        token = token or self.journal.get("op-1")["nonce"]
        deadline = time.monotonic() + 10
        while self.adapter.runs.read(token).state == "running":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)


class ConfigTests(CliCase):
    def test_explicit_creation_and_saved_resume_use_distinct_arguments(self):
        from fleet_openai import eligibility
        environment = WORKSPACE + "~asenvcfg_private001"
        client = dict(workspace=WORKSPACE, user="user-12345678")
        tail = ["--json", "--skip-git-repo-check", "-c", f'forced_chatgpt_workspace_id="{WORKSPACE}"']
        with patch.dict(os.environ, {"CODEX_MODEL": "other", "OPENAI_MODEL": "other"}):
            creation = cloudcli.create_args(environment, client)
            resume = cloudcli.resume_args(UUID, client)
        self.assertEqual(creation, ["exec", "--cloud", "--env", environment, *tail, "--model", "gpt-6-luna", "-"])
        self.assertEqual(creation[-2], eligibility.MODEL)
        self.assertEqual(resume, ["exec", "resume", "--cloud", *tail, UUID, "-"])
        self.assertFalse(self.calls())

    def test_saved_environment_with_owner(self):
        target = self.cfg["targets"]["cloud"]
        saved = WORKSPACE + "~asenvcfg_" + "a" * 32
        target["envId"] = saved
        checked = config.validate(self.cfg)["targets"]["cloud"]
        self.assertEqual(checked["environment"], saved)
        self.assertIn(saved, cloudcli.create_args(checked["environment"], checked["client"]))
        for bad in ("owner~asenvcfg_base", "owner~asenvcfg_", "owner~anywhere", "~asenvcfg_1",
                    "owner~another~asenvcfg_1", "owner~asenvcfg_1/abc", "owner~codex-cloud-lifetime-lab"):
            with self.subTest(bad=bad):
                target["envId"] = bad
                self.assertRaises(Outcome, config.validate, self.cfg)
        chrome = copy.deepcopy(CONFIG)
        chrome["targets"]["dev"]["environment"] = saved
        self.assertRaises(Outcome, config.validate, chrome)

    def test_opt_in_shape(self):
        cfg = config.validate(self.cfg)
        self.assertEqual(cfg["targets"]["cloud"]["client"], {"name": "codex-cli", "workspace": WORKSPACE})
        self.assertEqual(cfg["targets"]["cloud"]["environment"], "cloudenv0001")
        # Chrome targets are untouched and still need their operator.
        old = config.validate(CONFIG)
        self.assertNotIn("client", old["targets"]["dev"])
        self.assertNotIn("codex", old)
        mixed = copy.deepcopy(self.cfg)
        mixed["targets"]["dev"] = CONFIG["targets"]["dev"]
        for operator, ok in ((None, False), ("Bernardo", True)):
            if operator:
                mixed["operator"] = operator
            with self.subTest(operator=operator):
                if ok:
                    self.assertEqual(set(config.validate(mixed)["targets"]), {"cloud", "dev"})
                else:
                    self.assertRaises(Outcome, config.validate, mixed)

    def test_ambiguous_or_unsupported_targets_are_refused(self):
        for bad in (dict(client="chrome"), dict(client=None), dict(envId=""), dict(envId="Default environment"),
                    dict(envId="--last"), dict(workspace='x", model="y'), dict(workspace=""),
                    dict(environment="fleet-dev"), dict(archiveTask=True), dict(preserveState=True)):
            cfg = copy.deepcopy(self.cfg)
            cfg["targets"]["cloud"].update(bad)
            with self.subTest(bad=bad), self.assertRaises(Outcome) as ctx:
                config.validate(cfg)
            self.assertEqual(ctx.exception.reason, "config_invalid")
        for change in (lambda c: c.pop("codex"), lambda c: c["codex"].update(path="codex"),
                       lambda c: c["codex"].update(version="latest"), lambda c: c["targets"]["cloud"].pop("envId"),
                       lambda c: c["targets"]["cloud"].pop("workspace")):
            cfg = copy.deepcopy(self.cfg)
            change(cfg)
            self.assertRaises(Outcome, config.validate, cfg)


class LifecycleTests(CliCase):
    def test_first_git_task_end_to_end(self):
        self.assertEqual(self.reason("preflight", requestId="pre-1"), ("ok", "preflight_ready"))
        self.assertEqual(self.calls(), [])
        with patch.dict(os.environ, CPA_POOL_KEY="s", OPENAI_API_KEY="s", CODEX_ACCESS_TOKEN="s"):
            self.created()
        self.assertEqual(self.ask("bootstrap", externalId=UUID)["environmentId"], ENV_ID)
        rec = self.journal.get("op-1")
        self.assertEqual(rec["prep"]["firstTask"]["blob"], tasks.blob(rec["nonce"], "worker-1", 1))
        self.assertEqual(rec["turn"], {"receipt": "command", "usage": {"input_tokens": 12, "output_tokens": 3}})
        self.assertEqual(self.ask("verify", externalId=UUID, environmentId=ENV_ID),
                         {"version": 1, "status": "ok", "reason": "turn_receipt", "externalId": UUID,
                          "environmentId": ENV_ID, "bootId": BOOT, "verified": True})
        self.assertEqual(self.reason("observe", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(self.reason("lookup"), ("ok", "prepared"))
        [call] = self.calls()
        self.assertEqual(call["args"], ["exec", "--cloud", "--env", "cloudenv0001", "--json", "--skip-git-repo-check",
                                        "-c", f'forced_chatgpt_workspace_id="{WORKSPACE}"', "--model", "gpt-6-luna", "-"])
        self.assertIn(rec["nonce"], call["prompt"])
        self.assertTrue(call["prompt"].endswith("```"))
        self.assertFalse({"CPA_POOL_KEY", "OPENAI_API_KEY", "CODEX_ACCESS_TOKEN"} & set(call["env"]))
        for path in (self.journal.root / "cli").glob("*.*"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_create_returns_while_the_turn_runs(self):
        self.scenario(hold=True)
        self.created()
        self.assertEqual(self.reason("observe", externalId=UUID), ("ok", "turn_running"))
        self.assertEqual(self.reason("destroy", externalId=UUID), ("blocked", "turn_running"))
        with patch("fleet_openai.adapter.PREP_WAIT", 0):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "turn_running"))
        self.release()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(len(self.calls()), 1)

    def test_server_profile_is_refused_before_any_client(self):
        for action in ("preflight", "create"):
            self.assertEqual(self.reason(action, profile={**PROFILE, "server": "required"}),
                             ("blocked", "server_turn_scoped"))
        self.assertEqual(self.calls(), [])

    def test_receipts_that_do_not_prove_the_task(self):
        cases = [(dict(blob="0" * 40), ("failed", "first_task_mismatch")),
                 (dict(noCommand=True, claim="done"), ("failed", "preparation_missing")),
                 (dict(claim="FLEET_PREP {n} " + "cd" * 32 + " 1000 t3=1 env=other_env1 tools=claude:1,codex:0,git:1"),
                  ("failed", "ambiguous_result")),
                 (dict(failed=True), ("failed", "turn_failed"))]
        for i, (scenario, want) in enumerate(cases, 1):
            with self.subTest(want=want):
                task = f"{i:08d}" + UUID[8:]
                self.scenario(hold=True, thread=task, **scenario)
                (self.bin / "release").unlink(missing_ok=True)
                ids = dict(requestId=f"op-{i}", name=f"worker-{i}")
                self.assertEqual(self.reason("create", **ids), ("ok", ""))
                if "{n}" in scenario.get("claim", ""):
                    # The model's words contradict the console of the same turn.
                    log = self.adapter.runs.events(self.journal.get(ids["requestId"])["nonce"])
                    line = scenario["claim"].replace("{n}", self.journal.get(ids["requestId"])["nonce"])
                    with open(log, "a") as out:
                        out.write(json.dumps({"type": "item.completed", "item": {
                            "id": "item_9", "type": "agent_message", "text": line}}) + "\n")
                self.release()
                self.assertEqual(self.reason("bootstrap", externalId=task, **ids), want)
                self.assertEqual(self.reason("bootstrap", externalId=task, **ids), want)
                self.assertNotEqual(self.reason("verify", externalId=task, environmentId=ENV_ID, **ids)[0], "ok")
        self.assertEqual(len(self.calls()), len(cases))

    def test_message_only_receipt_is_recorded_as_such(self):
        self.scenario(noCommand=True)
        self.created()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(self.journal.get("op-1")["turn"]["receipt"], "message")

    def test_unsupported_phases_are_explicit(self):
        self.created()
        self.ask("bootstrap", externalId=UUID)
        ids = dict(externalId=UUID, environmentId=ENV_ID)
        self.assertEqual(self.reason("wake", **ids), ("blocked", "wake_unsupported"))
        self.assertEqual(self.reason("recover", **ids), ("blocked", "recover_unsupported"))
        self.assertEqual(self.reason("destroy", externalId=UUID), ("blocked", "archive_identity_missing"))
        self.assertEqual(self.reason("destroy", **ids), ("blocked", "archive_manual"))
        self.assertEqual(self.reason("check_archive", **ids), ("uncertain", "archive_unconfirmed"))
        self.assertEqual(len(self.calls()), 1)

    def test_changed_target_never_sends_or_verifies(self):
        self.created()
        self.ask("bootstrap", externalId=UUID)
        for change in (dict(envId="cloudenv0002"), dict(workspace="2" * 36)):
            with patch.dict(self.cfg["targets"]["cloud"], change):
                self.assertEqual(self.reason("verify", externalId=UUID, environmentId=ENV_ID),
                                 ("failed", "target_changed"))


class SubmissionTests(CliCase):
    def test_local_refusals_send_nothing_and_can_be_repeated(self):
        for scenario, want in [(dict(version="0.178.0"), "codex_version_mismatch"),
                               (dict(login="Not logged in"), "codex_login_required")]:
            self.scenario(**scenario)
            self.assertEqual(self.reason("preflight", requestId="pre-1", name="worker-2"), ("blocked", want))
            self.assertEqual(self.reason("create"), ("blocked", want))
            self.assertEqual(self.calls(), [])
        # The client itself refuses before submitting: exact messages of 0.177.4.
        self.scenario(stderr="Error: Your ChatGPT credential expired. Reopen Codex to reconnect.")
        self.assertEqual(self.reason("create"), ("blocked", "codex_login_expired"))
        first = self.journal.get("op-1")
        self.assertEqual(first["phase"], "intent")
        self.scenario()
        self.created()
        refused, sent = self.calls()
        self.assertNotIn(first["nonce"], refused["prompt"])  # Rotated: a late echo cannot satisfy the new send.
        self.assertIn(first["nonce"], sent["prompt"])

    def test_missing_client_is_not_a_chrome_fallback(self):
        self.codex.unlink()
        self.assertEqual(self.reason("create"), ("blocked", "codex_unavailable"))
        self.assertEqual(self.journal.get("op-1")["phase"], "intent")

    def test_client_that_ends_before_the_prompt_sent_nothing(self):
        # 0.177.4 writes `thread.started` and only then submits, so an empty log is a proof.
        for scenario in (dict(noThread=True), dict(stderr="Error: stream closed"),
                         dict(stderr="Error: Your ChatGPT credential expired.")):
            with self.subTest(scenario=scenario):
                n = len(self.calls())
                ids = dict(requestId=f"op-{n}", name=f"w-{n}")
                self.scenario(**scenario)
                self.assertEqual(self.reason("create", **ids), ("blocked", "client_not_submitted"))
                self.assertEqual(self.reason("lookup", **ids), ("failed", "not_created"))
                first = self.journal.get(ids["requestId"])["nonce"]
                self.scenario(thread=f"{n:08d}" + UUID[8:])
                self.assertEqual(self.reason("create", **ids), ("ok", ""))
                self.assertNotIn(first, self.calls()[-2]["prompt"])
                self.assertEqual(len(self.calls()), n + 2)

    def test_unreadable_output_is_never_resent(self):
        self.scenario(thread="task_e_1")
        for action in ("create", "lookup", "create"):
            self.assertEqual(self.reason(action), ("uncertain", "client_output_invalid"))
            self.scenario()
        self.assertEqual(self.reason("create", requestId="again"), ("failed", "generation_exists"))
        self.assertEqual(len(self.calls()), 1)

    def test_missing_log_is_never_resent(self):
        self.created()
        self.ended()
        rec = self.journal.get("op-1")
        rec.update(phase="sending")
        rec.pop("externalId")
        self.journal.put(rec)
        self.adapter.runs.events(rec["nonce"]).unlink()
        for action in ("create", "lookup", "create"):
            self.assertEqual(self.reason(action), ("uncertain", "create_unconfirmed"))
        self.assertEqual(len(self.calls()), 1)

    def test_unreviewed_version_starts_no_client(self):
        self.cfg["codex"]["version"] = "0.178.0"
        self.scenario(version="0.178.0")
        for action in ("preflight", "create"):
            self.assertEqual(self.reason(action), ("blocked", "codex_version_unreviewed"))
        self.assertEqual(self.calls(), [])

    def test_slow_start_is_settled_from_its_own_log(self):
        self.scenario(startDelay=0.4)
        with patch.object(cloudcli, "START_WAIT", 0):
            self.assertEqual(self.reason("create"), ("uncertain", "create_unconfirmed"))
        self.ended()
        self.assertEqual(self.reason("create", externalId=OTHER), ("failed", "reconcile_mismatch"))
        self.assertEqual(self.ask("lookup")["externalId"], UUID)
        self.created()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(len(self.calls()), 1)

    def test_unwritten_record_is_recovered(self):
        put = self.journal.put

        def broken(rec):
            if rec["phase"] == "created":
                raise OSError
            put(rec)

        with patch.object(self.journal, "put", broken):
            out = self.ask("create")
        self.assertEqual((out["status"], out["reason"], out["externalId"]), ("uncertain", "create_unrecorded", UUID))
        self.created()
        self.assertEqual(len(self.calls()), 1)

    def test_a_token_starts_one_client(self):
        self.created()
        self.ended()
        rec = self.journal.get("op-1")
        rec.update(phase="intent")
        rec.pop("externalId")
        self.journal.put(rec)  # A journal restored from before the send.
        self.created()
        self.assertEqual(len(self.calls()), 1)

    def test_lost_client_is_uncertain_and_not_repeated(self):
        for i, (scenario, want) in enumerate([(dict(cut=True), "client_lost"), (dict(submitLost=True), "submission_unconfirmed"),
                                              (dict(hold=True), "client_lost")]):
            with self.subTest(scenario=scenario):
                task = f"{i:08d}" + UUID[8:]
                ids = dict(requestId=f"op-{i}", name=f"w-{i}")
                self.scenario(thread=task, **scenario)
                self.assertEqual(self.reason("create", **ids), ("ok", ""))
                if scenario.get("hold"):
                    self.started(ids["requestId"])
                    os.killpg(self.calls()[-1]["pid"], signal.SIGKILL)
                for _ in range(2):
                    self.assertEqual(self.reason("bootstrap", externalId=task, **ids), ("uncertain", want))
                self.assertEqual(self.reason("observe", externalId=task, **ids), ("uncertain", want))
                self.assertEqual(self.reason("destroy", externalId=task, **ids), ("blocked", "archive_manual"))
                self.assertEqual(len(self.calls()), i + 1)


class ProcessTests(CliCase):
    """Real launchers refuse a turn. A disposable launcher exercises lost replies after a synthetic send."""

    def run_adapter(self, action, entry=None, **kw):
        path = self.tmp / ".config/fleet/openai.json"
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps(self.cfg))
        path.chmod(0o600)
        env = {"HOME": str(self.tmp), "PATH": os.environ["PATH"], "FLEET_OPENAI_CONFIG": str(path)}
        if entry is None:
            lab = HERE / "launcher.py"
            program = self.tmp / "fleet-openai-cli"
            if not program.exists():
                program.write_text(lab.read_text().replace("@REPO@", str(HERE.parents[2])))
        else:
            program = HERE.parent / entry
        p = subprocess.Popen([sys.executable, "-IBS", str(program)], text=True, env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p.stdin.write(request(action, **kw))
        p.stdin.close()
        self.addCleanup(p.stdout.close)
        return p

    def test_strict_entry_refuses_a_configuration_with_chrome(self):
        def ask(entry):
            p = self.run_adapter("preflight", entry)
            out = json.loads(p.stdout.read())
            p.wait()
            return out["status"], out["reason"]

        self.assertEqual(ask("fleet-openai-cli"), ("blocked", "provider_turn_unconfirmed"))
        self.cfg.update(operator="Bernardo")
        self.cfg["targets"]["dev"] = CONFIG["targets"]["dev"]
        self.assertEqual(ask("fleet-openai"), ("blocked", "provider_turn_unconfirmed"))
        self.assertEqual(ask("fleet-openai-cli"), ("blocked", "cli_target_required"))
        self.assertEqual(self.calls(), [])

    def test_killed_adapter_is_reconciled_by_a_new_process(self):
        self.scenario(startDelay=1)
        p = self.run_adapter("create")
        deadline = time.monotonic() + 15
        while not self.calls():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        p.kill()
        p.wait()
        out = {}
        while out.get("status") != "ok":
            self.assertLess(time.monotonic(), deadline)
            q = self.run_adapter("lookup")
            out = json.loads(q.stdout.read())
            q.wait()
        self.assertEqual(out["externalId"], UUID)
        q = self.run_adapter("bootstrap", externalId=UUID)
        self.assertEqual(json.loads(q.stdout.read())["reason"], "prepared")
        q.wait()
        self.assertEqual(len(self.calls()), 1)


class KilledRecoveryTests(ProcessTests):
    extra = {**GIT, "recoverTurn": True}
    test_strict_entry_refuses_a_configuration_with_chrome = None
    test_killed_adapter_is_reconciled_by_a_new_process = None

    def test_adapter_killed_during_the_follow_up_sends_only_one(self):
        self.scenario(orphan=True)
        p = self.run_adapter("create")
        self.assertEqual(json.loads(p.stdout.read())["externalId"], UUID)
        p.wait()
        (self.bin / "active").unlink()
        self.scenario(startDelay=1)
        p = self.run_adapter("bootstrap", externalId=UUID)
        deadline = time.monotonic() + 15
        while len(self.calls()) < 2:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        p.kill()
        p.wait()
        q = self.run_adapter("bootstrap", externalId=UUID)
        self.assertEqual(json.loads(q.stdout.read())["reason"], "prepared")
        q.wait()
        self.assertEqual((self.worked(), len(self.calls())), (1, 2))


class RecoverTurnTests(CliCase):
    """The client dies, the Cloud turn does not. One follow-up asks for the printed line."""
    extra = {**GIT, "recoverTurn": True}

    def orphan(self, **scenario):
        self.scenario(orphan=True, **scenario)
        self.created()
        self.ended()

    def test_result_is_recovered_without_repeating_the_work(self):
        self.orphan()
        # While the turn runs, the official client refuses to submit. Nothing is spent.
        for _ in range(2):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "turn_running"))
            self.assertNotIn("reread", self.journal.get("op-1"))
        (self.bin / "active").unlink()
        for _ in range(2):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(self.reason("verify", externalId=UUID, environmentId=ENV_ID), ("ok", "turn_receipt"))
        rec = self.journal.get("op-1")
        self.assertEqual(rec["turn"]["receipt"], "reread")
        self.assertEqual(self.worked(), 1)
        first, *refused, last = self.calls()
        self.assertEqual(len(refused), 2)
        self.assertIn("```bash", first["prompt"])
        for call in (*refused, last):
            self.assertEqual(call["args"][:3], ["exec", "resume", "--cloud"])
            self.assertEqual(call["args"][-2:], [UUID, "-"])
            self.assertFalse({"--model", "-m", "--env", "--effort"} & set(call["args"]))
            # The follow-up has neither the script nor the challenge that an answer must contain.
            for private in ("```", "guest.py", rec["nonce"]):
                self.assertNotIn(private, call["prompt"])

    def test_a_turn_without_a_printed_line_is_not_repeated(self):
        self.scenario(submitLost=True)
        self.created()
        self.ended()
        self.scenario()
        for _ in range(2):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("failed", "preparation_missing"))
        self.assertEqual((self.worked(), len(self.calls())), (0, 2))

    def test_a_lost_follow_up_is_the_last_one(self):
        self.orphan(rereadLost=True)
        (self.bin / "active").unlink()
        for _ in range(3):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("uncertain", "client_lost"))
        self.assertEqual((self.worked(), len(self.calls())), (1, 2))

    def test_a_follow_up_that_never_started_can_be_sent_again(self):
        self.orphan()
        (self.bin / "active").unlink()
        self.scenario(noThread=True)
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "client_not_submitted"))
        # The adapter died after journaling the follow-up and before starting the client.
        rec = self.journal.get("op-1")
        rec["reread"] = {"token": "0" * 32}
        self.journal.put(rec)
        self.adapter.runs.events("0" * 32).touch()
        self.scenario()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.assertEqual(self.worked(), 1)

    def test_an_archived_task_is_final_and_proves_its_close(self):
        self.orphan()
        (self.bin / "active").unlink()
        # The text of 0.177.4. Another task's refusal says nothing about this one.
        for task, want in ((OTHER, ("blocked", "client_not_submitted")), (UUID, ("failed", "task_archived"))):
            self.assertEqual(self.reason("check_archive", externalId=UUID), ("uncertain", "archive_unconfirmed"))
            self.scenario(stderr=f"Error: thread/resume failed: Cloud conversation {task} is archived. (code -32600), "
                                 f'data: {{"errorType":"thread_archived","threadId":"{task}"}}')
            self.assertEqual(self.reason("bootstrap", externalId=UUID), want)
        sent = len(self.calls())
        self.scenario()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("failed", "task_archived"))
        self.assertEqual(self.ask("create")["externalId"], UUID)
        self.assertEqual(self.reason("destroy", externalId=UUID, environmentId=ENV_ID), ("blocked", "archive_identity_missing"))
        for action in ("destroy", "check_archive"):
            self.assertEqual(self.reason(action, externalId=UUID), ("ok", "archived"))
        self.assertEqual((len(self.calls()), self.worked()), (sent, 1))

    def test_other_account_or_expired_login_recovers_nothing(self):
        self.orphan()
        (self.bin / "active").unlink()
        self.scenario(login="Not logged in")
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "codex_login_required"))
        self.scenario(stderr="Error: Your ChatGPT credential expired. Reopen Codex to reconnect.")
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "codex_login_expired"))
        with patch.dict(self.cfg["targets"]["cloud"], workspace="2" * 36):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("failed", "target_changed"))
        self.scenario()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))

    def test_without_the_option_nothing_is_spent(self):
        self.orphan()
        (self.bin / "active").unlink()
        self.cfg["targets"]["cloud"]["recoverTurn"] = False
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("uncertain", "client_lost"))
        self.assertEqual(len(self.calls()), 1)
        # Turning it on later does not disown the task.
        self.cfg["targets"]["cloud"]["recoverTurn"] = True
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))

    def test_a_turn_waiting_for_a_person_is_reported(self):
        self.scenario(approval=True)
        self.created()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("blocked", "approval_required"))
        self.assertEqual(len(self.calls()), 1)


class CancelTests(CliCase):
    def setUp(self):
        super().setUp()
        for name, value in [("CANCEL_WAIT", 5), ("CANCEL_GRACE", 1), ("ATTEND_WAIT", 1)]:
            p = patch.object(cloudcli, name, value)
            p.start()
            self.addCleanup(p.stop)

    def running(self, **scenario):
        self.scenario(hold=True, **scenario)
        self.created()
        self.started()

    def test_running_turn_is_interrupted_once_and_stays_cancelled(self):
        self.running()
        for _ in range(2):
            self.assertEqual(self.reason("cancel", externalId=UUID), ("ok", "cancelled"))
        for _ in range(2):
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("failed", "turn_cancelled"))
        self.assertEqual(self.reason("create"), ("ok", ""))
        self.assertEqual(self.reason("destroy", externalId=UUID), ("blocked", "archive_manual"))
        self.assertEqual((self.worked(), len(self.calls())), (0, 1))

    def test_finished_turn_keeps_its_result(self):
        self.created()
        self.ended()
        self.assertEqual(self.reason("cancel", externalId=UUID), ("ok", "turn_ended"))
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))

    def test_dead_client_cannot_carry_a_cancellation(self):
        self.running()
        os.killpg(self.calls()[-1]["pid"], signal.SIGKILL)
        self.ended()
        self.assertEqual(self.reason("cancel", externalId=UUID), ("blocked", "cancel_unavailable"))
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("uncertain", "client_lost"))

    def test_dead_parent_leaves_the_client_running(self):
        self.running()
        parent = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(self.calls()[-1]["pid"])],
                                    capture_output=True, text=True, check=True).stdout)
        os.kill(parent, signal.SIGKILL)  # The parent of this test's own fake client.
        self.assertEqual(self.reason("cancel", externalId=UUID), ("blocked", "cancel_unavailable"))
        self.release()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))

    def test_an_interruption_without_an_orderly_end_proves_nothing(self):
        for i, scenario in enumerate([dict(brokenStop=True), dict(deaf=True)]):
            with self.subTest(scenario=scenario):
                task = f"{i:08d}" + UUID[8:]
                ids = dict(requestId=f"op-{i}", name=f"w-{i}")
                self.scenario(hold=True, thread=task, **scenario)
                self.assertEqual(self.reason("create", **ids), ("ok", ""))
                self.started(ids["requestId"])
                self.assertEqual(self.reason("cancel", externalId=task, **ids), ("blocked", "cancel_unavailable"))
                self.assertEqual(self.reason("bootstrap", externalId=task, **ids), ("uncertain", "client_lost"))

    def test_a_stuck_client_is_interrupted_at_the_limit(self):
        with patch.object(config, "TURN_LIMIT", (0, 1, 2)):
            self.running()
            self.assertEqual(self.reason("bootstrap", externalId=UUID), ("failed", "turn_timeout"))

    def test_cancel_needs_the_exact_task(self):
        self.running()
        self.assertEqual(self.reason("cancel"), ("failed", "missing_external_id"))
        self.assertEqual(self.reason("cancel", externalId=OTHER), ("failed", "not_found"))
        self.assertEqual(self.reason("cancel", externalId=UUID, generation=2), ("failed", "generation_mismatch"))
        self.assertEqual(self.reason("observe", externalId=UUID), ("ok", "turn_running"))


class CapabilityTests(CliCase):
    def test_references_name_the_account_and_project_without_their_ids(self):
        out = self.ask("capabilities")
        self.assertEqual(self.calls(), [])
        self.assertRegex(out["accountRef"], "^acct-[0-9a-f]{24}$")
        self.assertRegex(out["projectRef"], "^proj-[0-9a-f]{24}$")
        self.created()
        rec = self.journal.get("op-1")
        self.assertEqual((rec["accountRef"], rec["projectRef"]), (out["accountRef"], out["projectRef"]))
        for key, change in (("projectRef", dict(envId="cloudenv0002")), ("accountRef", dict(workspace="2" * 36))):
            with patch.dict(self.cfg["targets"]["cloud"], change):
                self.assertNotEqual(self.ask("capabilities")[key], out[key])

    def test_missing_operations_are_named(self):
        levels = self.ask("capabilities")["capabilities"]
        self.assertEqual({k for k, v in levels.items() if v == "interactive"},
                         {"cancelDetached", "rereadWithoutTurn", "listTasks", "listEnvironments", "archive"})
        self.assertEqual({k for k, v in levels.items() if v == "unavailable"}, {"commandOutput", "cost", "release"})
        self.assertEqual((levels["cancel"], levels["reread"], levels["recoverServer"]), ("conditional", "disabled", "disabled"))
        self.cfg["targets"]["cloud"]["recoverTurn"] = True
        self.assertEqual(self.ask("capabilities")["capabilities"]["reread"], "automatic")

    def test_turn_options_are_validated(self):
        for bad in (dict(turnLimit=299), dict(turnLimit=7201), dict(turnLimit=True), dict(turnLimit="600"),
                    dict(recoverTurn=1)):
            with self.subTest(bad=bad), patch.dict(self.cfg["targets"]["cloud"], bad):
                self.assertEqual(self.reason("capabilities"), ("blocked", "config_invalid"))
        self.cfg.update(operator="Bernardo")
        self.cfg["targets"]["dev"] = {**CONFIG["targets"]["dev"], "recoverTurn": True}
        self.assertEqual(self.reason("capabilities"), ("blocked", "config_invalid"))


class ResumeTests(CliCase):
    extra = {"preserveState": True}

    def setUp(self):
        super().setUp()
        self.created()
        self.assertEqual(self.reason("bootstrap", externalId=UUID), ("ok", "prepared"))
        self.ids = dict(externalId=UUID, environmentId=ENV_ID, requestId="r1")

    def test_resume_same_task_once(self):
        self.assertNotIn("FLEET_LT", self.calls()[0]["prompt"])
        for _ in range(2):
            self.assertEqual(self.reason("recover", **self.ids), ("ok", "restarted"))
        self.assertEqual(self.reason("verify", **self.ids), ("ok", "turn_receipt"))
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.calls()[1]["args"], [
            "exec", "resume", "--cloud", "--json", "--skip-git-repo-check",
            "-c", f'forced_chatgpt_workspace_id="{WORKSPACE}"', UUID, "-"])
        self.assertEqual(self.reason("destroy", **dict(self.ids, requestId="d1")), ("blocked", "archive_manual"))
        self.assertEqual(self.reason("destroy", **dict(self.ids, requestId="d1")), ("blocked", "archive_manual"))
        self.assertTrue(self.journal.get("op-1")["prep"]["closed"])
        self.assertEqual(self.reason("verify", **self.ids), ("blocked", "task_closed"))
        self.assertEqual(len(self.calls()), 3)

    def test_refused_resume_can_be_repeated(self):
        for message, want in [("Error: remote thread already has an active turn", "turn_running"),
                              ("Error: Your ChatGPT credential expired. Reopen Codex to reconnect.",
                               "codex_login_expired")]:
            self.scenario(stderr=message)
            self.assertEqual(self.reason("recover", **self.ids), ("blocked", want))
            self.assertEqual(self.journal.get("op-1")["steps"], [])
        self.scenario()
        self.assertEqual(self.reason("recover", **self.ids), ("ok", "restarted"))

    def test_lost_resume_is_only_read(self):
        self.scenario(cut=True)
        self.assertEqual(self.reason("recover", **self.ids), ("uncertain", "followup_unconfirmed"))
        self.scenario()
        for action, rid in [("recover", "r1"), ("check_recovery", "r1"), ("recover", "r2")]:
            self.assertEqual(self.reason(action, **dict(self.ids, requestId=rid)), ("uncertain", "followup_unconfirmed"))
        self.assertEqual(self.reason("verify", **self.ids), ("uncertain", "followup_unconfirmed"))
        self.assertEqual(len(self.calls()), 2)

    def test_reply_lost_by_the_adapter_is_read_from_the_log(self):
        self.scenario(hold=True)
        with patch("fleet_openai.adapter.FOLLOW_WAIT", 0):
            self.assertEqual(self.reason("recover", **self.ids), ("uncertain", "followup_unconfirmed"))
        self.release()
        self.assertEqual(self.reason("check_recovery", **self.ids), ("ok", "restarted"))
        self.assertEqual(len(self.calls()), 2)


if __name__ == "__main__":
    unittest.main()
