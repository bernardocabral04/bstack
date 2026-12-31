"""Cloud machines without a network, a browser or T3."""
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest import mock

import support  # noqa: F401
from fleet_anthropic import cloud_gate as gate, cloud_machines as cloud

CONFIG = {"version": 1, "repository": "nodes", "environment": "Cloud", "container": "work", "tag": "tag:cloud", "networkSecret": "/nope", "poolHost": "100.64.0.9",
          "keys": "", "profiles": "", "fleet": "", "gate": ["127.0.0.1", 1],
          "machines": {"desk": {"address": "100.64.0.1", "port": 3775, "environment": "env-desk"},
                       "box": {"ssh": "box", "address": "100.64.0.2", "port": 3775, "environment": "env-box"}}}


class Home(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.patch(mock.patch.dict(os.environ, {"HOME": str(self.home)}))
        (self.home / cloud.STATE).mkdir(parents=True)
        self.write(self.home / cloud.CONFIG, json.dumps(CONFIG))

    def patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def write(self, path, text, mode=0o600):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)
        return path

    def machine(self, name, **more):
        self.write(cloud.here() / name / "token", "secret-" + name)
        cloud.save(name, session="https://claude.ai/code/session_x", keep=True, address="100.64.1." + name[-1], link=["env-" + name, name + ".net"], **more)


