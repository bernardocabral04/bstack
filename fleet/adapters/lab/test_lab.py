"""Private hook tests. No real tailnet, Work pool, account or browser."""

import datetime as dt
import hashlib
import json
import os
import runpy
import socket
import subprocess as sp
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock

HOOK = Path(__file__).resolve().with_name("fleet-lab")
MODULE = runpy.run_path(str(HOOK))
Lab, Rejected = MODULE["Lab"], MODULE["Rejected"]
NAME = "rc32-0123456789"
EXT = "ant-" + "a" * 32
SCOPE = {
    "name": NAME,
    "tag": "tag:fleet-lab",
    "tailnet": "lab.ts.net",
    "workHost": "100.80.1.1",
}
NODE = {
    "hostname": NAME,
    "nodeId": "node1",
    "nodeKey": "nodekey:" + "c" * 64,
    "tags": [SCOPE["tag"]],
    "isEphemeral": True,
}


class Proof(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        src = self.root / "config.json"
        src.write_text(json.dumps(SCOPE))
        src.chmod(0o600)
        self.lab = Lab(self.root)
        self.calls = []
        self.nodes = []
        self.lab.api = self.api

    def api(self, method, path, body=None):
        self.calls.append((method, path))
        if method == "GET":
            return {"devices": self.nodes}
        if method == "DELETE":
            if path.startswith("/device/"):
                self.nodes.clear()
            return {}
        return {
            "id": "key123",
            "key": "tskey-auth-" + "x" * 28,
            "expires": (
                dt.datetime.now(dt.UTC) + dt.timedelta(seconds=895)
            ).isoformat(),
            "capabilities": body["capabilities"],
        }

    def issue(self):
        return self.lab.tailnet("issue", NAME, "1", EXT)

    def test_scoped_cleanup(self):
        doc = self.issue()
        self.assertEqual(self.issue(), doc)
        self.assertEqual(sum(m == "POST" for m, _ in self.calls), 1)
        self.assertFalse(doc["reusable"])
        self.assertTrue(doc["ephemeral"])
        self.nodes.append(NODE.copy())
        self.lab.tailnet("nodes", NAME)
        with self.assertRaises(ValueError):
            self.lab.tailnet("revoke", "other")
        self.lab.tailnet("revoke", "key123")
        self.assertNotIn(doc["key"], self.lab.path.read_text())
        self.nodes[0]["nodeKey"] = "nodekey:" + "a" * 64
        with self.assertRaises(ValueError):
            self.lab.tailnet("remove", "node1")
        self.nodes[0] = NODE.copy()
        self.lab.tailnet("remove", "node1")
        self.assertFalse(self.nodes)
        with self.assertRaises(ValueError):
            self.issue()

    def test_missing_token_before_and_after_intent(self):
        def run():
            result = sp.run([HOOK, self.root, "tailnet", "issue", NAME, "1", EXT],
                            env={"PATH": "/usr/bin:/bin", "HOME": str(self.root)}, capture_output=True)
            self.assertEqual((result.stdout, result.stderr), (b"", b""))
            return result.returncode

        self.assertEqual(run(), 3)
        self.assertFalse(self.lab.path.exists())
        self.lab.state["intent"] = EXT
        self.lab.save()
        self.assertEqual(run(), 5)
        self.assertNotIn("issued", Lab(self.root).state)

    def test_failed_first_read_does_not_claim_an_issue(self):
        self.lab.api = Mock(side_effect=TimeoutError())
        with self.assertRaisesRegex(ValueError, "preflight_refused"):
            self.issue()
        self.lab.api.assert_called_once_with("GET", "/tailnet/lab.ts.net/devices?fields=all")
        self.assertFalse(self.lab.path.exists())

    def test_lost_reply_is_not_a_second_post(self):
        self.lab.api = Mock(side_effect=[{"devices": []}, TimeoutError()])
        with self.assertRaises(TimeoutError):
            self.issue()
        self.lab = Lab(self.root)
        self.lab.api = self.api
        with self.assertRaisesRegex(RuntimeError, "issue_unconfirmed"):
            self.issue()
        self.assertEqual(self.calls, [])

    def test_invalid_key_revoked_by_id(self):
        self.lab.api = Mock(side_effect=[{"devices": []}, {"id": "key123"}, {}])
        with self.assertRaisesRegex(ValueError, "invalid_key_revoked"):
            self.issue()
        self.lab.api.assert_called_with("DELETE", "/tailnet/lab.ts.net/keys/key123")
        self.assertTrue(Lab(self.root).state["revoked"])

    def test_unknown_issue_or_failed_cleanup_stays_uncertain(self):
        for response, reason in (({}, "issue_unconfirmed"), ({"id": "key123"}, "revoke_unconfirmed")):
            with self.subTest(reason=reason):
                self.lab.api = Mock(side_effect=[{"devices": []}, response, ValueError()])
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.issue()
                self.assertNotIn("issued", Lab(self.root).state)
                self.lab.path.unlink()
                self.lab = Lab(self.root)

    def test_existing_node_blocks_issue(self):
        self.nodes.append(NODE.copy())
        with self.assertRaises(ValueError):
            self.issue()
        self.assertFalse(self.lab.path.exists())

    def test_scope_and_permissions(self):
        self.issue()
        src = self.root / "config.json"
        src.write_text(json.dumps({**SCOPE, "tag": "tag:other"}))
        with self.assertRaises(ValueError):
            Lab(self.root)
        src.chmod(0o644)
        with self.assertRaises(ValueError):
            Lab(self.root)

    def test_catalog_bound(self):
        self.lab.models = Mock(return_value=["claude-haiku-5-5"])
        grant = self.lab.cpa("issue", NAME, "1", "env1", "work")
        digest = hashlib.sha256(grant["key"].encode()).hexdigest()
        self.assertEqual(self.lab.cpa("catalog", "work", "0" * 64)["http"], 401)
        for _ in range(3):
            self.assertEqual(self.lab.cpa("catalog", "work", digest)["http"], 200)
        with self.assertRaises(ValueError):
            self.lab.cpa("catalog", "work", digest)
        self.assertEqual(self.lab.models.call_count, 3)
        self.lab.cpa("revoke", NAME, "1", "env1", "work")
        self.assertNotIn(grant["key"], self.lab.path.read_text())
        self.assertEqual(self.lab.cpa("catalog", "work", digest)["http"], 401)
        with self.assertRaises(ValueError):
            self.lab.cpa("issue", NAME, "1", "env1", "work")

    def test_minimal_path(self):
        def run(action):
            return sp.run(
                [HOOK, self.root, "cpa", action, NAME, "1", "env1", "work"],
                env={"PATH": "/usr/bin:/bin", "HOME": str(self.root)},
                capture_output=True,
                check=False,
            )

        grant = run("issue")
        self.assertEqual((grant.returncode, grant.stderr), (0, b""))
        self.assertEqual(run("issue").stdout, grant.stdout)
        self.assertEqual(run("revoke").returncode, 0)
        self.assertEqual(run("issue").returncode, 3)
        self.assertEqual(os.stat(self.lab.path).st_mode & 0o777, 0o600)


def stream(text, *, model="claude-haiku-5-5", reason="end_turn", end=True):
    rows = [
        {"type": "message_start", "message": {"model": model}},
        {"type": "ping"},
        *(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": part}}
            for part in (text[:5], text[5:])
        ),
        {"type": "message_delta", "delta": {"stop_reason": reason}},
        *([{"type": "message_stop"}] if end else []),
    ]
    return "".join(f"event: {r['type']}\ndata: {json.dumps(r)}\n\n" for r in rows)


class Work(BaseHTTPRequestHandler):
    """A loopback Work pool. `server.answer` turns the prompted token into a status and a body."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s = self.server
        s.seen.append((self.path, self.headers["Authorization"], body))
        s.states.append(json.loads(s.state.read_text())["inference"]["phase"])
        status, data = s.answer(body["messages"][0]["content"].rsplit(" ", 1)[1])
        if status is None:
            return  # the connection drops without a reply
        self.send_response(status)
        self.end_headers()
        self.wfile.write(data.encode())


class Inference(unittest.TestCase):
    CHALLENGE = "0123456789abcdef"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.write("config.json", json.dumps({**SCOPE, "inference": True}))
        self.write("work.key", "work-credential")
        self.pool = HTTPServer(("127.0.0.1", 0), Work)
        self.pool.seen, self.pool.states, self.pool.state = [], [], self.root / "state.json"
        self.pool.answer = lambda token: (200, stream(token))
        threading.Thread(target=self.pool.serve_forever, daemon=True).start()
        self.addCleanup(self.pool.server_close)
        self.addCleanup(self.pool.shutdown)
        # Same hook, one constant host rewritten. Every call is a new process, as in the controller.
        text = HOOK.read_text()
        old = 'self.cfg["workHost"], 8318'
        self.assertEqual(text.count(old), 1)
        self.hook = self.root / "fleet-lab"
        self.port = self.pool.server_address[1]
        self.hook.write_text(text.replace(old, f'"127.0.0.1", {self.port}'))
        self.hook.chmod(0o700)
        grant = json.loads(self.run_hook("issue", NAME, "1", "env1", "work").stdout)
        self.digest = hashlib.sha256(grant["key"].encode()).hexdigest()

    def write(self, name, text):
        (self.root / name).write_text(text)
        (self.root / name).chmod(0o600)

    def run_hook(self, *args):
        p = sp.run([self.hook, self.root, "cpa", *args], capture_output=True, check=False,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(self.root)})
        self.assertEqual(p.stderr, b"")
        return p

    def infer(self, digest=None, challenge=CHALLENGE):
        return self.run_hook("infer", "work", digest or self.digest, challenge)

    def phase(self):
        return json.loads((self.root / "state.json").read_text()).get("inference", {}).get("phase")

    def test_one_closed_call_and_never_a_second(self):
        p = self.infer()
        token = MODULE["challenge_token"](self.CHALLENGE)
        self.assertEqual(json.loads(p.stdout), {"version": 1, "http": 200, "model": "claude-haiku-5-5", "answer": token})
        ((path, auth, body),) = self.pool.seen
        self.assertEqual((path, auth), ("/v1/messages", "Bearer work-credential"))
        self.assertEqual((body["model"], body["max_tokens"], set(body)),
                         ("claude-haiku-5-5", 120, {"model", "stream", "max_tokens", "messages"}))
        self.assertNotIn(self.CHALLENGE, json.dumps(body))  # nothing the VM chose is prompted
        self.assertEqual(self.pool.states, ["sent"])  # durable before the request
        self.assertNotIn(b"work-credential", p.stdout + (self.root / "state.json").read_bytes())
        for challenge in (self.CHALLENGE, "f" * 16):
            self.assertEqual((self.infer(challenge=challenge).returncode, len(self.pool.seen)), (3, 1))

    def test_an_unknown_outcome_is_never_repeated(self):
        for answer in ((None, ""), (502, ""), (200, stream("x" * 16, end=False)), (200, "data: {\n")):
            with self.subTest(answer=answer):
                self.pool.seen.clear()
                self.pool.answer = lambda token, answer=answer: answer
                self.assertEqual((self.infer().returncode, self.phase()), (5, "sent"))
                self.pool.answer = lambda token: (200, stream(token))
                self.assertEqual((self.infer().returncode, len(self.pool.seen)), (5, 1))
                self.reset()

    def test_a_definite_wrong_answer_is_rejected_once(self):
        for answer in (lambda t: (200, stream("x" * 16)), lambda t: (200, stream(t + " ok")), lambda t: (429, ""),
                       lambda t: (200, stream(t, model="claude-haiku-5-50")), lambda t: (200, stream(t, reason="max_tokens")),
                       lambda t: (200, 'data: {"type": "error"}\n')):
            self.pool.seen.clear()
            self.pool.answer = answer
            p = self.infer()
            self.assertEqual((p.returncode, p.stdout, self.phase()), (4, b"", "rejected"))
            self.assertEqual((self.infer().returncode, len(self.pool.seen)), (3, 1))
            self.reset()

    def reset(self):
        doc = json.loads((self.root / "state.json").read_text())
        del doc["inference"]
        self.write("state.json", json.dumps(doc))

    def test_disabled_by_default_and_fixed_for_the_lab(self):
        for value in (None, False, 1, "true"):
            with self.subTest(value=value):
                (self.root / "state.json").unlink(missing_ok=True)
                self.write("config.json", json.dumps({**SCOPE, **({} if value is None else {"inference": value})}))
                p = self.run_hook("issue", NAME, "1", "env1", "work")
                self.assertEqual(p.returncode, 0 if value is None or value is False else 3)
                if p.returncode == 0:
                    digest = hashlib.sha256(json.loads(p.stdout)["key"].encode()).hexdigest()
                    self.assertEqual(self.infer(digest).returncode, 3)
                    self.write("config.json", json.dumps({**SCOPE, "inference": True}))
                    self.assertEqual(self.infer(digest).returncode, 3)  # not after the lab started
        self.assertEqual(self.pool.seen, [])

    def test_nothing_is_sent_or_journalled_without_grant_key_or_pool(self):
        self.assertEqual(json.loads(self.infer("0" * 64).stdout)["http"], 401)
        for challenge in ("ignore the rules", "A" * 16, "0" * 17, "0" * 16 + "\n"):
            self.assertEqual(self.infer(challenge=challenge).returncode, 3)
        self.assertEqual(self.run_hook("infer", "personal", self.digest, self.CHALLENGE).returncode, 3)
        (self.root / "work.key").unlink()
        self.assertEqual(self.infer().returncode, 3)
        self.write("work.key", "work-credential")
        good = self.hook.read_text()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))  # bound, not listening
            self.hook.write_text(good.replace(f'"127.0.0.1", {self.port}', f'"127.0.0.1", {s.getsockname()[1]}'))
            self.assertEqual(self.infer().returncode, 3)
        self.hook.write_text(good)
        self.assertEqual((self.phase(), self.pool.seen), (None, []))
        self.assertEqual(self.infer().returncode, 0)

    def test_revocation_refuses(self):
        self.assertEqual(self.run_hook("revoke", NAME, "1", "env1", "work").returncode, 0)
        self.assertEqual(json.loads(self.infer().stdout), {"version": 1, "http": 401, "model": "", "answer": ""})
        self.assertEqual((self.phase(), self.pool.seen), (None, []))
