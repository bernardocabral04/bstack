"""RC32 private channel: the real guest text run locally, then the action through the fake Claude."""

import asyncio
import base64
import hashlib
import http.client
import io
import json
import os
import secrets
import tempfile
import time
import unittest
import uuid
import zipfile
from pathlib import Path

import support
from channel_vm import LocalVM, bins, encrypt, free_port
from fake_claude import VM, FakeClaude
from fleet_anthropic import guest
from fleet_anthropic.actions import Adapter
from fleet_anthropic.protocol import Stop, parse_request
from test_actions import LIMITS, Clock

MARKER = "0123456789abcdef"
NAME = "rc32-0123456789"


def package(body='from pathlib import Path\nPath("closed").touch()\n'):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("__main__.py", body)
    return buf.getvalue()


def put(port, token, data):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        c.request("PUT", "/package", data, {"Authorization": "Bearer " + token})
        return c.getresponse().status
    finally:
        c.close()


def wait_for(predicate, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.1)
    return False


class Guest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = "cse_" + secrets.token_hex(12)
        self.boot, self.eid = str(uuid.uuid4()), "env-" + secrets.token_hex(8)
        self.vm = LocalVM(Path(tmp.name).resolve(), session_id=self.session, boot=self.boot, eid=self.eid,
                          name=NAME)
        self.addCleanup(self.vm.close)
        self.vm.serve_t3()
        self.rpc, self.catalog = free_port(), free_port()
        self.pins = bins(self.vm)

    def params(self, mode, **extra):
        base = {"kind": "CHANNEL", "marker": MARKER, "mode": mode, "dir": self.vm.dir, "port": self.vm.port,
                "eid": self.eid, "sid": hashlib.sha256(self.session.encode()).hexdigest(), "boot": self.boot,
                "name": NAME, "seal": "", "image": [], "t3": "", "checks": [], "rpc": self.rpc,
                "catalog": self.catalog, "archive": [],
                "bins": [[n, self.pins[n]["path"], self.pins[n]["sha256"]] for n in ("tailscale", "tailscaled")]}
        return {**base, **extra}

    def code(self, text):
        return text.split()[-1]

    def key(self):
        text = self.vm.run(self.params("channel-key"))
        self.assertEqual(self.code(text), "ok", text)
        return guest.channel_extra(text, "channel-key", MARKER)

    def open(self, cipher, digest):
        p = self.params("channel-open", cipher=cipher, digest=digest)
        self.vm.start(dict(p, mode="channel-serve"))
        return self.vm.run(p)

    def test_identity_is_checked_before_any_effect(self):
        for field in ("sid", "boot", "eid"):
            with self.subTest(field=field):
                text = self.vm.run(self.params("channel-key", **{field: "0" * 64 if field == "sid" else "x" * 12}))
                self.assertEqual(self.code(text), "identity_mismatch")
                self.assertFalse(self.vm.channel.exists())
        self.vm.stop_t3()
        self.assertEqual(self.code(self.vm.run(self.params("channel-key"))), "server_unavailable")
        self.assertFalse(self.vm.channel.exists())

    def test_key_is_private_stable_and_single_use(self):
        first = self.key()
        self.assertEqual(self.vm.channel.stat().st_mode & 0o777, 0o700)
        self.assertEqual(first, self.key())  # a duplicate delivery shows the same key
        (self.vm.channel / "opened").touch()
        self.assertEqual(self.code(self.vm.run(self.params("channel-key"))), "channel_used")

    def test_open_upload_run_and_cleanup(self):
        pub = self.key()
        auth, token = "tskey-auth-" + secrets.token_hex(16), secrets.token_urlsafe(32)
        self.vm.net.allow(auth)
        data = package()
        text = self.open(encrypt(pub, {"a": auth, "t": token}), hashlib.sha256(data).hexdigest())
        self.assertEqual(self.code(text), "ok", text)
        self.assertEqual(guest.channel_extra(text, "channel-open", MARKER), (self.vm.net.node, "100.64.0.20"))
        self.assertEqual(self.vm.net.host, NAME)
        self.assertEqual((self.vm.net.dir / "keys").read_text().split(), [])  # the key was used once
        self.assertFalse((self.vm.channel / "key.pem").exists())
        self.assertFalse((self.vm.channel / "authkey").exists())
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "channel_open")
        self.assertEqual(put(self.rpc, "wrong" * 8, data), 403)
        self.assertEqual(put(self.rpc, token, data + b"x"), 403)
        self.assertEqual(put(self.rpc, token, data), 201)
        self.assertTrue(wait_for(lambda: (self.vm.channel / "channel-closed").exists()))
        self.assertEqual(sorted(os.listdir(self.vm.channel)), ["channel-closed", "closed", "opened"])
        self.assertEqual(self.vm.net.host, "")  # logged out: the ephemeral node is gone
        self.assertEqual(self.vm.net.calls(), ["up", "status", "logout"])
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ok")
        self.assertEqual(self.code(self.vm.run(self.params("channel-key"))), "channel_used")

    def test_authenticated_abort_closes_without_a_package(self):
        pub = self.key()
        auth, token = "tskey-auth-" + secrets.token_hex(16), secrets.token_urlsafe(32)
        self.vm.net.allow(auth)
        self.assertEqual(self.code(self.open(encrypt(pub, {"a": auth, "t": token}), "a" * 64)), "ok")

        def delete(bearer):
            c = http.client.HTTPConnection("127.0.0.1", self.rpc, timeout=10)
            try:
                c.request("DELETE", "/package", headers={"Authorization": "Bearer " + bearer})
                return c.getresponse().status
            finally:
                c.close()
        self.assertEqual(delete("x" * 43), 403)
        self.assertEqual(delete(token), 200)
        self.assertTrue(wait_for(lambda: (self.vm.channel / "channel-closed").exists()))
        self.assertEqual(self.vm.net.host, "")
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ok")

    def test_stopped_task_cleans_up_even_when_logout_is_unavailable(self):
        pub = self.key()
        auth, token = "tskey-auth-" + secrets.token_hex(16), secrets.token_urlsafe(32)
        self.vm.net.allow(auth)
        self.assertEqual(self.code(self.open(encrypt(pub, {"a": auth, "t": token}), "a" * 64)), "ok")
        # Model a daemon that is already unreachable. SIGTERM alone races the
        # simulator's socket removal against the guest's fallback logout.
        (self.vm.channel / "ts.sock").unlink()
        self.vm.close()  # SIGTERM to the whole task group, as when the platform stops it
        # Files are still removed. tailscaled stopped with the group, so no orphan stays online; the
        # offline ephemeral node is left for the controller's close to remove through the hook.
        self.assertTrue((self.vm.channel / "channel-closed").exists())
        self.assertEqual(self.vm.net.calls(), ["up", "status"])
        self.vm.serve_t3()
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ok")

    def test_one_check_waits_for_daemon_cleanup_after_peer_closed(self):
        import threading

        self.key()
        self.vm.run(self.params("channel-discard"))
        marker = self.vm.channel / "channel-closed"
        marker.unlink()
        (self.vm.channel / "closed").touch()
        timer = threading.Timer(0.6, marker.touch)
        timer.start()
        try:
            self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ok")
        finally:
            timer.join()

    def test_duplicate_daemon_never_runs_twice(self):
        pub = self.key()
        auth, token = "tskey-auth-" + secrets.token_hex(16), secrets.token_urlsafe(32)
        self.vm.net.allow(auth)
        p = self.params("channel-open", cipher=encrypt(pub, {"a": auth, "t": token}), digest="a" * 64)
        self.vm.start(dict(p, mode="channel-serve"))
        self.assertEqual(self.code(self.vm.run(p)), "ok")
        second = self.vm.start(dict(p, mode="channel-serve"))
        self.assertEqual(second.wait(timeout=60), 0)
        self.assertEqual(self.vm.net.calls().count("up"), 1)

    def test_wrong_binary_never_joins_and_cleans_up(self):
        pub = self.key()
        auth = "tskey-auth-" + secrets.token_hex(16)
        self.vm.net.allow(auth)
        self.pins["tailscaled"]["sha256"] = "0" * 64
        text = self.open(encrypt(pub, {"a": auth, "t": secrets.token_urlsafe(32)}), "a" * 64)
        self.assertEqual(self.code(text), "tailscale_mismatch")
        self.assertTrue(wait_for(lambda: (self.vm.channel / "channel-closed").exists()))
        self.assertEqual(self.vm.net.calls(), [])
        self.assertIn(auth, (self.vm.net.dir / "keys").read_text())  # unused: the controller revokes it
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ok")

    def test_bad_cipher_is_refused_and_the_key_removed(self):
        self.key()
        other = base64.b64encode(os.urandom(384)).decode()
        self.assertEqual(self.code(self.open(other, "a" * 64)), "cipher_invalid")
        self.assertTrue(wait_for(lambda: (self.vm.channel / "channel-closed").exists()))
        self.assertFalse((self.vm.channel / "key.pem").exists())

    def test_discard_before_open(self):
        self.assertEqual(self.code(self.vm.run(self.params("channel-discard"))), "ok")  # nothing there
        self.key()
        self.assertEqual(self.code(self.vm.run(self.params("channel-discard"))), "ok")
        self.assertEqual(os.listdir(self.vm.channel), ["channel-closed"])
        self.assertEqual(self.code(self.vm.run(self.params("channel-discard"))), "ok")
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ok")

    def test_check_reports_residue(self):
        self.key()
        self.vm.run(self.params("channel-discard"))
        (self.vm.home / ".agents").mkdir()
        self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "agent_home_present")
        (self.vm.home / ".agents").rmdir()
        with __import__("socket").socket() as s:
            s.bind(("127.0.0.1", self.rpc))
            s.listen()
            self.assertEqual(self.code(self.vm.run(self.params("channel-check"))), "ports_busy")


