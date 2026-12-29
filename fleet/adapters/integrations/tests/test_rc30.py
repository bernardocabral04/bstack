"""RC30 offline: instalação do Agent Home a partir da distribuição fixada e CPA por autorização limitada.

Nada abre rede, SSH, contas ou CPA reais. A sonda `sh` real corre num HOME descartável, com um
repositório Git local como distribuição e um `curl` falso.
"""

import datetime as dt
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_integrations as t

fi = t.fi
DIST_URL = "https://git.example.invalid/operator/agent-home.git"
ISSUER = "/usr/local/bin/fleet-cpa-grant"
PERSONAL = "personal-pool-key-0123456789abcdef"


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Rc30Target(t.Target):
    """Destino simulado com `~/.agents` opcional e uma chave CPA em ficheiro."""

    def __init__(self, provider):
        super().__init__(provider)
        self.present = False
        self.ah["ah_origin"] = sha(DIST_URL)
        self.install_result = "ok"
        self.lost = set()
        self.file_key = None
        self.accepted = set()
        self.anon = "401"
        self.secrets = []

    def install(self):
        self.present = True
        self.ah = {"ah_head": t.REV, "ah_branch": "main", "ah_clean": "yes", "ah_origin": sha(DIST_URL)}

    def run(self, args, timeout, secret=None):
        action = args[0]
        if secret is not None:
            self.secrets.append((action, secret))
        if action not in ("agenthome-install", "cpa-grant-install", "cpa-grant"):
            saved = self.ah
            if not self.present:
                self.ah = {"ah_head": "-"}
            try:
                return super().run(args, timeout)
            finally:
                self.ah = saved if not self.present else self.ah
        self.calls.append(list(args))
        lines = ["fleet-integrations=1"]
        if action == "agenthome-install":
            self.assertion(args[1:] == [DIST_URL, t.REV, "https"])
            state = "present" if self.present else self.install_result
            if state == "ok":
                self.install()
            lines.append("install=" + state)
        elif action == "cpa-grant-install":
            self.assertion(secret is not None and args[:2] == ["cpa-grant-install", "work"] and args[2] == (sha(self.file_key) if self.file_key else "-"))
            self.file_key = secret
            lines += ["grant=ok", "grant_fp=" + sha(secret)]
        else:
            self.assertion(args[:3] == ["cpa-grant", t.POOL_URL, "work"])
            lines += ["boot=" + self.boot, "environment=" + self.env]
            if self.file_key is None:
                lines.append("grant_fp=-")
            else:
                ok = self.file_key in self.accepted
                body = {"data": [{"id": "claude-sonnet-5-5"}]} if ok else {"error": "unauthorized"}
                lines += ["grant_fp=" + sha(self.file_key), "anon_http=" + self.anon,
                          "auth_http=" + ("200" if ok else "401"), "models=" + t.b64(body)]
            lines.append("boot_end=" + self.boot)
        lines.append("end=1")
        if action in self.lost:
            return None, b""
        return 0, ("\n".join(lines) + "\n").encode()

    @staticmethod
    def assertion(cond):
        if not cond:
            raise AssertionError("pedido inesperado ao destino")


