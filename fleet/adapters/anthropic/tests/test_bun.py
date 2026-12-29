import asyncio
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import zlib

from support import load, make_home, TARGET
from fake_claude import FLEET
from test_actions import Harness, Clock, LIMITS
from fleet_anthropic import bun, guest, project, work
from fleet_anthropic.actions import Adapter
from fleet_anthropic.config import CHECKOUT
from fleet_anthropic.protocol import Stop

SAMPLE = CHECKOUT / "tests/cloud/rc34/bun/project"
FILES = {"package.json": '{"name":"sample","private":true}', "a.test.ts": 'import "bun:test";\n'}


def folder(**changes):
    root = Path(tempfile.mkdtemp(prefix="fleet-bun-")).resolve()
    for name, text in {**FILES, **changes}.items():
        if text is None:
            continue
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return root


class ProjectTests(unittest.TestCase):
    def refused(self, root, reason):
        with self.assertRaises(project.Refused) as caught:
            project.load(root)
        self.assertEqual((caught.exception.status, caught.exception.reason), ("blocked", reason))

    def test_digest_covers_every_path_and_byte(self):
        root = folder()
        first = project.load(root)
        raw = zlib.decompress(base64.b64decode(first.data))
        self.assertEqual(hashlib.sha256(raw).hexdigest(), first.digest)
        self.assertEqual(json.loads(raw), {"format": project.FORMAT, "files": [["a.test.ts", FILES["a.test.ts"]],
                                                                              ["package.json", FILES["package.json"]]]})
        self.assertEqual(project.load(folder()).digest, first.digest)
        os.utime(root / "a.test.ts", (1, 1))
        for name in project.IGNORED:
            (root / name).write_text("ignored")
        self.assertEqual(project.load(root).digest, first.digest)
        (root / "a.test.ts").rename(root / "b.test.ts")
        self.assertNotEqual(project.load(root).digest, first.digest)

    def test_the_sample_is_accepted(self):
        self.assertEqual(project.load(SAMPLE).files,
                         ("package.json", "src/cases.json", "src/duration.test.ts", "src/duration.ts"))

    def test_only_bounded_text_files(self):
        for changes, reason in (
                ({"logo.png": "x"}, "project_file"), ({"bunfig.toml": "x"}, "project_file"),
                ({"run.sh": "x"}, "project_file"), ({"a b.ts": "x"}, "project_file"), ({"$(id).ts": "x"}, "project_file"),
                ({".hidden/a.ts": "x"}, "project_file"), ({"bad.ts": b"\xff\xfe"}, "project_text"),
                ({"nul.ts": "a\0b"}, "project_text"), ({"esc.ts": "\x1b[2J"}, "project_text"),
                ({"big.ts": "x" * project.MAX_BYTES}, "project_too_large"),
                ({"dense.ts": os.urandom(8000).hex()}, "project_too_large"),
                ({f"f{i}.ts": "x" for i in range(project.MAX_FILES)}, "project_too_large"),
                ({"a/b/c/d/e/f.ts": "x"}, "project_too_large"),
                ({"a.test.ts": None}, "project_tests"), ({"package.json": None}, "project_package")):
            with self.subTest(changes=list(changes)):
                self.refused(folder(**changes), reason)

    def test_no_way_out_of_the_folder(self):
        outside = folder()
        for name, target in (("link.ts", outside / "a.test.ts"), ("dir", outside), ("gone.ts", "/nonexistent")):
            root = folder()
            os.symlink(target, root / name)
            self.refused(root, "project_symlink")
        root = folder()
        os.link(outside / "a.test.ts", root / "hard.ts")
        self.refused(root, "project_file")
        root = folder()
        os.mkfifo(root / "pipe.ts")
        self.refused(root, "project_file")
        link = Path(tempfile.mkdtemp()).resolve() / "root"
        os.symlink(outside, link)
        self.refused(link, "project_symlink")
        self.refused(outside / "missing", "project_missing")
        self.refused("relative", "project_missing")

    def test_secrets(self):
        for name in (".env", ".env.local", ".npmrc", "server.pem", "id_rsa", "credentials.json", "secrets.ts"):
            with self.subTest(name=name):
                self.refused(folder(**{name: "x"}), "project_secret")
        for text in ("-----BEGIN RSA PRIVATE" + " KEY-----", "ghp_" + "a" * 36, "AKIA" + "A" * 16, "tskey-" + "auth-abcdef",
                     "sk-" + "ant-" + "a" * 30, "https://me:pw" + "@example.com", 'apiKey: "' + "a" * 20 + '"'):
            with self.subTest(text=text[:8]):
                self.refused(folder(**{"x.ts": f"const a = `{text}`"}), "project_secret")

    def test_package_cannot_install_anything(self):
        for doc, reason in (({"scripts": {"postinstall": "x"}}, "project_scripts"), ({"scripts": {"prepare": "x"}}, "project_scripts"),
                            ({"scripts": []}, "project_scripts"), ({"dependencies": {"x": "1"}}, "project_dependencies"),
                            ({"devDependencies": {"x": "1"}}, "project_dependencies"),
                            ({"workspaces": ["x"]}, "project_package"), ({"trustedDependencies": ["x"]}, "project_package")):
            with self.subTest(doc=doc):
                self.refused(folder(**{"package.json": json.dumps(doc)}), reason)
                self.refused(folder(**{"sub/package.json": json.dumps(doc)}), reason)
        self.refused(folder(**{"package.json": '{"dependencies":{"x":"1"},"dependencies":{}}'}), "project_package")
        self.refused(folder(**{"node_modules/x/index.js": "x"}), "project_dependencies")
        project.load(folder(**{"package.json": '{"scripts":{"test":"bun test","preview":"x"},"devDependencies":{}}'}))


