"""A consumed task's usage. Synthetic account and client, no network."""
import json
import platform
import unittest
from unittest.mock import patch

import test_eligibility as base
from fleet_openai import eligibility, eligibility_usage as usage, enroll

TASK = "11111111-2222-4333-8444-555555555555"


class Usage(base.Diagnostic):
    """Reuses the synthetic profile. The inherited cases stay in their own module."""
    def setUp(self):
        super().setUp()
        key = ("0.177.4", platform.system(), platform.machine())
        eligibility.native.REVIEWED[("0.180.0", *key[1:])] = eligibility.native.REVIEWED[key]
        self.use("0.180.0")
        self.group = dict(model="gpt-6-luna", reasoningEffort="low", speed="standard", estimatedUsageCreditsMicros=750000)
        self.usage = dict(threadId=TASK, estimatedUsageCreditsMicros=750000, nativeUsageUsdMicros=None,
                          groups=[self.group])

    def use(self, version):
        self.config["codex"]["version"] = version
        self.save()
        self.calls.clear()

    def rpc(self, method, params=None):
        if method == "account/usage/read":
            self.calls.append(method)
            self.assertEqual(params, {"threadId": TASK})
            return dict(summary={}, threadUsage=self.usage)
        return super().rpc(method, params)

    def ask(self, *args, expected=0):
        code, raw = enroll.main(["usage", *(args or (TASK,))])
        self.assertEqual(code, expected, raw)
        for value in (base.USER, base.OWNER, base.PROJECT, str(self.home), TASK):
            self.assertNotIn(value, raw)
        result = json.loads(raw)
        self.assertFalse(result["canSend"] or result["browserOpened"] or result["modelTurns"])
        return result

    def test_effective_selection_is_read_after_the_turn_and_funding_stays_open(self):
        got = self.ask()
        self.assertEqual(got["checks"], dict(model="ok", effort="ok", speed="ok", funding="funding_unconfirmed"))
        self.assertEqual((got["estimatedCreditsMicros"], got["nativeUsdMicros"]), (750000, None))
        self.assertEqual(self.calls, ["account/read", "modelProvider/list", "account/usage/read",
                                      "modelProvider/list", "account/read"])
        self.usage["nativeUsageUsdMicros"] = 0
        self.assertEqual(self.ask()["checks"]["funding"], "funding_unconfirmed")
        self.usage["nativeUsageUsdMicros"] = 1
        self.assertEqual(self.ask()["checks"]["funding"], "native_charge")

    def test_another_model_effort_or_speed_in_any_group_is_reported(self):
        for field, check in (("model", "model"), ("reasoningEffort", "effort"), ("speed", "speed")):
            for value, verdict in (("fast", "different"), (None, "unconfirmed"), ("", "unconfirmed"), (1, "unconfirmed")):
                self.usage["groups"] = [self.group, dict(self.group, estimatedUsageCreditsMicros=0, **{field: value})]
                self.assertEqual(self.ask()["checks"][check], verdict)
        self.usage["groups"] = []
        self.assertEqual(self.ask()["checks"]["speed"], "unconfirmed")

    def test_missing_or_foreign_usage_is_never_zero(self):
        original = self.usage
        for value, reason in ((None, "thread_usage_unavailable"), ([], "thread_usage_unconfirmed"),
                              (dict(original, threadId=TASK[:-1] + "6"), "thread_usage_unconfirmed"),
                              (dict(original, estimatedUsageCreditsMicros=None), "thread_usage_unconfirmed"),
                              (dict(original, estimatedUsageCreditsMicros=True), "thread_usage_unconfirmed"),
                              (dict(original, estimatedUsageCreditsMicros=1), "thread_usage_unconfirmed"),
                              (dict(original, nativeUsageUsdMicros=-1), "thread_usage_unconfirmed"),
                              (dict(original, groups=None), "thread_usage_unconfirmed")):
            self.usage = value
            self.assertEqual(self.ask(expected=1)["reason"], reason)

    def test_both_reviewed_clients_read_the_same_facts(self):
        original, answers = self.usage, []
        for version in ("0.177.4", "0.180.0"):
            self.use(version)
            self.usage = original
            answers.append(self.ask())
            self.assertEqual(self.calls, ["account/read", "modelProvider/list", "account/usage/read",
                                          "modelProvider/list", "account/read"])
            # The service answers 403 or 404 for this account or task. That is a missing estimate, not a free one.
            self.usage = None
            got = self.ask(expected=1)
            self.assertEqual((got["status"], got["reason"]), ("blocked", "thread_usage_unavailable"))
            self.assertFalse({"checks", "estimatedCreditsMicros", "nativeUsdMicros"} & set(got))
        self.assertEqual(*answers)
        self.assertEqual(answers[0]["checks"]["funding"], "funding_unconfirmed")

    def test_failed_estimate_is_not_an_empty_one(self):
        def fail(method, params=None):
            if method == "account/usage/read":
                raise ValueError("synthetic JSON-RPC error")
            return Usage.rpc(self, method, params)

        for version in ("0.177.4", "0.180.0"):
            self.use(version)
            with patch.object(self, "rpc", fail):
                self.assertEqual(self.ask(expected=1)["reason"], "thread_usage_unconfirmed")

    def test_bad_task_unreviewed_client_or_changed_account_reads_nothing_useful(self):
        self.assertEqual(self.ask("last", expected=2)["reason"], "invalid_request")
        self.assertFalse(self.calls)
        self.after = dict(self.pair, userId="someone-else")
        self.assertEqual(self.ask(expected=1)["reason"], "codex_account_mismatch")
        self.use("0.178.0")
        self.assertEqual(self.ask(expected=1)["reason"], "codex_version_unreviewed")
        self.assertFalse(self.calls)

    def test_price_is_confirmed_only_for_standard_speed(self):
        for row in self.rows:
            row["supportedReasoningEfforts"] = [dict(reasoningEffort="low", description="Light")]
        report = self.verdict()
        self.assertEqual(report["checks"]["price"], "ok")
        self.assertEqual(report["checks"]["speed"], "cloud_speed_unconfirmed")
        self.assertEqual(len(report["blockers"]), 8)


def load_tests(loader, _, __):
    return unittest.TestSuite(Usage(name) for name in vars(Usage) if name.startswith("test_"))


if __name__ == "__main__":
    unittest.main()