class Rc30Base(t.Base):
    provider = "anthropic"

    def setUp(self):
        super().setUp()
        self.world.target = Rc30Target("anthropic")
        self.issued, self.issues = 0, []
        self.issuer_reply = None
        self.issuer_rc = 0
        original = self.world.tool

        def tool(spec, args, timeout=30):
            if spec["argv"][0] != ISSUER:
                return original(spec, args, timeout)
            self.world.tools.append((ISSUER, list(args)))
            self.issues.append(list(args))
            if self.issuer_rc is None or self.issuer_rc:
                return self.issuer_rc, b""
            self.issued += 1
            key = "wk-%02d-" % self.issued + "a1b2c3d4e5f6a7b8c9d0e1f2"
            reply = {"version": 1, "pool": "work", "grant": "g-%02d" % self.issued, "key": key,
                     "expiresAt": fi.stamp(self.world.now() + dt.timedelta(hours=12))}
            if self.issuer_reply:
                reply.update(self.issuer_reply)
            self.world.target.accepted.add(reply["key"])
            return 0, (json.dumps(reply) + "\n").encode()

        self.world.tool = tool
        self.configure()

    def configure(self, apply=None, distribution=None, grant=True, cpa_auth="grant", pool_grant=True):
        tpl = t.template(cpaAuth=cpa_auth) if cpa_auth else t.template()
        pools = {"work": {"url": t.POOL_URL}}
        if pool_grant:
            pools["work"]["grant"] = {"argv": [ISSUER, "work"], "sha256": "7" * 64}
        cfg = t.config("anthropic", machines={}, provision={"worker-03": tpl}, pools=pools,
                       apply=apply if apply is not None else {"agentHomeInstall": True, "cpaGrant": grant})
        if distribution is not False:
            cfg["distribution"] = distribution or {"url": DIST_URL, "revision": t.REV}
        self.write_config(cfg)

    def actions(self):
        return [c[0] for c in self.world.target.calls]

    def private_texts(self):
        out = []
        for path in self.world.state_home.rglob("*.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            out.append(path.read_text())
        return out

    def assertNoKeys(self, *extra):
        keys = set(self.world.target.accepted) | {PERSONAL}
        texts = self.private_texts() + [json.dumps(self.world.target.calls), json.dumps(self.world.tools)] + list(extra)
        for key in keys:
            for text in texts:
                self.assertNotIn(key, text)


class Install(Rc30Base):
    def test_empty_vm_installs_pinned_distribution_once(self):
        code, reply = self.call()
        self.assertEqual((code, reply["status"]), (0, "ok"), reply)
        self.assertEqual(self.actions().count("agenthome-install"), 1)
        receipt = self.receipt()
        self.assertEqual(receipt["installed"], "ok")
        self.assertEqual([a["requirement"] for a in receipt["applied"]], ["agentHomeInstall", "cpaGrant"])
        self.assertEqual(receipt["requirements"]["agentHome"]["evidence"]["origin"], "distribution")
        # Repetir o mesmo pedido volta a provar tudo sem reinstalar nem emitir.
        self.world.target.calls.clear()
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertNotIn("agenthome-install", self.actions())
        self.assertNotIn("cpa-grant-install", self.actions())
        self.assertEqual(self.issued, 1)

    def test_install_is_opt_in(self):
        self.configure(apply={"cpaGrant": True})
        self.assertEqual(self.call()[1]["reason"], "agent_home_missing")
        self.assertNotIn("agenthome-install", self.actions())

    def test_install_needs_an_approved_distribution(self):
        self.configure(distribution=False)
        self.assertEqual(self.call()[1]["reason"], "distribution_unapproved")
        self.assertNotIn("agenthome-install", self.actions())

    def test_wrong_version_is_refused_before_any_effect(self):
        self.configure(distribution={"url": DIST_URL, "revision": "b" * 40})
        code, reply = self.call()
        self.assertEqual((code, reply["reason"]), (3, "distribution_revision_mismatch"))
        self.assertNotIn("agenthome-install", self.actions())
        self.world.target.calls.clear()
        reply = self.call(t.preflight_request())[1]
        self.assertEqual(reply["reason"], "distribution_revision_mismatch")
        self.assertEqual(self.world.target.calls, [])

    def test_revision_absent_from_distribution(self):
        self.world.target.install_result = "revision_missing"
        self.assertEqual(self.call()[1]["reason"], "distribution_revision_missing")
        self.assertFalse(self.world.target.present)
        self.world.target.install_result = "fetch_failed"
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0002"))[1]["reason"],
                         "distribution_unreachable")

    def test_lost_reply_is_uncertain_and_repeat_does_not_reinstall(self):
        self.world.target.lost.add("agenthome-install")
        code, reply = self.call()
        self.assertEqual((code, reply["status"], reply["reason"]), (5, "uncertain", "agent_home_install_unconfirmed"))
        self.assertTrue(self.world.target.present)
        self.world.target.lost.clear()
        self.world.target.calls.clear()
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertNotIn("agenthome-install", self.actions())
        self.assertEqual(self.receipt()["attempt"], 2)

    def test_existing_clone_is_never_replaced(self):
        self.world.target.install()
        self.world.target.ah.update(ah_head="b" * 40)
        self.assertEqual(self.call()[1]["reason"], "revision_mismatch")
        self.world.target.ah.update(ah_head=t.REV, ah_clean="no")
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0002"))[1]["reason"], "agent_home_dirty")
        self.assertNotIn("agenthome-install", self.actions())

    def test_clone_from_another_origin_does_not_count(self):
        self.world.target.install()
        self.world.target.ah["ah_origin"] = sha("https://github.com/someone/agent-home.git")
        self.assertEqual(self.call()[1]["reason"], "agent_home_origin")

    def test_distribution_policy_is_strict(self):
        for url, reason in (("https://user:pw@git.example.invalid/a.git", "config_invalid"),
                            ("https://git.example.invalid/a.git?x=1", "config_invalid"),
                            ("ssh://git@git.example.invalid/a.git", "config_invalid"),
                            ("git@git.example.invalid:a.git", "config_invalid"),
                            ("https://ghp_abcdef@git.example.invalid/a.git", "config_invalid"),
                            ("file:///srv/../etc", "config_invalid"),
                            ("http://git.example.com/a.git", "distribution_route_public")):
            self.configure(distribution={"url": url, "revision": t.REV})
            self.assertEqual(self.call()[1]["reason"], reason, url)
        self.configure(distribution={"url": DIST_URL, "revision": "main"})
        self.assertEqual(self.call()[1]["reason"], "config_invalid")
        self.assertEqual(self.world.target.calls, [])


