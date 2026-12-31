"""Testes offline do condutor de várias máquinas. HOME temporário, CLI sintética e um `ssh` que corre aqui.

python3 -B -m unittest discover -s scripts/install -p test_machines.py -v
"""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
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


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        target, digest = "darwin-arm64", "3" * 64
        self.targets = {target: dict.fromkeys(fi.DIGESTS, digest)}
        self.observed = dict(version="v1", role="client", target=target,
                             observedAt="2026-12-29T12:00:00Z", bundleSha256=digest)
        self.args = ["preview", "--json"]
        for flag, version in (("from", "v1"), ("to", "v2")):
            release = dict(format=1, kind="fleet-release", version=version, targets=self.targets)
            self.args.extend(self.input(flag, release))
        self.args.extend(self.input("metadata", dict(format=1, kind="fleet-machine-metadata",
                                                      machines={"station": self.observed})))

    def input(self, flag, value):
        path = self.root / (flag + ".json")
        path.write_text(json.dumps(value))
        return ["--" + flag, str(path), "--" + flag + "-sha256", fi.sha256_file(path)]

    def run_preview(self, code):
        before = base.tree(self.root)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(machines, "Host", side_effect=AssertionError), \
                mock.patch.object(machines.fi, "Layout", side_effect=AssertionError), \
                mock.patch.object(machines.subprocess, "run", side_effect=AssertionError), \
                mock.patch.object(machines.tempfile, "mkdtemp", side_effect=AssertionError), \
                mock.patch.object(machines.fi.sqlite3, "connect", side_effect=AssertionError):
            self.assertEqual(machines.main(self.args), code)
        self.assertEqual(base.tree(self.root), before)
        return json.loads(out.getvalue()) if code == 3 else None

    def test_preview_uses_only_metadata_and_never_approves(self):
        result = self.run_preview(3)
        self.assertEqual(result["kind"], "fleet-machine-preview")
        self.assertFalse(result["ok"] or result["applied"])
        self.assertTrue(result["machines"][0]["sourceMatches"])
        self.assertNotIn("rehearsal", result)
        self.args[-4:] = self.input("metadata", dict(format=1, kind="fleet-machine-metadata",
                                    machines={"old": dict(self.observed, version="v0")}))
        self.assertFalse(self.run_preview(3)["machines"][0]["sourceMatches"])

    def test_preview_rejects_bad_pin_link_unknown_role_or_extra_fields(self):
        saved = self.args[:]
        for i in (5, 9, 13):
            self.args = saved[:]
            self.args[i] = "f"*64
            self.run_preview(2)
        self.args = saved[:]
        link = self.root / "other.json"
        link.symlink_to(self.args[3])
        self.args[3] = str(link)
        self.run_preview(2)
        self.args = saved[:]
        for change in (dict(role="foreign"), dict(target="missing"), dict(path="/outside"),
                       dict(version=True), dict(observedAt="2026-02-31T12:00:00Z")):
            self.args[-4:] = self.input("metadata", dict(format=1, kind="fleet-machine-metadata",
                                        machines={"old": dict(self.observed, **change)}))
            self.run_preview(2)