class Controller(Home):
    def test_configuration_is_private_and_exact(self):
        self.assertEqual(cloud.config()["tag"], "tag:cloud")
        for change in ({"tag": "tag:x y"}, {"poolHost": "pool"}, {"extra": 1}, {"environment": 'a"b'}):
            self.write(self.home / cloud.CONFIG, json.dumps({**CONFIG, **change}))
            self.assertRaises(cloud.Problem, cloud.config)
        self.write(self.home / cloud.CONFIG, json.dumps(CONFIG), 0o644)
        self.assertRaises(cloud.Problem, cloud.config)

    def test_key_is_for_one_tagged_machine(self):
        self.write(self.home / "oauth", "tskey-client-ID-SECRET")
        self.write(self.home / cloud.CONFIG, json.dumps({**CONFIG, "networkSecret": str(self.home / "oauth")}))
        (cloud.here() / "cloud-1").mkdir()
        made = {"tags": ["tag:cloud"], "ephemeral": True, "reusable": False}
        fetch = self.patch(mock.patch.object(cloud, "fetch", side_effect=lambda url, *_, **__: {"access_token": "T"} if url.endswith("token") else {"key": "tskey-auth-K", "capabilities": {"devices": {"create": made}}}))
        text = cloud.join_text("cloud-1")
        token = (cloud.here() / "cloud-1/token").read_text()
        self.assertEqual(text, "fleet join cloud-1 tskey-auth-K " + hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token, text)
        self.assertEqual(json.loads(fetch.call_args[0][1])["capabilities"]["devices"]["create"], {"reusable": False, "ephemeral": True, "preauthorized": True, "tags": ["tag:cloud"]})
        made["reusable"] = True
        self.assertRaises(cloud.Problem, cloud.join_text, "cloud-1")

    def test_profile_declares_its_pools_and_agents(self):
        def bundle(profile, pools, active):
            repo = Path(tempfile.mkdtemp(dir=self.home))
            for name, doc in {**({"profile.json": {"profile": profile}} if profile else {}), "config/cpa.json": {"pools": pools}, "config.json": {"active": active}}.items():
                self.write(repo / name, json.dumps(doc))
            run = lambda *args: subprocess.run(["git", "-C", repo, "-c", "user.name=x", "-c", "user.email=x@example.invalid", *args], check=True, capture_output=True)
            run("init", "-q", "-b", "main"), run("add", "-A"), run("commit", "-qm", "x"), run("bundle", "create", "-q", repo / "b", "main")
            return repo / "b"
        pool = {"label": "Work", "port": 8318, "accentColor": "#d19a1a", "config": "private"}
        self.assertEqual(cloud.pools(bundle("work", {"work": pool}, ["codex", "opencode"]), "work"), ({"work": {"title": "Work", "port": 8318, "color": "#d19a1a"}}, ["codex"]))
        self.assertEqual(cloud.pools(bundle(None, {}, ["claude", "codex"]), "personal"), ({}, ["claude", "codex"]))
        self.assertRaises(cloud.Problem, cloud.pools, bundle("work", {}, []), "other")
        self.assertRaises(cloud.Problem, cloud.pools, bundle(None, {}, []), "work")
        self.assertRaises(cloud.Problem, cloud.pools, bundle("work", {"work": {**pool, "label": 'a"$(x)'}}, []), "work")

    def test_keep_speaks_before_the_pause_and_wakes_the_silent(self):
        for name in ("cloud-1", "cloud-2", "cloud-3", "cloud-4"):
            self.machine(name, said=time.time())
        cloud.save("cloud-2", said=0)
        cloud.save("cloud-4", keep=False)
        self.patch(mock.patch.object(cloud, "answers", side_effect=lambda name: name != "cloud-3"))
        self.patch(mock.patch.object(cloud, "Tab"))
        self.patch(mock.patch.object(cloud, "renew"))
        say = self.patch(mock.patch.object(cloud, "say", return_value=("", {})))
        wake = self.patch(mock.patch.object(cloud, "wake", side_effect=cloud.Problem("no")))
        cloud.keep()
        self.assertEqual((say.call_count, [call.args for call in wake.call_args_list]), (1, [("cloud-3",)]))
        self.assertGreater(cloud.held("cloud-2")["said"], 0)
        cloud.keep()
        # A failure waits before the next try.
        self.assertEqual((say.call_count, wake.call_count, cloud.held("cloud-3")["failures"]), (1, 1, 1))

    def test_page_program_never_leaves_a_session_open(self):
        self.patch(mock.patch.object(cloud, "program", return_value="ardia"))
        calls = []

        def run(argv, **_):
            calls.append(argv[1:])
            if "script" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "tskey-auth-secret failed")
            return subprocess.CompletedProcess(argv, 0, "tabs:\n  - tab-abc1\n", "")
        self.patch(mock.patch.object(cloud.subprocess, "run", side_effect=run))
        with self.assertRaisesRegex(cloud.Problem, "^KEY failed$"), cloud.Tab("https://claude.ai/code") as tab:
            tab.run("return {}")
        self.assertEqual([call[:4] for call in calls[1:3]], [["--session", "fleet-tab-abc1", "browse", "script"], ["--session", "fleet-tab-abc1", "browse", "close"]])
        self.assertIn("tab.close", calls[3][-1])

    def test_mesh_links_everything_once_and_survives_one_failure(self):
        self.machine("cloud-1"), self.machine("cloud-2")
        self.patch(mock.patch.object(cloud, "answers", return_value={"t3": True}))
        calls, box = [], [False]

        def call(name, path, doc=None):
            calls.append((name, path))
            if path == "/link" and doc["local"] == cloud.ports()["box"] and not box[0]:
                raise cloud.Problem("closed")
            return {"credential": "C"}
        self.patch(mock.patch.object(cloud, "call", side_effect=call))
        self.patch(mock.patch.object(cloud, "own", side_effect=lambda peer, *args, **_: json.dumps({"credential": "C"}) if "pairing" in args else ""))
        with self.assertRaises(cloud.Problem) as stopped:
            cloud.mesh()
        self.assertEqual(str(stopped.exception), "no link between cloud-1 and box, cloud-2 and box")
        self.assertEqual((set(cloud.held("cloud-1")["goes"]), set(cloud.held("cloud-1")["comes"])), ({"desk", "cloud-2"}, {"box"}))
        box[0] = True
        cloud.mesh()
        self.assertEqual(set(cloud.held("cloud-2")["goes"]), {"desk", "box", "cloud-1"})
        calls.clear()
        cloud.mesh()
        self.assertEqual({path for _, path in calls}, {"/peers"})

    def test_off_takes_back_every_access(self):
        self.machine("cloud-1", goes={"desk": ["env-desk", "env-cloud-1"]}, comes={"box": ["env-cloud-1", "cloud-1.net"]})
        self.machine("cloud-2", goes={"cloud-1": ["env-cloud-1", "env-cloud-2"]})
        call, own, t3 = (self.patch(mock.patch.object(cloud, name)) for name in ("call", "own", "t3"))
        cloud.off("cloud-1")
        call.assert_called_once_with("cloud-1", "/leave", {"environments": ["env-desk"]})
        own.assert_called_once_with("box", "environment", "unlink", "env-cloud-1")
        t3.assert_called_once_with("unlink", "env-cloud-1")
        self.assertEqual((cloud.held("cloud-1")["keep"], cloud.held("cloud-2")["goes"]), (False, {}))

    def test_two_machines_never_share_an_identity(self):
        self.machine("cloud-1"), self.machine("cloud-2")
        self.patch(mock.patch.object(cloud, "answers", return_value={"t3": True}))
        self.patch(mock.patch.object(cloud, "fetch", return_value={"environmentId": "env-cloud-1"}))
        with self.assertRaisesRegex(cloud.Problem, "same T3 identity"):
            cloud.settle("cloud-2", None, {"network": "Running", "name": "cloud-2", "address": "100.64.1.2", "boot": "b"})

    def test_new_github_key_is_sent_once(self):
        self.machine("cloud-1", github=hashlib.sha256(b"old").hexdigest())
        self.patch(mock.patch.object(cloud, "output", return_value="new"))
        sent = self.patch(mock.patch.object(cloud.urllib.request, "urlopen"))
        cloud.renew("cloud-1"), cloud.renew("cloud-1")
        self.assertEqual((sent.call_count, json.loads(sent.call_args[0][0].data)["key"]), (1, "new"))