class ConfigTests(unittest.TestCase):
    def test_closed_contract(self):
        good = dict(TARGET, image=FLEET, firstTask=bun.TASK, bunProject={"path": "/a/b", "sha256": "a" * 64})
        self.assertEqual(load(make_home({"targets": {"default": good}})).target("").bunProject.path, "/a/b")
        for change in ({"bunProject": None}, {"image": None}, {"firstTask": "git-roundtrip-v1"}, {"firstTask": ""},
                       {"firstTask": "bun"}, {"bunProject": {"path": "/a/b"}},
                       {"bunProject": {"path": "/a/b", "sha256": "a" * 64, "command": "x"}},
                       {"bunProject": {"path": "/a/b", "sha256": "A" * 64}},
                       {"bunProject": {"path": "/a/b", "sha256": "sha256:" + "a" * 64}},
                       {"bunProject": {"path": "a/b", "sha256": "a" * 64}},
                       {"bunProject": {"path": "/a/../b", "sha256": "a" * 64}}):
            for item in ({**good, **change}, {k: v for k, v in good.items() if k not in change}):
                with self.subTest(item=item), self.assertRaises(Stop) as caught:
                    load(make_home({"targets": {"default": item}}))
                self.assertEqual(caught.exception.reason, "config_invalid")


class Compatibility(unittest.TestCase):
    PARAMS = dict(dir="lab-1-g1", port=18234, t3="0.1.16", checks=[], eid="env-12345678", seal="a" * 32,
                  image=["/usr/local/bin/fleet", "a" * 64, "sha256:" + "b" * 64, "c" * 64, "d" * 64],
                  sid="e" * 64, boot="0" * 36, receipt="f" * 64)

    def test_git_message_is_the_one_proven_in_rc33(self):
        text = guest.prompt("WORK", "0123456789abcdef", dict(self.PARAMS, mode="work"))
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(),
                         "8ee1704d9a75a8a25dbeab1e403af32ed9ab6a4c8c07acc339c874f262937db4")

    def test_largest_bun_message_is_smaller_than_boot(self):
        full = dict(self.PARAMS, mode="bun", project="a" * 64, data="x" * project.MAX_ENCODED, limit=bun.LIMIT)
        self.assertLess(len(guest.prompt("WORK", "0123456789abcdef", full)),
                        len(guest.prompt("BOOT", "0123456789abcdef", dict(self.PARAMS, mode="boot"), serve=True)))

    def test_one_proof_per_code_shape(self):
        line = "FLEET_WORK 0123456789abcdef " + "a" * 64 + " " + "-".join("0" * n for n in (8, 4, 4, 4, 12)) + " env-12345678 "
        for code in ("bun_v1-5-0_e1_c_2p1f1s_0l3-12l40_" + "b" * 64, "bun_missing", "git_" + "c" * 64):
            self.assertEqual(guest.proof(f"```\n{line}{code}\n```", "WORK", "0123456789abcdef").code, code)
        for code in ("bun_v1-5-0_e1_c_2p1f1s_x_" + "b" * 63, "bun_v1-5-0_e1_c_2p1f1s_x_" + "b" * 65, "bun_v1-5-0"):
            self.assertIsNone(guest.proof(line + code, "WORK", "0123456789abcdef"), code)


