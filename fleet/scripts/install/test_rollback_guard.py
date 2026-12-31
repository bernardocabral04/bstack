"""Mudança de versão com operações Ardia por terminar. HOME temporário, pacotes e operações inventados.

python3 -IB scripts/install/test_rollback_guard.py
"""

from contextlib import closing, redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet_install as installing  # noqa: E402
from test_fleet_install import ROOT, fi, tree, write  # noqa: E402

OPEN = "operações Ardia por terminar"
UNKNOWN = "não consegui confirmar se há operações Ardia"
PRIVATE = "pedido-privado"


class Guard(installing.Base):
    """Duas versões com o mesmo formato, como a RC148.1 e a RC149.1."""

    def setUp(self):
        super().setUp()
        self.lay = self.layout()
        self.db = self.home / ".local/state/fleet/live/fleet.sqlite"
        # Os testes do instalador já executam os pacotes. Aqui só interessa a decisão.
        self.enterContext(mock.patch.object(fi, "smoke"))
        self.old, self.new = self.bundle("148"), self.bundle("149")

    def source(self, tag, optional=True):
        src, fleet = super().source(tag, optional)
        write(src / "adapters/openai/fleet-openai-ardia", f"#!/bin/sh\n# {tag}\n", 0o755)
        return src, fleet

    def folder(self, tag):
        return self.lay.versions / f"{tag}-{self.os}-{self.arch}"

    def approval(self, tag, **changes):
        exe = self.folder(tag) / "adapters/openai/fleet-openai-ardia"
        driver = dict(path=str(exe), sha256=fi.adapter_digest(exe), mode="automatic", limit=1, costCents=0,
                      supports=["tool:git", "t3", "git-roundtrip-v1", "ardia-owner-v1"])
        pool = dict(profile="openai-task", file=str(self.home / "pilot.yaml"), provision="openai", commands=[["git-roundtrip-v1"]])
        return dict(dict(version=1, budgetCents=0, providers=dict(openai=driver),
                         profiles={"openai-task": "sha256:" + "d" * 64}, cloudPool=pool), **changes)

    def approve(self, tag):
        doc = self.approval(tag)
        return self.policy(self.lay, doc), fi.ardia_policy(doc)

    def both(self, **options):
        for pack in (self.old, self.new):
            fi.apply_install(self.lay, *pack, options)

    def base(self, *operations, raw=None, digest=None):
        """Escrita pelo programa que a CLI usa, para a base ter a forma real."""
        doc = dict(version=18, simulated=False, machines={}, generations={}, links={}, heartbeat="0001-01-01T00:00:00Z",
                   operations={f"{PRIVATE}-{i}": op for i, op in enumerate(operations)})
        raw = json.dumps(doc).encode() if raw is None else raw
        self.db.parent.mkdir(parents=True, exist_ok=True)
        self.db.unlink(missing_ok=True)
        subprocess.run([sys.executable, "-IB", ROOT / "internal/store/helper.py", "update", self.db, "1", "2"],
                       input=b"W" + (2).to_bytes(8, "big") + b"{}", check=True, capture_output=True, timeout=10)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE state SET doc = ?, sha256 = ?", (raw, digest or hashlib.sha256(raw).hexdigest()))

    def op(self, status="uncertain", bound="a" * 64, step="step-" + "1" * 64, **fields):
        out = dict(requestId=PRIVATE, action="create", provider="openai", name="maquina-privada", status=status, stage="create",
                   reason="create_unconfirmed", fingerprint="f" * 64)
        if bound:
            out["ardiaPolicy"] = bound
        if step:
            out["pending"] = dict(requestId=step, action="create")
        return dict(out, **fields)

    def silent(self, text):
        for private in (PRIVATE, "maquina-privada", "a" * 64, "1" * 64, str(self.db), "journal"):
            self.assertNotIn(private, text)

    def denied(self, reason, action, *args, **options):
        """Recusa sem mudar um byte."""
        before = tree(self.home)
        with self.assertRaisesRegex(fi.Refused, reason) as caught:
            action(self.lay, *args, **options)
        self.assertEqual(tree(self.home), before)
        self.only(reason, str(caught.exception).split("; "))

    def only(self, reason, messages):
        """Uma só mensagem desta proteção, sem dados privados. As recusas mais antigas podem mostrar o caminho da base."""
        found, = [m for m in messages if re.search(reason, m)]
        self.silent(found)

    def stays(self, reason):
        self.only(reason, fi.plan_rollback(self.lay)[0]["blockers"])
        for force in (False, True):
            self.denied(reason, fi.apply_rollback, force=force)


