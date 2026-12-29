"""RC32: one private Anthropic generation with `wired`, from creation to `ready` without manual steps.

After `fleet create` stops at `blocked/integrations`, the controller opens the private channel
through the Anthropic adapter, verifies the node, uploads the pinned peer, links an isolated T3 on
the Mac read-only and resumes the same operation. `close` is idempotent and never repeats an
effect whose outcome is unknown. Every limit comes from the private policy in RC32_CLOUD_POLICY.

    python3 -B scripts/rc32_cloud.py NAME FLEET_BINARY plan|create|run|close|destroy|status

See docs/cloud-bootstrap.md.
"""

import fcntl
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess as sp
import sys
import time
import zipfile
from pathlib import Path

from rc32_cloud_hooks import (
    Halt,
    Net,
    Pool,
    Tailnet,
    check,
    encrypt,
    pinned,
    private_file,
    sha,
    tool_path,
)
from rc32_cloud_link import LabDesktop, Peer, Relay, verify_node

REPO = Path(__file__).resolve().parents[1]
LAB = REPO / "tests/cloud/rc32/cloud"
PROFILE = REPO / "examples/provision.yaml"
VERIFIER = REPO / "adapters/integrations/fleet-integrations"
PROVIDER = REPO / "adapters/anthropic/fleet-anthropic"
NAME = re.compile(r"rc32-[a-f0-9]{10}")
POLICY_KEYS = {"version", "anthropic", "environment", "channel", "tailnet", "cpa", "controller", "desktop"}
REASONS = {"identity": "identity_verified", "agentHome": "revision_applied", "cpa": "cpa_grant_verified",
           "desktop": "desktop_linked", "transport": "transport_verified"}
# Steps whose effect cannot be repeated: a recorded attempt without a result stays uncertain.
ONCE = ("upload", "link")