class Node(Home):
    def setUp(self):
        super().setUp()
        self.patch(mock.patch.dict(os.environ, {"FLEET_NODE_HOME": str(self.home / "agent"), "FLEET_NODE_BIN": str(self.home / "bin"), "ANTHROPIC_API_KEY": "session", "CLAUDE_CODE_X": "session"}))
        sys.modules.pop("fleet_anthropic.cloud_node", None)
        self.node = importlib.import_module("fleet_anthropic.cloud_node")
        (self.home / ".fleet-node").mkdir()
        (self.home / "agent/.t3/userdata").mkdir(parents=True)

    def hook(self, **doc):
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(doc))), mock.patch.object(sys, "stdout", io.StringIO()) as out:
            self.node.hook()
        return out.getvalue()

    def test_only_its_own_messages_are_answered(self):
        self.patch(mock.patch.object(self.node, "ensure", return_value=([], [])))
        self.patch(mock.patch.object(self.node, "status", return_value={"at": 1}))
        join = self.patch(mock.patch.object(self.node, "join", return_value="joined"))
        self.assertEqual(self.hook(hook_event_name="UserPromptSubmit", prompt="explain fleet wake to me"), "")
        self.assertEqual(json.loads(self.hook(hook_event_name="UserPromptSubmit", prompt="fleet wake"))["decision"], "block")
        self.assertTrue(self.hook(hook_event_name="SessionStart", source="resume").startswith("FLEET_NODE "))
        join.assert_not_called()
        self.hook(hook_event_name="UserPromptSubmit", prompt="fleet join cloud-1 tskey-auth-abcdefgh " + "a" * 64)
        join.assert_called_once_with("cloud-1", "tskey-auth-abcdefgh", "a" * 64)

    def test_a_failure_never_shows_the_key(self):
        self.patch(mock.patch.object(self.node, "ensure", side_effect=RuntimeError("bad tskey-auth-abcdefgh here")))
        said = self.hook(hook_event_name="UserPromptSubmit", prompt="fleet wake")
        self.assertIn("bad KEY here", said)

    def test_agents_do_not_see_the_account_of_the_session(self):
        env = self.node.clean()
        self.assertFalse([name for name in env if name.startswith(("ANTHROPIC", "CLAUDE"))])
        self.assertEqual(env["HOME"], str(self.home / "agent"))

    def test_disk_of_another_session_is_emptied(self):
        mark, state = self.home / ".fleet-node/owner", self.home / "agent/.t3/userdata/environment-id"
        for session, kept in (("one", False), ("one", True), ("two", False)):
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text("id")
            (self.home / ".fleet-node").mkdir(exist_ok=True)
            (self.home / ".fleet-node/log").touch()
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_REMOTE_SESSION_ID": session}):
                self.node.own()
            self.assertEqual((state.exists(), mark.read_text()), (kept, session))

    def test_pools_of_t3(self):
        pools = {"work": {"title": "Work", "port": 8318, "color": "#d19a1a"}}
        settings = self.home / "agent/.t3/userdata/settings.json"
        settings.write_text(json.dumps({"other": 1, "providerInstances": {"claude-old": {}, "mine": {}}}))
        self.node.providers(pools, ["codex"], False)
        doc = json.loads(settings.read_text())
        self.assertEqual((doc["other"], set(doc["providerInstances"])), (1, {"mine", "codex-work", "claudeAgent", "codex"}))
        self.assertFalse(doc["providerInstances"]["claudeAgent"]["enabled"])
        self.assertIn("127.0.0.1:8318/v1", doc["providerInstances"]["codex-work"]["config"]["launchArgs"])
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)

    def test_requests_need_the_token(self):
        self.write(self.home / ".fleet-node/node.json", json.dumps({"name": "cloud-1", "token": hashlib.sha256(b"right").hexdigest()}))
        self.patch(mock.patch.object(self.node, "status", return_value={"name": "cloud-1"}))
        server = self.node.ThreadingHTTPServer(("127.0.0.1", 0), self.node.Agent)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def ask(method, path, token):
            link = self.node.http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            link.request(method, path, headers={"Authorization": "Bearer " + token})
            return link.getresponse().status
        self.assertEqual(ask("GET", "/status", "right"), 200)
        for method, path in (("GET", "/status"), ("POST", "/pair"), ("POST", "/setup"), ("POST", "/leave"), ("POST", "/link")):
            self.assertEqual(ask(method, path, "wrong"), 403)

    def test_relay_follows_a_machine_that_changed_its_address(self):
        opened = self.patch(mock.patch.object(self.node, "relay"))
        self.node.relays("peers", [[21000, "100.64.0.1", 3775]])
        self.node.relays("pools", [[8318, "100.64.0.9", 8318]])
        self.node.relays("peers", [[21000, "100.64.0.7", 3775]])
        self.assertEqual((opened.call_count, self.node.RELAYS[21000]), (2, ["100.64.0.7", 3775]))
        self.assertEqual(set(json.loads((self.home / ".fleet-node/relays.json").read_text())), {"peers", "pools"})


class Gate(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_tag_comes_in(self):
        class Asked:
            async def communicate(self):
                return json.dumps({"Node": {"Tags": ["tag:cloud"]}}).encode(), None

        gate.KNOWN.clear()
        with mock.patch.object(gate.asyncio, "create_subprocess_exec", return_value=Asked()) as asked:
            self.assertTrue(await gate.tagged("100.64.0.5", "tag:cloud"))
            self.assertTrue(await gate.tagged("100.64.0.5", "tag:cloud"))
            self.assertEqual(asked.call_count, 1)
            self.assertFalse(await gate.tagged("100.64.0.6", "tag:other"))


if __name__ == "__main__":
    unittest.main()
