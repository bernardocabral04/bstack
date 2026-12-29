"""fleet-issuer offline: máquina de estados com relógio falso e pool em memória, e TLS mútuo em loopback."""

import base64
import datetime as dt
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import secrets
import shutil
import ssl
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("fleet_issuer", str(HERE.parent / "fleet-issuer"))
spec = importlib.util.spec_from_loader("fleet_issuer", loader)
fx = importlib.util.module_from_spec(spec)
loader.exec_module(fx)

T0 = dt.datetime(2026, 12, 23, 10, 0, tzinfo=dt.timezone.utc)
NAME, ENV, EXT = "worker-03", "env-worker-03", "h1-" + "a" * 32
MACHINE = "m1-" + "b" * 32
IDENT = [NAME, "1", ENV, "work", EXT, MACHINE]


class MemPool:
    """Gestão do pool em memória. Guarda só o SHA-256 da chave, como o pool sintético."""

    def __init__(self):
        self.keys, self.fail_add, self.fail_remove, self.calls = {}, False, False, []

    def add(self, pool, grant, key, expires):
        self.calls.append(("add", grant))
        if self.fail_add:
            return False
        self.keys[grant] = hashlib.sha256(key.encode()).hexdigest()
        return True

    def remove(self, pool, grant):
        self.calls.append(("remove", grant))
        if self.fail_remove:
            return False
        self.keys.pop(grant, None)
        return True

    def accepts(self, key):
        return hashlib.sha256(key.encode()).hexdigest() in self.keys.values()


def client(machines=(NAME,), rate=60, pools=("work",)):
    return {"sha256": "c" * 64, "pools": set(pools), "machines": set(machines), "rate": rate, "pem": ""}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "issuer"
        self.base.mkdir(mode=0o700)
        (self.base / "issuer.secret").write_bytes(base64.b64encode(secrets.token_bytes(32)) + b"\n")
        os.chmod(self.base / "issuer.secret", 0o600)
        self.clock = [T0]
        self.pool = MemPool()
        self.cfg = {"host": "127.0.0.1", "port": 1, "grace": 2000,
                    "pools": {"work": {"ttl": 43200, "backend": None}},
                    "clients": {"coord-a": client(), "coord-b": client(), "coord-x": client(machines=("worker-04",))}}
        self.issuer = self.make()

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        return fx.Issuer(self.base, cfg=self.cfg, backend=self.pool, now=lambda: self.clock[0])

    def at(self, **delta):
        self.clock[0] = T0 + dt.timedelta(**delta)

    def req(self, cid, op, *args):
        try:
            return self.issuer.request(cid, op, list(args))
        except fx.Refuse as r:
            return r.code, {"reason": r.reason}

    def issue(self, cid="coord-a", ident=IDENT):
        code, reply = self.req(cid, "issue", *ident)
        self.assertEqual(code, 0, reply)
        return reply

    def renewal(self):
        return "rn-" + secrets.token_hex(16)

    def renew(self, grant, renewal, cid="coord-a"):
        return self.req(cid, "renew", NAME, "1", ENV, "work", grant, renewal)

    def state(self):
        return json.loads((self.base / "state.json").read_text())


