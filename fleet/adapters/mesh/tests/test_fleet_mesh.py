"""Offline tests for fleet-mesh with synthetic environments only.

Each test builds a private home in a temporary directory, a synthetic T3 CLI
(fake_t3.py) and, where needed, synthetic MCP servers on loopback. No real T3
instance, account or network peer is involved.
"""

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADAPTER = HERE.parent / "fleet-mesh"
FAKE_T3 = HERE / "fake_t3.py"
SECRETS = ("PAIR-SECRET", "synthetic-token")


def load_module():
    loader = importlib.machinery.SourceFileLoader("fleet_mesh", str(ADAPTER))
    spec = importlib.util.spec_from_loader("fleet_mesh", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["fleet_mesh"] = module
    loader.exec_module(module)
    return module


fm = load_module()


def iso(delta_days=0.0, base=None):
    base = base or dt.datetime.now(dt.timezone.utc)
    return (base + dt.timedelta(days=delta_days)).isoformat().replace("+00:00", "Z")


class World:
    """Synthetic environments sharing one world.json, read by fake_t3.py and the MCP servers."""

    def __init__(self, root: Path):
        self.root = root
        self.path = root / "world" / "world.json"
        self.path.parent.mkdir()
        self.data = {"envs": {}}
        self.lock = threading.Lock()
        self.save()

    def load(self):
        return json.loads(self.path.read_text())

    def save(self):
        self.path.write_text(json.dumps(self.data))

    def edit(self, fn):
        self.data = self.load()
        fn(self.data)
        self.save()

    def add(self, eid, url):
        base = self.path.parent / eid
        (base / "userdata").mkdir(parents=True)
        (base / "userdata" / "environment-id").write_text(eid + "\n")
        db = sqlite3.connect(base / "userdata" / "statev2.sqlite")
        db.executescript("""
            CREATE TABLE orchestration_v2_projection_threads(thread_id PRIMARY KEY, payload_json);
            CREATE TABLE orchestration_v2_projection_runs(thread_id, run_id PRIMARY KEY, status, ordinal, payload_json);
            CREATE TABLE orchestration_v2_effect_outbox(effect_id PRIMARY KEY, thread_id, status);
        """)
        db.close()

        def add_env(d):
            d["envs"][eid] = {"baseDir": str(base), "url": url, "online": True, "links": [],
                              "sessions": [], "pairings": [], "projects": {}}
        self.edit(add_env)
        return base


class McpHandler(BaseHTTPRequestHandler):
    """Synthetic T3 MCP endpoint. Mirrors the replies tests/mesh/mesh.py observed."""

    def log_message(self, *_):
        pass

    def reply(self, status, body=None, headers=None):
        raw = json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_DELETE(self):
        self.reply(200)

    def do_POST(self):
        server = self.server
        if self.headers.get("Authorization") != "Bearer synthetic-token-" + server.eid:
            return self.reply(401)
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if msg.get("method") == "initialize":
            return self.reply(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {}}, {"mcp-session-id": "m1"})
        if msg.get("method") == "notifications/initialized":
            return self.reply(202)
        params = msg["params"]
        with server.world.lock:
            data = server.world.load()
            try:
                result = {"structuredContent": self.tool(data, params["name"], params["arguments"])}
            except LookupError as e:
                result = {"isError": True, "content": [{"type": "text", "text": str(e)}]}
            server.world.data = data
            server.world.save()
        self.reply(200, {"jsonrpc": "2.0", "id": msg["id"], "result": result})

    def tool(self, data, name, args):
        me = self.server.eid
        target = args.get("environmentId", me)
        if target != me:
            link = next((x for x in data["envs"][me]["links"] if x["environmentId"] == target), None)
            dst = data["envs"][target]
            if link is None or not any(s.get("client") == me for s in dst["sessions"]) or not dst["online"]:
                raise LookupError("environment not linked")
        else:
            link = {"access": "full-access"}
        env = data["envs"][target]
        if name == "t3_environment_read":
            return {"environmentId": self.server.claims.get(target, target)}
        if name in ("t3_thread_interrupt", "t3_thread_force_stop"):
            env.setdefault("stops", []).append([name, args["threadId"], args["runId"]])
            if name == "t3_thread_force_stop" or not env.get("ignore"):
                db = sqlite3.connect(Path(env["baseDir"]) / "userdata/statev2.sqlite")
                with db:
                    db.execute("UPDATE orchestration_v2_projection_runs SET status=? "
                               "WHERE thread_id=? AND run_id=? AND status='running'",
                               (env.get("outcome", "interrupted"), args["threadId"], args["runId"]))
                db.close()
            return {"status": "interrupt_requested"}
        if name == "t3_project_create":
            if link["access"] != "full-access" or data.get("deny"):
                raise LookupError("capability_denied: this link does not allow it")
            pid = "proj-" + os.urandom(4).hex()
            env["projects"][pid] = {"id": pid, "title": args["title"],
                                    "workspaceRoot": "/synthetic/" + target + "/" + args["title"]}
            return env["projects"][pid]
        if name == "t3_project_read":
            return env["projects"][args["projectId"]]
        raise LookupError("unknown tool")


