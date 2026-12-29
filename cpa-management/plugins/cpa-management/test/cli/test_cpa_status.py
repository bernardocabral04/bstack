"""Verificações locais sem chaves, rede ou Keepers reais."""
from contextlib import closing, redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fictitious

CLI = fictitious.load("cpa-status")
m = CLI["monitor"]
NOW = datetime(2026, 12, 15, 15, tzinfo=timezone.utc)
RESET = NOW + timedelta(hours=2)


def account(left, seen=NOW):
    return m.runtime(dict(status="active", quota=dict(observed_at=seen.isoformat(), signals={
        "X-Codex-Primary-Used-Percent": str(100 - left),
        "X-Codex-Primary-Window-Minutes": "10080",
        "X-Codex-Primary-Reset-At": str(int(RESET.timestamp())),
        "X-Codex-Secondary-Window-Minutes": "0",
        "X-Codex-Secondary-Used-Percent": "100",
        "X-Codex-Secondary-Reset-At": str(int(RESET.timestamp())),
        "Authorization": "secret"
    })), NOW) | dict(tokenExpired=False)


def pool(data):
    return dict(accounts={"codex-1": data})


class Quotas(unittest.TestCase):
    def test_shared_latest_only_and_levels(self):
        for left, level in [(20, "warning"), (5, "critical"), (0, "critical"), (21, None)]:
            pools = {"personal": pool(account(1, NOW - timedelta(minutes=10))), "work": pool(account(left))}
            latest, alerts = m.summarize(pools)
            self.assertEqual(list(latest["codex-1"]["windows"]), ["primary"])
            self.assertEqual(latest["codex-1"]["pools"], ["personal", "work"])
            self.assertEqual([a["level"] for a in alerts], [level] if level else [])
            self.assertNotIn("secret", json.dumps(pools))

    def test_claude_headers_old_windows_and_empty_signals(self):
        data = m.runtime(dict(status="active", quota=dict(observed_at=NOW.isoformat(), signals=[]),
                              model_quotas={"opus": dict(observed_at=NOW.isoformat(), signals={
                                  "Anthropic-Ratelimit-Unified-7d-Utilization": "0.823",
                                  "Anthropic-Ratelimit-Unified-7d-Reset": str(int(RESET.timestamp())),
                                  "Anthropic-Ratelimit-Unified-5h-Utilization": "0.99",
                                  "Anthropic-Ratelimit-Unified-5h-Reset": str(int(NOW.timestamp()))})}), NOW)
        self.assertEqual(data["windows"]["7d"]["remainingPercent"], 17.7)
        self.assertEqual(data["windows"]["5h"]["state"], "reset-passed")
        data["tokenExpired"] = False
        self.assertEqual([a["window"] for a in m.summarize({"work": pool(data)})[1]], ["7d"])

    def test_stale_and_unobserved_are_not_healthy_balances(self):
        old = account(0, NOW - timedelta(days=2))
        latest, alerts = m.summarize({"work": pool(old)})
        self.assertEqual(latest["codex-1"]["windows"]["primary"]["state"], "stale")
        self.assertEqual(alerts, [])
        old["windows"] = {}
        self.assertIn("codex-1", m.summarize({"work": pool(old)})[0])

    def test_status_distinguishes_model_pause_and_credentials(self):
        cd = dict(model_key="model", http_status=404)
        data = m.runtime(dict(status="active", cooldowns=[dict(**cd, retry_at=RESET.isoformat()),
                                                        dict(**cd, retry_at=NOW.isoformat())]), NOW)
        self.assertEqual(data["status"], "active")
        self.assertEqual(len(data["cooldowns"]), 1)
        for args, state in [({"disabled": True}, "disabled"), ({"unavailable": True}, "unavailable"),
                            ({"status_message": "invalid_grant secret"}, "reauth-required"),
                            ({"status_message": "token expired secret"}, "token-expired")]:
            result = m.runtime(args, NOW)
            self.assertEqual(result["status"], state)
            self.assertNotIn("secret", str(result))
        self.assertEqual(m.summarize({"work": pool(account(70) | {"tokenExpired": True})})[1][0]["kind"],
                         "health")

    def test_openrouter_key_budget_and_destination(self):
        entry = {"base-url": "https://openrouter.ai/api/v1", "keys": [{"api-key": "sk-or-secret"}]}
        with patch.object(m, "fetch") as fetch:
            fetch.return_value = {"data": {"limit": None, "limit_remaining": None, "label": "secret"}}
            self.assertEqual(m.openrouter(entry, NOW)["budgets"], [])
            fetch.return_value = {"data": {"limit": 40, "limit_remaining": 2, "label": "secret"}}
            report = m.openrouter(entry, NOW)
            self.assertNotIn("secret", str(report))
            alerts = m.summarize({"work": dict(accounts={}, openrouter=report)})[1]
            self.assertEqual(alerts[0]["level"], "critical")
            with self.assertRaises(ValueError):
                m.openrouter(entry | {"base-url": "https://other.invalid"}, NOW)
            self.assertEqual(fetch.call_count, 2)