class RollbackTests(Guard):
    def test_archive_waits_for_release_without_keeping_the_adapter(self):
        self.both()
        archived = self.op("blocked", action="destroy", stage="cleanup_pending", reason="archived", step=None)
        for reason in ("archived", "archive_manual"):
            self.base(dict(archived, reason=reason))
            self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [])
        for change in (dict(stage="destroy"), dict(action="create"), dict(status="uncertain"),
                       dict(reason="archive_unconfirmed"), dict(pending={"requestId": "archive-" + "c" * 64})):
            with self.subTest(change=change):
                self.base(dict(archived, **change))
                self.stays(OPEN)

    def test_keep_the_approved_version_until_the_archive_is_requested(self):
        self.both()
        create = self.op("completed", step=None, generation=2, jobId="job")
        machine = dict(generation=2, phase="task_verified")
        success = dict(status="succeeded", reason="task_verified", receiptId="e" * 64)
        failed = dict(status="failed", reason="task_unverified")
        refused = dict(failed, revisionCheck=dict(state="tree_mismatch"), receiptId="9" * 64)

        def place(op, job=None, current=machine):
            doc = dict(version=18, operations={PRIVATE: op}, machines={op["name"]: current} if current else {})
            if job is not None:
                doc["jobs"] = {"job": dict(job, intent="7" * 64)}
            self.base(raw=json.dumps(doc).encode())

        check = dict(create, task={"operation": "git-revision-v1"})
        for op, job in ((create, None), (create, success), (check, None), (check, refused),
                        (check, dict(success, revisionCheck=dict(state="verified")))):
            with self.subTest(job=job):
                place(op, job)
                self.stays(r"closing 1")
                self.denied(OPEN, fi.apply_install, *self.old, {})
        for op, job, m in ((create, None, None), (create, success, dict(machine, generation=3)),
                           (create, success, dict(machine, phase="cleanup_pending")), (create, failed, machine),
                           (create, dict(success, receiptId=""), machine), (check, failed, machine)):
            with self.subTest(job=job, machine=m):
                place(op, job, m)
                self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [])

    def test_same_policy_does_not_identify_the_binary_that_started_the_turn(self):
        fi.apply_install(self.lay, *self.old, {})
        _, bound = self.approve("148")
        fi.apply_install(self.lay, *self.new, {})
        self.base(self.op(bound=bound))
        self.stays(OPEN)
        self.denied(OPEN, fi.apply_install, *self.old, {})

    def test_terminal_archive_is_never_reissued(self):
        self.both()
        create = self.op("completed", step=None, generation=2, jobId="job")
        key = "release-" + hashlib.sha256(b'"job"').hexdigest()
        stop = self.op("cancelled", action="destroy", reason="operator_cancelled", step=None, generation=2)
        for op, refused in [(stop, False), (dict(stop, status="queued"), True), (dict(stop, generation=1), True),
                            (dict(stop, name="other"), True), (dict(stop, action="create"), True)]:
            with self.subTest(op=op):
                doc = dict(version=18, machines={create["name"]: dict(generation=2, phase="task_verified")},
                           jobs={"job": dict(status="succeeded", reason="task_verified", intent="b"*64, receiptId="e"*64)},
                           operations={PRIVATE: create, key: op})
                self.base(raw=json.dumps(doc).encode())
                if refused:
                    self.stays(OPEN)
                else:
                    self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [])

    def test_changed_backup_blocks_force_even_after_a_turn(self):
        fi.apply_install(self.lay, *self.old, {})
        self.approve("148")
        fi.apply_install(self.lay, *self.new, {"pin_policy": True})
        tx = fi.load_tx(self.lay, self.lay.load_state()["stack"][-1])
        backup, = [Path(e["backup"]) for e in tx["steps"] if e["kind"] == "file"]
        backup.write_bytes(backup.read_bytes() + b"\n")
        self.stays("cópia de segurança da instalação mudou")

    def test_every_open_operation_keeps_its_version(self):
        self.both()
        _, bound = self.approve("149")
        self.policy(self.lay, dict(version=1))  # Sem pins não há outro bloqueio.
        for op in (self.op("queued", step=None), self.op("running"), self.op("blocked", step=None), self.op(bound=bound),
                   self.op(stage="bootstrap", reason="turn_unfinished", step="ardia-" + "1" * 64),
                   self.op(reason="identity_mismatch"),
                   self.op(action="destroy", stage="destroy", step="archive-" + "1" * 64),
                   # Uma ponte anterior a `ardiaPolicy`.
                   self.op(bound=None, stage="bootstrap", step="ardia-" + "1" * 64)):
            with self.subTest(status=op["status"], reason=op["reason"], pending=op.get("pending")):
                self.base(self.op("completed", step=None), op)
                self.stays(rf"{OPEN} \({op['status']} 1\)")
        self.base(self.op(), self.op("running"), self.op())
        self.stays(r"\(running 1, uncertain 2\)")
        self.base(self.op("completed", step=None))
        fi.apply_rollback(self.lay)
        self.assertEqual(fi.read_link(self.lay.current), str(self.folder("148")))

    def test_previous_policy_does_not_adopt_a_later_operation(self):
        fi.apply_install(self.lay, *self.old, {})
        self.approve("148")
        fi.apply_install(self.lay, *self.new, {"pin_policy": True})
        self.base(self.op(bound=fi.ardia_policy(json.loads(self.lay.policy.read_bytes()))))
        self.stays(OPEN)

    def test_uninstall_and_changes_that_keep_the_version(self):
        fi.apply_install(self.lay, *self.new, {})
        self.base(self.op())
        self.stays(OPEN)  # Também a última versão, com --force.
        fi.apply_install(self.lay, *self.new, {"launcher": True, "agent_home": True})
        self.assertTrue(self.lay.launcher.is_symlink())
        fi.apply_rollback(self.lay)
        self.assertFalse(os.path.lexists(self.lay.launcher))
        self.assertEqual(fi.read_link(self.lay.current), str(self.folder("149")))

    def test_other_operations_do_not_block(self):
        self.both()
        for i, operations in enumerate((None, (), (self.op("completed", step=None), self.op("failed", step=None), self.op("cancelled", step=None)),
                                        (self.op(bound=None), self.op("running", bound=None, provider="anthropic")),
                                        (dict(status="queued", action="health", fingerprint="f"),))):
            with self.subTest(operations=operations):
                if operations is not None:
                    self.base(*operations)
                self.assertEqual(fi.plan_rollback(self.lay)[0]["blockers"], [])
                fi.apply_rollback(self.lay, force=bool(i % 2))
                fi.apply_install(self.lay, *self.new, {})
        old = json.dumps(dict(version=1, simulated=False, machines={}, jobs={})).encode()
        self.base(raw=old)  # Sem o mapa de operações.
        fi.apply_rollback(self.lay)

    def test_whatever_cannot_be_read_blocks(self):
        self.both()
        good = json.dumps(dict(version=18, operations={PRIVATE: self.op("completed", step=None)})).encode()

        def doc(op):
            return json.dumps(dict(version=18, operations={PRIVATE: op})).encode()
        for name, args in dict(
                digest=dict(raw=good, digest="0" * 64), json=dict(raw=b"{"), top=dict(raw=b"[]"),
                repeated=dict(raw=b'{"version":18,"operations":{},"operations":{}}'),
                operations=dict(raw=b'{"version":18,"operations":[1]}'), operation=dict(raw=doc(None)),
                state=dict(raw=doc(self.op("waiting"))), missing=dict(raw=doc(dict(ardiaPolicy="a" * 64))),
                policy=dict(raw=doc(self.op(bound=7))), null=dict(raw=doc(self.op("completed", ardiaPolicy=None))),
                pending=dict(raw=doc(self.op(bound=None, pending="ardia-")))).items():
            with self.subTest(case=name):
                self.base(**args)
                self.assertEqual(fi.ardia_blockers(self.lay, None, None), [UNKNOWN + " por terminar"])
                with self.assertRaises(fi.Refused):
                    fi.apply_rollback(self.lay, force=True)
                self.assertEqual(fi.read_link(self.lay.current), str(self.folder("149")))
        self.base()
        for change in ("rows", "application", "mode", "garbage"):
            with self.subTest(case=change):
                self.base()
                if change == "mode":
                    self.db.chmod(0o644)
                elif change == "garbage":
                    self.db.write_bytes(b"x" * 4096)
                else:
                    with closing(sqlite3.connect(self.db)) as db, db:
                        db.execute("DELETE FROM state" if change == "rows" else "PRAGMA application_id = 7")
                self.stays(UNKNOWN)

    def test_a_forced_uninstall_also_needs_a_readable_base(self):
        fi.apply_install(self.lay, *self.new, {})
        self.base(raw=b"{")
        self.stays(UNKNOWN)

    def test_force_does_not_leave_a_policy_pinning_what_it_deletes(self):
        self.both()
        raw, _ = self.approve("149")
        for force in (False, True):
            self.denied("continua a fixar 1", fi.apply_rollback, force=force)
        self.approve("148")
        fi.apply_rollback(self.lay)
        # Sem outra versão ativa, --force continua a servir para desinstalar.
        self.denied("continua a fixar 1", fi.apply_rollback)
        fi.apply_rollback(self.lay, force=True)
        self.assertFalse(self.folder("148").exists())

    def test_cli_answers(self):
        self.both()
        self.base(self.op())
        before = tree(self.home)
        for args, code in ((("rollback", "--json"), 3), (("rollback", "--apply"), 2), (("rollback", "--apply", "--force"), 2)):
            r = self.cli(*args)
            self.assertEqual(r.returncode, code, r.stderr)
            self.assertIn(OPEN, r.stdout + r.stderr)
            self.silent(r.stdout + r.stderr)
        self.assertEqual(tree(self.home), before)


