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
from fleet_anthropic import cloud_beat as beat, cloud_gate as gate, cloud_machines as cloud

CONFIG = {"version": 1, "repository": "nodes", "environment": "Cloud", "container": "work", "tag": "tag:cloud", "networkSecret": "/nope", "poolHost": "100.64.0.9",
          "keys": "", "profiles": "", "fleet": "", "gate": ["127.0.0.1", 1],
          "publishers": ["box"], "keeper": "box", "login": "",
          "machines": {"desk": {"user": "me", "address": "100.64.0.1", "port": 3775, "environment": "env-desk"},
                       "box": {"user": "me", "ssh": "box", "address": "100.64.0.2", "port": 3775, "environment": "env-box"}}}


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
        self.patch(mock.patch.object(cloud, "answers", side_effect=lambda name: None if name == "cloud-3" else {"heard": 0}))
        self.patch(mock.patch.object(cloud, "Tab"))
        self.patch(mock.patch.object(cloud, "renew"))
        say = self.patch(mock.patch.object(cloud, "message"))
        page = self.patch(mock.patch.object(cloud, "say", return_value=("", {})))
        rouse = self.patch(mock.patch.object(cloud, "rouse", return_value=False))
        wake = self.patch(mock.patch.object(cloud, "wake", side_effect=cloud.Problem("no")))
        cloud.keep()
        self.assertEqual((say.call_count, [call.args for call in wake.call_args_list]), (1, [("cloud-3",)]))
        self.assertGreater(cloud.held("cloud-2")["said"], 0)
        cloud.keep()
        page.assert_not_called()
        # The browser is only for a machine that does not come back by itself. A failure waits before the next try.
        rouse.assert_called_once_with("cloud-3")
        self.assertEqual((say.call_count, wake.call_count, cloud.held("cloud-3")["failures"]), (1, 1, 1))

    def test_command_line_wakes_without_a_browser(self):
        self.machine("cloud-1")
        login = self.home / "login"
        login.mkdir()
        self.write(self.home / cloud.CONFIG, json.dumps({**CONFIG, "login": str(login)}))
        self.patch(mock.patch.object(cloud, "program", return_value="claude"))
        run = self.patch(mock.patch.object(cloud.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, '{"ok":true}\n', "")))
        self.patch(mock.patch.object(cloud, "answers", side_effect=[None, {"boot": "new"}]))
        self.patch(mock.patch.object(cloud.time, "sleep"))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "other"}):
            self.assertTrue(cloud.rouse("cloud-1"))
        self.assertEqual(run.call_args[0][0][1:5], ["-p", "fleet wake", "--cloud", "session_x"])
        self.assertEqual((run.call_args[1]["env"]["CLAUDE_CONFIG_DIR"], "ANTHROPIC_API_KEY" in run.call_args[1]["env"]), (str(login), False))
        self.assertEqual(cloud.held("cloud-1")["boot"], "new")
        run.return_value = subprocess.CompletedProcess([], 1, '{"ok":false,"error":"archived"}\n', "")
        with self.assertRaisesRegex(cloud.Problem, "archived"):
            cloud.message("cloud-1")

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

        def call(name, path, doc=None, timeout=0):
            calls.append((name, path))
            if path == "/ssh":
                return {"key": "ssh-ed25519 " + "A" * 68 + " fleet-cloud-" + name}
            if path == "/link" and doc["local"] == cloud.ports()["box"] and not box[0]:
                raise cloud.Problem("closed")
            return {"credential": "C"}
        self.patch(mock.patch.object(cloud, "call", side_effect=call))
        at = self.patch(mock.patch.object(cloud, "at"))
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
        # Each key is written once in each machine of the owner, for the private network only.
        self.assertEqual(at.call_count, 5)
        self.assertTrue(all(call.args[2].startswith('from="100.64.0.0/10" ssh-ed25519 ') for call in at.call_args_list[:4]))
        self.assertEqual(json.loads(at.call_args[0][2]), {"cloud-1": "session_x", "cloud-2": "session_x"})

    def test_off_takes_back_every_access(self):
        self.machine("cloud-1", goes={"desk": ["env-desk", "env-cloud-1"]}, comes={"box": ["env-cloud-1", "cloud-1.net"]})
        self.machine("cloud-2", goes={"cloud-1": ["env-cloud-1", "env-cloud-2"]})
        call, own, t3, at = (self.patch(mock.patch.object(cloud, name)) for name in ("call", "own", "t3", "at"))
        cloud.off("cloud-1")
        call.assert_called_once_with("cloud-1", "/leave", {"environments": ["env-desk"]})
        own.assert_called_once_with("box", "environment", "unlink", "env-cloud-1")
        t3.assert_called_once_with("unlink", "env-cloud-1")
        self.assertEqual(json.loads(at.call_args_list[0][0][2]), {"cloud-2": "session_x"})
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