class Lab(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fleet-mesh-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir(mode=0o700)
        self.world = World(self.tmp)
        self.servers = {}
        self.envs = {}
        self.grants = []

    def tearDown(self):
        for srv in self.servers.values():
            srv.shutdown()
            srv.server_close()

    # synthetic fleet

    def env(self, eid, mcp=True, gen=1, id_file=True, claims=None):
        if mcp:
            srv = ThreadingHTTPServer(("127.0.0.1", 0), McpHandler)
            srv.eid, srv.world, srv.claims = eid, self.world, claims or {}
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.servers[eid] = srv
            port = srv.server_address[1]
        else:
            port = 40000 + len(self.envs)
        url = f"http://127.0.0.1:{port}"
        base = self.world.add(eid, url)
        ident = {"name": "syn-" + eid, "generation": gen, "provider": "synthetic",
                 "externalId": "ext-" + eid, "environmentId": eid, "port": port}
        entry = {"identity": ident, "t3": {"argv": [sys.executable, "-I", str(FAKE_T3)], "baseDir": str(base)},
                 "linkUrl": url}
        if id_file:
            entry["environmentIdFile"] = str(base / "userdata" / "environment-id")
        if mcp:
            entry["mcp"] = {"url": url + "/mcp",
                            "tokenCommand": [sys.executable, "-I", "-c", f"print('synthetic-token-{eid}')"]}
        self.envs[eid] = entry
        return ident

    def grant(self, src, dst, issued=-1, expires=10, gid=None, **override):
        g = {"id": gid or f"g{len(self.grants)}", "source": dict(src), "destination": dict(dst),
             "scope": "full-access", "issuedAt": iso(issued), "expiresAt": iso(expires)}
        g.update(override)
        self.grants.append(g)

    def write(self, name, obj, mode=0o600):
        path = self.home / name
        path.write_text(json.dumps(obj))
        os.chmod(path, mode)

    def configure(self):
        self.write("policy.json", {"version": 1, "grants": self.grants})
        self.write("environments.json", {"version": 1, "environments": list(self.envs.values())})

    def call(self, action, src, dst, configure=True, **extra):
        if configure:
            self.configure()
        req = {"version": 1, "action": action, "requestId": "req-" + os.urandom(3).hex(),
               "source": src, "destination": dst, "scope": "full-access"}
        req.update(extra)
        return self.raw(json.dumps(req))

    def raw(self, text, argv=None):
        env = {"FLEET_MESH_HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        p = subprocess.run(argv or [sys.executable, "-I", str(ADAPTER)], input=text, text=True,
                           capture_output=True, env=env, timeout=120, check=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stderr, "")
        for secret in SECRETS:
            self.assertNotIn(secret, p.stdout)
        out = json.loads(p.stdout)
        self.assertEqual(p.stdout.count("\n"), 1)
        self.assertEqual(out["version"], 1)
        self.assertLessEqual(set(out), {"version", "status", "reason", "verified", "expiresAt"})
        self.assertIn(out["status"], ("ok", "blocked", "failed", "uncertain"))
        self.assertRegex(out["reason"], r"^[a-z][a-z0-9_]{0,62}$")  # internal/control/driver.go reasonRE
        if out["status"] == "ok" and out["verified"] and "expiresAt" in out:
            self.assertRegex(out["expiresAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        if out["verified"]:
            self.assertEqual(out["status"], "ok")
        return out

    def state(self):
        return json.loads((self.home / "state.json").read_text())

    @staticmethod
    def direction(src, dst):
        return fm.direction_key(fm.Identity(**src), fm.Identity(**dst))

    def sessions(self, eid):
        return self.world.load()["envs"][eid]["sessions"]

    def set_online(self, eid, online):
        self.world.edit(lambda d: d["envs"][eid].update(online=online))

    def pair(self, mcp=True, **kw):
        a, b = self.env("A", mcp=mcp, **kw), self.env("B", mcp=mcp, **kw)
        self.grant(a, b)
        return a, b


class RequestValidation(Lab):
    def test_rejects_malformed_and_extra_fields(self):
        a, b = self.pair()
        self.configure()
        self.assertEqual(self.raw("not json")["reason"], "invalid_request")
        self.assertEqual(self.call("link", a, b, extra=1)["reason"], "invalid_request")
        self.assertEqual(self.call("delete", a, b)["reason"], "invalid_request")
        self.assertEqual(self.call("link", a, b, version=2)["reason"], "unsupported_version")
        self.assertEqual(self.call("link", a, b, scope="auto")["reason"], "unsupported_scope")
        self.assertEqual(self.call("link", {**a, "generation": True}, b)["reason"], "invalid_request")
        self.assertEqual(self.call("link", {**a, "port": 70000}, b)["reason"], "invalid_request")
        self.assertEqual(self.call("link", {**a, "name": "a b"}, b)["reason"], "invalid_request")
        self.assertEqual(self.call("link", a, a)["reason"], "same_environment")
        self.assertEqual(self.call("link", a, b, requestId="")["status"], "failed")

    def test_shebang_runs_the_executable_directly(self):
        a, b = self.pair()
        self.configure()
        req = {"version": 1, "action": "lookup", "requestId": "r1", "source": a, "destination": b,
               "scope": "full-access"}
        out = self.raw(json.dumps(req), argv=[str(ADAPTER)])
        self.assertEqual((out["status"], out["reason"]), ("ok", "not_linked"))


class PrivatePolicy(Lab):
    def test_missing_home_and_files_block(self):
        a, b = self.pair()
        shutil.rmtree(self.home)
        self.assertEqual(self.call("link", a, b, configure=False)["reason"], "policy_missing")
        self.home.mkdir(mode=0o700)
        self.assertEqual(self.call("link", a, b, configure=False)["reason"], "policy_missing")

    def test_readable_policy_blocks(self):
        a, b = self.pair()
        self.configure()
        os.chmod(self.home / "policy.json", 0o644)
        out = self.call("link", a, b, configure=False)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "policy_insecure"))

    def test_open_home_blocks(self):
        a, b = self.pair()
        self.configure()
        os.chmod(self.home, 0o755)
        self.assertEqual(self.call("link", a, b, configure=False)["reason"], "policy_insecure")

    def test_home_inside_a_checkout_blocks(self):
        a, b = self.pair()
        (self.tmp / ".git").mkdir()
        self.assertEqual(self.call("link", a, b)["reason"], "policy_insecure")

    def test_symlinked_policy_blocks(self):
        a, b = self.pair()
        self.configure()
        os.replace(self.home / "policy.json", self.tmp / "policy.json")
        os.symlink(self.tmp / "policy.json", self.home / "policy.json")
        self.assertEqual(self.call("link", a, b, configure=False)["reason"], "policy_insecure")

    def test_invalid_grant_fails_closed(self):
        a, b = self.pair()
        self.grants[0]["scope"] = "auto"
        self.assertEqual(self.call("lookup", a, b)["reason"], "policy_invalid")


class Trust(Lab):
    def test_name_alone_never_matches(self):
        a, b = self.pair()
        impostor = {**a, "environmentId": "Z", "externalId": "ext-Z"}
        self.assertEqual(self.call("link", impostor, b)["reason"], "identity_mismatch")

    def test_every_identity_field_must_match(self):
        a, b = self.pair()
        for field, value in (("provider", "other"), ("externalId", "ext-x"), ("port", 1), ("name", "syn-x")):
            out = self.call("link", {**a, field: value}, b)
            self.assertEqual((out["status"], out["reason"]), ("blocked", "identity_mismatch"), field)
        self.assertEqual(self.call("link", {**a, "generation": 2}, b)["reason"], "generation_mismatch")

    def test_grant_is_directional_and_exact(self):
        a, b = self.pair()
        self.assertEqual(self.call("link", b, a)["reason"], "no_grant")
        self.envs["A"]["identity"]["generation"] = 2
        self.assertEqual(self.call("link", {**a, "generation": 2}, b)["reason"], "generation_mismatch")

    def test_expired_and_future_grants_block(self):
        a, b = self.env("A"), self.env("B")
        self.grant(a, b, issued=-3, expires=-1)
        self.assertEqual(self.call("link", a, b)["reason"], "grant_expired")
        self.grants[0].update(issuedAt=iso(1), expiresAt=iso(2))
        self.assertEqual(self.call("link", a, b)["reason"], "grant_not_yet_valid")

    def test_runner_reaching_another_environment_blocks(self):
        a, b = self.pair()
        self.envs["B"]["environmentIdFile"] = self.envs["A"]["environmentIdFile"]
        self.assertEqual(self.call("link", a, b)["reason"], "identity_mismatch")
        self.assertEqual(self.sessions("B"), [])

    def test_identity_needs_a_confirmation_interface(self):
        a, b = self.pair(mcp=False, id_file=False)
        self.assertEqual(self.call("link", a, b)["reason"], "identity_unconfirmable")

    def test_identity_through_mcp_when_no_id_file(self):
        a, b = self.pair(id_file=False)
        out = self.call("link", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "linked", True))

    def test_mcp_claiming_another_identity_blocks(self):
        a, b = self.env("A", id_file=False), self.env("B", id_file=False, claims={"B": "A"})
        self.grant(a, b)
        self.assertEqual(self.call("link", a, b)["reason"], "identity_mismatch")