def save(path, value):
    """Atomic, fsynced, 0600."""
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(value, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_policy(path):
    """The private policy: absolute, owned, 0600 and outside the checkout. Unknown keys refused."""
    check(Path(path).is_absolute() and Path(path).is_file(), "blocked", "policy_missing")
    path = private_file(Path(path))
    check(not path.is_relative_to(REPO) and path.stat().st_mode & 0o077 == 0, "blocked", "policy_insecure")
    pol = json.loads(path.read_bytes())
    check(isinstance(pol, dict) and pol.get("version") == 1 and set(pol) == POLICY_KEYS, "blocked",
          "policy_invalid")
    t, c, ctl = pol["tailnet"], pol["cpa"], pol["controller"]
    check(set(t) - {"recoveryProbe"} == {"hook", "tag", "suffix", "maxTtlSeconds"}
          and type(t.get("recoveryProbe", False)) is bool
          and set(c) - {"inference"} == {"hook", "pool", "model", "maxCatalog"}
          and type(c.get("inference", False)) is bool
          and set(ctl) == {"tailscale", "openssl"} and set(pol["desktop"]) == {"runtime"}, "blocked", "policy_invalid")
    check(re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net", t["suffix"] or ""), "blocked", "policy_invalid")
    ch = pol["channel"]
    check(isinstance(ch, dict) and {"rpcPort", "catalogPort"} <= set(ch), "blocked", "policy_invalid")
    for spec in (t["hook"], c["hook"]):
        pinned(spec)
        private_file(Path(spec["argv"][0]), executable=True)
    return pol


class Journal:
    """rc32.json in the lab folder: one record per step, written before and after each effect."""

    def __init__(self, path):
        self.path = path
        self.data = json.loads(path.read_bytes()) if path.exists() else {"steps": {}, "close": {}}

    def get(self, name):
        return self.data["steps"].get(name)

    def set(self, name, **fields):
        self.data["steps"][name] = {**(self.data["steps"].get(name) or {}), **fields, "at": int(time.time())}
        save(self.path, self.data)
        return self.data["steps"][name]

    def close(self, **fields):
        self.data["close"].update(fields)
        save(self.path, self.data)
        return self.data["close"]


class Lab:
    def __init__(self, name, binary, policy, *, base=None, provider=PROVIDER, peer_source=None, vm_tmp="/tmp",
                 net=None, desktop=None, dist=None, sleep=time.sleep, waits=None, verifier=VERIFIER):
        check(NAME.fullmatch(name), "blocked", "name_invalid")
        self.name, self.policy = name, policy
        self.base = Path(base or Path.home() / ".local/state/fleet").resolve()
        self.root = self.base / name
        self.bin = Path(binary).resolve(strict=True)
        self.config = self.root / ".config/fleet"
        self.state = self.root / ".local/state/fleet"
        self.dir = self.config / "integrations"
        self.file = self.dir / "config.json"
        self.rid = name + "-create"
        self.provider = Path(provider)
        self.verifier = Path(verifier)
        self.profile = self.root / "provision.yaml"
        self.peer_source = peer_source or (LAB / "vm.py").read_text()
        self.vm_tmp = vm_tmp
        ch = policy["channel"]
        self.rpc, self.catalog = ch["rpcPort"], ch["catalogPort"]
        self.net = net or Net(policy["controller"]["tailscale"])
        self.desktop = desktop or (lambda folder: LabDesktop(folder, tool_path(policy["desktop"]["runtime"],
                                                                                "desktop_runtime_mismatch")))
        self.dist = dist
        self.sleep = sleep
        self.waits = {"node": 120, "gone": 180, "peer": 120, **(waits or {})}
        t, c = policy["tailnet"], policy["cpa"]
        self.tailnet = Tailnet(t["hook"], t["tag"], t["maxTtlSeconds"])
        self.pool = Pool(c["hook"], c["pool"], c["model"], c["maxCatalog"])
        self.journal = None
        if self.root.exists():
            info = self.root.lstat()
            check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                  "blocked", "lab_insecure")
            check(sha(self.bin) == (self.root / "pin").read_text(), "blocked", "binary_changed")
            self.journal = Journal(self.root / "rc32.json")

    # CLI and journals

    def env(self):
        return {"HOME": str(self.root), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}

    def cli(self, *args, accept=False):
        p = sp.run([str(self.bin), args[0], "--json", *args[1:]], env=self.env(), cwd=self.root,
                   capture_output=True, check=False, stdin=sp.DEVNULL, timeout=900)
        try:
            obj = json.loads(p.stdout)
        except ValueError:
            raise Halt("uncertain", "cli_unanswered") from None
        if obj.get("data") is None:
            if accept:
                return None
            raise Halt("blocked", "cli_refused")
        return obj["data"]

    def gen(self):
        doc = json.loads((self.state / "anthropic/machines" / (self.name + ".json")).read_bytes())
        return doc["generations"]["1"]

    def machine(self):
        return self.cli("status")["machines"].get(self.name)

    def checked(self, *, ready=False):
        """One generation of this machine, created, bootstrapped and verified, nothing else in flight."""
        op = self.cli("operation", "get", self.rid)
        check(op["requestId"] == self.rid and op["action"] == "create" and op["name"] == self.name
              and op["generation"] == 1, "failed", "operation_mismatch")
        if ready:
            check(op["status"] == "completed", "failed", "operation_not_completed")
        else:
            check(op["status"] == "blocked" and op["stage"] == "integrations", "blocked", "operation_not_waiting")
        g = self.gen()
        m = self.machine()
        check(m and m["provider"] == "anthropic" and m["generation"] == 1, "failed", "machine_mismatch")
        check(all(m[k] == g[k] for k in ("environmentId", "externalId", "bootId", "port")), "failed",
              "identity_changed")
        check(g["externalId"] == "ant-" + g["sessionHash"][:32] and not g.get("archived"), "failed",
              "identity_changed")
        life = {o["action"]: o for o in g["ops"].values() if o["action"] != "channel"}
        check(set(life) == {"create", "bootstrap", "verify"} and len(life) == len(
            [o for o in g["ops"].values() if o["action"] != "channel"]), "failed", "lifecycle_unexpected")
        check(all(o["phase"] == "done" and o["result"]["status"] == "ok" for o in life.values()), "failed",
              "lifecycle_unexpected")
        return g

    # plan

    def others_active(self):
        for other in self.base.glob("rc32-*/rc32.json"):
            if other.parent != self.root:
                doc = json.loads(other.read_bytes())
                if doc["steps"].get("create") and not doc["close"].get("closed"):
                    return True
        return False

    def plan(self):
        check(not self.root.exists(), "blocked", "lab_exists")
        check(not self.others_active(), "blocked", "another_lab_active")
        pol = self.policy
        src = private_file(Path(pol["anthropic"]))
        check(src.stat().st_mode & 0o077 == 0, "blocked", "policy_insecure")
        cfg = json.loads(src.read_bytes())
        check(cfg["targets"]["default"]["environment"] == pol["environment"] and "channel" not in
              cfg["targets"]["default"], "blocked", "anthropic_config_unexpected")
        self.root.mkdir(mode=0o700, parents=False)
        (self.root / "pin").write_text(sha(self.bin))
        self.dir.mkdir(parents=True)
        self.state.mkdir(parents=True)
        # Later steps repeat the same `create`: an edit to the checkout must not change its profile.
        shutil.copyfile(PROFILE, self.profile)
        self.journal = Journal(self.root / "rc32.json")
        if os.environ.get("T3CODE_THREAD_ID"):
            relay = self.root / "relay"
            import shlex

            relay.write_text("#!/bin/sh\nexport T3CODE_THREAD_ID=" + shlex.quote(os.environ["T3CODE_THREAD_ID"])
                             + "\nexport HOME=" + shlex.quote(str(Path.home()))
                             + '\nexec "$HOME/.local/bin/mac-chrome-mcp" "$@"\n')
            relay.chmod(0o700)
            cfg["macChromeMcp"] = str(relay)
        cfg["targets"]["default"]["channel"] = pol["channel"]
        save(self.config / "anthropic.json", cfg)
        if self.dist:
            rev = self.dist(self.root)
        else:
            from images.agent_home import build

            rev = build(Path.home() / ".agents", self.root / "dist", self.catalog)
            sp.run(["git", "-C", self.root / "dist", "bundle", "create", self.root / "runtime.bundle", "main"],
                   check=True, capture_output=True)

        def spec(path, supports):
            return {"path": str(path), "sha256": self.cli("adapter", "digest", path), "mode": "automatic",
                    "limit": 1, "costCents": 0, "supports": supports}

        provider = spec(self.provider, ["tool:git", "agent:claude", "t3"])
        provider["os"] = "linux"
        verifier = self.root / "fleet-integrations"
        shutil.copyfile(self.verifier, verifier)
        verifier.chmod(0o700)
        driver = spec(verifier, ["agentHome", "transport:tailscale", "cpa:work", "desktop"])
        policy = {"version": 1, "budgetCents": 0, "revision": rev,
                  "profiles": {"wired": self.cli("profile", "show", "wired", "--file", self.profile)["digest"]},
                  "providers": {"anthropic": provider}, "integrations": driver}
        save(self.config / "policy.json", policy)
        route = self.dir / "route"
        shutil.copyfile(LAB / "route.py", route)
        route.chmod(0o700)
        suffix = pol["tailnet"]["suffix"]
        template = {"provider": "anthropic", "desktopPairing": "operator", "cpaAuth": "grant",
                    "route": {"kind": "exec", "argv": [str(route)], "sha256": sha(route)},
                    "transport": {"tailnet": suffix, "dnsName": self.name + "." + suffix}}
        save(self.file, {
            "version": 1, "machines": {}, "provision": {self.name: template},
            "controller": {"tailscale": {"path": pol["controller"]["tailscale"]["path"],
                                         "sha256": pol["controller"]["tailscale"]["sha256"]}},
            "distribution": {"url": "file://" + self.vm_tmp + "/" + self.name + "/repo", "revision": rev},
            "apply": {"agentHomeInstall": True, "cpaGrant": True},
            "pools": {pol["cpa"]["pool"]: {"url": f"http://127.0.0.1:{self.catalog}", "grant": pol["cpa"]["hook"]}},
            "desktop": {"environmentId": "awaiting-lab", "mcpUrl": "http://127.0.0.1:1/mcp",
                        "tokenCommand": {"argv": ["/bin/cat", str(self.dir / "client")], "sha256": sha("/bin/cat")}},
        })
        plan = self.cli(*self.create_args(), "--dry-run")
        check(not plan["obstacles"] and not plan["warnings"] and plan["generation"] == 1
              and not self.cli("status")["machines"], "blocked", "plan_obstacles")
        self.journal.set("plan", phase="done", revision=rev)
        return plan

    def create_args(self):
        # Labs planned before the copy existed keep using the checkout's profile.
        profile = self.profile if self.profile.exists() else PROFILE
        return ("create", "anthropic", "--name", self.name, "--profile", "wired", "--file", profile,
                "--request-id", self.rid)

    # steps

    def step(self, name, fn):
        """Run a step once. Replayable steps repeat with the same request ID; ONCE steps never do."""
        s = self.journal.get(name)
        if s and s["phase"] == "done":
            return s
        if s and name in ONCE and s.get("sent"):
            raise Halt("uncertain", name + "_unconfirmed")
        self.journal.set(name, phase="pending")
        try:
            data = fn() or {}
        except Halt as h:
            self.journal.set(name, phase=h.status, reason=h.reason)
            raise
        return self.journal.set(name, phase="done", **data)

    def create(self):
        check(self.journal and self.journal.get("plan"), "blocked", "not_planned")
        check(not self.journal.data["close"], "blocked", "closing")
        check(not self.others_active(), "blocked", "another_lab_active")

        def run():
            op = self.cli(*self.create_args(), accept=True) or self.cli("operation", "get", self.rid)
            check(op["status"] == "blocked" and op.get("stage") == "integrations", "blocked",
                  "create_" + str(op.get("reason") or op["status"]))
            return {"reason": op.get("reason", "")}
        return self.step("create", run)

    def adapter(self, stage, rid=None, **fields):
        """One channel request to the same pinned Anthropic adapter the CLI uses."""
        pol = json.loads((self.config / "policy.json").read_bytes())["providers"]["anthropic"]
        check(self.cli("adapter", "digest", pol["path"]) == pol["sha256"], "blocked", "adapter_changed")
        g = self.gen()
        req = {"version": 1, "action": "channel", "requestId": rid or f"{self.name}-channel-{stage}",
               "name": self.name, "generation": 1, "provider": "anthropic", "target": "",
               "externalId": g["externalId"], "environmentId": g["environmentId"], "port": g["port"],
               "channel": {"stage": stage, **fields}}
        try:
            p = sp.run([pol["path"]], input=json.dumps(req).encode(), env=self.env(), cwd=self.root,
                       capture_output=True, timeout=420, check=False)
        except sp.TimeoutExpired:
            raise Halt("uncertain", "adapter_unanswered") from None
        try:
            r = json.loads(p.stdout)
        except ValueError:
            raise Halt("uncertain", "adapter_unanswered") from None
        if r["status"] != "ok":
            raise Halt(r["status"], r["reason"])
        check(r["externalId"] == g["externalId"] and r["environmentId"] == g["environmentId"]
              and r.get("bootId") == g["bootId"], "failed", "adapter_identity_mismatch")
        return r

    def key(self):
        def run():
            self.checked()
            return {"publicKey": self.adapter("key")["publicKey"]}
        return self.step("key", run)

    def package(self):
        def run():
            g = self.checked()
            rev = self.journal.get("plan")["revision"]
            cfg = {"name": self.name, "eid": g["environmentId"], "boot": g["bootId"], "session": g["sessionHash"],
                   "revision": rev, "token": secrets.token_urlsafe(32), "rpc": self.rpc, "catalog": self.catalog}
            if self.policy["tailnet"].get("recoveryProbe"):
                cfg["lifetime"] = 1980
            from rc21_integrations import load_adapter

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("__main__.py", self.peer_source)
                z.writestr("probe", load_adapter(self.root / "fleet-integrations").SCRIPT)
                z.write(self.root / "runtime.bundle", "runtime.bundle")
                z.writestr("config", json.dumps(cfg))
            data = buf.getvalue()
            check(len(data) <= 300000, "blocked", "package_too_large")
            path = self.root / "peer.pyz"
            path.write_bytes(data)
            path.chmod(0o600)
            return {"digest": sha(path), "token": cfg["token"], "size": len(data)}
        return self.step("package", run)

    def issue(self):
        def run():
            g = self.checked()
            try:
                doc = self.tailnet.issue(self.name, 1, g["externalId"])
            except Halt as h:
                if getattr(h, "keyId", None):
                    self.journal.set("issue", keyId=h.keyId)
                raise
            self.journal.set("issue", keyId=doc["keyId"])
            payload = {"a": doc["key"], "t": self.journal.get("package")["token"]}
            if self.policy["tailnet"].get("recoveryProbe"):
                payload["probe"] = True
            cipher = encrypt(self.policy["controller"]["openssl"], self.journal.get("key")["publicKey"], payload)
            return {"keyId": doc["keyId"], "expiresAt": doc["expiresAt"], "cipher": cipher}
        return self.step("issue", run)

    def open(self):
        def run():
            self.checked()
            i, pkg = self.journal.get("issue"), self.journal.get("package")
            r = self.adapter("open", cipher=i["cipher"], digest=pkg["digest"])
            return {"nodeKey": r["nodeKey"], "address": r["address"]}
        return self.step("open", run)

    def node(self):
        def run():
            o, t = self.journal.get("open"), self.policy["tailnet"]
            end = time.monotonic() + self.waits["node"]
            while True:
                try:
                    pin = verify_node(self.net, self.tailnet, self.name, t["suffix"], t["tag"], o["nodeKey"],
                                      o["address"])
                    break
                except Halt as h:
                    if h.reason not in ("node_missing", "node_offline") or time.monotonic() >= end:
                        raise
                    self.sleep(2)
            # The key was single use; revoking it now closes any doubt about a second join.
            self.tailnet.revoke(self.journal.get("issue")["keyId"])
            return pin
        return self.step("node", run)

    def peer(self):
        n, pkg = self.journal.get("node"), self.journal.get("package")
        return Peer(self.net, n["ip"], self.rpc, pkg["token"])

    def upload(self):
        def run():
            g = self.checked()
            n = self.journal.get("node")
            again = verify_node(self.net, self.tailnet, self.name, self.policy["tailnet"]["suffix"],
                                self.policy["tailnet"]["tag"], n["key"], n["ip"])
            check(again == {k: n[k] for k in ("ip", "dns", "id", "key")}, "failed", "node_changed")
            data = (self.root / "peer.pyz").read_bytes()
            check(sha(self.root / "peer.pyz") == self.journal.get("package")["digest"], "failed", "package_changed")
            try:
                status = self.peer().put(data, lambda: self.journal.set("upload", sent=True))
            except OSError:
                if (self.journal.get("upload") or {}).get("sent"):
                    raise Halt("uncertain", "upload_unconfirmed") from None
                raise Halt("blocked", "receiver_unreachable") from None
            check(status == 201, "failed", "upload_refused")
            self.peer().wait(g["environmentId"], g["bootId"], self.waits["peer"], self.sleep)
            return {"status": status}
        return self.step("upload", run)

    def link(self):
        def run():
            g = self.checked()
            # A different controller process may have uploaded the package
            # minutes ago. Re-pin before sending a bearer token or pairing.
            n, t = self.journal.get("node"), self.policy["tailnet"]
            pin = verify_node(self.net, self.tailnet, self.name, t["suffix"], t["tag"], n["key"], n["ip"])
            check(pin == {k: n[k] for k in ("ip", "dns", "id", "key")}, "failed", "node_changed")
            peer = self.peer()
            check(not any(peer.status(g["environmentId"], g["bootId"]).values()), "failed", "peer_not_fresh")
            folder = self.root / "desktop"
            folder.mkdir(mode=0o700)
            try:
                with self.desktop(folder) as desk:
                    self.journal.set("link", sent=True)
                    code = peer.call("pair").decode()
                    check(code and not any(c.isspace() for c in code), "failed", "pairing_invalid")
                    desk.link(f"http://{self.journal.get('node')['dns']}:{g['port']}", code, g["environmentId"])
                    del code
                    doc = json.loads(self.file.read_bytes())
                    check(doc["desktop"]["environmentId"] == "awaiting-lab", "failed", "desktop_config_changed")
                    doc["desktop"].update(environmentId=desk.eid, mcpUrl=desk.url)
                    with (self.dir / "client").open("x") as f:
                        f.write(desk.token)
                    save(self.file, doc)
                    save(self.dir / "endpoint", [self.net.host(peer.ip), self.rpc, peer.token])
                    check(self.checked() == g, "failed", "identity_changed")
                    with Relay(peer, self.pool) as relay:
                        op = self.cli("operation", "resume", self.rid, accept=True) or self.cli(
                            "operation", "get", self.rid)
                        check(op["status"] == "completed", "blocked", "resume_" + str(op.get("reason") or op["status"]))
                        m = self.machine()
                        check(m["phase"] == "ready" and m["generation"] == 1 and self.checked(ready=True) == g,
                              "failed", "not_ready")
                        (receipt,) = (self.state / "integrations/receipts").glob("*.json")
                        reasons = {k: v["reason"] for k, v in json.loads(receipt.read_bytes())["requirements"].items()}
                        check(reasons == REASONS, "failed", "receipt_unexpected")
                        check(peer.call("plan") == b"work" and all(peer.status(g["environmentId"], g["bootId"]).values()),
                              "failed", "peer_unexpected")
                        proof = {"catalog": self.pool.calls, "receipt": receipt.name}
                        if self.policy["cpa"].get("inference"):
                            check(relay.infer_once() is True, "failed", "inference_invalid")
                            proof["inference"] = self.policy["cpa"]["model"]
                        return proof
            finally:
                for name in ("client", "endpoint"):
                    (self.dir / name).unlink(missing_ok=True)
                shutil.rmtree(folder, ignore_errors=True)
        return self.step("link", run)

    def run(self):
        """create → key → package → issue → open → node → upload → link.

        A definite failure closes the channel. An uncertain one keeps everything for a resume with the
        same request IDs; `close` remains available."""
        check(not (self.journal and self.journal.data["close"]), "blocked", "closing")
        try:
            self.create()
            for stage in (self.key, self.package, self.issue, self.open, self.node, self.upload, self.link):
                stage()
        except Halt as h:
            if h.status != "uncertain":
                self.close()
            raise
        return self.summary()

    # close

    def open_unsent(self):
        """The adapter's journal records the intent before the click. `claimed`, or no record, proves that
        the VM never received the `open` message."""
        op = self.gen()["ops"].get(f"{self.name}-channel-open")
        return op is None or op["phase"] == "claimed"

    def close(self):
        """Idempotent. Each part is recorded; an effect with an unknown outcome is never repeated."""
        check(self.journal is not None, "blocked", "not_planned")
        c = self.journal.data["close"]
        if c.get("closed"):
            return c
        if not (self.state / "anthropic/machines" / (self.name + ".json")).exists():
            return self.journal.close(closed=True)  # the adapter never journalled a session: nothing was sent
        steps = self.journal.data["steps"]
        done = lambda n: (steps.get(n) or {}).get("phase") == "done"
        g = self.gen() if steps.get("create") and (self.state / "anthropic/machines").exists() else None
        # 1. The peer, then the receiver. One close request at most.
        if (steps.get("upload") or {}).get("sent") and not c.get("peer"):
            if not c.get("peerSent"):
                try:
                    self.peer().wait(g["environmentId"], g["bootId"], self.waits["peer"], self.sleep)
                    reachable = True
                except Halt:
                    reachable = False
                # A package that never arrived leaves the receiver waiting: abort it instead.
                if not reachable and self.peer().abort() != 200:
                    raise Halt("uncertain", "peer_unreachable")
                if reachable:
                    self.journal.close(peerSent=True)
                    try:
                        check(self.peer().call("close") == b"closing", "failed", "close_refused")
                    except OSError:
                        pass  # unknown: the node watch below decides, nothing is resent
            self.journal.close(peer=True)
        elif done("open") and not c.get("peer"):
            self.peer_for_abort().abort()
            self.journal.close(peer=True)
        # 2. The node: gone by itself at logout, otherwise removed by its pinned identity.
        if steps.get("open") and not c.get("node"):
            key = (steps["open"].get("nodeKey") or "")
            # The exercise delays logout only after /close on the pinned peer.
            retire = self.policy["tailnet"].get("recoveryProbe") and c.get("peerSent") and done("node")
            end = time.monotonic() + (0 if retire else self.waits["gone"])
            while True:
                rows = self.tailnet.nodes(self.name)
                if not rows:
                    break
                if time.monotonic() >= end:
                    # Only this lab's node: its reported key, or, if the open stayed uncertain, the
                    # exact lab name with the policy's single tag on an ephemeral node.
                    tag = [self.policy["tailnet"]["tag"]]
                    check(len(rows) == 1 and rows[0]["tags"] == tag and rows[0]["ephemeral"] is True
                          and (not key or rows[0]["nodeKey"] == key)
                          and (not done("node") or rows[0]["id"] == steps["node"]["id"]),
                          "blocked", "node_unknown")
                    for r in rows:
                        self.tailnet.remove(r["id"])
                    self.journal.close(nodeRemoved=[r["id"] for r in rows])
                    break
                self.sleep(2)
            self.journal.close(node=True)
        # 3. Credentials: the tailnet key and the CPA grant of this generation. Both idempotent.
        if steps.get("issue") and steps["issue"].get("keyId") and not c.get("key"):
            self.tailnet.revoke(steps["issue"]["keyId"])
            self.journal.close(key=True)
        elif (steps.get("issue") or {}).get("phase") in ("pending", "uncertain") and not c.get("key"):
            raise Halt("uncertain", "issue_unconfirmed")  # the hook may have issued: resolve with its owner
        if g and g.get("environmentId") and not c.get("grant"):
            self.pool.revoke(self.name, 1, g["environmentId"])
            self.journal.close(grant=True)
        # 4. The VM side: discard an unopened key, otherwise read the cleanup.
        if steps.get("key") and not c.get("vm"):
            if not steps.get("open") or self.open_unsent():
                # `check` would wait for a daemon that never started and spend a turn on every read.
                self.adapter("discard")
            else:
                n = c.get("checks", 0)
                end = time.monotonic() + self.waits["gone"]
                while True:
                    try:
                        self.adapter("check", rid=f"{self.name}-channel-check-{n}")
                        break
                    except Halt as h:
                        if h.status == "uncertain":
                            raise
                        n += 1
                        self.journal.close(checks=n)
                        if h.reason not in ("channel_open", "ports_busy") or time.monotonic() >= end:
                            raise
                        self.sleep(5)
            self.journal.close(vm=True)
        for name in ("client", "endpoint"):
            (self.dir / name).unlink(missing_ok=True)
        (self.root / "peer.pyz").unlink(missing_ok=True)
        shutil.rmtree(self.root / "desktop", ignore_errors=True)
        steps.get("package", {}).pop("token", None)
        steps.get("issue", {}).pop("cipher", None)
        return self.journal.close(closed=True)

    def peer_for_abort(self):
        o, pkg = self.journal.get("open"), self.journal.get("package")
        return Peer(self.net, o["address"], self.rpc, pkg["token"])

    def destroy(self):
        check(self.journal and self.journal.data["close"].get("closed"), "blocked", "not_closed")
        m = self.machine()
        check(m and m["provider"] == "anthropic" and m["generation"] == 1 and m["externalId"] == self.gen()["externalId"],
              "failed", "machine_mismatch")
        check(not any(v in ("running", "queued", "uncertain") for v in self.cli("status")["operations"].values()),
              "blocked", "operations_in_flight")

        def run():
            op = self.cli("destroy", self.name, "--generation", "1", "--request-id", self.name + "-destroy",
                          accept=True) or self.cli("operation", "get", self.name + "-destroy")
            check(op["status"] == "blocked" and op.get("stage") == "cleanup_pending"
                  and op.get("reason") == "archived" and self.gen().get("archived"),
                  "uncertain", "archive_unconfirmed")
            return {"status": op["status"], "reason": "archived"}
        return self.step("destroy", run)

    def summary(self):
        """Short, secret-free state: steps, close parts and the machine phase."""
        m = self.machine() if (self.config / "policy.json").exists() else None
        steps = {k: v["phase"] + ("/" + v["reason"] if v.get("reason") and v["phase"] != "done" else "")
                 for k, v in (self.journal.data["steps"] if self.journal else {}).items()}
        close = {k: v for k, v in (self.journal.data["close"] if self.journal else {}).items()}
        return {"name": self.name, "machine": m and {"phase": m.get("phase"), "reason": m.get("reason")},
                "steps": steps, "close": close}


def main(argv):
    os.environ.pop("CPA_POOL_KEY", None)
    os.umask(0o077)
    name, binary, action = argv
    policy = load_policy(os.environ.get("RC32_CLOUD_POLICY", ""))
    base = Path.home() / ".local/state/fleet"
    if action == "plan":
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    check(base.is_dir(), "blocked", "not_planned")
    # Lock before reading the journal. Two plans can predate either one's first create.
    with os.fdopen(os.open(base / "rc32.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Halt("blocked", "lab_busy") from None
        lab = Lab(name, binary, policy, base=base)
        if action == "plan":
            lab.plan()
        elif action in ("create", "run", "close", "destroy"):
            getattr(lab, action)()
        elif action != "status":
            raise Halt("failed", "unknown_action")
        print(json.dumps(lab.summary(), sort_keys=True))


if __name__ == "__main__" and __debug__:
    try:
        main(sys.argv[1:])
    except Halt as h:
        print(json.dumps({"status": h.status, "reason": h.reason}))
        raise SystemExit(3 if h.status == "blocked" else 5) from None
    except Exception as exc:  # noqa: BLE001 - never print private subprocess arguments
        frames = []
        tb = exc.__traceback__
        while tb:
            frames.append(tb.tb_lineno)
            tb = tb.tb_next
        print(json.dumps({"status": "uncertain", "reason": "internal_error", "type": type(exc).__name__,
                          "lines": frames}))
        raise SystemExit(5) from None
