"""Testes offline do condutor de várias máquinas. HOME temporário, CLI sintética e um `ssh` que corre aqui.

python3 -B -m unittest discover -s scripts/install -p test_machines.py -v
"""

import contextlib
import io
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_fleet_install as base
import test_rollout as tr

machines = tr.module("machines", base.HERE / "machines.py")
fi = tr.fi
# A CLI sintética não chega para o ensaio completo, que tem testes próprios. Aqui só interessa o relatório.
REHEARSAL = """
import hashlib, json, sys
a = sys.argv[1:]
o = dict(zip(a, a[1:]))
json.dump({"kind": "fleet-rollout-rehearsal", "ok": %r, "target": %r, "steps": [{"step": "ensaio", "ok": %r, "reason": "avaria"}],
           "from": {"bundleSha256": o["--from-sha256"]}, "to": {"bundleSha256": o["--to-sha256"]}}, open(o["--out"], "w"))
print("ruído da admissão")
"""


class MachinesTests(tr.RolloutBase):
    def setUp(self):
        super().setUp()
        self.agent_home()
        self.target = f"{self.os}-{self.arch}"
        self.old, self.new = self.package("v1"), self.package("v2")
        self.run_rollout("activate", self.old["path"], "--sha256", self.old["sha"], "--apply")
        self.dist = {}
        for name, side in (("old", self.old), ("new", self.new)):
            folder = self.tmp / f"dist-{name}" / self.target
            folder.mkdir(parents=True)
            shutil.copy(side["path"], folder)
            (folder / f"{Path(side['path']).name}.sha256").write_text(f"{side['sha']}  x\n")
            self.dist[name] = str(folder.parent)
        self.reports = self.tmp / "relatorios"
        self.rehearsal(True)
        bins = self.tmp / "bin"
        base.write(bins / "ssh", '#!/bin/sh\nfor a; do :; done\nexec /bin/sh -c "$a"\n', 0o755)
        # O `python3` da máquina é o que corre os programas. Aqui é o do teste.
        os.symlink(sys.executable, bins / "python3")
        os.environ["PATH"] = f"{bins}:{os.environ['PATH']}"
        self.common = ["--home", str(self.home), "--reports", str(self.reports), "--to", self.dist["new"], "--agent-home"]

    run_rollout = tr.RolloutBase.run_cli

    def rehearsal(self, ok):
        path = base.write(self.tmp / "ensaio.py", REHEARSAL % (ok, self.target, ok))
        self.via = ["--via", f"{sys.executable} {path}"]

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        # No Mac Intel só existe o pacote sintético que setUp criou para este ensaio.
        with mock.patch.dict(machines.TARGETS, {"Darwin x86_64": "darwin-amd64"}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = machines.main([*map(str, args), "--json"])
        self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()), err.getvalue()

    def check(self, *hosts, code=0):
        return self.cli("check", *hosts, *self.common, "--from", self.dist["old"], *self.via, code=code)[0]["machines"]

    def stages(self):
        return set(Path("/tmp").glob("fleet-machines-*"))

    def test_unpublished_target_is_refused(self):
        host = machines.Host("box")
        with mock.patch.object(host, "sh", return_value=("Darwin x86_64\n", 0)):
            with self.assertRaisesRegex(machines.Refused, "não há pacote para Darwin x86_64"):
                host.target()

    def test_check_activate_and_rollback_over_ssh(self):
        stages, before = self.stages(), self.tree()
        report = self.check("box=lab")[0]
        self.assertEqual((report["blockers"], report["flags"], report["to"]), ([], ["--agent-home"], self.new["sha"]))
        self.assertEqual((self.reports / "box.json").stat().st_mode & 0o777, 0o600)
        self.cli("activate", "box=lab", *self.common)
        self.assertEqual(self.tree(), before)  # nem a verificação nem o plano alteram o HOME
        done = self.cli("activate", "box=lab", *self.common, "--apply")[0]["machines"][0]
        self.assertEqual((done["applied"], done["diagnosis"]["version"]), (True, "v2"))
        self.cli("rollback", "box=lab", "--home", self.home)
        self.assertNotEqual(self.tree(), before)
        back = self.cli("rollback", "box=lab", "--home", self.home, "--apply")[0]["machines"][0]
        self.assertEqual(back["diagnosis"]["version"], "v1")
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.stages(), stages)

    def test_nothing_changes_until_every_machine_is_ready(self):
        self.check("a")
        before = self.tree()
        self.assertIn("b: sem verificação aprovada", self.cli("activate", "a", "b", *self.common, "--apply", code=2)[1])
        self.assertIn("mudaram", self.cli("activate", "a", *self.common, "--service", "--apply", code=2)[1])
        with mock.patch.object(machines, "tools", return_value={"rollout.py": b"outro"}):
            self.assertIn("mudaram", self.cli("activate", "a", *self.common, "--apply", code=2)[1])
        self.assertEqual(self.tree(), before)

    def test_failed_rehearsal_or_hidden_cli_is_not_approved(self):
        self.rehearsal(False)
        self.assertIn("o ensaio falhou: avaria", self.check("a", code=3)[0]["blockers"])
        self.rehearsal(True)
        base.write(self.home / "antigo/fleet", "#!/bin/sh\n", 0o755)
        (self.home / ".local/bin/fleet").unlink()
        os.environ["PATH"] = f"{self.home}/antigo:{os.environ['PATH']}"
        self.assertTrue(any(b.startswith("PATH: ") for b in self.check("a", code=3)[0]["blockers"]))
        self.cli("activate", "a", *self.common, "--apply", code=2)

    def test_rehearsal_of_an_equal_machine(self):
        self.check("a")
        self.via = ["--via", "false"]  # um ensaio novo falharia
        done = self.check("b", "--rehearsed-on", "a")[0]
        self.assertEqual((done["ok"], done["rehearsedOn"]), (True, "a"))
        path = self.reports / "a.json"
        report = json.loads(path.read_text())
        for change in ({"to": "0" * 64}, {"target": "outro"}, {"rehearsal": {"ok": False, "steps": []}}):
            path.write_text(json.dumps({**report, **change}))
            self.cli("check", "c", *self.common, "--from", self.dist["old"], "--rehearsed-on", "a", code=2)
        self.cli("check", "c", *self.common, "--from", self.dist["old"], "--rehearsed-on", "nada", code=2)

    def test_first_failure_stops_the_next_machine(self):
        self.check("a", "b", "c")
        seen = []

        def activate(host, *_):
            seen.append(host.name)
            if host.name == "b":
                raise machines.Failed("b: avaria")
            return {"machine": host.name, "ok": True}

        with mock.patch.object(machines, "activate", activate):
            err = self.cli("activate", "a", "b", "c", *self.common, "--apply", code=5)[1]
        self.assertEqual(seen, ["a", "b"])
        self.assertIn("já concluídas: a", err)

    def test_lost_connection_is_not_reported_as_failure_to_apply(self):
        base.write(self.tmp / "bin/ssh", "#!/bin/sh\nexit 255\n", 0o755)
        self.assertIn("resultado é desconhecido", self.cli("diagnose", "box=lab", code=5)[1])

    def test_ssh_waiting_for_a_person_says_why(self):
        base.write(self.tmp / "bin/ssh", "#!/bin/sh\necho 'precisa de autorização' >&2\nexec sleep 30\n", 0o755)
        run = machines.subprocess.run
        with mock.patch.object(machines.subprocess, "run", lambda *a, **k: run(*a, **{**k, "timeout": 1})):
            err = self.cli("check", "box=lab", *self.common, "--from", self.dist["old"], code=5)[1]
        self.assertIn("precisa de autorização", err)

    def test_names_and_destinations(self):
        for bad in ("box=-oProxyCommand=x", "../x", "box=", ""):
            with self.subTest(bad), self.assertRaises(machines.Refused):
                machines.Host(bad)
        self.cli("diagnose", "a", "a", code=2)


if __name__ == "__main__":
    unittest.main()
