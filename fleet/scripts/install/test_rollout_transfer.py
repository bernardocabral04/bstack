"""Ativação conjunta com dois acessos SSH no inventário ativo. HOME temporário, CLI e serviço sintéticos.

A CLI de ensaio nunca conhece transferSsh e o instalador dos pacotes ignora o campo, como na RC147.1.

python3 -B -m unittest discover -s scripts/install -p test_rollout_transfer.py -v
"""

import contextlib
import fcntl
import json
from types import SimpleNamespace
import unittest
from unittest import mock

import test_rollout as lab  # O módulo e não as classes: a descoberta não repete os testes dele.

base, rollout = lab.base, lab.rollout


def unaware_installer():
    """O instalador deste checkout sem a recusa de transferSsh, tanto no plano como no --apply."""
    head, main, tail = base.SCRIPT.read_text().rpartition('\nif __name__ == "__main__":')
    assert main
    return head + "\ndef transfer_blockers(*args, **options):\n    return []\n\n" + main + tail


class TransferRouteTests(lab.RolloutBase):
    def setUp(self):
        super().setUp()
        self.file = self.home / ".local/state/fleet/inventory/inventory.json"
        self.lock = self.file.with_name(".lock")
        installer = unaware_installer()
        self.old, self.new = (self.package(v, installer) for v in ("1.0.0", "2.0.0"))
        self.activate(self.old, "--apply")
        self.steps = []  # (programa, ação, inventário bloqueado) de cada alteração pedida
        real = rollout.Machine.tool

        def tool(m, tools, name, *args, **options):
            service = name == "fleet_service.py"
            if service or "--apply" in args:
                self.steps.append((name, args[0], self.locked()))
            if service:
                return SimpleNamespace(stdout='{"action": "update"}')
            result = real(m, tools, name, *args, **options)
            if args[0] in ("install", "rollback"):
                self.assertNotIn("transferSsh", result.stdout)  # A recusa tem de vir do rollout.
            return result

        patcher = mock.patch.object(rollout.Machine, "tool", tool)
        patcher.start()
        self.addCleanup(patcher.stop)

    def inventory(self, *, split, active=True):
        """Um inventário próprio e ativo, com o resumo que a CLI confirma."""
        def compact(value):
            return json.dumps(value, sort_keys=True, separators=(",", ":"))

        machine = {"host": "beta", "environment": "env-beta", "ssh": "dedicada",
                   "limits": {"jobs": 1, "reserve_gib": 1, "free_disk_gib": 2, "load_per_cpu": 1}}
        if split:
            machine["transferSsh"] = "habitual"
        own = {"machines": {"beta": machine}, "devices": {}, "roles": {}}
        raw = "{" + ",".join(f'"{k}":{compact(v)}' for k, v in own.items()) + "}"
        source = {"kind": "fleet", "digest": "sha256:" + rollout.fi.sha256_bytes(raw.encode()), "importedAt": "2026-01-01T00:00:00Z"}
        doc = dict(own, version=1, active=active, machineExclusions={}, source=source)
        self.file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        base.write(self.file, json.dumps(doc, indent=2) + "\n", 0o600)

    def locked(self):
        """Se `fleet inventory` seria recusado agora. None enquanto não houver ficheiro de bloqueio."""
        if not self.lock.exists():
            return None
        with self.lock.open("rb") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
        return False

    def version(self):
        return self.layout().current.resolve().name.split("-")[0]

    def split_after(self, name):
        """Divide o inventário logo depois do plano feito sob o bloqueio, o último antes do --apply."""
        real = getattr(rollout, name)

        def plan(m, *args, **options):
            result = real(m, *args, **options)
            if m.rollout_fd is not None:
                self.inventory(split=True)
            return result

        return mock.patch.object(rollout, name, plan)

    @contextlib.contextmanager
    def service(self):
        """Serviço sintético em execução. As ações dele ficam em `steps`."""
        base.write(self.home / ".local/opt/fleet/service/journal.json",
                   '{"status": "installed", "files": {}, "previous": {}}', 0o600)
        with mock.patch.multiple(rollout.Machine, service_options=lambda m: [], service_wait=lambda m, tools: None,
                                 service_health=lambda m, tools: {"loaded": True, "state": "holding"}):
            yield

    def test_split_inventory_refuses_activation_and_rollback(self):
        def refused(run):
            self.steps.clear()
            before = self.tree()
            run()
            self.assertEqual((self.steps, self.tree()), ([], before))

        def activation(side):
            for args in ((), ("--apply",)):
                self.assertIn("transferSsh", " ".join(self.activate(side, *args, code=3)["blockers"]))

        def rollback():
            self.assertIn("transferSsh", " ".join(self.run_cli("rollback", code=3)["blockers"]))
            self.assertIn("transferSsh", self.run_cli("rollback", "--apply", code=2)["reason"])

        self.inventory(split=True)
        refused(lambda: activation(self.new))
        self.inventory(split=False)  # Um inventário ativo com um só acesso não impede a troca.
        self.activate(self.new, "--apply")
        self.inventory(split=True)
        refused(lambda: activation(self.old))
        refused(rollback)
        self.inventory(split=False)
        self.run_cli("rollback", "--apply")
        self.assertEqual(self.version(), "1.0.0")

    def test_split_after_the_activation_plan(self):
        with self.split_after("prepare"):
            self.assertIn("transferSsh", self.activate(self.new, "--apply", code=2)["reason"])
        self.assertEqual((self.steps, self.version()), ([], "1.0.0"))
        self.inventory(split=False)
        self.activate(self.new, "--apply")  # A recusa não deixou uma ativação por concluir.
        self.assertEqual(self.version(), "2.0.0")

    def test_repair_needs_a_compatible_fallback_before_service_changes(self):
        self.inventory(split=True)
        new_binary = rollout.fi.read_bundle(self.new["path"], self.new["sha"])[1]["bin/fleet"]

        def fail(step):
            if step == "install":
                raise rollout.Failed("ensaio")

        with self.service(), mock.patch.object(rollout.fi, "verify_transfer_reader",
                                               side_effect=lambda binary: binary == new_binary):
            before = self.tree()
            for args in ((), ("--apply",)):
                reasons = self.activate(self.new, *args, code=3)["blockers"]
                self.assertIn("recuo", " ".join(reasons))
                self.assertIn("transferSsh", " ".join(reasons))
            self.assertEqual((self.steps, self.tree()), ([], before))
            self.inventory(split=True, active=False)
            with mock.patch.object(rollout, "checkpoint", fail):
                self.assertIn("Repus a versão anterior", self.activate(self.new, "--apply", code=5)["reason"])
            self.assertEqual(self.version(), "1.0.0")
            self.assertEqual(rollout.Machine().last()["status"], "active")
            self.activate(self.new, "--apply")
            self.assertEqual(self.version(), "2.0.0")

    def test_split_after_the_rollback_plan(self):
        with self.service():
            self.activate(self.new, "--apply")
            self.steps.clear()
            with self.split_after("plan_undo"):
                self.assertIn("transferSsh", self.run_cli("rollback", "--apply", code=2)["reason"])
            self.assertEqual((self.steps, self.version()), ([], "2.0.0"))
            self.assertEqual(rollout.Machine().last()["status"], "active")
            self.inventory(split=False)
            self.run_cli("rollback", "--apply")
            self.assertEqual(self.version(), "1.0.0")

    def test_inventory_locked_from_the_installer_to_the_service(self):
        self.inventory(split=False)
        base.write(self.lock, "", 0o600)
        with self.service():
            for run in (lambda: self.activate(self.new, "--apply"), lambda: self.run_cli("rollback", "--apply")):
                self.steps.clear()
                run()
                self.assertEqual({name for name, _, _ in self.steps}, {"fleet_install.py", "fleet_service.py"})
                self.assertTrue(all(locked for _, _, locked in self.steps), self.steps)
                self.assertFalse(self.locked())

    def test_inventory_being_written_stops_before_the_service(self):
        self.inventory(split=False)
        base.write(self.lock, "", 0o600)

        def refused(*args):
            self.steps.clear()
            before = self.tree()
            with self.lock.open("rb") as writer:
                fcntl.flock(writer, fcntl.LOCK_EX)
                self.run_cli(*args, "--apply", code=2)
            self.assertEqual((self.steps, self.tree()), ([], before))

        with self.service():
            refused("activate", self.new["path"], "--sha256", self.new["sha"])
            self.activate(self.new, "--apply")
            refused("rollback")


if __name__ == "__main__":
    unittest.main()