class PoolReading(unittest.TestCase):
    def inspect(self, files):
        """Lê um pool fictício de duas contas Claude a quem a API de gestão responde `files`."""
        args = type("Args", (), dict(pool=None, request=None, days=None, alerts=True, openrouter=False))
        with fictitious.home() as root:
            entry = fictitious.add_pool(root, "work", 1234, [
                ("a.json", dict(type="claude", account_uuid="one", email="ana@example.com")),
                ("b.json", dict(type="claude", account_uuid="two", email="rui@example.org"))])
            with patch.object(m, "management", return_value={"files": files}):
                return m.inspect_pool(entry, NOW, m.period(NOW, None), args, {}, CLI["INVENTORY"])

    def file(self, name, index, signals):
        return dict(name=name, provider="claude", auth_index=index, status="active",
                    quota=dict(observed_at=NOW.isoformat(), signals=signals))

    def test_unreadable_header_loses_only_its_window(self):
        reset = str(int(RESET.timestamp()))
        good = {"Anthropic-Ratelimit-Unified-7d-Utilization": "0.4", "Anthropic-Ratelimit-Unified-7d-Reset": reset}
        for broken in ({"Anthropic-Ratelimit-Unified-5h-Utilization": "high",
                        "Anthropic-Ratelimit-Unified-5h-Reset": reset},
                       {"Anthropic-Ratelimit-Unified-5h-Utilization": "0.3",
                        "Anthropic-Ratelimit-Unified-5h-Reset": "soon"},
                       {"Anthropic-Ratelimit-Unified-5h-Utilization": "-0.3",
                        "Anthropic-Ratelimit-Unified-5h-Reset": reset},
                       {"X-Codex-Primary-Window-Minutes": "5h"}):
            with self.subTest(broken):
                result = self.inspect([self.file("a.json", "a", good | broken), self.file("b.json", "b", good)])
                # A janela perde-se em silêncio: a consulta do pool não fica incompleta.
                self.assertEqual(result["issues"], [])
                for key in ("claude-1", "claude-2"):
                    self.assertEqual(result["accounts"][key]["status"], "active")
                    self.assertEqual(list(result["accounts"][key]["windows"]), ["7d"])
                    self.assertEqual(result["accounts"][key]["windows"]["7d"]["remainingPercent"], 60)

    def test_over_the_maximum_is_an_exhausted_account(self):
        reset = str(int(RESET.timestamp()))
        result = self.inspect([
            self.file("a.json", "a", {"Anthropic-Ratelimit-Unified-7d-Utilization": "1.04",
                                      "Anthropic-Ratelimit-Unified-7d-Reset": reset}),
            self.file("b.json", "b", {})])
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["accounts"]["claude-1"]["windows"]["7d"]["remainingPercent"], 0)
        alerts = m.summarize({"work": result})[1]
        self.assertEqual([(a["account"], a["level"]) for a in alerts if a["kind"] == "quota"],
                         [("claude-1", "critical")])


