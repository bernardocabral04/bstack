"""Verificação prévia: lê configuração, perfil e diário. Nunca abre o browser."""
import unittest

from test_adapter import PROFILE, UUID, AdapterCase
from fleet_openai.adapter import Adapter


class PreflightTests(AdapterCase):
    def pre(self, **kw):
        kw.setdefault("requestId", "pre-1")
        return self.run_req("preflight", **kw)

    def test_ready_without_browser_or_journal(self):
        self.assertEqual(self.pre(), {"version": 1, "status": "ok", "reason": "preflight_ready"})
        self.assertEqual((self.chrome.calls, self.chrome.sent), ([], 0))
        self.assertIsNone(self.journal.get("pre-1"))
        self.created()
        self.assertEqual(self.chrome.sent, 1)

    def test_turn_scoped_profiles_are_refused_before_a_task(self):
        cases = [
            ({"server": "required"}, "server_turn_scoped"),
            ({"agentHomeSync": True}, "agent_home_sync_unsupported"),
            ({"desktop": "required"}, "desktop_unsupported"),
            ({"os": "darwin"}, "os_unsupported"),
            ({"tools": {"xcode": "required"}}, "tool_unsupported"),
        ]
        for change, reason in cases:
            with self.subTest(reason=reason):
                out = self.pre(profile={**PROFILE, **change})
                self.assertEqual((out["status"], out["reason"]), ("blocked", reason))
        self.assertEqual(self.chrome.calls, [])

    def test_target_port_identity_and_generation(self):
        self.assertEqual(self.pre(target="other")["reason"], "target_unknown")
        self.assertEqual(self.pre(port=0)["reason"], "missing_port")
        self.assertEqual(self.pre(externalId=UUID)["reason"], "invalid_request")
        self.created()
        out = self.pre()
        self.assertEqual((out["status"], out["reason"]), ("failed", "generation_exists"))

    def test_missing_configuration_blocks(self):
        from fleet_openai.protocol import blocked

        def load():
            raise blocked("config_missing")
        self.adapter = Adapter(load_config=load, journal=self.journal, browser=self.chrome.browser, log=lambda *a: None)
        out = self.pre()
        self.assertEqual((out["status"], out["reason"]), ("blocked", "config_missing"))


if __name__ == "__main__":
    unittest.main()
