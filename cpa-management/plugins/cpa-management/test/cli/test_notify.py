"""Os avisos por Pushover e webhook, com pools fictícios: nada sai para a rede nem lê a pasta pessoal."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fictitious

# O cpa-status põe a pasta dos comandos no sys.path, e é daí que vem o cpa_notify.
CLI = fictitious.load("cpa-status")
import cpa_notify

m = CLI["monitor"]
NOW = datetime(2026, 12, 15, 15, tzinfo=timezone.utc)
RESET = NOW + timedelta(hours=2)
ALICE = dict(type="codex", account_id="id-alice", email="alice@example.org", access_token="secret")
BRUNO = dict(type="claude", account_uuid="id-bruno", email="bruno@example.com", refresh_token="secret")
VARIABLES = ("CPA_PUSHOVER_CONFIG", "CPA_ALERT_STATE_DIR", "CPA_ALERT_CHANNEL", "CPA_WEBHOOK_CONFIG", "CPA_TIMEZONE")
DEFAULT_CONFIG = ".config/cpa-management/pushover.conf"
DEFAULT_STATE = ".local/state/cpa-management/alerts"
# O formato das chaves do estado que já existe nos servidores. Mudá-lo repetiria avisos.
ALICE_KEY = hashlib.sha256(b"codex/id-alice").hexdigest() + "/primary"


@contextmanager
def home():
    """A pasta pessoal fictícia, sem os caminhos que o ambiente de quem testa possa indicar."""
    with fictitious.home() as root, patch.dict(os.environ):
        for name in VARIABLES:
            os.environ.pop(name, None)
        yield root


def configure(path, text="PUSHOVER_USER_KEY=user\nPUSHOVER_APP_TOKEN=token\n", mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def quota(left, now, reset):
    return dict(observed_at=now.isoformat(), signals={
        "X-Codex-Primary-Used-Percent": str(100 - left),
        "X-Codex-Primary-Window-Minutes": "10080",
        "X-Codex-Primary-Reset-At": str(int(reset.timestamp()))})


class Pushover:
    """O falso da ligação ao Pushover: regista os pedidos e responde sempre o mesmo."""

    def __init__(self, status=200, answer=None):
        self.status = status
        self.answer = {"status": 1} if answer is None else answer
        self.sent = []

    def __call__(self, host, timeout):
        self.host = host
        return self

    def request(self, method, path, body, headers):
        self.sent.append((self.host, method, path, {k: v[0] for k, v in parse_qs(body).items()}))

    def getresponse(self):
        return types.SimpleNamespace(status=self.status, read=lambda: json.dumps(self.answer))

    def close(self):
        pass


def pushover(fake):
    return patch.object(cpa_notify.http.client, "HTTPSConnection", fake)


class Thresholds(unittest.TestCase):
    def setUp(self):
        self.ids = {"codex": {"private-id": 1}}
        data = m.runtime(dict(status="active", quota=quota(19, NOW, RESET)), NOW) | dict(tokenExpired=False)
        self.report = dict(at=m.stamp(NOW), alerts=m.summarize({"work": dict(accounts={"codex-1": data})})[1])

    def test_once_per_level_even_after_renumbering_and_reset_jitter(self):
        state = {}
        messages = cpa_notify.reserve(state, self.report, self.ids)
        self.assertEqual(len(messages), 1)
        self.assertNotIn("private-id", str(state) + str(messages))
        alert = self.report["alerts"][0]
        alert.update(account="codex-2", resetAt=m.stamp(RESET + timedelta(seconds=2)))
        self.ids["codex"]["private-id"] = 2
        self.assertEqual(cpa_notify.reserve(state, self.report, self.ids), [])
        alert.update(level="critical", remainingPercent=4)
        self.assertEqual(len(cpa_notify.reserve(state, self.report, self.ids)), 1)
        alert.update(level="warning", remainingPercent=9)
        self.assertEqual(cpa_notify.reserve(state, self.report, self.ids), [])
        self.report["at"] = m.stamp(RESET + timedelta(hours=1))
        alert.update(observedAt=self.report["at"], resetAt=m.stamp(RESET + timedelta(days=7)))
        self.assertEqual(len(cpa_notify.reserve(state, self.report, self.ids)), 1)

    def test_the_state_keeps_the_identity_and_the_fields_it_always_had(self):
        state = {"gone/primary": dict(threshold=5, reset=NOW.timestamp() - 86401),
                 "recent/primary": dict(threshold=5, reset=NOW.timestamp() - 86399)}
        cpa_notify.reserve(state, self.report, self.ids)
        key = hashlib.sha256(b"codex/private-id").hexdigest() + "/primary"
        self.assertEqual(state, {"recent/primary": dict(threshold=5, reset=NOW.timestamp() - 86399),
                                 key: dict(threshold=20, reset=RESET.timestamp())})

    def test_uncertain_delivery_is_not_retried(self):
        def lost(message):
            raise TimeoutError

        with home() as root:
            with self.assertRaises(SystemExit):
                cpa_notify.notify(self.report, self.ids, lost)
            self.assertEqual(cpa_notify.notify(self.report, self.ids, self.fail), 0)
            path, = root.rglob("thresholds.json")
            self.assertEqual(path, root / DEFAULT_STATE / "thresholds.json")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertNotIn("private-id", path.read_text())

    def test_only_quota_is_sent(self):
        with home():
            messages = []
            self.report["alerts"].append({"kind": "health", "status": "unavailable"})
            self.assertEqual(cpa_notify.notify(self.report, self.ids, lambda events: messages.append(cpa_notify.summary(events))), 1)
            self.assertEqual(messages, ["CPA · Codex · primary · 19% remaining. Resets 2026-12-15 17:00 (UTC)."])
            self.assertEqual(cpa_notify.notify(self.report, self.ids, messages.append), 0)
            self.assertEqual(len(messages), 1)

    def test_times_follow_the_time_zone_and_its_dst(self):
        for reset, shown in (("2026-07-15T17:00:00Z", "2026-07-15 13:00"), ("2026-12-15T17:00:00Z", "2026-12-15 12:00")):
            with self.subTest(reset), home(), patch.dict(os.environ, CPA_TIMEZONE="America/New_York"):
                now = m.when(reset) - timedelta(hours=2)
                data = m.runtime(dict(status="active", quota=quota(19, now, m.when(reset))), now) | dict(tokenExpired=False)
                report = dict(at=m.stamp(now), alerts=m.summarize({"work": dict(accounts={"codex-1": data})})[1])
                messages = []
                cpa_notify.notify(report, self.ids, lambda events: messages.append(cpa_notify.summary(events)))
                self.assertEqual(messages, [f"CPA · Codex · primary · 19% remaining. Resets {shown} (America/New_York)."])

    def test_another_time_zone_does_not_repeat_an_alert(self):
        state = {}
        self.assertEqual(len(cpa_notify.reserve(state, self.report, self.ids)), 1)
        with patch.dict(os.environ, CPA_TIMEZONE="Asia/Kolkata"):
            self.report["at"] = m.stamp(NOW)
            for key, at in (("observedAt", NOW), ("resetAt", RESET)):
                self.report["alerts"][0][key] = m.stamp(at)
            self.assertEqual(cpa_notify.reserve(state, self.report, self.ids), [])

    def test_many_alerts_become_one_short_message(self):
        numbers = range(1, 31)
        self.ids["codex"] = {f"id-{number}": number for number in numbers}
        self.report["alerts"] = [dict(self.report["alerts"][0], account=f"codex-{number}") for number in numbers]
        with home():
            messages = []
            self.assertEqual(cpa_notify.notify(self.report, self.ids, lambda events: messages.append(cpa_notify.summary(events))), 1)
        self.assertEqual(messages, ["CPA · 30 quota alerts. Check the local report."])

    def test_a_state_folder_others_can_open_is_refused(self):
        with home() as root:
            folder = root / DEFAULT_STATE
            folder.mkdir(parents=True)
            folder.chmod(0o755)
            with self.assertRaises(ValueError):
                cpa_notify.notify(self.report, self.ids, self.fail)
            self.assertEqual(list(folder.iterdir()), [])

    def test_a_state_folder_that_is_not_a_real_absolute_path_is_refused(self):
        with home() as root:
            (root / "real").mkdir(mode=0o700)
            (root / "link").symlink_to(root / "real")
            for value in ("", "relative/alerts", "~/alerts", str(root / "link"), str(root / "link/alerts")):
                with self.subTest(value), patch.dict(os.environ, CPA_ALERT_STATE_DIR=value), \
                        patch.object(Path, "mkdir") as mkdir:
                    with self.assertRaises(ValueError):
                        cpa_notify.notify(self.report, self.ids, self.fail)
                    mkdir.assert_not_called()


class Credentials(unittest.TestCase):
    def test_default_file_and_the_file_the_variable_names(self):
        with home() as root:
            configure(root / DEFAULT_CONFIG)
            self.assertEqual(cpa_notify.credentials(), dict(user="user", token="token"))
            legacy = configure(root / "legacy/pushover.conf",
                               "# privado\nPUSHOVER_APP_TOKEN=old2\nPUSHOVER_USER_KEY=old1\n")
            with patch.dict(os.environ, CPA_PUSHOVER_CONFIG=str(legacy)):
                self.assertEqual(cpa_notify.credentials(), dict(user="old1", token="old2"))

    def test_a_variable_that_leads_nowhere_does_not_fall_back(self):
        with home() as root:
            configure(root / DEFAULT_CONFIG)
            (root / "link.conf").symlink_to(root / DEFAULT_CONFIG)
            for value in ("", "pushover.conf", str(root / "missing.conf"), str(root / "link.conf")):
                with self.subTest(value), patch.dict(os.environ, CPA_PUSHOVER_CONFIG=value):
                    with self.assertRaises(ValueError):
                        cpa_notify.credentials()

    def test_open_or_incomplete_files_are_refused(self):
        with home() as root:
            configure(root / DEFAULT_CONFIG, mode=0o640)
            with self.assertRaises(ValueError):
                cpa_notify.credentials()
            configure(root / DEFAULT_CONFIG, "PUSHOVER_USER_KEY=user\n")
            with self.assertRaises(ValueError):
                cpa_notify.credentials()


class Notify(unittest.TestCase):
    """O comando inteiro, da leitura dos pools ao pedido ao Pushover."""

    def setUp(self):
        self.reset = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=2)
        self.left = 19

    def fetch(self, connection, path, key, method="GET", data=None):
        if connection.port != 1234:
            raise ValueError("secret")
        return {"files": [dict(name="alice.json", provider="codex", auth_index="idx-a", status="active",
                               quota=quota(self.left, datetime.now(timezone.utc), self.reset))]}

    def server(self, root, *more):
        return fictitious.server(root, [fictitious.add_pool(root, "alpha", 1234, [("alice.json", ALICE)]), *more])

    def run_status(self, fake, *args):
        output = StringIO()
        with patch.object(sys, "argv", ["cpa-status", *args]), patch.object(m, "fetch", self.fetch), \
                pushover(fake), redirect_stdout(output):
            code = CLI["main"]()
        return code, output.getvalue()

    def test_sends_once_and_writes_only_in_its_own_folders(self):
        fake = Pushover()
        with home() as root:
            self.server(root)
            configure(root / DEFAULT_CONFIG)
            self.assertEqual(self.run_status(fake, "--notify"),
                             (0, "Alerts accepted by Pushover in this run: 1\n"))
            self.assertEqual(self.run_status(fake, "--notify"),
                             (0, "Alerts accepted by Pushover in this run: 0\n"))
            state = json.loads((root / DEFAULT_STATE / "thresholds.json").read_text())
        (host, method, path, form), = fake.sent
        self.assertEqual((host, method, path), ("api.pushover.net", "POST", "/1/messages.json"))
        message = form.pop("message")
        self.assertEqual(form, dict(user="user", token="token", priority="1"))
        self.assertTrue(message.startswith("CPA · Codex · primary · 19% remaining. Resets "), message)
        self.assertNotIn("alice", message)
        self.assertEqual(state, {ALICE_KEY: dict(threshold=20, reset=self.reset.timestamp())})

    def test_legacy_files_are_used_where_they_are(self):
        fake = Pushover()
        with home() as root:
            self.server(root)
            config = configure(root / "legacy/config/pushover.conf")
            folder = root / "legacy/state"
            folder.mkdir(mode=0o700)
            path = folder / "thresholds.json"
            path.write_text(json.dumps({ALICE_KEY: dict(threshold=20, reset=self.reset.timestamp())}))
            with patch.dict(os.environ, CPA_PUSHOVER_CONFIG=str(config), CPA_ALERT_STATE_DIR=str(folder)):
                self.assertEqual(self.run_status(fake, "--notify")[0], 0)
                self.assertEqual(fake.sent, [])
                self.left = 4
                self.assertEqual(self.run_status(fake, "--notify")[0], 0)
            self.assertEqual(len(fake.sent), 1)
            self.assertEqual(json.loads(path.read_text())[ALICE_KEY]["threshold"], 5)
            self.assertFalse((root / DEFAULT_CONFIG).exists())
            self.assertFalse((root / DEFAULT_STATE).exists())

    def test_without_credentials_no_threshold_is_reserved(self):
        fake = Pushover()
        with home() as root:
            self.server(root)
            with self.assertRaisesRegex(SystemExit, "Invalid alert configuration"):
                self.run_status(fake, "--notify")
            self.assertEqual(list(root.rglob("thresholds.json")), [])
        self.assertEqual(fake.sent, [])

    def test_a_refused_or_unclear_answer_is_not_sent_again(self):
        for status, answer in ((500, {}), (200, {"status": 0})):
            fake = Pushover(status, answer)
            with self.subTest(status), home() as root:
                self.server(root)
                configure(root / DEFAULT_CONFIG)
                with self.assertRaises(SystemExit) as error:
                    self.run_status(fake, "--notify")
                self.assertIn("Pushover delivery was not confirmed", str(error.exception.code))
                self.assertEqual(self.run_status(fake, "--notify")[0], 0)
                self.assertEqual(len(fake.sent), 1)

    def test_an_incomplete_reading_sends_what_it_has_and_says_so(self):
        fake = Pushover()
        with home() as root:
            self.server(root, fictitious.add_pool(root, "beta-2", 1235, [("bruno.json", BRUNO)]))
            configure(root / DEFAULT_CONFIG)
            code, output = self.run_status(fake, "--notify")
        self.assertEqual(code, 2)
        self.assertEqual(output, "Alerts accepted by Pushover in this run: 1\nIncomplete report for beta-2\n")
        self.assertEqual(len(fake.sent), 1)

    def refuse(self, *args):
        fake = Pushover()
        with redirect_stderr(StringIO()), patch.object(subprocess, "run") as run, \
                patch.object(m, "inspect_pool") as inspect:
            with self.assertRaises(SystemExit) as error:
                self.run_status(fake, *args)
        self.assertEqual(error.exception.code, 2)
        run.assert_not_called()
        inspect.assert_not_called()
        self.assertEqual(fake.sent, [])

    def test_runs_alone(self):
        with home() as root:
            self.server(root)
            configure(root / DEFAULT_CONFIG)
            for args in (["--pool", "alpha"], ["--openrouter"], ["--json"], ["--local"], ["--alerts"],
                         ["--days", "1"], ["--request", "req"]):
                with self.subTest(args):
                    self.refuse("--notify", *args)

    def test_a_client_never_notifies_nor_asks_the_server_to(self):
        with home() as root:
            fictitious.client(root)
            configure(root / DEFAULT_CONFIG)
            self.refuse("--notify")
            self.refuse("--notify", "--local")
            self.refuse("--check-notify")

    def test_an_invalid_time_zone_sends_and_reserves_nothing(self):
        fake = Pushover()
        with home() as root, patch.object(m, "inspect_pool") as inspect, \
                patch.dict(os.environ, CPA_TIMEZONE="Nowhere/City"):
            self.server(root)
            configure(root / DEFAULT_CONFIG)
            for option in ("--notify", "--check-notify"):
                with self.subTest(option), self.assertRaisesRegex(m.SettingError, "CPA_TIMEZONE"):
                    self.run_status(fake, option)
            inspect.assert_not_called()
            self.assertEqual(fake.sent, [])
            self.assertFalse((root / DEFAULT_STATE).exists())

    def test_check_only_validates_local_config(self):
        fake = Pushover()
        with home() as root, patch.object(m, "inspect_pool") as inspect:
            self.server(root)
            configure(root / DEFAULT_CONFIG)
            self.assertEqual(self.run_status(fake, "--check-notify"), (0, "Channel valid locally: Pushover\n"))
            with patch.dict(os.environ, CPA_ALERT_CHANNEL="webhook"):
                configure(root / ".config/cpa-management/webhook.json", '{"url":"https://example.org/hook"}')
                self.assertEqual(self.run_status(fake, "--check-notify"), (0, "Channel valid locally: webhook\n"))
            inspect.assert_not_called()
            self.assertEqual(fake.sent, [])
            self.assertFalse((root / DEFAULT_STATE).exists())

    def test_webhook_receives_only_quota_fields_once_and_shares_history(self):
        fake = Webhook(204)
        with home() as root:
            self.server(root)
            config = configure(root / "custom.json", json.dumps({
                "url": "https://example.org:8443/hook?route=private", "bearerToken": "fake-token"}))
            with patch.dict(os.environ, CPA_ALERT_CHANNEL="webhook", CPA_WEBHOOK_CONFIG=str(config)):
                self.assertEqual(self.run_status(fake, "--notify"), (0, "Alerts accepted by webhook in this run: 1\n"))
                self.assertEqual(self.run_status(fake, "--notify")[0], 0)
            configure(root / DEFAULT_CONFIG)
            self.assertEqual(self.run_status(fake, "--notify")[0], 0)
            self.left = 5
            new = Pushover()
            self.assertEqual(self.run_status(new, "--notify")[0], 0)
            self.assertEqual(len(new.sent), 1)
        (host, method, path, body, headers), = fake.sent
        self.assertEqual((host, method, path), ("example.org:8443", "POST", "/hook?route=private"))
        self.assertEqual(headers, {"Content-Type": "application/json", "Authorization": "Bearer fake-token"})
        self.assertEqual(set(body), {"event", "text", "alerts"})
        self.assertEqual(body["event"], "cpa.quota.v1")
        self.assertIn("19% remaining", body["text"])
        (item,) = body["alerts"]
        self.assertEqual(set(item), {"provider", "level", "window", "observedAt", "resetAt", "remainingPercent"})
        self.assertEqual((item["provider"], item["level"], item["remainingPercent"]), ("codex", "warning", 19))
        for value in ("alice", "alpha", "fake-token", "private", "example.org"):
            self.assertNotIn(value, str(body))

    def test_bad_webhook_never_reserves_or_falls_back(self):
        fake = Webhook(200)
        with home() as root, patch.dict(os.environ, CPA_ALERT_CHANNEL="webhook"):
            self.server(root)
            configure(root / DEFAULT_CONFIG)
            target = root / ".config/cpa-management/webhook.json"
            valid = {"url": "https://example.org/hook"}
            for invalid in [None, [], {}, {"url": "http://example.org"}, {"url": "https://user@example.org"},
                            {"url": "https://example.org:99999"}, {"url": "https://example.org/a#fragment"},
                            {"url": "https://example.org/a\nb"}, {**valid, "bearerToken": "a\nb"},
                            {**valid, "token": "wrong"}]:
                with self.subTest(invalid):
                    configure(target, json.dumps(invalid))
                    with self.assertRaisesRegex(SystemExit, "Invalid alert configuration"):
                        self.run_status(fake, "--notify")
            configure(target, json.dumps(valid), mode=0o644)
            with self.assertRaises(SystemExit):
                self.run_status(fake, "--notify")
            target.chmod(0o600)
            link = root / "link"
            link.symlink_to(target)
            with patch.dict(os.environ, CPA_WEBHOOK_CONFIG=str(link)), self.assertRaises(SystemExit):
                self.run_status(fake, "--notify")
            with patch.dict(os.environ, CPA_ALERT_CHANNEL="other"), self.assertRaises(SystemExit):
                self.run_status(fake, "--notify")
            self.assertEqual(fake.sent, [])
            self.assertFalse((root / DEFAULT_STATE).exists())

    def test_no_redirect_retry_or_leaked_url(self):
        for status in (302, 401, 503, None):
            fake = Webhook(status)
            with self.subTest(status), home() as root, patch.dict(os.environ, CPA_ALERT_CHANNEL="webhook"):
                self.server(root)
                configure(root / ".config/cpa-management/webhook.json", '{"url":"https://example.org/private"}')
                with self.assertRaisesRegex(SystemExit, "webhook delivery was not confirmed") as error:
                    self.run_status(fake, "--notify")
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(self.run_status(fake, "--notify")[0], 0)
                self.assertEqual(len(fake.sent), 1)
                self.assertNotIn("Authorization", fake.sent[0][-1])


class Webhook(Pushover):
    def request(self, method, path, body, headers):
        self.sent.append((self.host, method, path, json.loads(body), headers))
        if self.status is None:
            raise TimeoutError(path)


if __name__ == "__main__":
    unittest.main()