class Link(Lab):
    def test_link_with_proof_is_verified_and_hides_secrets(self):
        a, b = self.pair()
        out = self.call("link", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "linked", True))
        world = self.world.load()["envs"]
        self.assertEqual(world["A"]["links"][0]["access"], "full-access")
        self.assertEqual(world["B"]["pairings"], [])
        self.assertEqual(world["B"]["projects"], {}, "proof project must be removed")
        self.assertEqual(world["A"]["links"], [x for x in world["A"]["links"] if x["environmentId"] == "B"])
        self.assertEqual(world["B"]["links"], [], "A -> B must not create B -> A")
        record = self.state()["links"]
        self.assertEqual(len(record), 1)
        self.assertEqual(next(iter(record.values()))["sessionId"], self.sessions("B")[0]["sessionId"])
        self.assertNotIn("PAIR-SECRET", (self.home / "state.json").read_text())

    def test_expiry_is_the_earlier_of_grant_and_link(self):
        a, b = self.env("A"), self.env("B")
        self.grant(a, b, expires=2)
        out = self.call("link", a, b)
        expires = dt.datetime.fromisoformat(out["expiresAt"].replace("Z", "+00:00"))
        self.assertLess(expires - dt.datetime.now(dt.timezone.utc), dt.timedelta(days=2, minutes=1))
        self.world.edit(lambda d: d.update(linkDays=1))
        self.call("revoke", a, b)
        self.grants[0].update(id="g-new", issuedAt=iso(0))
        out = self.call("link", a, b)
        expires = dt.datetime.fromisoformat(out["expiresAt"].replace("Z", "+00:00"))
        self.assertLess(expires - dt.datetime.now(dt.timezone.utc), dt.timedelta(days=1, minutes=1))

    def test_link_requires_proof_interface_before_pairing(self):
        a, b = self.pair(mcp=False)
        out = self.call("link", a, b)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "proof_interface_missing"))
        self.assertEqual(self.sessions("B"), [])

    def test_failed_first_proof_cuts_new_session(self):
        a, b = self.pair()
        self.world.edit(lambda d: d.update(deny=True))
        self.assertEqual(self.call("link", a, b)["reason"], "capability_denied")
        self.assertEqual(self.sessions("B"), [])
        self.assertEqual(self.world.load()["envs"]["A"]["links"], [])

    def test_existing_lower_access_blocks(self):
        a, b = self.pair()
        self.world.edit(lambda d: d["envs"]["A"]["links"].append(
            {"environmentId": "B", "status": "reachable", "access": "auto", "expiresAt": iso(5)}))
        self.assertEqual(self.call("link", a, b)["reason"], "existing_link_mismatch")

    def test_link_failure_revokes_pairing(self):
        a, b = self.pair()
        self.world.edit(lambda d: d.update(breakLink=True))
        out = self.call("link", a, b)
        self.assertEqual((out["status"], out["reason"]), ("failed", "link_failed"))
        self.assertEqual(self.world.load()["envs"]["B"]["pairings"], [])

    def test_unreachable_endpoints_fail(self):
        a, b = self.pair()
        self.set_online("B", False)
        self.assertEqual(self.call("link", a, b)["reason"], "destination_unreachable")
        self.set_online("B", True)
        self.set_online("A", False)
        self.assertEqual(self.call("link", a, b)["reason"], "source_unreachable")

    def test_missing_link_url_blocks(self):
        a, b = self.pair()
        del self.envs["B"]["linkUrl"]
        self.assertEqual(self.call("link", a, b)["reason"], "link_url_missing")

    def test_parallel_links_to_one_destination_do_not_cross(self):
        a, b, c = self.env("A"), self.env("B"), self.env("C")
        self.grant(a, b)
        self.grant(c, b)
        self.configure()
        results = {}

        def run(src):
            results[src["environmentId"]] = self.call("link", src, b, configure=False)

        threads = [threading.Thread(target=run, args=(x,)) for x in (a, c)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({k: v["reason"] for k, v in results.items()}, {"A": "linked", "C": "linked"})
        by_client = {s["client"]: s["sessionId"] for s in self.sessions("B")}
        for key, record in self.state()["links"].items():
            client = key.split("|")[4]
            self.assertEqual(record["sessionId"], by_client[client])


class Verify(Lab):
    def test_verify_proves_a_live_link(self):
        a, b = self.pair()
        self.call("link", a, b)
        out = self.call("verify", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "verified", True))
        self.assertEqual(self.world.load()["envs"]["B"]["projects"], {})

    def test_verify_requires_mcp_on_both_sides(self):
        a, b = self.pair(mcp=False)
        self.assertEqual(self.call("verify", a, b)["reason"], "proof_interface_missing")

    def test_verify_fails_when_not_linked_or_denied(self):
        a, b = self.pair()
        self.assertEqual(self.call("verify", a, b)["reason"], "not_linked")
        self.call("link", a, b)
        self.world.edit(lambda d: d.update(deny=True))
        out = self.call("verify", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("failed", "capability_denied", False))

    def test_verify_detects_a_session_cut_at_destination(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.world.edit(lambda d: d["envs"]["B"].update(sessions=[]))
        out = self.call("verify", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("failed", "link_rejected", False))

    def test_verify_rejects_expired_link(self):
        a, b = self.pair()
        self.world.edit(lambda d: d["envs"]["A"]["links"].append(
            {"environmentId": "B", "status": "reachable", "access": "full-access", "expiresAt": iso(-1)}))
        self.assertEqual(self.call("verify", a, b)["reason"], "link_expired")

    def test_rejected_token_blocks(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.envs["A"]["mcp"]["tokenCommand"] = [sys.executable, "-I", "-c", "print('synthetic-token-wrong')"]
        self.assertEqual(self.call("verify", a, b)["reason"], "client_rejected")


class Revoke(Lab):
    def test_revoke_cuts_destination_and_source(self):
        a, b = self.pair()
        self.call("link", a, b)
        out = self.call("revoke", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "revoked", True))
        self.assertEqual(self.sessions("B"), [])
        self.assertEqual(self.world.load()["envs"]["A"]["links"], [])
        self.assertEqual(self.state()["links"], {})

    def test_revoke_with_source_offline_is_confirmed_at_destination(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.set_online("A", False)
        out = self.call("revoke", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "revoked_source_offline", True))
        self.assertEqual(self.sessions("B"), [])
        self.set_online("A", True)
        self.assertEqual(self.call("link", a, b)["reason"], "direction_revoked")
        out = self.call("lookup", a, b)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "link_without_grant"))

    def test_revoked_direction_needs_a_newer_grant(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.call("revoke", a, b)
        self.assertEqual(self.call("link", a, b)["reason"], "direction_revoked")
        self.grant(a, b, issued=0, gid="g-after")
        out = self.call("link", a, b)
        self.assertEqual((out["reason"], out["verified"]), ("linked", True))

    def test_revoke_with_destination_offline_stays_pending(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.set_online("B", False)
        out = self.call("revoke", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("blocked", "cancellation_unconfirmed", False))
        self.assertEqual(self.state()["revoked"][self.direction(a, b)]["unconfirmed"], "destination_unreachable")
        self.assertEqual(self.call("link", a, b)["reason"], "direction_revoked")

    def test_revoke_without_tracked_session_stays_pending(self):
        a, b = self.pair()
        self.call("link", a, b)
        (self.home / "state.json").unlink()
        out = self.call("revoke", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("blocked", "cancellation_unconfirmed", False))
        self.assertEqual(self.state()["revoked"][self.direction(a, b)]["unconfirmed"], "destination_unconfirmed")
        self.assertEqual(self.world.load()["envs"]["A"]["links"], [])

    def test_revoke_needs_no_grant_but_exact_identities(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.grants.clear()
        self.assertEqual(self.call("revoke", a, b)["reason"], "revoked")
        self.assertEqual(self.call("revoke", {**a, "generation": 9}, b)["reason"], "generation_mismatch")

    def test_revoking_one_direction_keeps_the_other(self):
        a, b = self.env("A"), self.env("B")
        self.grant(a, b)
        self.grant(b, a)
        self.call("link", a, b)
        self.call("link", b, a)
        self.assertEqual(self.call("revoke", a, b)["reason"], "revoked")
        out = self.call("verify", b, a)
        self.assertEqual((out["reason"], out["verified"]), ("verified", True))


class Lookup(Lab):
    def test_lookup_reports_without_claiming_proof(self):
        a, b = self.pair()
        self.assertEqual(self.call("lookup", a, b)["reason"], "not_linked")
        self.call("link", a, b)
        out = self.call("lookup", a, b)
        self.assertEqual((out["status"], out["reason"], out["verified"]), ("ok", "linked_unverified", False))
        self.assertIn("expiresAt", out)

    def test_lookup_flags_links_without_grant(self):
        a, b = self.pair()
        self.call("link", a, b)
        self.grants.clear()
        self.assertEqual(self.call("lookup", a, b)["reason"], "link_without_grant")


class Units(unittest.TestCase):
    def test_link_state(self):
        now = dt.datetime.now(dt.timezone.utc)
        dst = fm.Identity("b", 1, "p", "x", "B", 1)
        ok = {"environmentId": "B", "status": "reachable", "access": "full-access", "expiresAt": iso(1)}
        self.assertEqual(fm.link_state([], dst, now)[0], "not_linked")
        self.assertEqual(fm.link_state([ok], dst, now)[0], "linked")
        self.assertEqual(fm.link_state([{**ok, "status": "offline"}], dst, now)[0], "link_unreachable")
        self.assertEqual(fm.link_state([{**ok, "expiresAt": "soon"}], dst, now)[0], "expiry_unknown")
        self.assertEqual(fm.link_state([ok, ok], dst, now)[0], "link_duplicated")

    def test_cli_refuses_unsafe_arguments(self):
        env = fm.Environment(fm.Identity("b", 1, "p", "x", "B", 1), ("t3",), None, None, None, None, None)
        cli = fm.T3Cli(env, lambda *a: (0, ""))
        with self.assertRaises(fm.Stop):
            cli("environment", "unlink", "B; rm -rf /")

    def test_internal_errors_are_opaque(self):
        import io

        class Boom(fm.Adapter):
            def handle(self, req):
                raise ValueError("PAIR-SECRET-leak")

        out = io.StringIO()
        req = {"version": 1, "action": "lookup", "requestId": "r", "scope": "full-access",
               "source": {"name": "a", "generation": 1, "provider": "p", "externalId": "x",
                          "environmentId": "A", "port": 1},
               "destination": {"name": "b", "generation": 1, "provider": "p", "externalId": "y",
                               "environmentId": "B", "port": 2}}
        original = fm.Adapter
        fm.Adapter = Boom
        try:
            fm.main(io.StringIO(json.dumps(req)), out, {})
        finally:
            fm.Adapter = original
        self.assertEqual(json.loads(out.getvalue()),
                         {"version": 1, "status": "failed", "reason": "internal_error", "verified": False})


if __name__ == "__main__":
    unittest.main()