class MachinesTests(tr.RolloutBase):
    def database(self, role="client", generation=1, running=False):
        self.live = self.home / ".local/state/fleet/live/fleet.sqlite"
        self.live.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.backup = self.home / "saved" / "fleet.sqlite"
        self.backup.parent.mkdir(mode=0o700, exist_ok=True)
        data = dict(version=1, simulated=False, operations={}, heartbeat="0001-01-01T00:00:00Z",
                    generations={"lab": generation}, machines={}, links={})
        if role == "manager":
            data["leadership"] = dict(id="station", epoch=1, pulse=1, role="")
            if running:
                data["leadership"]["role"] = "primary"
                data.update(owner="a"*24, heartbeat="2025-01-01T00:00:00Z")
            self.policy(self.layout(), {"version": 1, "manager": {"id": "station"}})
        raw = json.dumps(data, separators=(",", ":")).encode()
        with closing(sqlite3.connect(self.live)) as db, db:
            if not db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]:
                db.executescript("PRAGMA application_id=0x464C5431;PRAGMA user_version=1;"
                                 "CREATE TABLE state(id INTEGER PRIMARY KEY CHECK (id = 1), doc BLOB NOT NULL, sha256 TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO state VALUES(1,?,?)", (raw, fi.sha256_bytes(raw)))
        self.live.chmod(0o600)
        if not self.backup.exists():
            shutil.copy(self.live, self.backup)

    def state(self, name="box", role="client", purpose="activate", code=0):
        result = self.cli("reference", name, "--for", purpose, "--state-copy", self.backup,
                          "--state-sha256", fi.sha256_file(self.backup),
                          *(["--state-client"] if role == "client" else []), code=code)[0]
        if not code:
            return ["--state-ref", result["reference"]]

    def test_state_reference_keeps_database_local_and_requires_fresh_rollback(self):
        self.database()
        ref = self.state()
        saved = fi.sha256_file(self.live)
        calls = []
        stage = machines.Host.stage

        @contextlib.contextmanager
        def guarded(host, files):
            self.assertTrue(set(files) <= set(machines.TOOLS) | {"old.tar.gz", "new.tar.gz", "rehearsal.json"})
            self.assertTrue(all(b"SQLite format 3\x00" not in data for data in files.values()))
            calls.append(set(files))
            with stage(host, files) as folder:
                yield folder

        with mock.patch.object(machines.Host, "stage", guarded):
            report = self.check("box=lab", *ref)[0]
            self.assertEqual((report["plan"]["stateComparison"], report["plan"]["stateGuard"]), ("exact", "client"))
            self.assertNotIn(ref[1].split("=")[1], json.dumps(report))
            self.assertNotIn(str(self.backup), json.dumps(report))
            self.cli("activate", "box=lab", *self.common, code=2)
            self.cli("activate", "box=other", *self.common, *ref, code=2)
            self.cli("activate", "box=lab", *self.common, *ref, "--apply")
            after = self.tree()
            for wrong in ([], ref):
                self.cli("rollback", "box=lab", "--home", self.home, *wrong, "--apply", code=5)
                self.assertEqual(self.tree(), after)
            back = self.state(purpose="rollback")
            marker = self.home / ".local/state/fleet/pool-receipts" / ("a"*64)
            marker.mkdir(parents=True)
            before = self.tree()
            plan = self.cli("rollback", "box=lab", "--home", self.home, *back, code=3)[0]["machines"][0]
            self.assertIn("recibo", " ".join(plan["blockers"]))
            self.cli("rollback", "box=lab", "--home", self.home, *back, "--apply", code=5)
            self.assertEqual(self.tree(), before)
            marker.rmdir()
            result = self.cli("rollback", "box=lab", "--home", self.home, *back, "--apply")[0]["machines"][0]
        self.assertTrue(calls and result["applied"])
        self.assertEqual(result["diagnosis"]["version"], "v1")
        self.assertEqual(saved, fi.sha256_file(self.live))

    def test_state_reference_cannot_change_machine_role_or_purpose(self):
        self.database()
        ref = self.state()[1]
        before = self.tree()
        role = ref.replace("=client:", "=manager:")
        other = self.state("peer")[1].replace("peer=", "box=")
        for bad in (role, other, self.state(purpose="rollback")[1]):
            self.check("box=lab", "--state-ref", bad, code=5)
        for args in (["--state-ref", ref, "--state-ref", ref], ["--state-ref", ref.replace("box=", "unknown=")]):
            self.check("box=lab", *args, code=2)
        self.assertEqual(before, self.tree())
        self.state(role="manager", code=2)
        self.policy(self.layout(), {"version": 1, "manager": {"id": "station"}})
        self.state(code=2)

    def test_state_reference_rechecks_files_and_current_data_before_activation(self):
        self.database()
        ref = self.state()
        self.check("box=lab", *ref)
        self.database(generation=2)
        before = self.tree()
        self.cli("activate", "box=lab", *self.common, *ref, "--apply", code=5)
        self.assertEqual(before, self.tree())
        self.state(code=2)
        self.check("box=lab", code=5)

    def test_same_bytes_in_another_file_after_plan_stop_both_operations(self):
        self.database()
        lock = tr.rollout.Machine.lock

        @contextlib.contextmanager
        def replaced(machine):
            with lock(machine):
                other = self.backup.with_suffix(".replacement")
                shutil.copy(self.backup, other)
                other.replace(self.backup)
                yield

        for cmd in ("activate", "rollback"):
            target = [self.new["path"], "--sha256", self.new["sha"]] if cmd == "activate" else []
            args = [cmd, *target, "--machine", "box", "--state-ref", self.state(purpose=cmd)[1].split("=")[1], "--apply"]
            before = self.tree()
            with mock.patch.object(tr.rollout.Machine, "lock", replaced):
                result = self.run_rollout(*args, code=2)
            self.assertIn("referência", result["reason"])
            self.assertEqual(self.tree(), before)
            args[-2] = self.state(purpose=cmd)[1].split("=")[1]
            self.assertTrue(self.run_rollout(*args)["applied"])

    def test_state_reference_requires_stopped_manager(self):
        self.database("manager", running=True)
        self.state(role="manager", code=2)
        self.backup.unlink()
        self.database("manager")
        ref = self.state(role="manager")
        self.state(role="client", code=2)
        report = self.check("box=lab", *ref)[0]
        self.assertEqual(report["plan"]["stateGuard"], "manager")
        self.assertEqual(report["plan"]["stateComparison"], "exact")
        self.cli("activate", "box=lab", *self.common, *ref, "--apply")
        back = self.state(role="manager", purpose="rollback")
        self.cli("rollback", "box=lab", "--home", self.home, *back, "--apply")

    def test_preview_and_report_for_another_machine_cannot_authorise(self):
        report = self.check("box=lab")[0]
        path = self.reports / "box.json"
        for change in (dict(kind="fleet-machine-preview"), dict(machine="peer"), dict(destination="0"*64)):
            path.write_text(json.dumps({**report, **change}))
            before = self.tree()
            self.cli("activate", "box=lab", *self.common, "--apply", code=2)
            self.assertEqual(before, self.tree())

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

    def test_unpublished_target_is_refused(self):
        host = machines.Host("box")
        with mock.patch.object(host, "sh", return_value=("Darwin x86_64\n", 0)):
            with self.assertRaisesRegex(machines.Refused, "não há pacote para Darwin x86_64"):
                host.target()

    def test_check_activate_and_rollback_over_ssh(self):
        # Outra suite pode criar e retirar as suas próprias pastas em /tmp.
        # Observa apenas os diretórios entregues a este cliente pelo condutor.
        stage = machines.Host.stage
        folders = []

        @contextlib.contextmanager
        def observed(host, files):
            with stage(host, files) as folder:
                self.assertTrue(Path(folder).is_dir())
                folders.append(folder)
                yield folder
            self.assertFalse(os.path.lexists(folder), folder)

        patcher = mock.patch.object(machines.Host, "stage", observed)
        patcher.start()
        self.addCleanup(patcher.stop)
        before = self.tree()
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
        self.assertGreaterEqual(len(folders), 5)  # check e os planos e aplicações nos dois sentidos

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

    def test_last_blocked_plan_stops_every_machine_before_apply(self):
        self.check("a", "b")
        for cmd in ("activate", "rollback"):
            seen = []

            def change(host, options, _):
                self.assertFalse(options.apply)
                seen.append(host.name)
                return {"ok": host.name == "a"}

            flags = self.common if cmd == "activate" else ["--home", self.home]
            with mock.patch.object(machines, cmd, change):
                err = self.cli(cmd, "a", "b", *flags, "--apply", code=2)[1]
            self.assertEqual(seen, ["a", "b"])
            self.assertIn("b: o plano atual está bloqueado", err)

    def test_first_failure_stops_the_next_machine(self):
        self.check("a", "b", "c")
        seen = []

        def activate(host, options, _):
            if not options.apply:
                return {"ok": True}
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
