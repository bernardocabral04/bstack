"""Testes locais de fleet_mesh_link.py. Só loopback, sem systemd, T3 ou contas.

    unset CPA_POOL_KEY; umask 077
    python3 -IB scripts/mesh/test_fleet_mesh_link.py
"""

import asyncio
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fleet_mesh_link", HERE / "fleet_mesh_link.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
os.umask(0o077)
M.say = lambda *_, **__: None
WHO = {n: {"name": n, "generation": 1, "environmentId": "env-" + n} for n in ("alpha", "beta")}
OTHER = {"alpha": "beta", "beta": "alpha"}
ALL = ("work-in", "work-out")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cli(*args, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
        code = M.main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class Lab:
    """As duas pastas privadas. alpha escuta e beta liga."""

    def __init__(self, root, grants=ALL, source="127.0.0.1"):
        self.root = Path(root)
        self.lay, self.port, self.dial = {}, free_port(), None
        self.served = {"alpha": 0, "beta": 0}
        self.messages = {"alpha": 0, "beta": 0}
        self.closed = {"alpha": 0, "beta": 0}
        for n in WHO:
            d = self.root / n / OTHER[n]
            d.mkdir(parents=True)
            self.lay[n] = M.Layout(d)
            self.lay[n].keys.mkdir()
            M.create_identity(self.lay[n], WHO[n])
        for n in WHO:
            self.configure(n, grants, source=source)

    def configure(self, n, grants=ALL, seconds=3600, source="127.0.0.1", **extra):
        c = {"version": 1, "self": WHO[n], "peer": M.public(self.lay[OTHER[n]]),
             "serve": {"echo": f"unix:{self.root}/{n}/own"}, "call": {"echo": f"unix:{self.root}/{n}/far"},
             "grants": {g: M.grant(seconds) for g in grants}, "leafSeconds": 3600}
        if n == "alpha":
            c["listen"] = {"address": f"127.0.0.1:{self.port}", "source": source}
        else:
            c["dial"] = f"127.0.0.1:{self.dial or self.port}"
        c.update(extra)
        M.write_json(self.lay[n].config, c)
        return c

    async def echo(self, n):
        """Responde com o nome da máquina e o resumo do que recebeu."""
        async def handle(r, w):
            self.served[n] += 1
            try:
                while line := await r.readline():
                    data = await r.readexactly(int(line))
                    self.messages[n] += 1
                    w.write(n.encode()[:1] + hashlib.sha256(data).digest())
                    await w.drain()
            except (OSError, asyncio.IncompleteReadError, ValueError):
                pass
            finally:
                w.close()
                self.closed[n] += 1
        return await asyncio.start_unix_server(handle, self.root / n / "own")

    def link(self, n, **config):
        return M.Link(self.lay[n], M.load_config(self.lay[n]) | config)

    async def open(self, n):
        return await asyncio.open_unix_connection(self.root / n / "far")

    async def call(self, n, data=b"x"):
        r, w = await self.open(n)
        try:
            w.write(b"%d\n" % len(data) + data)
            return await asyncio.wait_for(r.readexactly(33), 15)
        except (OSError, asyncio.IncompleteReadError):
            return None
        finally:
            w.close()


async def until(check, limit=15, what="condição"):
    end = time.monotonic() + limit
    while not check():
        assert time.monotonic() < end, what
        await asyncio.sleep(0.02)


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc34-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.running = []

    async def asyncTearDown(self):
        for link, task in self.running:
            link.stopping.set()
            await asyncio.wait_for(task, 10)

    async def start(self, lab, n, **config):
        link = lab.link(n, **config)
        self.running.append((link, asyncio.ensure_future(link.run())))
        return link

    async def stop(self, link):
        entry = next(x for x in self.running if x[0] is link)
        self.running.remove(entry)
        link.stopping.set()
        return await asyncio.wait_for(entry[1], 10)

    async def pair(self, wait=True, **kw):
        lab = Lab(self.tmp, **kw)
        lab.echoes = [await lab.echo(n) for n in WHO]
        for s in lab.echoes:
            self.addCleanup(s.close)
        a, b = await self.start(lab, "alpha"), await self.start(lab, "beta")
        if wait:
            await self.ready(a, b)
        return lab, a, b

    async def ready(self, a, b):
        await until(lambda: a.connected() and b.connected() and sum(not c.closing() for c in a.parked) == M.PARKED, what="ligação")

    async def refusal(self, dialer, leaf):
        """Tenta ligar com outro certificado e devolve o que aconteceu."""
        try:
            conn = await dialer.connect(M.tls(False, dialer.identity, leaf))
        except M.Denied as e:
            return str(e)
        dialer.forget(conn)
        return "ACCEPTED"


class Traffic(Base):
    async def test_cancelled_answer_closes_local_stream(self):
        lab = Lab(self.tmp)
        link, conn = lab.link("alpha"), mock.Mock()
        self.addCleanup((await lab.echo("alpha")).close)
        with mock.patch.object(M, "pump", side_effect=asyncio.CancelledError) as pump:
            with self.assertRaises(asyncio.CancelledError):
                await link._answer(b"call echo\n", conn)
            writer = pump.call_args.args[1][1]
            self.addCleanup(writer.close)
            self.assertTrue(writer.is_closing())
            await until(lambda: lab.closed["alpha"] == 1, 3, "fecho após cancelamento")

    async def test_both_directions_at_once(self):
        lab, a, b = await self.pair()

        async def one(n):
            data = secrets.token_bytes(secrets.randbelow(1 << 20))
            self.assertEqual(await lab.call(n, data), OTHER[n].encode()[:1] + hashlib.sha256(data).digest())

        await asyncio.gather(*(one(n) for n in ["alpha", "beta"] * 30))
        self.assertEqual(lab.served, {"alpha": 30, "beta": 30})
        self.assertEqual(a.view()["peerGrants"], {"work-in": "active", "work-out": "active"})

    async def test_only_named_services_and_no_addresses(self):
        lab, a, b = await self.pair()
        for verb in (b"call ../own\n", b"call 127.0.0.1:22\n", b"call manage\n", b"\n"):
            conn = await b.connect()
            conn.writer.write(verb)
            self.assertEqual(await asyncio.wait_for(conn.reader.read(), 5), b"no unknown_service\n")
            b.forget(conn)
        self.assertEqual(lab.served["alpha"], 0)

    async def test_local_service_down(self):
        lab, a, b = await self.pair()
        lab.echoes[0].close()
        self.assertIsNone(await lab.call("beta"))
        self.assertEqual((b.last_error["reason"], a.stats["refused_unavailable"]), ("echo: unavailable", 1))
        self.assertIsNotNone(await lab.call("alpha"))

    async def test_only_expected_source(self):
        lab, a, b = await self.pair(wait=False, source="127.0.0.2")
        await until(lambda: a.stats["rejected_source"] >= 2)
        self.assertEqual((a.connected(), a.stats["rejected_identity"]), (False, 0))


class Identity(Base):
    async def test_unknown_identities(self):
        lab, a, b = await self.pair()
        other = Lab(self.tmp + "/x")
        stranger = other.lay["beta"]
        M.issue(stranger, WHO["beta"], 3600, time.time() + 9999)
        for leaf in (None, stranger.leaf, lab.lay["beta"].identity):
            with self.assertRaises((OSError, M.Denied)) as e:
                b.forget(await b.connect(M.tls(False, b.identity, leaf)))
            self.assertNotIn("ACCEPTED", str(e.exception))
        # A chave certa com outra geração ou ambiente também não serve.
        for who in (WHO["beta"] | {"generation": 2}, WHO["beta"] | {"environmentId": "env-x"}):
            M.issue(lab.lay["beta"], who, 3600, time.time() + 9999)
            self.assertEqual(await self.refusal(b, lab.lay["beta"].leaf), "identity")
        self.assertEqual(lab.served, {"alpha": 0, "beta": 0})
        self.assertGreaterEqual(a.stats["rejected_identity"], 5)

    async def test_dialer_refuses_other_listener(self):
        lab = Lab(self.tmp)
        x = Lab(self.tmp + "/x")
        lab.configure("beta", peer=M.public(x.lay["alpha"]))
        a, b = await self.start(lab, "alpha"), await self.start(lab, "beta")
        await until(lambda: b.stats["dial_failed"] >= 2)
        self.assertFalse(a.connected() or b.connected() or a.parked)
        self.assertIsNone(await asyncio.wait_for(lab.call("beta"), 10))


class Rotation(Base):
    async def test_dial_respects_refusal_and_concurrent_revocation(self):
        lab, a, b = await self.pair()
        # A ligação de controlo e os canais em espera não usam _call.
        original = b.connect

        async def revoke_during_dial():
            conn = await original()
            M.write_json(b.lay.revoked, {"version": 1, "revoked": {"work-out": {"at": M.stamp()}}})
            return conn

        with mock.patch.object(b, "connect", side_effect=M.Denied("identity")) as dial:
            with self.assertRaisesRegex(M.Denied, "identity"):
                await b._call("echo")
            self.assertEqual(dial.await_count, 1)
        with mock.patch.object(b, "connect", revoke_during_dial):
            with self.assertRaisesRegex(M.Denied, "revoked"):
                await b._call("echo")
        self.assertEqual(lab.served["alpha"], 0)

    async def test_rotation_during_dial_delivers_payload_once(self):
        lab, a, b = await self.pair()
        original = asyncio.open_connection
        rotated = False

        async def open_and_rotate(*args, **kwargs):
            nonlocal rotated
            stream = await original(*args, **kwargs)
            if not rotated:
                rotated = True
                M.issue(b.lay, WHO["beta"], 3600, time.time() + 9999)
                await b.renew_leaf()
            return stream

        with mock.patch.object(asyncio, "open_connection", open_and_rotate):
            reply = await lab.call("beta", b"once")
        self.assertTrue(rotated)
        self.assertEqual(reply, b"a" + hashlib.sha256(b"once").digest(), b.last_error)
        self.assertEqual(lab.messages["alpha"], 1)

    def keep(self, lab, n):
        """Uma cópia do certificado e da chave atuais, como a teria quem os tivesse copiado."""
        path = lab.root / f"{n}-{secrets.token_hex(3)}.pem"
        path.write_bytes(lab.lay[n].leaf.read_bytes())
        path.chmod(0o600)
        return path

    async def test_previous_certificate_is_refused_and_active_call_survives(self):
        lab, a, b = await self.pair()
        old = self.keep(lab, "beta")
        self.assertEqual(await self.refusal(b, old), "ACCEPTED")
        r, w = await lab.open("beta")
        w.write(b"1\nx")
        self.assertEqual((await r.readexactly(33))[:1], b"a")
        before = b.leaf["counter"]
        self.assertEqual(cli("renew", "--dir", lab.lay["beta"].dir)[0], 0)
        await until(lambda: b.leaf["counter"] > before and a.ratchet["counter"] == b.leaf["counter"], what="rotação")
        self.assertEqual(await self.refusal(b, old), "retired")
        w.write(b"1\ny")
        self.assertEqual((await r.readexactly(33))[:1], b"a")
        w.close()
        await self.ready(a, b)
        self.assertEqual({c.theirs for c in a.parked if not c.closing()}, {b.leaf["counter"]})
        self.assertEqual(b.stats["leaf_issued"], 1)  # a troca pedida, sem emissões extra por corrida
        for n in WHO:
            self.assertIsNotNone(await lab.call(n))
        await until(lambda: len(a.conns) <= M.PARKED + 2, what="ligações fechadas esquecidas")
        await until(lambda: b.view()["leaf"]["confirmedByPeer"], what="confirmação")
        # A recusa sobrevive ao reinício de quem verifica.
        await self.stop(a)
        a = await self.start(lab, "alpha")
        await self.ready(a, b)
        self.assertEqual(await self.refusal(b, old), "retired")

    async def test_active_call_on_old_certificate_ends_after_drain(self):
        lab, a, b = await self.pair()
        r, w = await lab.open("alpha")
        w.write(b"1\nx")
        await r.readexactly(33)
        with mock.patch.object(M, "DRAIN", 1):
            M.issue(lab.lay["beta"], WHO["beta"], 3600, time.time() + 9999)
            self.assertEqual(await asyncio.wait_for(r.read(), 10), b"")
        w.close()
        self.assertGreaterEqual(a.stats["cut"] + b.stats["cut"], 1)

    async def test_restored_backup_recovers_without_operator(self):
        """Repor uma cópia antiga em qualquer lado: o par recusa-a e a máquina emite outro."""
        lab, a, b = await self.pair()
        for n in WHO:
            old = lab.lay[n].leaf.read_bytes()
            M.issue(lab.lay[n], WHO[n], 3600, time.time() + 9999)
            verifier = b if n == "alpha" else a
            await until(lambda: verifier.ratchet["counter"] == M.leaf_info(lab.lay[n])["counter"], what="visto")
            link = a if n == "alpha" else b
            await self.stop(link)
            M.write(lab.lay[n].leaf, old)
            link = await self.start(lab, n)
            a, b = (link, b) if n == "alpha" else (a, link)
            await self.ready(a, b)
            self.assertGreaterEqual(link.stats["denied_retired"], 1)
            self.assertGreater(link.leaf["counter"], M.json.loads(old.decode().split("\n")[0][2:])["counter"])
            for x in WHO:
                self.assertIsNotNone(await lab.call(x))

    async def test_automatic_renewal(self):
        lab = Lab(self.tmp)
        self.addCleanup((await lab.echo("alpha")).close)
        a, b = await self.start(lab, "alpha", leafSeconds=33), await self.start(lab, "beta", leafSeconds=33)
        await self.ready(a, b)
        first, failed = (a.leaf["counter"], b.leaf["counter"]), 0
        end = time.monotonic() + 60
        while a.leaf["counter"] == first[0] or b.leaf["counter"] == first[1] or not a.connected():
            self.assertLess(time.monotonic(), end)
            failed += await lab.call("beta") is None
            await asyncio.sleep(0.2)
        self.assertEqual(failed, 0)
        await until(lambda: (a.ratchet["counter"], b.ratchet["counter"]) == (b.leaf["counter"], a.leaf["counter"]), what="vistos")
        self.assertLessEqual(a.stats["leaf_issued"] + b.stats["leaf_issued"], 5)

    async def test_damaged_leaf_is_replaced(self):
        lab, a, b = await self.pair()
        await self.stop(b)
        info = M.header(lab.lay["beta"].leaf.read_bytes())
        for bad in (b"", b"# " + json.dumps(info).encode() + b"\nlixo\n"):
            M.write(lab.lay["beta"].leaf, bad)
            b = await self.start(lab, "beta")
            await self.ready(a, b)
            await self.stop(b)


class Decisions(Base):
    async def test_revoke_one_direction(self):
        lab, a, b = await self.pair()
        r, w = await lab.open("beta")   # beta → alpha, em curso
        w.write(b"1\nx")
        await r.readexactly(33)
        r2, w2 = await lab.open("alpha")  # alpha → beta, em curso
        w2.write(b"1\nx")
        await r2.readexactly(33)
        code, out, _ = await asyncio.get_running_loop().run_in_executor(None, cli, "revoke", "--dir", lab.lay["alpha"].dir, "work-in")
        self.assertEqual((code, json.loads(out)["applied"]), (0, True))
        self.assertEqual(await asyncio.wait_for(r.read(), 3), b"")
        w2.write(b"1\ny")
        self.assertEqual(len(await r2.readexactly(33)), 33)
        w.close(), w2.close()
        self.assertIsNone(await lab.call("beta"))
        self.assertEqual(b.last_error["reason"], "echo: revoked")
        self.assertIsNotNone(await lab.call("alpha"))
        await until(lambda: b.view()["peerGrants"]["work-in"] == "revoked", what="par informado")
        # Continua depois de reiniciar e só uma autorização posterior a repõe, sem reiniciar.
        await self.stop(a)
        a = await self.start(lab, "alpha")
        await self.ready(a, b)
        self.assertIsNone(await lab.call("beta"))
        self.assertEqual(cli("authorize", "--dir", lab.lay["alpha"].dir, "work-in", "--days", "1")[0], 0)
        await until(lambda: a.grants.why("work-in") is None and a.config_mark == M.mark(a.lay.config), what="autorização")
        self.assertIsNotNone(await lab.call("beta"))

    async def test_origin_can_stop_itself(self):
        lab, a, b = await self.pair()
        M.write_json(lab.lay["beta"].revoked, {"version": 1, "revoked": {"work-out": {"at": M.stamp()}}})
        self.assertIsNone(await lab.call("beta"))
        self.assertIsNotNone(await lab.call("alpha"))
        self.assertEqual(lab.served["alpha"], 0)

    async def test_first_refusal_means_active_calls_are_gone(self):
        lab, a, b = await self.pair()
        r, w = await lab.open("beta")
        w.write(b"1\nx")
        await r.readexactly(33)
        M.write_json(lab.lay["alpha"].revoked, {"version": 1, "revoked": {"work-in": {"at": M.stamp()}}})
        self.assertIsNone(await lab.call("beta"))
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                w.write(b"1\ny")
            # Com dados por ler, o Linux pode sinalizar o corte por reset em vez de EOF.
            with contextlib.suppress(ConnectionResetError, BrokenPipeError):
                self.assertEqual(await asyncio.wait_for(r.read(1), 3), b"")
            await until(lambda: lab.closed["alpha"] == 1, 3, "fecho no destino")
            self.assertEqual((lab.served["alpha"], lab.messages["alpha"], a.stats["cut"]), (1, 1, 1))
        finally:
            w.close()

    async def test_expiry_cuts_and_closes(self):
        lab, a, b = await self.pair()
        c = M.load_config(lab.lay["alpha"])
        c["grants"]["work-in"]["expiresAt"] = M.stamp(time.time() + 2)
        M.write_json(lab.lay["alpha"].config, c)
        r, w = await lab.open("beta")
        w.write(b"1\nx")
        await r.readexactly(33)
        self.assertEqual(await asyncio.wait_for(r.read(), 6), b"")
        w.close()
        self.assertIsNone(await lab.call("beta"))
        self.assertEqual(b.last_error["reason"], "echo: expired")
        self.assertIsNotNone(await lab.call("alpha"))
        # Sem nada em vigor num lado, a própria ligação fecha.
        M.write_json(lab.lay["alpha"].revoked, {"version": 1, "revoked": {g: {"at": M.stamp()} for g in M.GRANTS}})
        await until(lambda: not a.conns and b.stats["denied_closed"], what="fecho")
        await until(lambda: a.view()["state"] == "closed", what="estado")

    async def test_unreadable_revocations_close_everything(self):
        lab, a, b = await self.pair()
        for damage in (lambda p: p.write_text("{"), lambda p: p.unlink()):
            damage(lab.lay["alpha"].revoked) if lab.lay["alpha"].revoked.exists() else M.write(lab.lay["alpha"].revoked, b"{")
            self.assertIsNone(await lab.call("beta"))
            self.assertEqual(a.grants.why("work-in"), "revocations_unreadable")


class Network(Base):
    async def test_silent_network_loss(self):
        """Pacotes engolidos sem fecho, como um cabo desligado. Nada é entregue tarde."""
        lab = Lab(self.tmp)
        hole, port = {"open": True}, free_port()

        async def relay(r, w):
            async def copy(x, y):
                try:
                    while data := await x.read(65536):
                        if hole["open"]:
                            y.write(data)
                except OSError:
                    pass
                finally:
                    y.close()
            try:
                r2, w2 = await asyncio.open_connection("127.0.0.1", lab.port)
                await asyncio.gather(copy(r, w2), copy(r2, w))
            finally:
                w.close()

        server = await asyncio.start_server(relay, "127.0.0.1", port)
        self.addCleanup(server.close)
        lab.dial = port
        lab.configure("beta")
        for n in WHO:
            self.addCleanup((await lab.echo(n)).close)
        a, b = await self.start(lab, "alpha"), await self.start(lab, "beta")
        await self.ready(a, b)
        served = dict(lab.served)
        hole["open"] = False
        self.assertEqual(await asyncio.gather(*(asyncio.wait_for(lab.call(n), 20) for n in WHO)), [None, None])
        await until(lambda: not a.connected() and not b.connected(), M.DEAD + 8, "deteção")
        self.assertEqual(lab.served, served)
        hole["open"] = True
        await until(lambda: a.connected() and b.connected(), 40, "retoma")
        self.assertIsNotNone(await lab.call("beta"))
        self.assertIsNotNone(await lab.call("alpha"))
        self.assertEqual({k: lab.served[k] - served[k] for k in served}, {"alpha": 1, "beta": 1})


class Process(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc34-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lab = Lab(self.tmp)
        self.procs = {}
        self.addCleanup(lambda: [self.kill(n) for n in list(self.procs)])

    def spawn(self, n):
        self.procs[n] = subprocess.Popen([sys.executable, "-IB", str(HERE / "fleet_mesh_link.py"), "run", "--dir", str(self.lab.lay[n].dir)],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def kill(self, n, sig=signal.SIGKILL):
        p = self.procs.pop(n)
        p.send_signal(sig)
        return p.wait(15)

    def state(self, n, want, limit=20):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            h = M.health(self.lab.lay[n])
            if h["state"] == want:
                return h
            time.sleep(0.1)
        self.fail(f"{n}: {want}, {h}")

    def test_killed_process_resumes_same_identity(self):
        self.spawn("alpha"), self.spawn("beta")
        self.assertEqual(self.state("beta", "connected")["problems"], [])
        self.state("alpha", "connected")
        leaf = M.leaf_info(self.lab.lay["beta"])
        for n in WHO:
            self.kill(n)
            keys = self.lab.lay[n].keys
            (keys / ".issue-x").mkdir()
            (keys / ".issue-x/k").touch(), (keys / ".leaf.pem.1.2").touch()
            self.assertEqual(M.health(self.lab.lay[n])["state"], "down")
            self.spawn(n)
            self.state(n, "connected")
        self.assertEqual(M.leaf_info(self.lab.lay["beta"]), leaf)
        self.assertEqual(sorted(p.name for p in keys.iterdir()), [".lock", "identity.pem", "leaf.pem"])
        r = subprocess.run([sys.executable, "-IB", str(HERE / "fleet_mesh_link.py"), "run", "--dir", str(self.lab.lay["beta"].dir)],
                           capture_output=True, text=True, timeout=20)
        self.assertEqual((r.returncode, "já está em execução" in r.stderr), (2, True))
        self.assertEqual(self.kill("beta", signal.SIGTERM), 0)
        self.assertEqual(M.health(self.lab.lay["beta"])["state"], "down")

    def test_invalid_configuration_waits_for_correction(self):
        lay = self.lab.lay["beta"]
        good = lay.config.read_bytes()
        M.write(lay.config, b"{}")
        self.spawn("alpha"), self.spawn("beta")
        self.assertIn("config.json inválido", self.state("beta", "blocked")["problems"][0])
        M.write(lay.config, good)
        self.state("beta", "connected")


class Rules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc34-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lab = Lab(self.tmp)

    def test_configuration(self):
        lay = self.lab.lay["alpha"]
        good = self.lab.configure("alpha")
        M.load_config(lay)
        long = {"id": "g", "issuedAt": M.stamp(0), "expiresAt": M.stamp(91 * 86400)}
        for change in ({"dial": "10.0.0.1:1"}, {"listen": {"address": "0.0.0.0:5", "source": "10.0.0.1"}}, {"extra": 1},
                       {"listen": {"address": "10.0.0.1:5"}}, {"serve": {"t3": "10.0.0.1:3773"}}, {"serve": {"t3": "0.0.0.0:3773"}},
                       {"call": {"t3": "192.168.1.1:80"}}, {"serve": {"manage": "127.0.0.1:1"}}, {"grants": {}},
                       {"grants": {"work-in": long}}, {"grants": {"all": M.grant(60)}}, {"grants": {"manage-in": M.grant(60)}},
                       {"leafSeconds": 5}, {"self": WHO["beta"]}, {"self": WHO["alpha"] | {"generation": 2}},
                       {"peer": good["peer"] | {"identity": good["peer"]["identity"] * 2}}, {"version": True},
                       {"manage": {"t3": "/x", "baseDir": "/y", "runIndex": "/z", "links": {"e": "http://127.0.0.1:1"}}}):
            with self.subTest(change=list(change)):
                M.write_json(lay.config, good | change)
                with self.assertRaises(M.Refused):
                    M.load_config(lay)
        M.write_json(lay.config, good)
        lay.config.chmod(0o640)
        with self.assertRaises(M.Refused):
            M.load_config(lay)
        lay.config.chmod(0o600)
        lay.dir.chmod(0o750)
        with self.assertRaises(M.Refused):
            M.load_config(lay)

    def test_operator_commands(self):
        d = {n: Path(self.tmp) / "new" / n / OTHER[n] for n in WHO}
        for n in WHO:
            code, out, _ = cli("init", "--dir", d[n], "--name", n, "--environment-id", "env-" + n)
            self.assertEqual(code, 0)
            self.assertNotIn("PRIVATE", out)
            (Path(self.tmp) / f"{n}.json").write_text(out)
            self.assertEqual(cli("init", "--dir", d[n], "--name", n, "--environment-id", "e")[0], 2)
        common = ("--serve", "t3=127.0.0.1:3773", "--call", "t3=127.0.0.1:13773")
        code, _, err = cli("configure", "--dir", d["alpha"], "--peer-file", f"{self.tmp}/beta.json", "--listen", "10.0.0.1:18577",
                           "--source", "10.0.0.2", *common, "--grant", "work-in,work-out,manage-out", "--days", "30")
        self.assertEqual((code, err), (0, ""))
        code, _, err = cli("configure", "--dir", d["beta"], "--peer-file", f"{self.tmp}/alpha.json", "--dial", "10.0.0.1:18577", *common,
                           "--grant", "work-in,work-out,manage-in", "--manage-t3", "/opt/t3", "--manage-base", "/home/x/.t3",
                           "--run-index", "/opt/fleet-mesh")
        self.assertEqual((code, err), (0, ""))
        again = ("configure", "--dir", d["alpha"], "--peer-file", f"{self.tmp}/beta.json", "--listen", "10.0.0.1:18577",
                 "--source", "10.0.0.2", *common, "--grant", "work-in,work-out,manage-out", "--days", "30")
        self.assertEqual((cli(*again)[0], cli(*again, "--replace")[0]), (2, 0))
        lay = M.Layout(d["beta"])
        c = M.load_config(lay)
        self.assertEqual(c["manage"]["links"], {"env-alpha": "http://127.0.0.1:13773"})
        units = M.services(lay, c)
        self.assertEqual(list(units), ["fleet-mesh-alpha.service", "fleet-mesh-alpha-manage.service"])
        text = M.render("fleet-mesh-alpha.service", units["fleet-mesh-alpha.service"], "alpha").decode()
        for line in ("Restart=always", "WatchdogSec=20", "ProtectHome=tmpfs", f"BindPaths={lay.dir}", "StartLimitIntervalSec=0", "LimitCORE=0"):
            self.assertIn(line + "\n", text)
        # As chaves ficam fora do alcance da gestão e um socket configurado fora da pasta é montado na ligação.
        self.assertIn(("InaccessiblePaths", str(lay.keys)), units["fleet-mesh-alpha-manage.service"]["service"])
        far = M.services(lay, c | {"call": {"t3": "unix:/run/x/far"}})["fleet-mesh-alpha.service"]["service"]
        self.assertIn(("BindPaths", f"{lay.dir} /run/x"), far)
        self.assertEqual(cli("health", "--dir", lay.dir)[0], 4)
        self.assertEqual(cli("authorize", "--dir", d["alpha"], "manage-in")[0], 2)
        # Revogar funciona com o serviço parado.
        code, out, _ = cli("revoke", "--dir", d["alpha"], "work-in", "manage-out")
        self.assertEqual((code, json.loads(out)["running"]), (0, False))
        g = M.Grants(M.Layout(d["alpha"]), M.load_config(M.Layout(d["alpha"])))
        self.assertEqual(g.state(), {"work-in": "revoked", "work-out": "active", "manage-out": "revoked"})


FAKE_T3 = """#!/usr/bin/env python3
import json, sys
a = sys.argv[1:]
assert a[-2:] == ["--base-dir", "{base}"]
if a[:3] == ["auth", "session", "list"]:
    print(json.dumps([dict(sessionId="s-link", subject="mcp-client", client=dict(label="T3 Code · alpha")),
                      dict(sessionId="s-phone", subject="phone", client=dict(label="iPhone"))]))
else:
    print(json.dumps([a[:-2], sys.stdin.read()]))
"""


class Managing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rc34-", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        lab = Lab(self.tmp)
        self.lay, base = lab.lay["beta"], Path(self.tmp) / "t3base"
        (base / "userdata").mkdir(parents=True)
        import sqlite3
        with contextlib.closing(sqlite3.connect(base / "userdata/statev2.sqlite")) as db:
            db.execute("CREATE TABLE projection_projects (project_id TEXT, title TEXT)")
            db.executemany("INSERT INTO projection_projects VALUES (?, ?)", [("p-proof", "fleet-mesh-" + "a" * 16), ("p-real", "Trabalho")])
            db.commit()
        (base / "userdata/environment-id").write_text("env-beta\n")
        t3 = Path(self.tmp) / "t3"
        t3.write_text(FAKE_T3.replace("{base}", str(base)))
        index = Path(self.tmp) / "index"
        index.write_text('#!/bin/sh\necho "$1 $2"; cat\n')
        t3.chmod(0o700), index.chmod(0o700)
        config = lab.configure("beta", (*ALL, "manage-in"), manage={
            "t3": str(t3), "baseDir": str(base), "runIndex": str(index), "links": {"env-alpha": "http://127.0.0.1:13773"}})
        self.base, self.m = base, M.Manager(self.lay, config)

    def ask(self, *args, stdin=""):
        return self.m.answer({"op": "t3", "args": list(args), "stdin": stdin})

    def test_allowed(self):
        for args, stdin in ((("environment", "list", "--json"), ""), (("auth", "session", "revoke", "s-link"), ""),
                            (("environment", "unlink", "env-alpha"), ""), (("project", "remove", "p-proof", "--force"), ""),
                            (("environment", "link", "--from", "-", "--access", "full-access"), "http://127.0.0.1:13773 CODE\n"),
                            (("auth", "pairing", "create", "--ttl", "2m", "--label", "fleet-mesh", "--json"), "")):
            code, out = self.ask(*args, stdin=stdin)
            self.assertEqual((code, json.loads(out)), (0, [list(args), stdin]))
        self.assertEqual([s["sessionId"] for s in json.loads(self.ask("auth", "session", "list", "--json")[1])], ["s-link"])
        self.assertEqual(self.m.answer({"op": "index", "stdin": "{}"}), (0, f"--run-index {self.base}\n{{}}"))

    def test_refused(self):
        for args, stdin in ((("auth", "session", "revoke", "s-phone"), ""), (("project", "remove", "p-real", "--force"), ""),
                            (("project", "remove", "p-none", "--force"), ""), (("environment", "unlink", "env-other"), ""),
                            (("auth", "session", "issue", "--json"), ""), (("serve",), ""), (("--help",), ""),
                            (("environment", "list", "--json", "--base-dir", "/x"), ""), (("auth", "session", "revoke", "--json"), ""),
                            (("auth", "pairing", "create", "--ttl", "30d", "--label", "fleet-mesh", "--json"), ""),
                            (("environment", "link", "--from", "-", "--access", "full-access"), "http://evil:1 CODE\n"),
                            (("environment", "link", "--from", "-", "--access", "full-access"), "http://127.0.0.1:13773 A\nhttp://x B\n"),
                            (("environment", "list", "--json"), "x")):
            with self.subTest(args=args), self.assertRaises(M.Refused):
                self.ask(*args, stdin=stdin)
        (self.base / "userdata/environment-id").write_text("env-other")
        with self.assertRaises(M.Refused):
            self.ask("environment", "list", "--json")


class ManageOverLink(Base):
    async def test_manager_reaches_only_when_authorised(self):
        """O pedido do gestor em alpha atravessa a ligação e corre em beta."""
        lab = Lab(self.tmp)
        base = Path(self.tmp) / "t3base"
        (base / "userdata").mkdir(parents=True)
        (base / "userdata/environment-id").write_text("env-beta\n")
        t3 = Path(self.tmp) / "t3"
        t3.write_text(FAKE_T3.replace("{base}", str(base)))
        t3.chmod(0o700)
        lab.configure("alpha", (*ALL, "manage-out"))
        lab.configure("beta", (*ALL, "manage-in"), manage={"t3": str(t3), "baseDir": str(base), "runIndex": str(t3),
                                                            "links": {"env-alpha": "http://127.0.0.1:13773"}})
        p = subprocess.Popen([sys.executable, "-IB", str(HERE / "fleet_mesh_link.py"), "manage", "--dir", str(lab.lay["beta"].dir)],
                             stdout=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        a, b = await self.start(lab, "alpha"), await self.start(lab, "beta")
        await self.ready(a, b)
        await until(lab.lay["beta"].manage.exists)

        def ask(*args):
            return subprocess.run([sys.executable, "-IB", str(HERE / "fleet_mesh_link.py"), "t3", "--dir", str(lab.lay["alpha"].dir), *args],
                                  capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        run = asyncio.get_running_loop().run_in_executor
        r = await run(None, ask, "environment", "list", "--json")
        self.assertEqual((r.returncode, json.loads(r.stdout)[0]), (0, ["environment", "list", "--json"]))
        self.assertEqual((await run(None, ask, "serve")).returncode, 126)
        self.assertEqual(cli("authorize", "--dir", lab.lay["beta"].dir, "work-in", "--days", "1")[0], 0)
        await asyncio.sleep(2.5)
        self.assertIsNone(p.poll())
        # Cortar o trabalho não corta a gestão, para o gestor ainda poder revogar no T3.
        M.write_json(lab.lay["beta"].revoked, {"version": 1, "revoked": {"work-in": {"at": M.stamp()}}})
        self.assertEqual((await run(None, ask, "environment", "list", "--json")).returncode, 0)
        M.write_json(lab.lay["beta"].revoked, {"version": 1, "revoked": {"manage-in": {"at": M.stamp()}}})
        self.assertEqual((await run(None, ask, "environment", "list", "--json")).returncode, 69)


FAKE_SYSTEMCTL = """#!{py}
import json, os, signal, subprocess, sys, time
root = {root!r}
a = sys.argv[2:]
open(root + "/calls", "a").write(" ".join(a) + "\\n")
if os.path.exists(root + "/fail") and a[0] == "restart": sys.exit(1)
pidfile = root + "/pid"
if a[0] == "restart" or a[:2] == ["disable", "--now"]:
    if os.path.exists(pidfile):
        os.kill(int(open(pidfile).read()), signal.SIGTERM); time.sleep(1); os.unlink(pidfile)
if a[0] == "restart":
    p = subprocess.Popen([sys.executable, "-IB", {runner!r}, "run", "--dir", {dir!r}], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    open(pidfile, "w").write(str(p.pid))
"""


class Installing(unittest.TestCase):
    def test_cycle(self):
        tmp = tempfile.mkdtemp(prefix="rc34-", dir="/tmp")
        self.addCleanup(shutil.rmtree, tmp, True)
        lab, lay = Lab(tmp), None
        lay = lab.lay["beta"]
        fake = Path(tmp) / "systemctl"
        fake.write_text(FAKE_SYSTEMCTL.format(py=sys.executable, root=tmp, runner=str(lay.runner), dir=str(lay.dir)))
        fake.chmod(0o700)
        unit = Path(tmp) / "xdg/systemd/user/fleet-mesh-alpha.service"
        config = lay.config.read_bytes()
        with mock.patch.object(M, "SYSTEMCTL", str(fake)), mock.patch.object(M.platform, "system", lambda: "Linux"), \
                mock.patch.object(M, "birth", lambda pid: str(pid) if subprocess.run(["/bin/ps", "-p", str(pid)], capture_output=True).returncode == 0 else None), \
                mock.patch.object(M, "alive", lambda run: bool(run.get("process")) and M.birth(run["process"]["pid"]) is not None), \
                mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp + "/xdg"}):
            self.assertEqual(cli("install", "--dir", lay.dir, "--python", "/usr/bin/false")[0], 2)
            code, out, _ = cli("install", "--dir", lay.dir, "--python", sys.executable, "--json")
            self.assertEqual((code, unit.exists(), len(json.loads(out)["files"])), (0, False, 2))
            # Falha na ativação: volta ao que havia.
            (Path(tmp) / "fail").touch()
            self.assertEqual(cli("install", "--dir", lay.dir, "--python", sys.executable, "--apply")[0], 5)
            self.assertFalse(unit.exists() or lay.runner.exists() or lay.journal.exists())
            (Path(tmp) / "fail").unlink()
            code, out, err = cli("install", "--dir", lay.dir, "--python", sys.executable, "--apply", "--json")
            self.assertEqual((code, json.loads(out)["state"], err), (0, "waiting", ""))
            self.assertEqual(json.loads(cli("install", "--dir", lay.dir, "--python", sys.executable, "--json")[1])["action"], "none")
            # Um ficheiro alterado por fora nunca é apagado.
            text = unit.read_bytes()
            unit.write_bytes(text + b"#\n")
            self.assertEqual(cli("install", "--dir", lay.dir, "--python", sys.executable)[0], 3)
            self.assertEqual(cli("uninstall", "--dir", lay.dir, "--apply")[0], 2)
            unit.write_bytes(text)
            self.assertEqual(cli("uninstall", "--dir", lay.dir, "--apply")[0], 0)
            self.assertFalse(unit.exists() or lay.runner.exists() or lay.run.exists())
            self.assertEqual(lay.config.read_bytes(), config)
            self.assertEqual(cli("uninstall", "--dir", lay.dir, "--apply", "--purge")[0], 0)
            self.assertFalse(lay.dir.exists())


if __name__ == "__main__":
    unittest.main()