class Grant(Rc30Base):
    def setUp(self):
        super().setUp()
        self.world.target.install()

    def test_grant_is_issued_delivered_and_proven_from_the_target(self):
        code, reply = self.call()
        self.assertEqual((code, reply["status"]), (0, "ok"), reply)
        cpa = self.receipt()["requirements"]["cpa"]
        self.assertEqual((cpa["reason"], cpa["evidence"]["mode"], cpa["evidence"]["http"], cpa["evidence"]["anon"]),
                         ("cpa_grant_verified", "grant", "200", "401"))
        self.assertEqual(self.issues, [["issue", "worker-03", "2", t.ENV, "work"]])
        # A chave só seguiu no stdin da entrega. Nunca em argumentos, recibos, estado ou resposta.
        self.assertEqual([a for a, _ in self.world.target.secrets], ["cpa-grant-install"])
        self.assertNoKeys(json.dumps(reply))
        # Nunca usa os perfis do Agent Home, que copiariam a chave do pool.
        self.assertNotIn("harness-add", self.actions())
        self.assertFalse(any("cpa" in c for c in self.world.target.calls if c[0] == "probe"))
        grants = json.loads((self.world.state_home / "grants.json").read_text())["worker-03"]
        self.assertEqual((grants["generation"], grants["pool"], grants["grant"]), (2, "work", "g-01"))
        self.call()
        self.assertEqual(self.issued, 1)

    def test_without_authorization_nothing_is_issued(self):
        self.configure(apply={"agentHomeInstall": True})
        self.assertEqual(self.call()[1]["reason"], "cpa_grant_missing")
        self.assertEqual(self.issues, [])
        self.assertNotIn("cpa-grant-install", self.actions())
        self.world.target.calls.clear()
        self.assertEqual(self.call(t.preflight_request())[1]["reason"], "cpa_grant_not_allowed")
        self.assertEqual(self.world.target.calls, [])

    def test_without_issuer_the_grant_mode_fails_closed(self):
        self.configure(pool_grant=False)
        self.assertEqual(self.call()[1]["reason"], "cpa_grant_unapproved")
        self.assertEqual(self.call(t.preflight_request())[1]["reason"], "cpa_grant_unapproved")
        self.assertNotIn("harness-add", self.actions())

    def test_preflight_pins_the_issuer(self):
        self.assertEqual(self.call(t.preflight_request())[1]["reason"], "preflight_ready")
        self.assertIn((ISSUER, "pinned"), self.world.tools)
        self.assertEqual(self.issues, [])

    def test_a_key_not_issued_here_never_counts(self):
        self.world.target.file_key = PERSONAL
        self.world.target.accepted.add(PERSONAL)
        self.configure(apply={"agentHomeInstall": True})
        self.assertEqual(self.call()[1]["reason"], "cpa_grant_unrecognized")
        self.configure()
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0002"))[1]["reason"], "cpa_grant_unrecognized")
        self.assertEqual(self.world.target.file_key, PERSONAL)
        self.assertEqual(self.issued, 0)
        self.assertNoKeys()

    def test_expired_grant_is_reissued_only_when_allowed(self):
        self.assertEqual(self.call()[1]["status"], "ok")
        later = self.world.now() + dt.timedelta(hours=12)
        self.world.now = lambda: later
        self.configure(apply={"agentHomeInstall": True})
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0002"))[1]["reason"], "cpa_grant_expired")
        self.configure()
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0003"))[1]["status"], "ok")
        self.assertEqual(self.issued, 2)

    def test_issuer_replies_outside_the_contract_are_refused(self):
        cases = ({"expiresAt": fi.stamp(self.world.now() + dt.timedelta(hours=48))},
                 {"expiresAt": fi.stamp(self.world.now() + dt.timedelta(hours=24, seconds=30))},
                 {"version": True},
                 {"expiresAt": fi.stamp(self.world.now() + dt.timedelta(seconds=60))},
                 {"pool": "personal"}, {"key": "short"}, {"extra": 1})
        for i, case in enumerate(cases):
            self.issuer_reply = case
            reply = self.call(t.request("anthropic", requestId="step-%d" % i))[1]
            self.assertEqual(reply["reason"], "cpa_grant_invalid", case)
        self.issuer_reply, self.issuer_rc = None, 1
        self.assertEqual(self.call(t.request("anthropic", requestId="step-rc"))[1]["reason"], "cpa_grant_unavailable")
        self.issuer_rc = None
        self.assertEqual(self.call(t.request("anthropic", requestId="step-to"))[1]["reason"], "cpa_grant_unconfirmed")
        self.assertNotIn("cpa-grant-install", self.actions())
        self.assertIsNone(self.world.target.file_key)

    def test_pool_must_refuse_anonymous_and_accept_the_grant(self):
        self.world.target.anon = "200"
        self.assertEqual(self.call()[1]["reason"], "cpa_auth_not_enforced")
        self.world.target.anon = "401"
        self.world.target.accepted.clear()
        self.assertEqual(self.call(t.request("anthropic", requestId="step-0002"))[1]["reason"], "cpa_grant_rejected")

    def test_lost_delivery_is_uncertain_and_repeat_does_not_reissue(self):
        self.world.target.lost.add("cpa-grant-install")
        code, reply = self.call()
        self.assertEqual((code, reply["reason"]), (5, "cpa_grant_unconfirmed"))
        self.assertTrue((self.world.state_home / "grants.json").exists())
        self.world.target.lost.clear()
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.issued, 1)

    def test_harness_mode_is_unchanged(self):
        self.configure(cpa_auth=None)
        self.assertEqual(self.call()[1]["status"], "ok")
        self.assertEqual(self.issues, [])
        self.assertNotIn("cpa-grant", self.actions())

    def test_audit_never_issues(self):
        cfg = t.config("ssh", apply={"cpaGrant": True, "agentHomeInstall": True},
                       pools={"work": {"url": t.POOL_URL, "grant": {"argv": [ISSUER], "sha256": "7" * 64}}})
        cfg["machines"]["worker-03"]["cpaAuth"] = "grant"
        self.write_config(cfg)
        self.world.target = Rc30Target("ssh")
        self.world.target.install()
        self.world.target.ah.pop("ah_origin")
        out = t.io.StringIO()
        code = fi.main(stdin=t.io.BytesIO(json.dumps(t.request("ssh", action="audit")).encode()), stdout=out,
                       world=self.world)
        reply = json.loads(out.getvalue())
        self.assertEqual((code, reply["reason"], reply["checks"]["cpa"]), (3, "audit_only",
                         {"status": "blocked", "reason": "cpa_grant_missing"}))
        self.assertEqual(self.issues, [])
        self.assertNotIn("cpa-grant-install", self.actions())
        self.assertFalse(self.world.state_home.exists())


