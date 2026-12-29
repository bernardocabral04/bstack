"""fleet-cpa-backend contra uma gestão CPA simulada, com o ETag, o If-Match e a lista vazia do CPA 8.1.27.

O comportamento do CPA real é provado em tests/cloud/rc56/cpa.
"""

import hashlib
import json
import os
import subprocess as sp
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "fleet-cpa-backend"
SERVER = "0f8fad5b-d9cb-469f-a165-70867728950e"
KEY, OTHER, ADMIN = "fg1-" + "k" * 43, "other-" + "o" * 24, "adm-" + "a" * 24
SOON = "2999-01-01T00:00:00Z"


class Fake(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.keys, self.writes, self.denied, self.race, self.etag, self.status = [OTHER], 0, 0, [], True, None
        self.live, self.lag = None, 0
        super().__init__(("127.0.0.1", 0), self.Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def tag(self):
        return '"%s"' % hashlib.sha256(json.dumps(self.keys).encode()).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, code, body, tag=False):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("X-Cpa-Server-Id", SERVER)
            if tag and self.server.etag:
                self.send_header("ETag", self.server.tag())
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def go(self):
            srv = self.server
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path == "/v1/models":
                key = self.headers.get("Authorization", "")[7:]
                live = srv.keys if srv.live is None else srv.live
                return self.reply(200 if not live or key in live else 401, {})
            if self.headers.get("X-Management-Key") != ADMIN:
                srv.denied += 1
                return self.reply(401, {})
            if srv.status:
                return self.reply(srv.status, {"error": "x"})
            if self.command == "GET":
                self.reply(200, srv.keys, tag=True)
                if srv.race:
                    srv.keys = srv.keys + [srv.race.pop()]
                return None
            if self.headers.get("If-Match") != srv.tag():
                return self.reply(412, {"error": "precondition_failed"})
            if srv.lag:
                # O CPA responde à gestão antes de o plano de dados ver a alteração.
                srv.live = srv.keys
                timer = threading.Timer(srv.lag, lambda: setattr(srv, "live", None))
                timer.daemon = True
                timer.start()
            srv.keys, srv.writes = json.loads(body), srv.writes + 1
            return self.reply(200, {"status": "ok"})

        do_GET = do_PUT = go


class Backend(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.pool = Fake()
        self.addCleanup(self.pool.server_close)
        self.addCleanup(self.pool.shutdown)
        (self.dir / "admin.key").write_text(ADMIN + "\n")
        self.configure()

    def configure(self, **change):
        cfg = {"version": 1, "pool": "work", "url": "http://127.0.0.1:%d" % self.pool.server_address[1],
               "serverId": SERVER, "managementKey": str(self.dir / "admin.key"), **change}
        (self.dir / "cpa.json").write_text(json.dumps({k: v for k, v in cfg.items() if v is not None}))

    def run_it(self, *args, key=KEY, **env):
        p = sp.run([str(BACKEND), str(self.dir / "cpa.json"), *args], input=key, capture_output=True, text=True,
                   env={"PATH": os.environ["PATH"], **env}, timeout=40, check=False)
        self.assertNotIn(KEY, p.stdout + p.stderr)
        self.assertNotIn(ADMIN, p.stdout + p.stderr)
        self.assertNotIn(OTHER, p.stdout + p.stderr)
        return p.returncode, p.stderr.strip().removeprefix("fleet-cpa-backend: ") or p.stdout

    def add(self, **env):
        return self.run_it("add", "work", "g-1", SOON_OK, **env)

    def remove(self):
        return self.run_it("remove", "work", "g-1")

    def test_add_and_remove_are_idempotent(self):
        self.assertEqual([self.add()[0], self.add()[0]], [0, 0])
        self.assertEqual((self.pool.keys, self.pool.writes), ([OTHER, KEY], 1))
        self.assertEqual([self.remove()[0], self.remove()[0]], [0, 0])
        self.assertEqual((self.pool.keys, self.pool.writes), ([OTHER], 2))

    def test_concurrent_write_is_kept(self):
        # A lista muda depois de cada leitura: a da verificação e a que serve de base à escrita.
        self.pool.race = ["late-2", "late-1"]
        self.assertEqual(self.add()[0], 0)
        self.assertEqual(self.pool.keys, [OTHER, "late-1", "late-2", KEY])

    def test_success_waits_until_the_pool_really_changed(self):
        self.pool.lag = 0.6
        for op in (self.add, self.remove):
            self.assertEqual((op()[0], self.pool.live), (0, None))
        self.pool.lag = 60
        self.assertEqual(self.add(), (3, "key_not_accepted"))

    def test_last_key_leaves_a_guard(self):
        self.pool.keys = [KEY]
        self.assertEqual(self.remove()[0], 0)
        guard, = self.pool.keys
        self.assertRegex(guard, r"^fgx-[\w-]{43}$")

    def test_open_pool_is_left_as_it_is(self):
        self.pool.keys = []
        self.assertEqual((self.add(), self.remove(), self.pool.writes), ((3, "pool_open"), (3, "pool_open"), 0))

    def test_nothing_is_written_without_identity_version_or_a_plain_list(self):
        self.configure(serverId="1" * 8 + SERVER[8:])
        self.assertEqual(self.add(), (3, "pool_identity_mismatch"))
        self.configure(serverId=None)
        self.assertEqual(self.add(), (2, "pool_not_pinned"))
        self.assertEqual(self.run_it("check")[0], 3)
        self.configure()
        self.pool.etag = False
        self.assertEqual(self.add(), (5, "management_unsupported"))
        self.pool.etag, self.pool.keys = True, [OTHER, 12]
        self.assertEqual(self.add(), (3, "list_unsupported"))
        self.pool.keys, self.pool.status = [OTHER], 500
        self.assertEqual(self.add(), (3, "management_failed"))
        self.assertEqual(self.pool.writes, 0)

    def test_refused_credential_is_not_sent_again(self):
        (self.dir / "admin.key").write_text("wrong")
        self.assertEqual([self.add(), self.remove(), self.remove()], [(5, "management_denied")] * 3)
        self.assertEqual(self.pool.denied, 1)
        (self.dir / "admin.key").write_text(ADMIN)
        self.assertEqual(self.add()[0], 0)

    def test_addition_that_outlived_its_issuer_is_dropped(self):
        self.assertEqual(self.add(FLEET_ISSUER_PID="1"), (3, "issuer_gone"))
        self.assertEqual(self.add(FLEET_ISSUER_PID=str(os.getpid()))[0], 0)

    def test_arguments_and_files(self):
        self.assertEqual(self.run_it("add", "personal", "g-1", SOON_OK), (2, "pool_mismatch"))
        self.assertEqual(self.run_it("add", "work", "g-1", SOON), (2, "expiry_invalid"))
        self.assertEqual(self.run_it("add", "work", "g-1", "2020-01-01T00:00:00Z"), (2, "expiry_invalid"))
        self.assertEqual(self.run_it("add", "work", "g-1", SOON_OK, key=OTHER), (2, "key_invalid"))
        self.assertEqual(self.run_it("purge"), (2, "usage"))
        self.configure(url="http://203.0.113.7:8318")
        self.assertEqual(self.add(), (2, "pool_public"))
        self.configure()
        (self.dir / "admin.key").chmod(0o644)
        self.assertEqual(self.add(), (2, "insecure"))
        self.assertEqual((self.pool.writes, self.pool.denied), (0, 0))

    def test_check_reports_counts_only(self):
        self.pool.keys = [OTHER, KEY]
        code, out = self.run_it("check")
        out = json.loads(out)
        self.assertEqual((code, out["clientKeys"], out["fleetKeys"], out["anonymous"], out["serverId"]), (0, 2, 1, 401, SERVER))


def soon():
    import datetime as dt
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


SOON_OK = soon()

if __name__ == "__main__":
    unittest.main()
