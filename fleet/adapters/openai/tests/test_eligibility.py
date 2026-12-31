"""The explicit eligibility command is diagnostic only. No Cloud call, no browser or credential."""
from contextlib import contextmanager
import copy
import hashlib
import json
import os
import platform
import tempfile
import time
import unittest
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fleet_openai import eligibility, eligibility_client as client, eligibility_prices as prices, enroll

USER = "private-user-01"
OWNER = "synthetic-owner"
PROJECT = OWNER + "~asenvcfg_private9876"


class Diagnostic(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        home = Path(work.name).resolve()
        self.home = home / "codex-lab"
        self.home.mkdir(mode=0o700)
        self.file = home / ".config/fleet/openai.json"
        self.file.parent.mkdir(parents=True)
        self.binary = home / "vendor/test-native/bin/codex"
        self.binary.parent.mkdir(parents=True, mode=0o700)
        body = b"inert synthetic Codex client"
        self.binary.write_bytes(body)
        self.binary.chmod(0o700)
        fake = {("0.177.4", platform.system(), platform.machine()):
                ("test-native", len(body), hashlib.sha256(body).hexdigest())}
        self.target = dict(client="codex-cli", workspace=OWNER, user=USER, envId=PROJECT,
                           t3Path="/usr/bin/t3", t3Version="0.1.16")
        self.config = dict(version=1, codex=dict(path=str(self.binary), home=str(self.home), version="0.177.4"),
                           defaultTarget="lab", targets=dict(lab=self.target))
        self.save()
        self.pair = dict(account=dict(type="chatgpt", planType="pro", email="hidden@example.invalid"),
                         userId=USER, workspaceRouting=dict(chatgptAccountId=OWNER))
        self.rows = [dict(model=m, hidden=False) for m in prices.PUBLIC.values()]
        self.provider = dict(defaultProviderId="openai", data=[dict(id="openai", settings=dict(type="openai"))])
        self.window = dict(usedPercent=32, resetsAt=int(time.time()) + 600)
        self.quota = dict(accountId=OWNER, ordinaryUsageAllowed=True, rateLimits=dict(
            credits=dict(hasCredits=False, unlimited=False), primary=self.window, spendControlReached=False))
        self.calls = []
        self.after = None
        self.quotes = dict(model="gpt-6-luna", input="2.5", cachedInput="0.25", output="12.5",
                           unit="credits_per_million")
        for p in (patch.dict(os.environ, {"HOME": str(home), "FLEET_CLI_ONLY": "1"}, clear=True),
                  patch.dict(eligibility.native.REVIEWED, fake, clear=True),
                  patch.object(client, "session", self.session), patch.object(client.cloudcli, "check_version")):
            p.start()
            self.addCleanup(p.stop)
        self.price_reader = prices.read
        p = patch.object(prices, "read", return_value=self.quotes)
        self.read = p.start()
        self.addCleanup(p.stop)

    def save(self):
        self.file.write_text(json.dumps(self.config))
        self.file.chmod(0o600)

    @contextmanager
    def session(self, codex):
        self.assertEqual(codex["home"], str(self.home))
        yield self.rpc

    def rpc(self, method, params=None):
        self.calls.append(method)
        if method == "account/read":
            if self.after is not None and self.calls.count(method) == 2:
                return self.after
            return self.pair
        if method == "modelProvider/list":
            return self.provider
        if method == "model/list":
            self.assertEqual(params, {"modelProvider": "openai"})
            return dict(data=self.rows)
        if method == "account/rateLimits/read":
            self.assertEqual(params, {"excludeResetCreditDetails": True})
            return self.quota
        self.fail(method)

    def verdict(self, *args, expected=1):
        code, raw = enroll.main(["eligibility", *args])
        self.assertEqual(code, expected)
        for value in (USER, OWNER, PROJECT, str(self.home), "hidden@example.invalid"):
            self.assertNotIn(value, raw)
        result = json.loads(raw)
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["canSend"] or result["browserOpened"] or result["modelTurns"])
        self.assertTrue(result["blockers"])
        return result

    def test_explicit_diagnostic_confirms_only_readable_facts(self):
        got = self.verdict()
        self.assertEqual(self.calls, ["account/read", "modelProvider/list", "model/list", "account/rateLimits/read",
                                     "modelProvider/list", "account/read"])
        self.assertEqual(got["price"], self.quotes)
        self.assertEqual(got["blockers"], list(eligibility.LIMITS.values()))
        for key in ("config", "client", "account", "provider", "catalog", "quota", "price"):
            self.assertEqual(got["checks"][key], "ok")
        self.assertFalse((self.home.parent / ".local").exists())

    def test_conditional_quote_leaves_all_eight_cloud_limitations_in_force(self):
        from test_revalidate import Response, THEN, page
        self.read.side_effect = self.price_reader
        self.window["resetsAt"] = THEN + 600
        with patch.object(prices.time, "time", return_value=THEN), \
                patch.object(prices.http.client, "HTTPSConnection") as connector:
            connector.return_value.getresponse.side_effect = [Response(200, page()), Response(304)]
            report = self.verdict()
        self.assertEqual(connector.call_count, 2)
        self.assertEqual(report["price"], self.quotes)
        self.assertEqual(report["checks"]["price"], "ok")
        self.assertEqual(report["blockers"], [
            "cloud_environment_unconfirmed", "cloud_model_selection_unconfirmed", "cloud_effort_unsupported",
            "cloud_speed_unconfirmed", "auto_reload_unconfirmed", "cloud_billing_unconfirmed", "archive_manual", "release_unconfirmed"])

    def test_digest_required_before_version_and_before_app_server(self):
        body = self.binary.read_bytes()
        self.binary.write_bytes(b"X" + body[1:])
        self.assertIn("codex_digest_unconfirmed", self.verdict()["blockers"])
        client.cloudcli.check_version.assert_not_called()
        self.binary.write_bytes(body)
        client.cloudcli.check_version.side_effect = lambda _: self.binary.write_bytes(b"Y" + body[1:])
        result = self.verdict()
        self.assertIn("codex_digest_unconfirmed", result["blockers"])
        client.cloudcli.check_version.assert_called_once()
        self.assertFalse(self.calls)
        self.read.assert_not_called()

    def test_native_alias_uses_resolved_binary_and_checks_both_file_identities(self):
        alias = self.home.parent / ".local/share/fleet-clients/codex"
        alias.parent.mkdir(parents=True, mode=0o700)
        alias.symlink_to(self.binary)
        self.config["codex"]["path"] = str(alias)
        self.save()
        self.assertEqual(self.verdict()["checks"]["client"], "ok")
        self.assertEqual(client.cloudcli.check_version.call_args.args[0]["path"], str(self.binary))
        for path in (alias, self.binary):
            before = len(self.calls)
            def replace(_):
                copy = self.home.parent / "replacement"
                if path == alias:
                    copy.symlink_to(self.binary)
                else:
                    copy.write_bytes(self.binary.read_bytes())
                    copy.chmod(0o700)
                os.replace(copy, path)
            client.cloudcli.check_version.side_effect = replace
            self.assertIn("codex_digest_unconfirmed", self.verdict()["blockers"])
            self.assertEqual(len(self.calls), before)

    def test_binary_changed_during_price_read_invalidates_every_observation(self):
        def mutate(_):
            self.binary.chmod(0o777)
            return self.quotes
        self.read.side_effect = mutate
        result = self.verdict()
        self.assertEqual(result["checks"]["client"], "codex_digest_unconfirmed")
        for field in ("account", "provider", "catalog", "quota", "price"):
            self.assertEqual(result["checks"][field], "not_checked")
        self.assertNotIn("price", result)

    def test_named_profile_replaced_by_identical_file_discards_the_quote(self):
        named = self.file.with_name("openai-lab.json")
        named.write_bytes(self.file.read_bytes())
        named.chmod(0o600)
        def mutate(_):
            os.replace(self.file, named)
            return self.quotes
        self.read.side_effect = mutate
        with patch.dict(os.environ, FLEET_PROVIDER_PROFILE="lab"):
            result = self.verdict()
        self.assertEqual(result["checks"]["config"], "config_changed")
        self.assertNotIn("price", result)

    def test_unknown_version_refused_before_any_launch(self):
        self.config["codex"]["version"] = "0.177.5"
        self.save()
        self.assertIn("codex_version_unreviewed", self.verdict()["blockers"])
        client.cloudcli.check_version.assert_not_called()
        self.assertFalse(self.calls)

    def test_unqualified_or_wrong_target_is_not_contacted(self):
        for value, why in [("asenvcfg_private", "environment_unqualified"),
                           ("other-team~asenvcfg_private99", "environment_workspace_mismatch"),
                           ("asenvcfg_base", "config_invalid")]:
            with self.subTest(value=value):
                self.target["envId"] = value
                self.save()
                self.assertIn(why, self.verdict()["blockers"])
        self.assertFalse(self.calls)
        self.read.assert_not_called()

    def test_private_user_and_home_are_required(self):
        self.config["codex"]["home"] = str(self.home.parent / ".codex")
        self.save()
        self.assertIn("codex_home_shared", self.verdict()["blockers"])
        self.config["codex"]["home"] = str(self.home)
        del self.target["user"]
        self.save()
        self.assertIn("user_unpinned", self.verdict()["blockers"])
        self.file.chmod(0o644)
        self.assertIn("config_insecure", self.verdict()["blockers"])
        self.file.chmod(0o600)
        self.file.write_text('{"version":1,' + self.file.read_text()[1:])
        self.assertIn("config_invalid", self.verdict()["blockers"])
        self.assertFalse(self.calls)

    def test_unknown_arguments_or_extra_settings_are_not_authority(self):
        for args in (["--live"], ["lab", "other"], [""]):
            self.assertIn("invalid_request", self.verdict(*args, expected=2)["blockers"])
        self.assertIn("target_unknown", self.verdict("missing")["blockers"])
        self.assertFalse(self.calls)
        self.read.assert_not_called()

    def test_renewed_or_different_identity_drops_intermediate_evidence(self):
        self.after = dict(self.pair, userId="other-person")
        result = self.verdict()
        self.assertIn("codex_account_mismatch", result["blockers"])
        self.assertEqual(result["checks"]["catalog"], "not_checked")
        self.assertEqual(result["checks"]["quota"], "not_checked")
        self.read.assert_not_called()

    def test_provider_and_its_origin_must_be_confirmed(self):
        self.provider["data"][0]["baseUrl"] = "https://other.invalid"
        self.assertIn("provider_unconfirmed", self.verdict()["blockers"])
        self.assertNotIn("model/list", self.calls)
        self.assertNotIn("account/rateLimits/read", self.calls)
        self.read.assert_not_called()

    def test_catalog_duplicates_or_new_models_reject_minimum_comparison(self):
        for extra in (self.rows[0], {"model": "other", "hidden": False}, {"model": "other"}):
            self.rows.append(extra)
            self.assertIn("model_catalog_unconfirmed", self.verdict()["blockers"])
            self.rows.pop()
        self.read.assert_not_called()

    def test_quota_facts_are_independent_from_price(self):
        original = copy.deepcopy(self.quota)
        for patch_key, changes, reason in [
            ("top", {"accountId": "other"}, "budget_account_unconfirmed"),
            ("top", {"ordinaryUsageAllowed": None}, "included_usage_unconfirmed"),
            ("limits", {"spendControlReached": None}, "spend_control_unconfirmed"),
            ("limits", {"credits": None}, "credits_unconfirmed"),
            ("limits", {"credits": {"hasCredits": True, "unlimited": False}}, "credits_available"),
            ("limits", {"primary": None}, "included_window_missing"),
            ("limits", {"rateLimitReachedType": "reached"}, "limit_reached"),
            ("window", {"usedPercent": True}, "quota_unconfirmed"),
            ("window", {"usedPercent": 100}, "allowance_exhausted"),
            ("window", {"resetsAt": 0}, "quota_stale"),
            ("window", {"resetsAt": None}, "quota_expiry_unconfirmed"),
        ]:
            with self.subTest(reason=reason):
                self.quota = copy.deepcopy(original)
                selected = {"top": self.quota, "limits": self.quota["rateLimits"],
                            "window": self.quota["rateLimits"]["primary"]}[patch_key]
                selected.update(changes)
                report = self.verdict()
                self.assertIn(reason, report["blockers"])
                self.assertEqual(report["checks"]["price"], "ok")

    def test_price_fails_closed_and_config_change_drops_quote(self):
        for error, why in [(prices.OldQuote(), "price_stale"), (ValueError(), "price_unconfirmed")]:
            self.read.side_effect = error
            self.assertIn(why, self.verdict()["blockers"])
        def mutate(_):
            self.target["envId"] = OWNER + "~asenvcfg_other1234"
            self.save()
            return self.quotes
        self.read.side_effect = mutate
        report = self.verdict()
        self.assertIn("config_changed", report["blockers"])
        self.assertNotIn("price", report)