class SwitchTests(Guard):
    def test_install_does_not_leave_the_version(self):
        fi.apply_install(self.lay, *self.new, {})
        raw, bound = self.approve("149")
        self.base(self.op(bound=bound))
        for pack in (self.old, self.bundle("150")):
            for options in ({}, {"pin_policy": True}):
                self.assertIn(OPEN, " ".join(fi.plan_install(self.lay, *pack, options)[0]["blockers"]))
                self.denied(OPEN, fi.apply_install, *pack, options)
        # A mesma versão pode ganhar o lançador. Reescrever a política não.
        fi.apply_install(self.lay, *self.new, {"launcher": True, "pin_policy": True})
        self.assertEqual(self.lay.policy.read_bytes(), raw)
        other = self.approval("149")
        other["providers"]["openai"]["sha256"] = "0" * 64
        self.policy(self.lay, other)
        self.denied(OPEN, fi.apply_install, *self.new, {"pin_policy": True})

    def test_unconfirmed_base_stops_a_switch(self):
        fi.apply_install(self.lay, *self.new, {})
        self.base(raw=json.dumps(dict(version=18, operations={PRIVATE: self.op("waiting")})).encode())
        with self.assertRaisesRegex(fi.Refused, UNKNOWN):
            fi.apply_install(self.lay, *self.old, {})

    def test_return_after_an_upgrade_by_an_earlier_installer(self):
        fi.apply_install(self.lay, *self.old, {})
        raw, bound = self.approve("148")
        self.base(self.op(bound=bound))
        with mock.patch.object(fi, "install_ardia", return_value=[]):
            fi.apply_install(self.lay, *self.new, {"pin_policy": True})
        later = fi.ardia_policy(json.loads(self.lay.policy.read_bytes()))
        self.assertNotEqual(later, bound)
        self.base(self.op(bound=bound), self.op(bound=later))  # Uma de cada versão: nenhuma troca serve às duas.
        self.stays(OPEN)
        self.base(self.op(bound=bound))
        module = self.folder("148") / "adapters/openai/fleet_openai/core.py"
        module.chmod(0o600)
        content = module.read_bytes()
        module.write_bytes(b"# outro\n")
        self.stays(OPEN)  # O adaptador aprovado já não é aquele.
        module.write_bytes(content)
        tx = fi.load_tx(self.lay, self.lay.load_state()["stack"][-1])
        backup, = [Path(e["backup"]) for e in tx["steps"] if e["kind"] == "file"]
        backup.write_bytes(raw + b"\n")  # Mesmo resumo do adaptador, bytes diferentes no regresso.
        self.stays(OPEN)
        backup.write_bytes(raw)
        fi.apply_rollback(self.lay)
        self.assertEqual((fi.read_link(self.lay.current), self.lay.policy.read_bytes()), (str(self.folder("148")), raw))

    def test_return_after_a_rollback_by_an_earlier_installer(self):
        self.both()
        raw, bound = self.approve("149")
        self.policy(self.lay, dict(version=1))
        with mock.patch.object(fi, "ardia_blockers", return_value=[]):
            fi.apply_rollback(self.lay)
        self.base(self.op(bound=bound))
        self.denied(OPEN, fi.apply_install, *self.new, {})
        self.lay.policy.write_bytes(raw)
        self.denied(OPEN, fi.apply_install, *self.bundle("150"), {})
        tx = next(p for p in self.lay.tx.glob("*/journal.json") if json.loads(p.read_bytes())["status"] == "reverted")
        original = tx.read_bytes()
        tx.write_bytes(json.dumps(dict(json.loads(original), bundleSha256="e"*64)).encode())
        self.denied(OPEN, fi.apply_install, *self.new, {})
        tx.write_bytes(original)
        fi.apply_install(self.lay, *self.new, {})
        self.assertEqual((fi.read_link(self.lay.current), self.lay.policy.read_bytes()), (str(self.folder("149")), raw))
        self.stays(OPEN)

    def test_interrupted_installation(self):
        fi.apply_install(self.lay, *self.old, {})
        self.approve("148")

        def crash(when):
            def stop(step):
                if step.startswith(when):
                    raise SystemExit
            with mock.patch.object(fi, "checkpoint", stop), mock.patch.object(fi, "revert"), self.assertRaises(SystemExit):
                fi.apply_install(self.lay, *self.new, {})
        crash("version:")
        self.base(self.op("running"))
        self.stays(OPEN)
        self.base(self.op())
        self.approve("149")
        self.denied("continua a fixar 1", fi.apply_rollback, force=True)
        self.approve("148")
        fi.apply_rollback(self.lay)  # A versão extraída nunca esteve ativa.
        self.assertFalse(self.folder("149").exists())
        self.base()
        crash("link:")
        self.base(self.op())
        self.stays(OPEN)  # Esta já esteve.

    def test_resume_rollback_after_current_was_restored(self):
        self.both()
        real = fi.undo

        def stop(layout, entry, *args):
            if entry["kind"] == "version":
                raise SystemExit
            return real(layout, entry, *args)
        with mock.patch.object(fi, "undo", stop), self.assertRaises(SystemExit):
            fi.apply_rollback(self.lay)
        self.assertEqual(fi.read_link(self.lay.current), str(self.folder("148")))
        _, bound = self.approve("148")
        self.base(self.op("running", bound=bound))
        self.stays(OPEN)
        self.base(self.op(bound=bound))
        fi.apply_rollback(self.lay)
        self.assertFalse(self.folder("149").exists())

    def test_recover_exact_extraction_after_a_cut_at_rename(self):
        fi.apply_install(self.lay, *self.old, {})
        rename = os.rename

        def stop(src, dst):
            rename(src, dst)
            if Path(dst) == self.folder("149"):
                raise SystemExit
        err = io.StringIO()
        with mock.patch.object(os, "rename", stop), mock.patch.object(fi, "revert"), redirect_stderr(err), self.assertRaises(SystemExit):
            fi.apply_install(self.lay, *self.new, {})
        self.assertEqual(err.getvalue(), "falha durante a aplicação: . A reverter.\n")
        target = self.folder("149")
        moved = self.tmp / "real"
        target.rename(moved)
        target.mkdir()
        self.denied("pasta extraída", fi.apply_rollback, force=True)
        target.rmdir()
        moved.rename(target)
        extra = target / "__pycache__"
        extra.mkdir()
        note = extra / "added-after-interruption"
        note.write_text("keep this")
        self.denied("pasta extraída", fi.apply_rollback, force=True)
        self.assertEqual(note.read_text(), "keep this")
        note.unlink()
        extra.rmdir()
        fi.apply_rollback(self.lay)
        self.assertFalse(target.exists())
        fi.apply_install(self.lay, *self.new, {})


