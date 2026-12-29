"""Os casos partilhados com a app: as três regras que estão escritas em Python e em Swift.

Lê `shared-cases.json`, aqui ao lado, e confere as regras do CLI de gestão. O
mesmo ficheiro é lido por um teste Swift: mudar uma regra de um lado sem mudar a
do outro falha um dos dois testes.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import cpa_monitor as monitor  # noqa: E402

CASES = json.loads((HERE / "shared-cases.json").read_text(encoding="utf-8"))

# Os nomes do ficheiro são os da app; estes são os que o CLI dá aos mesmos estados e níveis.
STATES = {"observed": "current", "stale": "old", "reset-passed": "resetWithoutReading"}
LEVELS = {"warning": "attention", "critical": "critical"}


def instant(text):
    """Uma hora do ficheiro, escrita em UTC com `Z`."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def measured(case):
    """A medição de um caso, tal como o CLI a guarda."""
    window = case["window"]
    return monitor.quota(window["remainingPercent"], instant(window["observedAt"]), instant(window["resetAt"]),
                         window["durationSeconds"], instant(case["now"]), "cpa")


def quota_level(item):
    """O nível que o relatório dá a uma medição, ou `None` quando não a assinala."""
    account = dict(status="active", tokenExpired=False, windows={"7d": item})
    _, alerts = monitor.summarize({"alpha": dict(accounts={"claude-1": account})})
    levels = [alert["level"] for alert in alerts if alert["kind"] == "quota"]
    return LEVELS[levels[0]] if levels else None


def read_windows(account):
    """As janelas que o CLI lê dos cabeçalhos de uma conta, com os nomes de campo do ficheiro."""
    # A hora dada não entra na leitura dos cabeçalhos: só no estado, que tem os seus casos.
    now = instant("2026-12-16T12:00:00Z")
    return {
        name: dict(remainingPercent=item["remainingPercent"],
                   observedAt=datetime.fromisoformat(item["observedAt"]),
                   resetAt=datetime.fromisoformat(item["resetAt"]),
                   durationSeconds=item["seconds"])
        for name, item in monitor.live_windows(account, now).items()}


def expected_windows(case):
    """As janelas que o ficheiro espera de uma conta."""
    return {
        name: dict(window, observedAt=instant(window["observedAt"]), resetAt=instant(window["resetAt"]))
        for name, window in case["windows"].items()}


class SharedCases(unittest.TestCase):
    def test_the_file_covers_the_three_rules(self):
        # Uma secção vazia era um teste a passar sem ver nada.
        for rule in ("readingState", "windowHeaders", "windowHeadersInAPool", "levels"):
            self.assertTrue(CASES[rule], rule)

    def test_reading_state(self):
        for case in CASES["readingState"]:
            with self.subTest(case["name"]):
                self.assertEqual(STATES[measured(case)["state"]], case["state"])

    def test_window_headers(self):
        for case in CASES["windowHeaders"]:
            with self.subTest(case["name"]):
                self.assertEqual(read_windows(case["account"]), expected_windows(case))

    def test_window_headers_in_a_pool(self):
        for case in CASES["windowHeadersInAPool"]:
            with self.subTest(case["name"]):
                # As contas leem-se de seguida, como na resposta do pool: uma conta que
                # deitasse abaixo a leitura não deixava chegar às seguintes.
                found = [read_windows(one["account"]) for one in case["accounts"]]
                self.assertEqual(found, [expected_windows(one) for one in case["accounts"]])

    def test_levels(self):
        for case in CASES["levels"]:
            with self.subTest(case["name"]):
                item = measured(case)
                # O relatório só assinala a atenção e o crítico: o normal e o sem nível não dão
                # alerta. O que os separa é a medição ser atual, e um caso sem nível só prova a
                # regra se a sua percentagem marcasse a janela.
                self.assertEqual(item["state"] == "observed", case["level"] is not None)
                if case["level"] is None:
                    self.assertLessEqual(case["window"]["remainingPercent"], 20)
                expected = None if case["level"] == "normal" else case["level"]
                self.assertEqual(quota_level(item), expected)


if __name__ == "__main__":
    unittest.main()