class Publish(Node):
    """git push and gh of a cloud machine, with a GitHub made of folders and an `ssh` that runs here."""

    def setUp(self):
        super().setUp()
        for name in ("github", "bin", "server", "agent/.local/bin"):
            (self.home / name).mkdir(parents=True, exist_ok=True)
        publish = Path(cloud.__file__).with_name("cloud_publish.py")
        self.write(self.home / "bin/fleet-cloud-publish", f'#!/bin/sh\nHOME={self.home}/server exec {sys.executable} {publish} "$@"\n', 0o755)
        # The other machine has its own home and programs.
        self.write(self.home / "bin/ssh", f'#!/bin/sh\n[ "$1" = -n ] && shift\n[ "$1" = gone ] && exit 255\nshift\nexec env -i HOME="{self.home}/server" PATH="{self.home}/bin:{os.environ["PATH"]}" sh -c "$*"\n', 0o755)
        self.write(self.home / "bin/gh-real", '#!/bin/sh\necho local "$@"\n', 0o755)
        self.write(self.home / "server/.local/bin/gh", '#!/bin/sh\necho "$GH_REPO" "$@"\n', 0o755)
        for name, text in {"git-remote-fleet": self.node.REMOTE, "gh": self.node.GH, "fleet-cloud-door": self.node.DOOR, "fleet": self.node.FLEET}.items():
            text = text.replace("{doors}", "gone box").replace("{real}", str(self.home / "bin/gh-real"))
            self.write(self.home / "agent/.local/bin" / name, text, 0o755)
        github = f'[url "file://{self.home}/github/"]\n insteadOf = https://github.com/\n'
        self.write(self.home / "server/.gitconfig", github)
        # The agents read from GitHub and push through the helper, as in ssh().
        self.write(self.home / "agent/.gitconfig", github + '[url "fleet::https://github.com/"]\n pushInsteadOf = https://github.com/\n[user]\n name = x\n email = x@example.invalid\n[init]\n defaultBranch = main\n')
        self.env = {"HOME": str(self.home / "agent"), "PATH": f"{self.home}/agent/.local/bin:{self.home}/bin:" + os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1"}
        self.bare = self.home / "github/me/demo.git"
        self.git(self.home, "init", "-q", "--bare", self.bare)
        self.work = self.home / "work"
        self.git(self.home, "clone", "-q", "https://github.com/me/demo.git", self.work)

    def git(self, folder, *args, ok=True):
        done = subprocess.run(["git", "-C", folder, *args], env=self.env, capture_output=True, text=True, timeout=60)
        if ok:
            self.assertEqual(done.returncode, 0, done.stderr)
        return done if not ok else done.stdout.strip()

    def commit(self, text):
        (self.work / "a").write_text(text)
        self.git(self.work, "add", "-A")
        self.git(self.work, "commit", "-qm", text)
        return self.git(self.work, "rev-parse", "HEAD")

    def test_push_reaches_github_or_fails(self):
        first = self.commit("one")
        self.git(self.work, "push", "-q", "-u", "origin", "main")
        self.assertEqual(self.git(self.bare, "rev-parse", "main"), first)
        self.git(self.work, "switch", "-qc", "topic")
        self.commit("two"), self.commit("three")
        self.git(self.work, "push", "-q", "origin", "topic")
        self.assertEqual(self.git(self.bare, "rev-list", "--count", "topic"), "3")
        self.git(self.work, "commit", "-q", "--amend", "-m", "other")
        self.assertNotEqual(self.git(self.work, "push", "origin", "topic", ok=False).returncode, 0)
        self.git(self.work, "push", "-q", "--force-with-lease", "origin", "topic")
        self.assertEqual(self.git(self.bare, "rev-parse", "topic"), self.git(self.work, "rev-parse", "HEAD"))
        # A rule of GitHub refuses it here too.
        self.write(self.bare / "hooks/pre-receive", "#!/bin/sh\necho protected >&2\nexit 1\n", 0o755)
        self.commit("four")
        refused = self.git(self.work, "push", "origin", "topic", ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("protected", refused.stderr)
        (self.bare / "hooks/pre-receive").unlink()
        self.git(self.work, "push", "-q", "origin", "topic")
        self.git(self.work, "push", "-q", "origin", ":topic")
        self.assertEqual(self.git(self.bare, "branch", "--list", "topic"), "")

    def test_gh_runs_in_the_publisher(self):
        self.commit("one")
        self.git(self.work, "switch", "-qc", "topic")
        self.write(self.work / "body.md", "it's $HOME\nand more")

        def gh(*args):
            return subprocess.run(["gh", *args], cwd=self.work, env=self.env, capture_output=True, text=True, timeout=60).stdout.strip()
        self.assertEqual(gh("pr", "create", "--title", "a b", "--body-file", "body.md"), "me/demo pr create --title a b --body it's $HOME\nand more --head topic")
        self.assertEqual(gh("pr", "view", "--json", "url"), "me/demo pr view topic --json url")
        self.assertEqual(gh("pr", "close", "7"), "me/demo pr close 7")
        self.assertEqual(gh("auth", "status"), "local auth status")

    def test_groups_are_asked_to_a_machine_that_knows_them(self):
        self.write(self.home / "bin/fleet", '#!/bin/sh\necho there "$@"\n', 0o755)

        def fleet(*args):
            done = subprocess.run([self.home / "agent/.local/bin/fleet", *args], env=self.env, capture_output=True, text=True, timeout=60)
            return done.stdout.strip() or done.returncode
        self.assertEqual(fleet("run", "--pool", "local", "--home", "--", "echo", "a b", "$HOME"), "there run --pool local --home -- echo a b $HOME")
        self.assertEqual(fleet("pool", "list"), "there pool list")
        self.assertEqual(fleet("inventory", "status"), "local inventory status")
        self.assertEqual(fleet("run", "--", "echo", "--pool"), "local run -- echo --pool")
        self.assertEqual(fleet("run", "--pool", "local", "--", "ls"), 1)

    def test_only_a_repository_name_is_accepted(self):
        for name in ("../x", "me/../x", "me", "me/.git", "-x/y;id"):
            done = subprocess.run([self.home / "bin/fleet-cloud-publish", "receive", name], env=self.env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(done.returncode, 0, name)
        self.assertFalse((self.home / "server/.local/share").exists())


class Beat(unittest.TestCase):
    def test_speaks_in_time_and_slows_down_with_failures(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(beat, "send") as send, mock.patch("builtins.print"):
            folder, state = Path(folder), {}
            beat.turn(folder, state, 0)
            (folder / "sessions.json").write_text('{"a": "session_a", "b": "session_b"}')
            send.side_effect = lambda _, session: "archived" if session == "session_b" else None
            for now in range(0, 3600, 10):
                beat.turn(folder, state, now)
            sent = [call.args[1] for call in send.call_args_list]
            self.assertEqual(sent.count("session_a"), 24)
            self.assertLess(sent.count("session_b"), 9)
            (folder / "sessions.json").write_text("{}")
            send.reset_mock()
            beat.turn(folder, state, 9999)
            send.assert_not_called()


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