class Usage(unittest.TestCase):
    def start(self, zone, now, days):
        with patch.dict(os.environ, {"CPA_TIMEZONE": zone} if zone else {}):
            return m.period(m.when(now), days).isoformat()

    def test_the_calendar_is_utc_by_default(self):
        self.assertEqual(self.start(None, "2026-12-15T15:00:00Z", None), "2026-12-14T00:00:00+00:00")
        self.assertEqual(self.start(None, "2026-12-15T15:00:00Z", 1), "2026-12-15T00:00:00+00:00")
        self.assertEqual(m.stamp(NOW), "2026-12-15T15:00:00+00:00")

    def test_the_calendar_follows_the_time_zone(self):
        # A mesma hora é terça em Nova Iorque e quarta em Calcutá.
        now = "2026-12-15T22:00:00Z"
        self.assertEqual(self.start("America/New_York", now, 1), "2026-12-15T05:00:00+00:00")
        self.assertEqual(self.start("Asia/Kolkata", now, 1), "2026-12-15T18:30:00+00:00")
        # E a mesma hora pode cair em semanas diferentes.
        now = "2026-12-14T02:00:00Z"
        self.assertEqual(self.start("America/New_York", now, None), "2026-12-07T05:00:00+00:00")
        self.assertEqual(self.start("Asia/Kolkata", now, None), "2026-12-13T18:30:00+00:00")

    def test_days_start_at_local_midnight_across_dst(self):
        # Berlim muda a 30 de março e a 26 de outubro de 2025: o dia tem 23 e 25 horas.
        for now, days, start in (("2025-03-31T10:00:00Z", 1, "2025-03-30T22:00:00+00:00"),
                                 ("2025-03-31T10:00:00Z", 2, "2025-03-29T23:00:00+00:00"),
                                 ("2025-10-27T10:00:00Z", 1, "2025-10-26T23:00:00+00:00"),
                                 ("2025-10-27T10:00:00Z", 2, "2025-10-25T22:00:00+00:00"),
                                 ("2025-10-26T12:00:00Z", None, "2025-10-19T22:00:00+00:00")):
            with self.subTest(now=now, days=days):
                self.assertEqual(self.start("Europe/Berlin", now, days), start)
        with patch.dict(os.environ, CPA_TIMEZONE="Europe/Berlin"):
            self.assertEqual([m.stamp(m.when(f"2025-10-26T0{hour}:30:00Z")) for hour in (0, 1)],
                             ["2025-10-26T02:30:00+02:00", "2025-10-26T02:30:00+01:00"])

    def test_a_midnight_that_is_skipped_or_repeated(self):
        # Em Havana a hora muda à meia-noite: a 9 de março de 2025 não existe, a 2 de novembro repete-se.
        self.assertEqual(self.start("America/Havana", "2025-03-09T15:00:00Z", 1), "2025-03-09T05:00:00+00:00")
        for now in ("2025-11-02T04:30:00Z", "2025-11-02T05:30:00Z", "2025-11-02T15:00:00Z"):
            with self.subTest(now):
                self.assertEqual(self.start("America/Havana", now, 1), "2025-11-02T04:00:00+00:00")

    def test_usage_is_counted_from_the_local_midnight(self):
        with closing(sqlite3.connect(":memory:")) as db:
            for table in ("usage_events", "usage_events_archive"):
                db.execute(f"""CREATE TABLE {table} (provider,auth_index,model,failed,total_tokens,timestamp,
                           status_code,request_id,execution_id,trace_id)""")
            db.executemany("INSERT INTO usage_events VALUES ('codex','abc','test',0,?,?,200,'r','e','t')", [
                (1, "2025-10-25T21:59:59Z"), (10, "2025-10-26T00:00:00+02:00"), (100, "2025-10-26T23:30:00Z")])
            now = m.when("2025-10-27T10:00:00Z")
            for days, tokens in ((1, 100), (2, 110)):
                with patch.dict(os.environ, CPA_TIMEZONE="Europe/Berlin"):
                    rows = m.events(db, {"abc": "codex-1"}, m.period(now, days), now)
                self.assertEqual(m.totals(rows)["tokens"], tokens)

    def test_events_archive_offsets_and_ids(self):
        with closing(sqlite3.connect(":memory:")) as db:
            for table in ("usage_events", "usage_events_archive"):
                db.execute(f"""CREATE TABLE {table} (provider,auth_index,model,failed,total_tokens,timestamp,
                           status_code,request_id,execution_id,trace_id)""")
            db.executemany("INSERT INTO usage_events VALUES (?,?,?,?,?,?,?,?,?,?)", [
                ("codex","abc","test",0,10,"2026-12-14T02:00:00+02:00",200,"req","e","trace"),
                ("codex","abc","test",1,12,"2026-12-13T23:00:00Z",403,"req2","e2","trace"),
                ("claude","def","test",1,15,"2026-12-16T00:00:00Z",403,"req3","e3","trace3")])
            db.execute("""INSERT INTO usage_events_archive VALUES
                       ('codex','abc','test',1,2,'2026-12-15T12:00:00Z',429,'req','e4','trace4')""")
            def lookup(request=None):
                return m.events(db, {"abc": "codex-1"}, m.period(NOW, None), NOW, request)
            self.assertEqual(m.totals(lookup()), {"events": 2, "failures": 1, "tokens": 12})
            self.assertEqual([row["http"] for row in lookup("req")], [200, 429])
            self.assertEqual([row["http"] for row in lookup("trace")], [403, 200])
            self.assertEqual(lookup("e3")[0]["account"], "unknown")
            self.assertEqual(lookup("re"), [])
            self.assertNotIn("abc", json.dumps(lookup("e")))

    def test_read_only_history(self):
        with tempfile.TemporaryDirectory() as temp:
            keeper = Path(temp).resolve()
            (keeper / "data").mkdir()
            with closing(sqlite3.connect(keeper / "data/app.db")) as db:
                db.executescript("""
                    CREATE TABLE quota_cycles (id, auth_index, quota_key, window_seconds, reset_at, last_observed_at);
                    CREATE TABLE quota_percent_segments (id, cycle_id, last_observed_at, remaining_percent);
                    INSERT INTO quota_cycles VALUES (1,'a','seven_day',604800,'2026-12-17T17:00:00Z','2026-12-15T14:00:00Z');
                    INSERT INTO quota_percent_segments VALUES (1,1,'2026-12-15T13:00:00Z',70),(2,1,'2026-12-15T14:00:00Z',25);
                """)
            with closing(m.connect(keeper)) as db:
                self.assertEqual(m.history(db, NOW)["a"]["7d"]["remainingPercent"], 25)
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("DELETE FROM quota_cycles")

    def test_history_readings_stay_validated(self):
        # Os valores fora dos limites só se toleram nos cabeçalhos lidos do pool (ADR 0019):
        # uma medição do histórico do Keeper fora de 0 a 100 continua a falhar a leitura.
        for left in (104, -1):
            with self.subTest(left), closing(sqlite3.connect(":memory:")) as db:
                db.executescript(f"""
                    CREATE TABLE quota_cycles (id, auth_index, quota_key, window_seconds, reset_at, last_observed_at);
                    CREATE TABLE quota_percent_segments (id, cycle_id, last_observed_at, remaining_percent);
                    INSERT INTO quota_cycles VALUES (1,'a','seven_day',604800,'2026-12-17T17:00:00Z','2026-12-15T14:00:00Z');
                    INSERT INTO quota_percent_segments VALUES (1,1,'2026-12-15T14:00:00Z',{left});
                """)
                with self.assertRaises(ValueError):
                    m.history(db, NOW)

    def test_partial_report_does_not_expose_exception(self):
        args = type("Args", (), dict(pool=None, request=None, days=None, alerts=False))
        with patch.object(m, "inspect_pool", side_effect=[ValueError("secret"), dict(accounts={}, issues=[], usage=[])]):
            report = CLI["collect"](args, fictitious.SERVER, {"work": {}, "personal": {}})
        self.assertEqual(report["incomplete"], ["work"])
        self.assertIn("total", report["pools"]["personal"])
        self.assertNotIn("secret", json.dumps(report))

    def test_untrusted_arguments_stay_off_ssh(self):
        for args in (["--request", "x$(echo)"], ["--days", "91"], ["--request", "x", "--openrouter"]):
            with fictitious.home() as root, patch.object(sys, "argv", ["cpa-status", *args]), \
                    redirect_stderr(StringIO()), patch.object(subprocess, "run") as run:
                fictitious.client(root)
                with self.assertRaises(SystemExit) as exc:
                    CLI["main"]()
                self.assertEqual(exc.exception.code, 2)
                run.assert_not_called()


