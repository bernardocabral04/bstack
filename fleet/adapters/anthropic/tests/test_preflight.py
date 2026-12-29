"""Verificação prévia: lê configuração, perfil e diário. Não abre o browser nem envia nada."""

import unittest

from fleet_anthropic.protocol import blocked

from test_actions import Harness


class PreflightTests(Harness):
    def preflight(self, **fields):
        fields.setdefault("requestId", "pre-1")
        return self.run_action("preflight", **fields)

    def test_ready_without_browser_or_journal_entry(self):
        r = self.preflight()
        self.assertEqual(r, {"version": 1, "status": "ok", "reason": "preflight_ready"})
        self.assertEqual((self.web.sends, self.ready_calls), (0, 1))
        self.assertEqual(self.run_action("lookup")["reason"], "not_found")
        # A criação seguinte, com outro ID, continua disponível e única.
        self.created()
        self.assertEqual(self.web.sends, 1)

    def test_blocks_what_create_would_block(self):
        cases = [
            ({"target": "other"}, "target_unknown"),
            ({"profile": {"os": "darwin"}}, "unsupported_os"),
            ({"profile": {"tools": {"xcode": "required"}}}, "unsupported_tool"),
            ({"profile": {"cpa": "work"}}, "cpa_unsupported"),
            ({"profile": {"transport": "tailscale"}}, "transport_unsupported"),
            ({"profile": {"desktop": "required"}}, "desktop_unsupported"),
            ({"profile": {"peers": "pilot", "scope": "full-access"}}, "mesh_unsupported"),
        ]
        for fields, reason in cases:
            with self.subTest(reason=reason):
                r = self.preflight(**fields)
                self.assertEqual((r["status"], r["reason"]), ("blocked", reason))
        r = self.run_action("preflight", requestId="pre-2", ready=lambda cfg: blocked("chrome_unavailable"))
        self.assertEqual((r["status"], r["reason"]), ("blocked", "chrome_unavailable"))
        self.assertEqual(self.web.sends, 0)

    def test_existing_or_unconfirmed_generation(self):
        self.created()
        r = self.preflight()
        self.assertEqual((r["status"], r["reason"]), ("failed", "generation_exists"))
        self.web.no_session_url = True
        self.assertEqual(self.run_action("create", name="lab-2")["reason"], "create_unconfirmed")
        r = self.preflight(name="lab-2")
        self.assertEqual((r["status"], r["reason"]), ("blocked", "create_unconfirmed"))
        self.assertEqual(self.web.sends, 2)

    def test_identities_are_refused(self):
        r = self.preflight(externalId="ant-" + "0" * 32)
        self.assertEqual((r["status"], r["reason"]), ("failed", "invalid_request"))


if __name__ == "__main__":
    unittest.main()
