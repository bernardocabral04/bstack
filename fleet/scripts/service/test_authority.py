"""Testes offline da política mínima. HOME temporário e uma base igual à da CLI, escrita pelo auxiliar real.

python3 -B -m unittest discover -s scripts/service -v
"""

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import authority as au  # noqa: E402
import test_fleet_service as base  # noqa: E402

SCHEMA = "CREATE TABLE state(id INTEGER PRIMARY KEY CHECK (id = 1), doc BLOB NOT NULL, sha256 TEXT NOT NULL)"


def state(**extra):
    return {"version": 1, "simulated": False, "machines": {}, "generations": {}, "operations": {}, "links": {}, "heartbeat": "0001-01-01T00:00:00Z",
            "leadership": {"id": "", "role": "", "epoch": 0, "pulse": 0}} | extra


def op(status="blocked", step=0, **extra):
    return {"requestId": "r", "status": status, "step": step} | extra


HELD = {"id": "daily", "role": "", "epoch": 1, "pulse": 3}


class Authority(base.Base):
    def setUp(self):
        super().setUp()
        self.lay.policy.unlink()
        os.rmdir(self.lay.policy.parent)
        os.rmdir(self.home / ".config")
        self.place = au.Place()

    def save(self, doc):
        """Escreve como o auxiliar da CLI: cria a tabela ou troca o documento."""
        raw = json.dumps(doc).encode()
        self.place.db.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.place.db)
        with contextlib.closing(db), db:
            if not db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                db.execute(SCHEMA)
                db.execute("PRAGMA application_id = %d" % 0x464C5431)
                db.execute("PRAGMA user_version = 1")
            db.execute("INSERT OR REPLACE INTO state VALUES (1, ?, ?)", (raw, hashlib.sha256(raw).hexdigest()))
        self.place.db.chmod(0o600)
        return raw

    def plan(self):
        return au.plan(self.place, "daily", 60)

    def test_plan_writes_nothing_and_the_policy_grants_nothing(self):
        before = base.tree(self.home)
        out = self.plan()
        self.assertEqual((out["blockers"], out["inventory"], base.tree(self.home)), ([], {"present": False}, before))
        au.prepare(self.place, "daily", 60)
        self.assertEqual(self.lay.policy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(au.fs.authorises(self.lay), [])
        self.assertEqual(json.loads(self.lay.policy.read_text())["budgetCents"], 0)

    def test_it_never_touches_an_existing_policy(self):
        self.policy(providers={"local": {}})
        raw = self.lay.policy.read_bytes()
        with self.assertRaisesRegex(au.Refused, "já existe uma política"):
            au.prepare(self.place, "daily", 60)
        # A mesma recusa se aparecer entre o plano e a escrita.
        with mock.patch.object(au, "plan", return_value={"blockers": [], "policy": {}}), self.assertRaises(au.Conflict):
            au.prepare(self.place, "daily", 60)
        self.assertEqual(self.lay.policy.read_bytes(), raw)
        self.assertFalse(self.place.record.exists())

    def test_blockers(self):
        for doc, text in ((state(leadership=HELD), "já pertence ao gestor daily"), (state(owner="x"), "coordenador ativo ou perdido"),
                          (state(operations={"r": op("queued")}), "por concluir"), (state(operations={"r": op("uncertain")}), "por concluir")):
            with self.subTest(text):
                self.save(doc)
                self.assertIn(text, "; ".join(self.plan()["blockers"]))
        self.save(state(machines={"m": {}}, operations={"r": op("completed", 4)}))
        out = self.plan()
        self.assertEqual(out["blockers"], [])
        self.assertIn("histórico", out["warnings"][0])
        self.version("old", resumes=False)
        self.assertIn("não suporta a retoma", self.plan()["blockers"][0])
        for name, seconds in (("A", 60), ("a", 2), ("a", 3601)):
            with self.assertRaises(au.Refused):
                au.plan(self.place, name, seconds)

    def test_undo_without_previous_inventory(self):
        before = base.tree(self.home)
        au.prepare(self.place, "daily", 60)
        self.save(state(leadership=HELD, operations={"r": op()}))
        out = au.undo(self.place)
        self.assertIn("1 pedidos", out["warnings"][0])
        self.assertIsNone(au.read(self.place))
        self.assertFalse(self.lay.policy.exists())
        kept = [p.name.split("-")[0] for p in sorted(self.place.dir.iterdir())]
        self.assertEqual(kept, ["after", "policy", "undone"])
        left = {n for n in base.tree(self.home) if n not in before}
        self.assertEqual({n for n in left if not n.startswith(".local/state")}, set())
        # Depois de desfazer, volta a ser possível preparar.
        self.assertEqual(self.plan()["blockers"], [])

    def test_undo_restores_the_exact_previous_inventory(self):
        # Como a base do Mac: escrita por uma CLI anterior à reserva do gestor, sem `leadership`.
        old = state(machines={"m": {"phase": "cleanup_pending"}}, generations={"m": 1}, operations={"r": op("blocked", 2)})
        del old["leadership"]
        raw = self.save(old)
        self.assertEqual(self.plan()["blockers"], [])
        au.prepare(self.place, "daily", 60)
        self.save(old | {"leadership": HELD, "heartbeat": "2026-12-25T00:00:00Z", "operations": old["operations"] | {"new": op()}})
        au.undo(self.place)
        self.assertEqual(au.read(self.place), raw)

    def test_undo_refuses_to_lose_work(self):
        old = state(operations={"r": op("completed", 2)})
        self.save(old)
        au.prepare(self.place, "daily", 60)
        for change, text in (({"operations": {"r": op("completed", 2), "n": op("completed", 3)}}, "operação n"),
                             ({"operations": {"r": op("completed", 2), "n": op("blocked", 0, pending={"id": "x"})}}, "operação n"),
                             ({"operations": {}}, "operação r em falta"), ({"operations": {"r": op("cancelled", 2)}}, "operação r"),
                             ({"machines": {"m": {}}}, "machines"), ({"jobs": {"j": {}}}, "jobs"), ({"migrations": {"j": {}}}, "migrations")):
            with self.subTest(text):
                raw = self.save(old | {"leadership": HELD} | change)
                with self.assertRaisesRegex(au.Refused, text):
                    au.undo(self.place)
                self.assertEqual(au.read(self.place), raw)
                self.assertTrue(self.lay.policy.exists())

    def test_undo_waits_for_the_service_the_holder_and_the_policy(self):
        au.prepare(self.place, "daily", 60)
        self.lay.dir.mkdir()
        au.fs.write_json(self.lay.journal, {"version": 1})
        self.assertIn("retira primeiro o serviço", au.plan_undo(self.place)[0]["blockers"][0])
        self.lay.journal.unlink()
        self.save(state(leadership=HELD, owner="x", heartbeat=au.fs.now_iso()))
        self.assertIn("gestor titular", au.plan_undo(self.place)[0]["blockers"][0])
        self.save(state(leadership=HELD, owner="x", heartbeat="2020-01-01T00:00:00Z"))
        self.assertEqual(au.plan_undo(self.place)[0]["blockers"], [])
        self.policy(providers={"local": {}})
        self.assertIn("mudou depois da preparação", au.plan_undo(self.place)[0]["blockers"][0])

    def test_a_hand_made_policy_can_be_undone_only_without_work(self):
        with self.assertRaisesRegex(au.Refused, "não define `manager`"):
            au.undo(self.place)
        self.policy(budgetCents=0)
        raw = self.save(state(leadership=HELD, machines={"m": {}}))
        self.assertIn("machines", au.plan_undo(self.place)[0]["blockers"][0])
        self.assertEqual(au.read(self.place), raw)
        self.save(state(leadership=HELD, operations={"r": op()}))
        self.policy(providers={"local": {}})
        self.assertIn("autoriza trabalho", au.plan_undo(self.place)[0]["blockers"][0])
        self.policy(budgetCents=0)
        kept = self.lay.policy.read_bytes()
        au.undo(self.place)
        self.assertIsNone(au.read(self.place))
        self.assertFalse(self.lay.policy.exists())
        self.assertIn(kept, [p.read_bytes() for p in self.place.dir.glob("policy-*.json")])

    def test_an_interrupted_undo_can_be_repeated(self):
        raw = self.save(state(machines={"m": {}}))
        au.prepare(self.place, "daily", 60)
        self.save(state(machines={"m": {}}, leadership=HELD))
        with mock.patch.object(au.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            au.undo(self.place)
        self.assertTrue(self.place.record.exists())
        real = Path.unlink
        with mock.patch.object(Path, "unlink", lambda p, **k: (_ for _ in ()).throw(OSError) if p == self.lay.policy else real(p, **k)):
            with self.assertRaises(OSError):
                au.undo(self.place)
        self.assertEqual((au.read(self.place), self.lay.policy.exists()), (raw, True))
        self.lay.policy.unlink()  # o corte também pode vir depois de retirar a política
        au.undo(self.place)
        self.assertFalse(self.place.record.exists())
        self.assertEqual(au.read(self.place), raw)

    def test_cli_codes(self):
        def run(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
                return au.main(list(args)), out.getvalue()
        self.assertEqual(run("plan")[0], 0)
        self.assertEqual(run("prepare")[0], 0)
        self.assertFalse(self.lay.policy.exists(), "o plano escreveu")
        self.assertEqual(run("undo", "--apply")[0], 2)
        self.assertEqual(run("prepare", "--apply")[0], 0)
        self.assertEqual(run("plan")[0], 3)
        self.assertEqual(run("undo", "--apply")[0], 0)


if __name__ == "__main__":
    unittest.main()