REAUTH = fictitious.load("cpa-reauth")


class ManagementV8(unittest.TestCase):
    def test_api_path_and_address_guard(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(m, "fetch") as fetch:
            keeper = Path(temp).resolve()
            (keeper / ".env").write_text("CPA_BASE_URL=http://localhost:1235\nCPA_MANAGEMENT_KEY=test\n")
            with self.assertRaises(ValueError):
                m.management(keeper, "localhost", 1234)
            fetch.assert_not_called()
            m.management(keeper, "localhost", 1235)
            self.assertEqual(fetch.call_args.args[1:], ("/v8/management/credentials", "test", "GET", None))

    def test_renewal_and_expiry_are_independent(self):
        active = dict(status="active", requires_sign_in=True, access_token_expires_at=RESET.isoformat())
        state = m.runtime(active, NOW)
        self.assertEqual(state["status"], "reauth-required")
        self.assertFalse(state["tokenExpired"])
        self.assertEqual(m.runtime(dict(active, disabled=True), NOW)["status"], "disabled")
        self.assertTrue(m.runtime(active, RESET)["tokenExpired"])

    def test_target_is_bound_to_pool_file_and_identity(self):
        rec = dict(type="codex", account_id="one", email="test@example.org")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "codex.json"
            path.write_text(json.dumps(rec))
            item = dict(name=path.name, id=path.name, provider="codex", email=rec["email"],
                        disabled=False, requires_sign_in=False, status="active")
            target = m.target_id("work", path.name, rec)

            def resolve(pool="work"):
                return REAUTH["resolve"](pool, target, path.parent, lambda: {"files": [item]})[1]

            self.assertFalse(resolve()["eligible"])
            item["requires_sign_in"] = True
            self.assertTrue(resolve()["eligible"])
            self.assertNotIn(rec["email"], str(resolve()))
            with self.assertRaises(ValueError):
                resolve("personal")
            item["disabled"] = True
            with self.assertRaises(ValueError):
                resolve()
            item["disabled"] = False
            path.write_text(json.dumps(dict(rec, account_id="two")))
            with self.assertRaises(ValueError):
                resolve()

    def flow(self, redirect, *, target="a.json", adopted=True, confirm=lambda: None):
        self.calls = []
        self.sent = []

        def api(path, method="GET", data=None):
            self.calls.append((path, method, data))
            if path.startswith("oauth/auth-url"):
                return dict(status="ok", target_auth_id=target, state="abc",
                            url="https://claude.ai/oauth/authorize?state=abc&redirect_uri=http://localhost:54545/callback")
            if path.startswith("oauth/status"):
                return dict(status="ok", saved=True, adopted=adopted, auth_id="a.json", requires_sign_in=False)
            return {"status": "ok"}

        return REAUTH["renew"](api, "a.json", "claude", confirm, self.sent.append, lambda: redirect)

    def test_renew_only_the_selected_account_without_inference(self):
        callback = "http://localhost:54545/callback?state=abc&code=test"
        self.assertEqual(self.flow(callback), {"status": "adopted"})
        self.assertEqual(self.calls[0], ("oauth/auth-url?provider=claude", "POST", {"name": "a.json", "verify": False}))
        self.assertEqual(self.calls[1][2], {"provider": "claude", "state": "abc", "code": "test"})
        with self.assertRaises(ValueError):
            self.flow(callback, adopted=False)
        with self.assertRaises(ValueError):
            self.flow(callback, target="other.json")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.calls[-1][1], "DELETE")

    def test_cancel_or_reject_redirect_before_submission(self):
        self.assertEqual(self.flow(None), {"status": "cancelled"})
        self.assertEqual(self.calls[-1][1], "DELETE")
        for callback in ("https://other.invalid/?state=abc&code=test",
                         "http://localhost:54545/callback?state=def&code=test",
                         "http://localhost:54545/callback?state=abc&code=test&code=other"):
            with self.assertRaises(ValueError):
                self.flow(callback)
            self.assertEqual([call[1] for call in self.calls], ["POST", "DELETE"])