class BunWork(Harness):
    def setUp(self):
        super().setUp()
        self.root = folder()
        self.digest = project.load(self.root).digest
        self.cfg = load(make_home({"targets": {"default": dict(
            TARGET, image=FLEET, firstTask=bun.TASK, bunProject={"path": str(self.root), "sha256": self.digest})}}))

    def prepared(self):
        result = self.created()
        boot = self.run_action("bootstrap", port=18234, **self.ids(result))
        self.q = dict(version=1, name="lab-1", generation=1, requestId="job", receiptId="a" * 64,
                      externalId=result["externalId"], environmentId=boot["environmentId"], bootId=boot["bootId"])
        (self.session,) = self.web.sessions.values()

    def call(self, action="submit", **kwargs):
        clock = Clock()
        adapter = Adapter(self.cfg, browser=self.web.factory, ready=self.ready, sleep=clock.sleep, clock=clock, limits=LIMITS)
        q = dict(self.q, action=action)
        if action == "submit":
            q["argv"] = ["bun", "test", "sha256:" + self.digest]
        return asyncio.run(work.compute(adapter, {**q, **kwargs}))

    def outcome(self, reply):
        return reply["status"], reply["reason"], reply.get("exitCode")

    def test_changed_project_never_opens_a_session(self):
        (self.root / "a.test.ts").write_text("changed")
        for action in ("preflight", "create"):
            reply = self.run_action(action)
            self.assertEqual((reply["status"], reply["reason"]), ("blocked", "project_changed"))
        shutil.rmtree(self.root)
        self.assertEqual(self.run_action("create", requestId="again")["reason"], "project_missing")
        self.assertEqual((self.web.sends, self.web.calls), (0, []))

    def test_success_once_and_read_from_the_journal(self):
        self.prepared()
        self.assertEqual(self.call("status")["reason"], "receipt_missing")
        self.assertEqual(self.outcome(self.call()), ("succeeded", "verified", 0))
        self.assertNotIn("logs", self.call())
        self.assertEqual(self.web.sends, 3)
        self.assertEqual(self.session.vm.projects, [["a.test.ts", "package.json"]])
        logs = self.call("logs")["logs"]
        self.assertIn("bun=1.5.0 exit=0", logs)
        self.assertIn("pass=3 fail=0 skip=0", logs)
        # The job outlives the folder and the approval that sent it.
        shutil.rmtree(self.root)
        self.cfg = replace(self.cfg, targets={"default": replace(self.cfg.target(""), firstTask="", bunProject=None)})
        self.assertEqual(self.outcome(self.call("status")), ("succeeded", "verified", 0))
        self.assertEqual(self.call(receiptId="b" * 64)["reason"], "receipt_mismatch")
        self.assertEqual(self.call(argv=["git-roundtrip-v1"])["reason"], "receipt_mismatch")
        self.assertEqual(self.call(argv=["bun", "test", "sha256:" + "0" * 64])["reason"], "receipt_mismatch")
        self.assertEqual(self.web.sends, 3)

    def test_failed_tests_are_a_result(self):
        self.prepared()
        self.session.vm.bun = "bun_v1-5-0_e1_r_2p1f0s_0l7"
        self.assertEqual(self.outcome(self.call()), ("failed", "exit_nonzero", 1))
        self.assertEqual(self.outcome(self.call("status")), ("failed", "exit_nonzero", 1))
        logs = self.call("logs")
        self.assertEqual(self.outcome(logs), ("failed", "exit_nonzero", 1))
        self.assertIn("failed: a.test.ts:7\nresidue", logs["logs"])
        self.assertEqual(self.web.sends, 3)

    def test_other_ends(self):
        for code, wanted in (("bun_v1-5-0_t124_c_x_x", ("failed", "time_limit", 124)),
                             ("bun_v1-5-0_e137_c_x_x", ("failed", "exit_nonzero", 137)),
                             ("bun_v1-5-0_e0_c_x_x", ("failed", "report_missing", 0)),
                             ("bun_missing", ("failed", "launch_failed", None)),
                             ("bun_interrupted", ("uncertain", "work_unconfirmed", None)),
                             ("duplicate", ("uncertain", "work_unconfirmed", None)),
                             ("bun_v1-5-0_e999_c_x_x", ("uncertain", "work_unconfirmed", None)),
                             ("bun_v1-5-0_e1_c_0p1f0s_9l1", ("uncertain", "work_unconfirmed", None))):
            with self.subTest(code=code):
                self.setUp()
                self.prepared()
                self.session.vm.bun = code
                self.assertEqual(self.outcome(self.call()), wanted)
                self.assertEqual(self.outcome(self.call("status")), wanted)
                self.assertEqual(self.web.sends, 3)

    def test_receipt_is_bound_to_exit_code_and_identity(self):
        q = dict(receiptId="a" * 64, environmentId="env-1", bootId="b")
        head = "bun_v1-5-0_e1_c_2p1f0s_x"
        seal = hashlib.sha256(":".join(("fleet-bun-v1", "a" * 64, "env-1", "b", "c" * 64, head)).encode()).hexdigest()
        self.assertEqual(bun.outcome(q, "c" * 64, ["x"], f"{head}_{seal}").exit, 1)
        self.assertIsNone(bun.outcome(q, "c" * 64, ["x"], f"{head.replace('e1', 'e0')}_{seal}"))
        self.assertIsNone(bun.outcome(q, "d" * 64, ["x"], f"{head}_{seal}"))
        for key in q:
            self.assertIsNone(bun.outcome({**q, key: "other"}, "c" * 64, ["x"], f"{head}_{seal}"))

    def test_refused_before_effect(self):
        self.prepared()
        for argv in (["bun", "test"], ["bun", "test", self.digest], ["bun", "test", "sha256:" + self.digest, "x"],
                     ["bun", "run", "sha256:" + self.digest], ["bun", "test", "sha256:" + "0" * 64], ["git-roundtrip-v1"]):
            self.assertEqual(self.outcome(self.call(argv=argv)), ("blocked", "command_unapproved", None), argv)
        (self.root / "a.test.ts").write_text("changed")
        self.assertEqual(self.outcome(self.call()), ("blocked", "project_changed", None))
        self.assertEqual(self.web.sends, 2)

    def test_lost_answer_is_queried_without_a_second_run(self):
        self.prepared()
        self.web.respond, self.web.busy_next = False, True
        self.assertEqual(self.outcome(self.call()), ("running", "turn_running", None))
        self.assertEqual(self.outcome(self.call("status")), ("running", "turn_running", None))
        self.session.busy = False
        self.assertEqual(self.outcome(self.call("status")), ("uncertain", "result_pending", None))
        (self.root / "a.test.ts").write_text("the operator keeps working")
        self.web.complete(self.session)
        self.assertEqual(self.outcome(self.call()), ("succeeded", "verified", 0))
        self.assertEqual((self.web.sends, self.session.vm.runs.count("bun")), (3, 1))

    def test_lost_click_is_never_resent(self):
        self.prepared()
        self.web.drop_send = True
        self.assertEqual(self.call()["status"], "uncertain")
        self.web.drop_send = False
        self.assertEqual(self.outcome(self.call()), ("uncertain", "send_unconfirmed", None))
        self.assertEqual((self.web.sends, self.session.vm.runs.count("bun")), (3, 0))


if __name__ == "__main__":
    unittest.main()