class PublicTariffs(unittest.TestCase):
    def test_explicit_shared_lifetime_max_age_expires_and_delay(self):
        date = "Tue, 29 Dec 2026 18:38:47 GMT"
        expiry = "Tue, 29 Dec 2026 18:39:47 GMT"
        then = prices.calendar.timegm(time.strptime(date, "%a, %d %b %Y %H:%M:%S GMT"))

        class Reply(dict):
            getheader = dict.get

        for headers in [
                {"Age": "59", "Cache-Control": "public, max-age=0, s-maxage=60"},
                {"Age": "58", "Cache-Control": "max-age=60", "Expires": date},
                {"Age": "59", "Expires": expiry}]:
            with self.subTest(headers=headers):
                reply = Reply(headers, Date=date)
                prices.freshness(reply, then, then + 0.1)
                with self.assertRaises(prices.OldQuote):
                    prices.freshness(reply, then, then + 2)
        for headers in [
                {"Age": "6999", "Cache-Control": "public, max-age=0, must-revalidate"},
                {"Age": "1", "Cache-Control": "max-age=15, max-age=20"},
                {"Age": "1", "Cache-Control": "s-maxage=0, max-age=60"},
                {"Age": "1", "Cache-Control": "max-age=1e2"},
                {"Age": "0", "Cache-Control": "max-age=100,no-cache"},
                {"Age": "01x", "Cache-Control": "max-age=60"}, {"Expires": date}]:
            with self.subTest(headers=headers), self.assertRaises(prices.OldQuote):
                prices.freshness(Reply(headers, Date=date), then, then)

    def page(self, *, override=None):
        rows = []
        for name in prices.PUBLIC:
            values = ("2.5", "0.25", "12.5") if name == "GPT-6 Luna" else ("5", "1.25", "1,000")
            if name == "GPT-6.1 Sol" and override:
                values = override
            cells = "".join("<td>" + v + " credits</td>" for v in values)
            rows.append("<tr><td>" + name + "</td>" + cells + "</tr>")
        header = "".join("<th><p>" + name + "</p></th>" for name in prices.HEAD)
        return ("<table><tr>" + header + "</tr>" + "".join(rows) + "</table>").encode()

    def test_only_the_exact_table_covers_the_pinned_catalog(self):
        page = self.page()
        self.assertTrue(prices.cheapest(prices.table(page), "gpt-6-luna"))
        for bad in (page + page, page.replace(b"1M tokens", b"1000 tokens"), page.replace(b"credits", b"USD"),
                    page.replace(b"1,000 credits", b"10,00 credits"), page.replace(b"GPT-6 Sol", b"GPT-6 Astra")):
            with self.assertRaises(ValueError):
                prices.table(bad)
        for column in range(3):
            values = ["5", "1.25", "1000"]
            values[column] = "0.01"
            self.assertFalse(prices.cheapest(prices.table(self.page(override=values)), "gpt-6-luna"))

    def test_missing_stale_or_future_prices_are_never_current(self):
        stamp = "Tue, 29 Dec 2026 18:38:47 GMT"
        moment = prices.calendar.timegm(time.strptime(stamp, "%a, %d %b %Y %H:%M:%S GMT"))
        current = {"Content-Type": "text/html", "Date": stamp}
        with patch.object(prices.time, "time", return_value=moment), \
             patch.object(prices.http.client, "HTTPSConnection") as connector:
            conn = connector.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.getheader.side_effect = current.get
            response.status = 200
            response.read.return_value = self.page()
            self.assertEqual(prices.read("gpt-6-luna")["input"], "2.5")
            connector.assert_called_once_with("learn.chatgpt.com", timeout=15)
            conn.request.assert_called_once_with("GET", "/docs/pricing", headers={
                "Accept": "text/html", "Accept-Encoding": "identity", "Cache-Control": "no-cache"})
            for bad in ({"Age": "6713"}, {"Date": ""}, {"Date": stamp.replace("47", "48")},
                        {"Date": stamp.replace("47", "46")}):
                response.getheader.side_effect = dict(current, **bad).get
                with self.assertRaises(prices.OldQuote):
                    prices.read("gpt-6-luna")
            response.status = 302
            with self.assertRaises(ValueError):
                prices.read("gpt-6-luna")
            self.assertEqual(conn.close.call_count, 6)