class FenceTests(Guard):
    def test_reservation_started_between_rollback_plan_and_fence(self):
        with mock.patch.object(fi, "STATE_SCHEMA", 18):
            pack = self.bundle("previous")
            fi.apply_install(self.lay, *pack, {})
        fi.apply_install(self.lay, *self.new, {})
        self.base()
        fence = fi.base_fence

        def reserve(lay, handover):
            self.base(raw=json.dumps(dict(version=19, operations={})).encode())
            return fence(lay, handover)

        for force in (False, True):
            self.base()
            with mock.patch.object(fi, "base_fence", reserve), self.assertRaisesRegex(fi.Refused, "formato 18"):
                fi.apply_rollback(self.lay, force=force)
            self.assertEqual(fi.read_link(self.lay.current), str(self.folder("149")))

    def test_schema_changed_between_extraction_and_activation(self):
        fi.apply_install(self.lay, *self.old, {})
        self.base()

        def advance(step):
            if step.startswith("version:"):
                self.base(raw=json.dumps(dict(version=fi.STATE_SCHEMA + 1, operations={})).encode())
        err = io.StringIO()
        with mock.patch.object(fi, "checkpoint", advance), redirect_stderr(err), self.assertRaisesRegex(fi.Refused, f"formato {fi.STATE_SCHEMA}"):
            fi.apply_install(self.lay, *self.new, {})
        self.assertIn(f"tem o formato {fi.STATE_SCHEMA + 1}", err.getvalue())
        self.assertEqual(fi.read_link(self.lay.current), str(self.folder("148")))
        self.assertFalse(self.folder("149").exists())

    def busy(self):
        with closing(sqlite3.connect(self.db, timeout=0, isolation_level=None)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                return False
            except sqlite3.OperationalError:
                return True

    def test_operation_recorded_after_the_plan(self):
        fi.apply_install(self.lay, *self.old, {})
        self.base()
        before = tree(self.lay.versions)

        def begin(step):
            if step.startswith("version:"):
                self.base(self.op())
        with mock.patch.object(fi, "checkpoint", begin), self.assertRaisesRegex(fi.Refused, OPEN):
            fi.apply_install(self.lay, *self.new, {})
        self.assertEqual((tree(self.lay.versions), fi.read_link(self.lay.current)), (before, str(self.folder("148"))))
        self.assertFalse(self.lay.hold.exists())
        self.assertEqual(len(self.lay.load_state()["stack"]), 1)
        self.base()
        fi.apply_install(self.lay, *self.new, {})
        real = fi.plan_rollback

        def late(*args, **options):
            plan = real(*args, **options)
            self.base(self.op())
            return plan
        for force in (False, True):
            self.base()
            with mock.patch.object(fi, "plan_rollback", late), self.assertRaisesRegex(fi.Refused, OPEN):
                fi.apply_rollback(self.lay, force=force)
            self.assertTrue(self.folder("149").exists())
            self.assertFalse(self.busy())

    def test_the_base_is_reserved_only_during_the_switch(self):
        fi.apply_install(self.lay, *self.old, {})
        self.base()
        raw, seen = self.db.read_bytes(), []

        def look(step):
            seen.append((step.split(":")[0], self.busy()))
        with mock.patch.object(fi, "checkpoint", look):
            fi.apply_install(self.lay, *self.new, {})
        self.assertEqual(seen, [("version", False), ("link", True)])
        self.assertFalse(self.busy())
        real = fi.undo

        def undo(layout, entry, *args):
            real(layout, entry, *args)
            look("undo:")
        with mock.patch.object(fi, "undo", undo):
            fi.apply_rollback(self.lay)
        self.assertEqual(seen[2:], [("undo", True)] * 2)
        self.assertEqual((self.busy(), self.db.read_bytes()), (False, raw))

    def test_the_reservation_covers_the_automatic_reversal(self):
        fi.apply_install(self.lay, *self.old, {})
        self.base()
        seen, real = [], fi.revert

        def revert(*args):
            seen.append(self.busy())
            real(*args)

        def fail(step):
            if step.startswith("link:"):
                raise RuntimeError("falha sintética")
        with mock.patch.object(fi, "revert", revert), mock.patch.object(fi, "checkpoint", fail), self.assertRaises(RuntimeError):
            fi.apply_install(self.lay, *self.new, {})
        self.assertEqual((seen, self.busy(), fi.read_link(self.lay.current)), ([True], False, str(self.folder("148"))))

    def test_a_busy_base_changes_nothing(self):
        self.both()
        self.base()
        third = self.bundle("150")
        with mock.patch.object(fi, "BASE_WAIT", 0), closing(sqlite3.connect(self.db, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            for force in (False, True):
                with self.assertRaisesRegex(fi.Refused, "reservar a base"):
                    fi.apply_rollback(self.lay, force=force)
            with self.assertRaisesRegex(fi.Refused, "reservar a base"):
                fi.apply_install(self.lay, *third, {})
            # A transferência protegida já tem a reserva: uma segunda ficaria à espera de si própria.
            with fi.base_fence(self.lay, ("cópia", "resumo")):
                self.assertEqual(fi.ardia_pending(self.lay), [])
        self.assertEqual(fi.read_link(self.lay.current), str(self.folder("149")))
        self.assertFalse(self.folder("150").exists() or self.lay.hold.exists())


class PolicyTests(unittest.TestCase):
    GRANT = dict(tree="4" * 40, revision="3" * 40, profileSha256="sha256:" + "d" * 64, project="lab", operation="git-revision-v1")

    def doc(self, **pool):
        return dict(version=1, budgetCents=0, profiles={"openai-task": "sha256:" + "d" * 64},
                    providers=dict(openai=dict(supports=["t3"], costCents=0, limit=1, mode="automatic", sha256="e" * 64, path="/v/ardia")),
                    cloudPool=dict(dict(provision="openai", commands=[["git-roundtrip-v1"]], file="/p/pilot.yaml", profile="openai-task"), **pool))

    def test_exact_bytes(self):
        driver = '{"path":"/v/ardia","sha256":"' + "e" * 64 + '","mode":"automatic","limit":1,"costCents":0,"supports":["t3"]}'
        grant = ('"revisionCheck":{"operation":"git-revision-v1","project":"lab","profileSha256":"sha256:' + "d" * 64
                 + '","revision":"' + "3" * 40 + '","tree":"' + "4" * 40 + '"},')
        for doc, extra in ((self.doc(), ""), (self.doc(revisionCheck=self.GRANT), grant)):
            raw = ('["ardia-owner-v1",' + driver + ',{' + extra + '"profile":"openai-task","file":"/p/pilot.yaml",'
                   '"commands":[["git-roundtrip-v1"]],"provision":"openai"},"sha256:' + "d" * 64 + '",0]')
            self.assertEqual(fi.ardia_policy(doc), hashlib.sha256(raw.encode()).hexdigest())

    def test_any_other_shape_is_refused(self):
        def changed(change):
            doc = self.doc()
            change(doc)
            return doc
        for change in (lambda d: d.update(mesh={}), lambda d: d.update(version=2), lambda d: d.update(budgetCents=False),
                       lambda d: d["providers"].update(anthropic={}), lambda d: d["profiles"].update(outro="x"),
                       lambda d: d["providers"]["openai"].update(os="linux"), lambda d: d["providers"]["openai"].pop("costCents"),
                       lambda d: d["providers"]["openai"].update(limit=1.0), lambda d: d["providers"]["openai"].update(path="/v/<a>"),
                       lambda d: d["cloudPool"].update(useWarm=False), lambda d: d["cloudPool"].update(file="/p/é"),
                       lambda d: d["cloudPool"].update(revisionCheck=None), lambda d: d.pop("cloudPool")):
            with self.assertRaises((ValueError, KeyError, TypeError)):
                fi.ardia_policy(changed(change))

    def test_the_go_source_still_has_this_shape(self):
        folder = ROOT / "internal/control"
        if not folder.is_dir():
            self.skipTest("sem checkout")

        def fields(name, struct):
            body = re.search(rf"^type {struct} struct {{\n(.*?)^}}", (folder / name).read_text(), re.M | re.S)[1]
            return re.findall(r'json:"([^"]+)"', body)
        self.assertEqual(fields("policy.go", "Driver"),
                         ["path,omitempty", "sha256,omitempty", "mode", "limit", "costCents", "os,omitempty", "supports"])
        pool = fields("cloud_pool.go", "CloudPool")
        self.assertEqual(pool[0], "revisionCheck,omitempty")
        self.assertEqual([f for f in pool[1:] if f.split(",")[0] in ("profile", "file", "commands", "provision")],
                         ["profile", "file,omitempty", "commands", "provision,omitempty"])
        # Os restantes campos só ficam fora do resumo enquanto forem omitidos vazios.
        self.assertTrue(all(f.endswith(",omitempty") for f in pool if f not in ("profile", "commands")))
        self.assertEqual(fields("revision.go", "RevisionCheck"), ["operation", "project", "profileSha256", "revision", "tree"])
        owner = (folder / "ardia_owner.go").read_text()
        self.assertIn('hash([]any{ardiaOwner, d, e.Policy.CloudPool, e.Policy.Profiles["openai-task"], e.Policy.Budget})', owner)
        self.assertRegex(owner, r'ardiaOwner\s+= "ardia-owner-v1"')
        types = (folder / "types.go").read_text()
        self.assertIn('json:"ardiaPolicy,omitempty"', types)
        self.assertIn('o.Status == "completed" || o.Status == "failed" || o.Status == "cancelled"', (folder / "engine.go").read_text())


if __name__ == "__main__":
    unittest.main()
