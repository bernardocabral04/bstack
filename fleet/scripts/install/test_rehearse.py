"""Testes do ensaio de atualização com uma CLI sintética que grava a base no formato do Fleet. Sem rede."""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_fleet_install as base

ROOT = base.ROOT
SCRIPT = base.HERE / "rehearse.py"
spec = importlib.util.spec_from_file_location("rehearse", SCRIPT)
rehearse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rehearse)
fi = rehearse.fi

FLEET = '''#!@PY@ -I
# @TAG@
import hashlib, json, os, sqlite3, subprocess, sys
from pathlib import Path
a = [x for x in sys.argv[1:] if x not in ("--json", "--simulate")]
if a[:2] == ["adapter", "digest"]:
    sys.exit(subprocess.call([sys.executable, "-I", @INSTALLER@, "digest", a[2]]))
mode = "simulation" if "--simulate" in sys.argv else "live"
path = Path(os.environ["HOME"]) / ".local/state/fleet" / mode / "fleet.sqlite"
SCHEMA, READS, LOSES = @SCHEMA@, @READS@, @LOSES@

def load():
    if not path.exists():
        return {"version": 1, "machines": {}, "generations": {}, "operations": {}, "links": {}, "jobs": {}}
    db = sqlite3.connect(path)
    doc = json.loads(bytes(db.execute("SELECT doc FROM state").fetchone()[0]))
    db.close()
    if doc["version"] > READS:
        sys.exit("formato desconhecido")
    return doc

def save(doc):
    os.umask(0o077)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc["version"] = SCHEMA
    raw = json.dumps(doc).encode()
    db = sqlite3.connect(path)
    with db:
        db.execute("PRAGMA application_id = %d" % 0x464C5431)
        db.execute("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY, doc BLOB, sha256 TEXT)")
        db.execute("REPLACE INTO state VALUES (1, ?, ?)", (raw, hashlib.sha256(raw).hexdigest()))
    db.close()

def option(name):
    return a[a.index(name) + 1]

out = {}
if a[0] == "profile":
    out = {"digest": @PROFILE@}
elif a[0] == "route":
    out = {"target": "station"}
elif a[0] in ("create", "destroy", "mesh", "run"):
    doc, rid = load(), option("--request-id")
    if LOSES:
        doc["operations"].pop("create-a", None)
    name = a[1] if a[0] == "destroy" else option("--name") if "--name" in a else "mesh"
    if a[0] == "run":
        doc["jobs"][rid] = {"status": "succeeded", "intent": "i"}
    elif rid not in doc["operations"]:
        doc["operations"][rid] = {"status": "completed", "fingerprint": rid, "action": a[0], "name": name, "generation": 1}
        if a[0] == "create":
            doc["machines"][name], doc["generations"][name] = {"generation": 1}, 1
        doc["machines"].pop(name if a[0] == "destroy" else "", None)
    save(doc)
    out = doc["operations"].get(rid, {})
elif a[0] == "operation":
    out = load()["operations"].get(a[2])
    if out is None:
        sys.exit("not_found")
elif a[0] == "job":
    out = load()["jobs"][a[2]]
elif a[0] == "status":
    doc = load()
    out = {"machines": doc["machines"], "operations": {}}
print(json.dumps({"status": "ok", "data": out}))
'''


class RehearseTests(base.Base):
    def package(self, tag, schema=1, reads=9, loses=False, project=True):
        src, _ = self.source(tag)
        text = FLEET
        for key, value in {"PY": sys.executable, "TAG": tag, "INSTALLER": repr(str(base.SCRIPT)), "PROFILE": repr(base.PROFILE),
                           "SCHEMA": schema, "READS": reads, "LOSES": loses}.items():
            text = text.replace(f"@{key}@", str(value))
        name = "adapters/authority/fleet-authority"
        base.write(src / name, (ROOT / name).read_text(), 0o755)
        if project:
            base.write(src / "adapters/anthropic/fleet_anthropic/project.py", "# sintético\n")
        out = self.out / tag
        out.mkdir()
        path, digest = fi.build_bundle(src, base.write(self.tmp / f"fleet-{tag}", text, 0o755), tag, self.os, self.arch, out)
        return rehearse.side(path, digest)

    def failed(self, report):
        self.assertFalse(report["ok"])
        self.assertTrue(all(s["ok"] for s in report["steps"][:-1]))
        return report["steps"][-1]

    def test_complete_and_isolated(self):
        old, new = self.package("1.0.0"), self.package("2.0.0")
        before = base.tree(self.home)
        env = dict(os.environ, CPA_POOL_KEY="segredo")
        r = subprocess.run([sys.executable, "-IB", str(SCRIPT), "--from", str(old["path"]), "--to", str(new["path"]), "--json"],
                           env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        report = json.loads(r.stdout)
        self.assertEqual((report["ok"], len(report["steps"]), report["warnings"]), (True, 9, []))
        self.assertNotIn(str(self.tmp), r.stdout)
        self.assertNotIn("segredo", r.stdout)
        self.assertEqual(base.tree(self.home), before)

    def test_candidate_that_loses_operations(self):
        step = self.failed(rehearse.rehearse(self.package("1.0.0"), self.package("2.0.0", loses=True)))
        self.assertIn("trabalhar", step["step"])
        self.assertRegex(step["reason"], "operação [0-9a-f]{16} desapareceu")

    def test_state_unreadable_after_rollback(self):
        step = self.failed(rehearse.rehearse(self.package("1.0.0", reads=1), self.package("2.0.0", schema=7)))
        self.assertIn("reverter depois de usar", step["step"])
        self.assertIn("formato desconhecido", step["reason"])

    def test_helper_with_missing_module(self):
        step = self.failed(rehearse.rehearse(self.package("1.0.0"), self.package("2.0.0", project=False)))
        self.assertIn("auxiliares", step["step"])
        self.assertNotIn(str(self.tmp), step["reason"])

    def test_refusals_are_json(self):
        old = self.package("1.0.0")
        for args in (["--from", old["path"], "--to", old["path"]],
                     ["--from", old["path"], "--to", old["path"], "--to-sha256", "0" * 64],
                     ["--from", self.home / "falta.tar.gz", "--to", old["path"]]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), mock.patch.object(rehearse, "rehearse") as run:
                self.assertEqual(rehearse.main([*map(str, args), "--json"]), 2)
            run.assert_not_called()
            self.assertEqual(json.loads(out.getvalue())["kind"], "fleet-refused")
            self.assertNotIn(str(self.home), out.getvalue())


if __name__ == "__main__":
    unittest.main()