class RealProbe(unittest.TestCase):
    """A sonda `sh` real num HOME descartável, com uma distribuição Git local e um curl falso."""

    GIT_ENV = {"PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin", "GIT_CONFIG_GLOBAL": "/dev/null",
               "GIT_CONFIG_NOSYSTEM": "1"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.src = root / "dist"
        self.src.mkdir()
        env = dict(self.GIT_ENV, HOME=str(root))
        self.revs = []
        self.git(["init", "-q", "-b", "main"], env)
        for name in ("one", "two"):
            (self.src / (name + ".txt")).write_text(name)
            self.git(["add", "-A"], env)
            self.git(["-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", name], env)
            self.revs.append(self.git(["rev-parse", "HEAD"], env))
        self.url = "file://" + str(self.src)
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, args, env):
        return subprocess.run(["git"] + args, cwd=self.src, env=env, check=True, capture_output=True,
                              text=True).stdout.strip()

    def home(self, name="home"):
        home = self.root / name
        (home / ".t3" / "userdata").mkdir(parents=True)
        (home / ".t3" / "userdata" / "environment-id").write_text(t.ENV + "\n")
        return home

    def run_sh(self, home, *args, secret=None, route=None):
        remote = fi.Remote(route or {"kind": "local"}, fi.World({"HOME": str(home)}))
        code, out = remote.run(list(args), 60, secret=secret)
        self.assertEqual(code, 0)
        return fi.parse_facts(out)

    def head(self, home):
        env = dict(self.GIT_ENV, HOME=str(home))
        run = lambda *a: subprocess.run(["git", "-C", str(home / ".agents")] + list(a), env=env, check=True,  # noqa: E731
                                        capture_output=True, text=True).stdout.strip()
        return run("rev-parse", "HEAD"), run("symbolic-ref", "--short", "HEAD"), run("status", "--porcelain")

    def leftovers(self, home):
        return [p.name for p in home.iterdir() if p.name.startswith(".fleet-agent-home")]

    def test_install_in_disposable_home_then_repeat(self):
        home = self.home()
        old = self.revs[0]
        self.assertEqual(self.run_sh(home, "agenthome-install", self.url, old, "file")["install"], "ok")
        self.assertEqual(self.head(home), (old, "main", ""))
        facts = self.run_sh(home, "probe", "agenthome")
        self.assertEqual((facts["ah_head"], facts["ah_branch"], facts["ah_clean"]), (old, "main", "yes"))
        self.assertEqual(facts["ah_origin"], sha(self.url))
        self.assertEqual(self.leftovers(home), [])
        # Repetir nunca toca num clone existente.
        self.assertEqual(self.run_sh(home, "agenthome-install", self.url, self.revs[1], "file")["install"], "present")
        self.assertEqual(self.head(home)[0], old)

    def test_wrong_or_unreachable_version_leaves_nothing(self):
        home = self.home()
        self.assertEqual(self.run_sh(home, "agenthome-install", self.url, "f" * 40, "file")["install"],
                         "revision_missing")
        self.assertEqual(self.run_sh(home, "agenthome-install", self.url + "-none", self.revs[1], "file")["install"],
                         "fetch_failed")
        self.assertFalse((home / ".agents").exists())
        self.assertEqual(self.leftovers(home), [])

    def test_only_the_approved_protocol_and_no_personal_git_config(self):
        home = self.home()
        # Um insteadOf global desviaria o clone. A instalação ignora a configuração global.
        (home / ".gitconfig").write_text('[url "file:///nonexistent/"]\n\tinsteadOf = file://%s\n' % self.src.parent)
        self.assertEqual(self.run_sh(home, "agenthome-install", self.url, self.revs[1], "https")["install"],
                         "fetch_failed")
        self.assertEqual(self.run_sh(home, "agenthome-install", self.url, self.revs[1], "file")["install"], "ok")
        self.assertEqual(self.head(home)[0], self.revs[1])

    def test_grant_delivery_and_authenticated_check(self):
        home = self.home()
        key = "wk-01-a1b2c3d4e5f6a7b8c9d0e1f2"
        bin_dir = home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        curl = bin_dir / "curl"
        curl.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$HOME/curl-argv\"\ncfg=\n"
                        "for a in \"$@\"; do [ \"$a\" = --config ] && cfg=1; done\n"
                        "if [ -n \"$cfg\" ]; then\n"
                        "  if grep -q 'header = \"Authorization: Bearer " + key + "\"'; then\n"
                        "    printf '{\"data\":[{\"id\":\"m-1\"}]}\\n200'; else printf '{}\\n401'; fi\n"
                        "else printf 401; fi\n")
        os.chmod(curl, 0o700)
        self.assertEqual(self.run_sh(home, "cpa-grant", t.POOL_URL, "work")["grant_fp"], "-")
        facts = self.run_sh(home, "cpa-grant-install", "work", secret=key)
        self.assertEqual((facts["grant"], facts["grant_fp"]), ("ok", sha(key)))
        path = home / ".local/state/fleet/cpa/work.key"
        self.assertEqual((path.read_text(), stat.S_IMODE(path.stat().st_mode)), (key, 0o600))
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.run_sh(home, "cpa-grant", t.POOL_URL, "work", "f" * 64)
        self.assertFalse((home / "curl-argv").exists())
        self.assertEqual(self.run_sh(home, "cpa-grant-install", "work", secret=PERSONAL)["grant"], "conflict")
        self.assertEqual(path.read_text(), key)
        facts = self.run_sh(home, "cpa-grant", t.POOL_URL, "work", sha(key))
        self.assertEqual((facts["grant_fp"], facts["anon_http"], facts["auth_http"]), (sha(key), "401", "200"))
        self.assertEqual(fi.decode_json(facts["models"]), {"data": [{"id": "m-1"}]})
        self.assertNotIn(key, (home / "curl-argv").read_text())
        # Na Anthropic a chave fica na pasta da geração, nunca na pasta pessoal.
        facts = self.run_sh(home, "cpa-grant-install", "work", secret=key, route={"kind": "local", "anthropicDir": "vm-a-g2"})
        self.assertEqual(facts["grant"], "ok")
        self.assertTrue((home / ".local/share/fleet/vm-a-g2/cpa/work.key").is_file())

    def test_grant_refuses_public_or_shared_files_before_http(self):
        home = self.home()
        key = "wk-01-a1b2c3d4e5f6a7b8c9d0e1f2"
        self.assertEqual(self.run_sh(home, "cpa-grant-install", "work", secret=key)["grant"], "ok")
        path = home / ".local/state/fleet/cpa/work.key"
        path.chmod(0o644)
        for shared in (False, True):
            if shared:
                path.chmod(0o600)
                os.link(path, home / "second")
            facts = self.run_sh(home, "cpa-grant", t.POOL_URL, "work", sha(key))
            self.assertEqual(facts["grant_fp"], "insecure")
            self.assertNotIn("auth_http", facts)
            self.assertEqual(self.run_sh(home, "cpa-grant-install", "work", sha(key), secret=PERSONAL)["grant"],
                             "insecure")
            self.assertEqual(path.read_text(), key)

    def test_grant_refuses_symlinks_and_bad_secrets(self):
        home = self.home()
        (home / ".local" / "state" / "fleet").mkdir(parents=True)
        (home / ".local" / "state" / "fleet" / "cpa").symlink_to(home)
        self.assertEqual(self.run_sh(home, "cpa-grant-install", "work", secret="wk-01-a1b2c3d4e5f6a7b8c9d0e1f2")["grant"],
                         "insecure")
        with self.assertRaises(fi.Stop):
            fi.Remote({"kind": "local"}, fi.World({"HOME": str(home)})).run(["cpa-grant-install", "work"], 5,
                                                                             secret="x'; id; '" + "a" * 30)


if __name__ == "__main__":
    unittest.main()