class Issue(Base):
    def test_sweep_continues_past_untrusted_and_missing_pools(self):
        granted = self.issue()["grant"]
        state = self.state()
        good = state["grants"][granted]
        state["grants"] = {"first": dict(good, pool="tampered"), "second": dict(good, pool="gone"),
                           granted: good}
        program = self.base / "remove"
        program.write_text('#!/bin/sh\ntest "$1" = remove && test "$2" = work\n')
        program.chmod(0o700)
        spec = {"argv": [str(program)], "sha256": hashlib.sha256(program.read_bytes()).hexdigest()}
        self.issuer.backend = fx.Backend({"work": {"backend": spec},
                                         "tampered": {"backend": dict(spec, sha256="0" * 64)}}, self.base)
        self.at(hours=13)
        self.issuer.sweep(state)
        saved = self.state()["grants"]
        for gid in ("first", "second"):
            self.assertTrue(saved[gid]["inPool"])
            self.assertIn("removeFailed", saved[gid])
        self.assertFalse(saved[granted]["inPool"])

    def test_same_generation_gets_the_same_grant_and_key(self):
        first = self.issue()
        again = self.issue(cid="coord-b")
        self.assertEqual((first["grant"], first["key"]), (again["grant"], again["key"]))
        self.assertEqual(len(self.pool.keys), 1)
        self.assertTrue(self.pool.accepts(first["key"]))
        self.assertEqual(set(first), {"version", "pool", "grant", "key", "expiresAt"})

    def test_state_and_disk_never_hold_a_key(self):
        key = self.issue()["key"]
        for path in self.base.rglob("*"):
            if path.is_file():
                self.assertNotIn(key.encode(), path.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_other_identity_with_the_same_name_is_refused(self):
        self.issue()
        for ident in ([NAME, "1", ENV, "work", "h1-" + "c" * 32, MACHINE],
                      [NAME, "1", ENV, "work", EXT, "m1-" + "d" * 32],
                      [NAME, "1", "env-other", "work", EXT, MACHINE]):
            code, reply = self.req("coord-a", "issue", *ident)
            self.assertNotEqual(code, 0)
        self.assertEqual(len(self.pool.keys), 1)

    def test_new_generation_supersedes_and_old_generation_is_stale(self):
        old = self.issue()
        new = self.issue(ident=[NAME, "2", ENV, "work", EXT, MACHINE])
        self.assertNotEqual(old["grant"], new["grant"])
        self.assertFalse(self.pool.accepts(old["key"]))
        self.assertTrue(self.pool.accepts(new["key"]))
        self.assertEqual(self.req("coord-a", "issue", *IDENT), (3, {"reason": "stale_generation"}))
        self.assertEqual(self.req("coord-a", "lookup", *IDENT)[1]["state"], "superseded")

    def test_expired_grant_is_replaced_once(self):
        old = self.issue()
        self.at(hours=12)
        new = self.issue()
        self.assertNotEqual(old["grant"], new["grant"])
        self.assertEqual(list(self.pool.keys), [new["grant"]])

    def test_backend_failure_leaves_nothing_live(self):
        self.pool.fail_add = True
        self.assertEqual(self.req("coord-a", "issue", *IDENT)[0], 3)
        self.assertEqual(self.pool.keys, {})
        self.assertEqual(self.req("coord-a", "lookup", *IDENT)[1]["state"], "absent")
        self.pool.fail_add = False
        self.assertEqual(self.issue()["version"], 1)

    def test_crash_during_add_is_rolled_back_before_the_next_operation(self):
        self.issue()
        state = self.state()
        gid = "g-crashed"
        state["grants"][gid] = dict(next(iter(state["grants"].values())), state="adding", inPool=True)
        self.pool.keys[gid] = "f" * 64
        (self.base / "state.json").write_text(json.dumps(state))
        self.req("coord-a", "lookup", *IDENT)
        self.assertNotIn(gid, self.pool.keys)
        self.assertEqual(self.state()["grants"][gid]["state"], "aborted")

    def test_client_scope_and_rate(self):
        self.assertEqual(self.req("coord-x", "issue", *IDENT), (3, {"reason": "machine_not_allowed"}))
        self.assertEqual(self.req("coord-a", "issue", NAME, "1", ENV, "other", EXT, MACHINE),
                         (3, {"reason": "pool_not_allowed"}))
        self.assertEqual(self.req("coord-z", "lookup", *IDENT), (3, {"reason": "client_unknown"}))
        self.assertEqual(self.req("coord-a", "issue", NAME, "1", ENV, "work", EXT, "m1-bad")[0], 3)
        self.cfg["clients"]["coord-a"]["rate"] = 2
        gen = lambda n: [NAME, str(n), ENV, "work", EXT, MACHINE]  # noqa: E731
        self.issue(ident=gen(1))
        self.issue(ident=gen(2))
        self.assertEqual(self.req("coord-a", "issue", *gen(3)), (3, {"reason": "rate_limited"}))
        self.at(hours=1, seconds=1)
        self.issue(ident=gen(3))


class Renew(Base):
    def setUp(self):
        super().setUp()
        self.first = self.issue()
        self.at(hours=11)

    def test_renew_confirm_rotates_and_removes_the_previous_key(self):
        rn = self.renewal()
        code, reply = self.renew(self.first["grant"], rn)
        self.assertEqual((code, reply["state"]), (0, "issued"))
        self.assertGreater(fx.parse_stamp(reply["expiresAt"]), fx.parse_stamp(self.first["expiresAt"]))
        self.assertTrue(self.pool.accepts(self.first["key"]) and self.pool.accepts(reply["key"]))
        look = self.req("coord-b", "lookup", *IDENT)[1]
        self.assertEqual(look["pending"]["grant"], reply["grant"])
        self.assertEqual((look["pending"]["stale"], look["pending"]["mine"]), (False, False))
        self.assertEqual(look["pending"]["fingerprint"], hashlib.sha256(reply["key"].encode()).hexdigest())
        self.assertNotIn("key", json.dumps(look))
        code, done = self.req("coord-b", "confirm", NAME, "1", ENV, "work", self.first["grant"], rn)
        self.assertEqual((code, done["state"], done["grant"]), (0, "confirmed", reply["grant"]))
        self.assertFalse(self.pool.accepts(self.first["key"]))
        self.assertTrue(self.pool.accepts(reply["key"]))
        # Confirmar outra vez não muda nada.
        self.assertEqual(self.req("coord-a", "confirm", NAME, "1", ENV, "work", self.first["grant"], rn)[1]["state"],
                         "confirmed")
        look = self.req("coord-a", "lookup", *IDENT)[1]
        self.assertEqual((look["grant"], look["renewals"], "pending" in look), (reply["grant"], 1, False))

    def test_same_renewal_replays_and_nothing_else_is_issued(self):
        rn = self.renewal()
        _, a = self.renew(self.first["grant"], rn)
        _, b = self.renew(self.first["grant"], rn, cid="coord-b")
        self.assertEqual((a["grant"], a["key"]), (b["grant"], b["key"]))
        self.assertEqual(self.renew(self.first["grant"], self.renewal())[1]["state"], "refused")
        self.assertEqual(self.renew("g-old", self.renewal())[1]["state"], "refused")
        self.assertEqual(len(self.pool.keys), 2)
        self.assertEqual(self.req("coord-a", "issue", *IDENT), (3, {"reason": "renewal_pending"}))

    def test_status_reports_without_key(self):
        rn = self.renewal()
        self.assertEqual(self.req("coord-a", "status", NAME, "1", ENV, "work", self.first["grant"], rn)[1]["state"],
                         "absent")
        _, issued = self.renew(self.first["grant"], rn)
        _, st = self.req("coord-a", "status", NAME, "1", ENV, "work", self.first["grant"], rn)
        self.assertEqual((st["state"], st["grant"], "key" in st), ("issued", issued["grant"], False))

    def test_lost_key_is_revoked_only_after_grace_by_another_coordinator(self):
        rn = self.renewal()
        _, lost = self.renew(self.first["grant"], rn)
        args = (NAME, "1", ENV, "work", self.first["grant"], rn)
        self.assertEqual(self.req("coord-b", "revoke", *args)[1]["state"], "busy")
        self.assertTrue(self.pool.accepts(lost["key"]))
        self.at(hours=11, seconds=2001)
        self.assertTrue(self.req("coord-b", "lookup", *IDENT)[1]["pending"]["stale"])
        self.assertEqual(self.req("coord-b", "revoke", *args)[1]["state"], "revoked")
        self.assertFalse(self.pool.accepts(lost["key"]))
        self.assertTrue(self.pool.accepts(self.first["key"]))
        # Nada utilizável ficou: a consulta permite um pedido novo e a repetição não devolve a chave.
        self.assertEqual(self.req("coord-b", "status", *args)[1]["state"], "absent")
        self.assertEqual(self.renew(self.first["grant"], rn)[1]["state"], "refused")
        self.assertEqual(self.renew(self.first["grant"], self.renewal())[1]["state"], "issued")

    def test_own_pending_can_be_revoked_at_once_but_never_the_current(self):
        rn = self.renewal()
        self.renew(self.first["grant"], rn)
        args = (NAME, "1", ENV, "work", self.first["grant"], rn)
        self.assertEqual(self.req("coord-a", "revoke", *args)[1]["state"], "revoked")
        rn2 = self.renewal()
        _, nxt = self.renew(self.first["grant"], rn2)
        self.req("coord-a", "confirm", NAME, "1", ENV, "work", self.first["grant"], rn2)
        self.assertEqual(self.req("coord-a", "revoke", NAME, "1", ENV, "work", self.first["grant"], rn2),
                         (3, {"reason": "grant_current"}))
        self.assertTrue(self.pool.accepts(nxt["key"]))

    def test_failed_removal_is_reported_as_lost_and_retried(self):
        rn = self.renewal()
        _, nxt = self.renew(self.first["grant"], rn)
        self.pool.fail_remove = True
        self.req("coord-a", "confirm", NAME, "1", ENV, "work", self.first["grant"], rn)
        look = self.req("coord-a", "lookup", *IDENT)[1]
        self.assertEqual(look["lost"], [{"grant": self.first["grant"], "expiresAt": self.first["expiresAt"]}])
        self.pool.fail_remove = False
        look = self.req("coord-a", "lookup", *IDENT)[1]
        self.assertNotIn("lost", look)
        self.assertFalse(self.pool.accepts(self.first["key"]))

    def test_backend_failure_on_renew_is_refused(self):
        self.pool.fail_add = True
        rn = self.renewal()
        self.assertEqual(self.renew(self.first["grant"], rn)[1]["state"], "refused")
        self.assertEqual(self.req("coord-a", "status", NAME, "1", ENV, "work", self.first["grant"], rn)[1]["state"],
                         "absent")
        self.assertEqual(list(self.pool.keys), [self.first["grant"]])

    def test_expired_pending_and_current_leave_the_pool(self):
        _, nxt = self.renew(self.first["grant"], self.renewal())
        self.at(hours=24, seconds=1)
        self.req("coord-a", "lookup", *IDENT)
        self.assertEqual(self.pool.keys, {})
        self.assertEqual(self.renew(self.first["grant"], self.renewal())[1]["state"], "refused")

    def test_old_history_is_pruned_but_the_current_grant_stays(self):
        rn = self.renewal()
        _, nxt = self.renew(self.first["grant"], rn)
        self.req("coord-a", "confirm", NAME, "1", ENV, "work", self.first["grant"], rn)
        self.at(days=9)
        self.req("coord-a", "lookup", *IDENT)
        state = self.state()
        self.assertEqual(set(state["grants"]), {nxt["grant"]})
        self.assertEqual(set(state["renewals"]), {rn})

    def test_operator_revocation(self):
        _, nxt = self.renew(self.first["grant"], self.renewal())
        self.assertEqual(self.issuer.revoke_machine("work", NAME), [])
        self.assertEqual(self.pool.keys, {})
        self.assertEqual(self.req("coord-a", "lookup", *IDENT)[1]["state"], "revoked")
        self.assertEqual(self.renew(self.first["grant"], self.renewal())[1]["state"], "revoked")
        self.assertEqual(self.req("coord-a", "issue", *IDENT), (3, {"reason": "revoked"}))
        show = self.issuer.show()[0]
        self.assertTrue(show["revoked"])
        self.assertEqual(show["inPool"], [])


class RevokeGeneration(Base):
    def cut(self, generation=1, environment=ENV):
        out = self.issuer.revoke_generation("work", NAME, generation, environment)
        self.assertEqual((out["record"], out["generation"]), ("work/" + NAME, generation))
        return out["state"], out["stillInPool"]

    def refused(self, expected, *args):
        """A condição falha: nem o registo, nem o pool mudam."""
        def seen():
            path = self.base / "state.json"
            return path.read_bytes() if path.exists() else None, dict(self.pool.keys), len(self.pool.calls)
        before = seen()
        self.assertEqual(self.cut(*args), (expected, []))
        self.assertEqual(seen(), before)

    def gen(self, n):
        return [NAME, str(n), ENV, "work", EXT, MACHINE]

    def test_same_generation_loses_every_key_and_repeats(self):
        first = self.issue()
        self.at(hours=11)
        self.renew(first["grant"], self.renewal())
        self.assertEqual(len(self.pool.keys), 2)
        for _ in range(2):
            self.assertEqual(self.cut(), ("revoked", []))
            self.assertEqual(self.pool.keys, {})
        self.assertEqual(len([c for c in self.pool.calls if c[0] == "remove"]), 2)
        self.assertEqual(self.req("coord-a", "issue", *IDENT), (3, {"reason": "revoked"}))
        # Só a geração cortada fica fechada.
        self.issue(ident=self.gen(2))
        self.assertEqual(len(self.pool.keys), 1)

    def test_other_generations_are_left_alone(self):
        self.refused("absent")
        self.issue(ident=self.gen(2))
        self.refused("superseded", 1)
        self.refused("absent", 3)

    def test_other_environment_is_left_alone(self):
        self.issue()
        self.refused("mismatch", 1, "env-other")
        self.refused("mismatch", 1, "")
        self.assertEqual(self.cut(1, "-"), ("revoked", []))

    def test_failed_removal_keeps_the_revocation_and_is_retried(self):
        self.issue()
        self.pool.fail_remove = True
        for _ in range(2):
            self.assertEqual(self.cut(), ("revoked", list(self.pool.keys)))
        self.assertEqual(self.req("coord-a", "issue", *IDENT), (3, {"reason": "revoked"}))
        self.pool.fail_remove = False
        self.assertEqual(self.cut(), ("revoked", []))
        self.assertEqual(self.pool.keys, {})

    def test_interruption_at_the_pool_leaves_the_generation_revoked(self):
        for name, call in (("generation", self.cut), ("operator", lambda: self.issuer.revoke_machine("work", NAME))):
            with self.subTest(name):
                n = {"generation": 1, "operator": 2}[name]
                self.issue(ident=self.gen(n))

                def die(*_):
                    raise KeyboardInterrupt
                real, self.pool.remove = self.pool.remove, die
                with self.assertRaises(KeyboardInterrupt):
                    call()
                self.pool.remove = real
                self.assertEqual(self.state()["records"]["work/" + NAME]["revoked"]["by"], name)
                self.issuer = self.make()
                self.assertEqual((self.issuer.show()[0]["revoked"], self.pool.keys), (True, {}))

    def test_race_with_a_new_generation(self):
        """Dois processos lógicos sobre o mesmo estado. Em qualquer ordem, só a geração nova fica com chave."""
        seen = set()
        for i in range(1, 60, 2):
            self.issue(ident=self.gen(i))
            other, start, out = self.make(), threading.Barrier(2), []

            def cut():
                start.wait()
                out.append(self.cut(i))
            t = threading.Thread(target=cut)
            t.start()
            start.wait()
            code, new = other.request("coord-a", "issue", self.gen(i + 1))
            t.join()
            self.assertIn(out[0], (("revoked", []), ("superseded", [])))
            seen.add(out[0][0])
            self.assertEqual((code, list(self.pool.keys)), (0, [new["grant"]]))
            self.assertFalse(self.issuer.show()[0]["revoked"])
        self.assertTrue(seen)


class RetireGeneration(Base):
    def retire(self, generation=1, env=ENV, name=NAME):
        return self.issuer.retire_generation("work", name, generation, env)

    def ident(self, generation):
        return [NAME, str(generation), *IDENT[2:]]

    def test_never_issued_generation_is_closed_for_good(self):
        self.assertEqual(self.retire(2), {"record": "work/" + NAME, "generation": 2, "state": "retired", "stillInPool": []})
        self.assertEqual(self.retire(2)["state"], "retired")
        self.issuer = self.make()
        self.at(days=400)
        self.assertEqual(self.req("coord-a", "issue", *self.ident(2)), (3, {"reason": "revoked"}))
        self.assertEqual(self.req("coord-a", "issue", *self.ident(1)), (3, {"reason": "stale_generation"}))
        self.assertEqual([self.req("coord-b", "lookup", *self.ident(g))[1]["state"] for g in (1, 2, 3)],
                         ["superseded", "retired", "absent"])
        self.assertEqual(self.pool.calls, [])
        row, = self.issuer.show()
        self.assertEqual((row["generation"], row["revoked"], row["inPool"], row["current"]), (2, True, [], None))
        self.assertTrue(self.pool.accepts(self.issue(ident=self.ident(3))["key"]))
        self.assertEqual([r["generation"] for r in self.issuer.show()], [3])

    def test_issued_generation_is_revoked_and_identity_is_compared(self):
        first = self.issue()
        self.assertEqual(self.retire(env="env-other")["state"], "mismatch")
        self.assertTrue(self.pool.accepts(first["key"]))
        self.pool.fail_remove = True
        self.assertEqual(self.retire()["stillInPool"], [first["grant"]])
        self.pool.fail_remove = False
        self.assertEqual((self.retire()["state"], self.pool.keys), ("revoked", {}))

    def test_retiring_the_next_generation_keeps_the_keys_of_the_live_one(self):
        first = self.issue()
        self.assertEqual(self.retire(2)["state"], "retired")
        self.assertTrue(self.pool.accepts(first["key"]))
        # A anterior funciona até ao seu próprio corte ou ao fim do prazo, mas não recebe mais nada.
        self.assertEqual(self.renew(first["grant"], self.renewal())[1]["state"], "refused")
        self.assertEqual(self.req("coord-a", "issue", *IDENT)[1]["reason"], "stale_generation")
        self.assertEqual((self.retire()["state"], self.pool.keys), ("revoked", {}))

    def test_other_names_are_not_affected(self):
        self.cfg["clients"]["coord-a"]["machines"].add("worker-04")
        self.retire(5, "-", "worker-04")
        self.assertTrue(self.pool.accepts(self.issue()["key"]))
        self.assertEqual(self.retire(4, "-", "worker-04")["state"], "retired")
        self.assertEqual(self.state()["retired"]["work/worker-04"]["generation"], 5)
        with self.assertRaises(fx.Refuse):
            self.issuer.retire_generation("other", NAME, 1, ENV)


class Secret(Base):
    def test_other_master_secret_is_refused(self):
        self.issue()
        (self.base / "issuer.secret").write_bytes(base64.b64encode(secrets.token_bytes(32)) + b"\n")
        with self.assertRaises(fx.Refuse) as cm:
            self.make()
        self.assertEqual(cm.exception.reason, "secret_mismatch")

    def test_missing_or_shared_secret_is_refused(self):
        os.chmod(self.base / "issuer.secret", 0o644)
        with self.assertRaises(fx.Refuse) as cm:
            self.make()
        self.assertEqual(cm.exception.reason, "insecure")
        os.unlink(self.base / "issuer.secret")
        with self.assertRaises(fx.Refuse) as cm:
            self.make()
        self.assertEqual(cm.exception.reason, "not_configured")


@unittest.skipUnless(shutil.which("openssl"), "openssl em falta")
class Tls(unittest.TestCase):
    """Servidor e cliente reais em loopback, com certificados fixados e um pool em memória."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        os.chmod(root, 0o700)
        cls.base = root / "issuer"
        with open(os.devnull, "w") as null, contextlib_redirect(null):
            fx.init(cls.base, "127.0.0.1", 0)
        cls.server_fp = fx.cert_sha256((cls.base / "server.pem").read_text())
        cls.clients = {}
        for cid in ("coord-a", "coord-z"):
            d = root / cid
            with open(os.devnull, "w") as null, contextlib_redirect(null):
                fx.keygen(d, cid)
            cls.clients[cid] = d
        backend = root / "backend"
        backend.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n")
        os.chmod(backend, 0o700)
        cfg = json.loads((cls.base / "config.json").read_text())
        cfg["listen"]["port"] = 1
        cfg["pools"] = {"work": {"ttlSeconds": 3600, "backend": {"argv": [str(backend)],
                                                                 "sha256": hashlib.sha256(backend.read_bytes()).hexdigest()}}}
        (cls.base / "config.json").write_text(json.dumps(cfg))
        with open(os.devnull, "w") as null, contextlib_redirect(null):
            fx.add_client(cls.base, "coord-a", cls.clients["coord-a"] / "client.pem", ["work"], [NAME])
        issuer = fx.Issuer(cls.base)
        issuer.cfg["port"] = 0
        cls.srv = fx.Server(issuer, fx.server_context(cls.base, issuer.cfg))
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.tmp.cleanup()

    def cfg(self, cid="coord-a", pin=None):
        d = self.clients[cid]
        return {"host": "127.0.0.1", "port": self.port, "issuer": pin or self.server_fp,
                "cert": str(d / "client.pem"), "key": str(d / "client.key")}

    def test_registered_client_gets_a_grant(self):
        out = fx.client_call(self.cfg(), "issue", IDENT)
        self.assertEqual(out["code"], 0)
        self.assertEqual(out["reply"]["pool"], "work")
        again = fx.client_call(self.cfg(), "lookup", IDENT)["reply"]
        self.assertEqual(again["fingerprint"], hashlib.sha256(out["reply"]["key"].encode()).hexdigest())

    def test_wrong_pin_never_sends_the_request(self):
        with self.assertRaises(fx.Refuse) as cm:
            fx.client_call(self.cfg(pin="0" * 64), "issue", IDENT)
        self.assertEqual(cm.exception.reason, "issuer_mismatch")

    def test_unregistered_certificate_is_refused_in_the_handshake(self):
        with self.assertRaises((ssl.SSLError, OSError)):
            fx.client_call(self.cfg("coord-z"), "lookup", IDENT)

    def test_client_config_must_be_private_and_point_to_a_private_host(self):
        d = self.clients["coord-a"]
        path = d / "client.json"
        doc = {"version": 1, "url": "https://203.0.113.7:8443", "issuer": self.server_fp,
               "cert": str(d / "client.pem"), "key": str(d / "client.key")}
        path.write_text(json.dumps(doc))
        os.chmod(path, 0o600)
        with self.assertRaises(fx.Refuse) as cm:
            fx.load_client(path)
        self.assertEqual(cm.exception.reason, "issuer_public")
        doc["url"] = "https://127.0.0.1:8443"
        path.write_text(json.dumps(doc))
        os.chmod(path, 0o644)
        with self.assertRaises(fx.Refuse) as cm:
            fx.load_client(path)
        self.assertEqual(cm.exception.reason, "insecure")


def contextlib_redirect(target):
    import contextlib
    return contextlib.redirect_stdout(target)


class Config(Base):
    def write(self, cfg):
        (self.base / "config.json").write_text(json.dumps(cfg))
        os.chmod(self.base / "config.json", 0o600)

    def config(self, **kw):
        cfg = {"version": 1, "listen": {"host": "127.0.0.1", "port": 8443}, "clients": {},
               "pools": {"work": {"ttlSeconds": 3600, "backend": {"argv": ["/bin/true"], "sha256": "0" * 64}}}}
        cfg.update(kw)
        return cfg

    def reason(self, cfg):
        self.write(cfg)
        with self.assertRaises(fx.Refuse) as cm:
            fx.load_config(self.base)
        return cm.exception.reason

    def test_policy_is_strict(self):
        self.assertEqual(self.reason(self.config(listen={"host": "203.0.113.7", "port": 8443})), "listen_public")
        bad = self.config()
        bad["pools"]["work"]["ttlSeconds"] = 600
        self.assertEqual(self.reason(bad), "config_invalid")
        bad = self.config()
        bad["pools"]["work"]["backend"]["argv"] = ["/bin/true", "sk-live-0123456789"]
        self.assertEqual(self.reason(bad), "config_secret")
        self.assertEqual(self.reason(self.config(extra=1)), "config_invalid")
        self.assertEqual(self.reason(self.config(pendingGraceSeconds=1)), "config_invalid")
        self.write(self.config())
        self.assertEqual(fx.load_config(self.base)["grace"], fx.GRACE)


if __name__ == "__main__":
    unittest.main()