class ChannelVM(VM):
    """The fake session VM, running channel commands through the real guest text."""
    local = None

    def run(self, params):
        if not params["mode"].startswith("channel-"):
            return super().run(params)
        self.runs.append(params["mode"])
        if params["mode"] == "channel-open":
            self.local.start(dict(params, mode="channel-serve"))
        return self.local.run(params)


class Action(unittest.TestCase):
    """The adapter action: journal identity, one message per request, extra lines, no resend."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.web = FakeClaude()
        self.port = free_port()
        self.rpc, self.catalog = free_port(), free_port()
        self.vm = None
        import fake_claude
        original = fake_claude.Session.__init__

        def init(session, sid):
            original(session, sid)
            session.vm = ChannelVM(sid)
            self.vm = LocalVM(self.root / sid, session_id="cse_" + sid.removeprefix("session_"),
                              boot=session.vm.boot, eid=session.vm.eid, name="lab-1", port=self.port)
            self.vm.serve_t3()
            self.addCleanup(self.vm.close)
            session.vm.local = self.vm
        fake_claude.Session.__init__ = init
        self.addCleanup(setattr, fake_claude.Session, "__init__", original)
        self.home = None

    def adapter(self):
        if self.home is None:
            # Pins are only known once the VM exists; the binaries are written by LocalVM.
            self.home = support.make_home()
        clock = Clock()
        return Adapter(support.load(self.home), browser=self.web.factory, ready=lambda cfg: None,
                       sleep=clock.sleep, clock=clock, limits=LIMITS)

    def configure(self):
        cfg = self.home / ".config/fleet/anthropic.json"
        data = json.loads(cfg.read_text())
        data["targets"]["default"]["channel"] = {"rpcPort": self.rpc, "catalogPort": self.catalog, **bins(self.vm)}
        cfg.write_text(json.dumps(data))

    def act(self, action, **fields):
        return asyncio.run(self.adapter().run(parse_request(support.request(action, **fields))))

    def bootstrapped(self):
        r = self.act("create", profile={})
        self.assertEqual(r["status"], "ok", r)
        ext = r["externalId"]
        b = self.act("bootstrap", externalId=ext, port=self.port, profile={})
        self.assertEqual(b["status"], "ok", b)
        return ext, b["environmentId"]

    def channel(self, stage, rid, ext, eid, **extra):
        return self.act("channel", requestId=rid, externalId=ext, environmentId=eid, port=self.port,
                        profile={}, channel={"stage": stage, **extra})

    def test_unconfigured_blocks_before_sending(self):
        ext, eid = self.bootstrapped()
        sends = self.web.sends
        r = self.channel("key", "k1", ext, eid)
        self.assertEqual((r["status"], r["reason"]), ("blocked", "channel_unconfigured"))
        self.assertEqual(self.web.sends, sends)

    def test_wrong_identity_never_sends(self):
        ext, eid = self.bootstrapped()
        self.configure()
        sends = self.web.sends
        r = self.channel("key", "k1", ext, "env-" + "0" * 16)
        self.assertEqual((r["status"], r["reason"]), ("failed", "environment_mismatch"))
        r = self.act("channel", requestId="k2", externalId=ext, environmentId=eid, port=self.port + 1,
                     profile={}, channel={"stage": "key"})
        self.assertEqual(r["reason"], "port_mismatch")
        self.assertEqual(self.web.sends, sends)

    def test_key_open_check_and_replay(self):
        ext, eid = self.bootstrapped()
        self.configure()
        sends = self.web.sends
        k = self.channel("key", "k1", ext, eid)
        self.assertEqual((k["status"], k["reason"]), ("ok", "channel_key_ready"), k)
        self.assertEqual(self.channel("key", "k1", ext, eid), k)  # replay from the journal
        self.assertEqual(self.web.sends, sends + 1)
        auth, token = "tskey-auth-" + secrets.token_hex(16), secrets.token_urlsafe(32)
        self.vm.net.allow(auth)
        data = package()
        cipher = encrypt(k["publicKey"], {"a": auth, "t": token})
        o = self.channel("open", "o1", ext, eid, cipher=cipher, digest=hashlib.sha256(data).hexdigest())
        self.assertEqual((o["status"], o["reason"], o["nodeKey"], o["address"]),
                         ("ok", "channel_opened", self.vm.net.node, "100.64.0.20"), o)
        r = self.channel("open", "o1", ext, eid, cipher=encrypt(k["publicKey"], {"a": auth, "t": token}),
                         digest=hashlib.sha256(data).hexdigest())
        self.assertEqual((r["status"], r["reason"]), ("failed", "request_mismatch"))
        self.assertEqual(self.web.sends, sends + 2)
        self.assertEqual(put(self.rpc, token, data), 201)
        self.assertTrue(wait_for(lambda: (self.vm.channel / "channel-closed").exists()))
        c = self.channel("check", "c1", ext, eid)
        self.assertEqual((c["status"], c["reason"]), ("ok", "channel_closed"), c)
        self.assertEqual(self.web.sends, sends + 3)

    def test_lost_proof_is_uncertain_and_never_resent(self):
        ext, eid = self.bootstrapped()
        self.configure()
        self.web.respond = False
        sends = self.web.sends
        r = self.channel("key", "k1", ext, eid)
        self.assertEqual((r["status"], r["reason"]), ("uncertain", "result_pending"))
        r = self.channel("key", "k1", ext, eid)
        self.assertEqual(r["status"], "uncertain")
        self.assertEqual(self.web.sends, sends + 1)
        # A different request is refused while the first has no proof: nothing else is sent.
        r = self.channel("discard", "d1", ext, eid)
        self.assertEqual((r["status"], r["reason"]), ("blocked", "previous_unconfirmed"))
        self.assertEqual(self.web.sends, sends + 1)
        (session,) = self.web.sessions.values()
        self.web.complete(session)
        r = self.channel("key", "k1", ext, eid)
        self.assertEqual((r["status"], r["reason"]), ("ok", "channel_key_ready"))
        self.assertEqual(self.web.sends, sends + 1)

    def test_garbled_key_line_fails(self):
        text = f"FLEET_CHANNELKEY {MARKER} {'0' * 64} {base64.b64encode(os.urandom(422)).decode()}"
        with self.assertRaises(Stop):
            guest.channel_extra(text, "channel-key", MARKER)

    def test_request_shapes(self):
        base = json.loads(support.request("channel", channel={"stage": "key"}))
        for bad in ({"stage": "nope"}, {"stage": "key", "cipher": "x"}, {"stage": "open"},
                    {"stage": "open", "cipher": "A" * 511, "digest": "a" * 64},
                    {"stage": "open", "cipher": "A" * 512, "digest": "A" * 64}):
            with self.subTest(bad=bad), self.assertRaises(Stop):
                parse_request(json.dumps({**base, "channel": bad}).encode())
        with self.assertRaises(Stop):
            parse_request(support.request("verify", channel={"stage": "key"}))


if __name__ == "__main__":
    unittest.main()
