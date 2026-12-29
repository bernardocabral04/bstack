"""RC33: one private cloud generation, from preflight to an authorised first task and a reconciled close.

    python3 -B scripts/rc33_provision.py preflight [anthropic|openai] [--adapters]
    python3 -B scripts/rc33_provision.py plan   PROVIDER RUN
    python3 -B scripts/rc33_provision.py run    PROVIDER RUN [--close] [--adopt TASK_UUID]
    python3 -B scripts/rc33_provision.py status PROVIDER RUN
    python3 -B scripts/rc33_provision.py close  PROVIDER RUN [--operator-confirmed EXTERNAL_ID|none]

RUN is 10 hexadecimal characters. The same RUN always resumes the same generation. The private policy
is the absolute path in RC33_PROVISION_POLICY. stdout is one JSON line. Exit codes follow the CLI:
0 ok, 2 invalid arguments, 3 blocked, 4 failed, 5 uncertain.

Anthropic keeps a session with a T3 server after the task (profile `pilot`, or `wired` through the RC32
controller). An OpenAI task only exists for its turn: its first task runs inside the preparation and
nothing remains to be used afterwards. Archiving never proves that a provider released a VM.

See docs/provision.md.
"""

import argparse
import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

import rc32_cloud
from rc32_cloud import Journal, save
from rc32_cloud_hooks import SHA, Halt, check, private_file, sha, tool_path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "adapters" / p) for p in ("anthropic", "openai")]

import fleet_anthropic.config  # noqa: E402
import fleet_anthropic.protocol  # noqa: E402
import fleet_anthropic.work  # noqa: E402
import fleet_openai.config  # noqa: E402
import fleet_openai.protocol  # noqa: E402
import fleet_openai.tasks  # noqa: E402

TASK = "git-roundtrip-v1"
PROFILES = REPO / "examples/pilot.yaml"
RUN = re.compile(r"[a-f0-9]{10}")
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,79}")
IDS = ("externalId", "environmentId", "bootId")
# The PATH the Go coordinator gives to every adapter.
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
# Messages sent when nothing has to be repeated: (run, close).
TURNS = {"pilot": (4, 1), "wired": (6, 2), "openai-task": (1, 0)}
# Reading the page again is the whole retry: these never send.
WAITABLE = {"openai": ("turn_running", "result_not_visible"), "anthropic": ()}
# Pending calls that `operation resume` settles without repeating their effect (Go canInspect).
INSPECTABLE = {"anthropic": ("create", "destroy", "preflight"),
               "openai": ("create", "destroy", "preflight", "verify")}
EXIT = {"ok": 0, "blocked": 3, "failed": 4, "uncertain": 5}
RELEASE = {"none_created", "unproven", "operator_observed"}


def validate_authority(spec):
    check(isinstance(spec, dict) and set(spec) == {"path", "sha256"} and isinstance(spec["path"], str)
          and Path(spec["path"]).is_absolute() and SHA.fullmatch(str(spec["sha256"])), "blocked", "policy_invalid")


def load_policy(path):
    """Absolute, owned, 0600 and outside the checkout. Unknown keys refused. No credentials belong here."""
    check(path and Path(path).is_absolute() and Path(path).is_file(), "blocked", "policy_missing")
    path = private_file(Path(path))
    check(not path.is_relative_to(REPO) and path.stat().st_mode & 0o077 == 0, "blocked", "policy_insecure")
    try:
        pol = json.loads(path.read_bytes())
    except ValueError:
        raise Halt("blocked", "policy_invalid") from None
    check(isinstance(pol, dict) and pol.get("version") == 1 and
          {"version", "fleet"} <= set(pol) <= {"version", "fleet", "task", "package", "anthropic", "openai", "authority"},
          "blocked", "policy_invalid")
    # The operator names the one task this controller may run. There is no default.
    check(pol.get("task") == TASK, "blocked", "task_not_authorized")
    check(isinstance(pol["fleet"], dict) and SHA.fullmatch(str(pol["fleet"].get("sha256"))), "blocked",
          "policy_invalid")
    tool_path(pol["fleet"], "fleet_mismatch")
    package_root(pol.get("package"))
    if "authority" in pol:
        validate_authority(pol["authority"])
    for provider, keys in (("anthropic", {"profile", "costCents"}), ("openai", {"config", "costCents"})):
        if (spec := pol.get(provider)) is None:
            continue
        check(isinstance(spec, dict) and keys <= set(spec), "blocked", "policy_invalid")
        extra = {"restoreLocation"}
        if provider == "anthropic":
            check(spec["profile"] in ("pilot", "wired"), "blocked", "policy_invalid")
            extra = {"lab"} if spec["profile"] == "wired" else {"config"}
            check(extra <= set(spec), "blocked", "policy_invalid")
        check(set(spec) <= keys | extra, "blocked", "policy_invalid")
        # A flat subscription costs nothing more per run. Any other cost needs a budget, not this script.
        check(type(spec["costCents"]) is int and spec["costCents"] == 0, "blocked", "cost_not_zero")
        check(all(isinstance(spec[k], str) for k in extra & set(spec)), "blocked", "policy_invalid")
        check(LABEL.fullmatch(spec.get("restoreLocation", "x")), "blocked", "policy_invalid")
    check(pol.get("anthropic") or pol.get("openai"), "blocked", "policy_invalid")
    return pol


def wire(profile):
    """The resolved profile as Go sends it to a cloud adapter (internal/control/driver.go)."""
    return {"tools": profile["tools"], "agents": profile["agents"], "revision": "", "agentHomeSync": False,
            "server": profile["server"], "desktop": "" if profile["desktop"] == "required" else profile["desktop"],
            "scope": "", "peers": "", "cpa": "", "transport": "", "os": profile["os"]}


@contextlib.contextmanager
def adapter_errors():
    """The adapters' own validators end with their own exceptions. Keep only status and reason."""
    try:
        yield
    except (fleet_anthropic.protocol.Stop, fleet_openai.protocol.Outcome) as exc:
        raise Halt(exc.status, exc.reason) from None


def locate(folder, old, new):
    """Change the Location of the operator's ChatGPT composer between two exact names. Sends nothing."""
    cfg = folder / ".config/fleet/openai.json"
    try:
        p = sp.run(["uv", "run", "--quiet", "--no-project", "--with", "mcp==1.30.0", "python", "-B",
                    str(REPO / "scripts/rc33_provision_location.py"), str(cfg), old, new],
                   capture_output=True, timeout=240, stdin=sp.DEVNULL, check=False,
                   env={k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG", "T3CODE_THREAD_ID")})
        r = json.loads(p.stdout)
    except (OSError, ValueError, sp.TimeoutExpired):
        raise Halt("uncertain", "location_unconfirmed") from None
    check(r["status"] == "ok", r["status"], r["reason"])
    return r["reason"]


WiredLab = rc32_cloud.Lab


def package_root(spec):
    """An installed release instead of the checkout's adapters: every file must match its pinned manifest."""
    if spec is None:
        return REPO
    check(isinstance(spec, dict) and set(spec) == {"path", "manifestSha256"} and
          SHA.fullmatch(str(spec["manifestSha256"])) and Path(str(spec["path"])).is_absolute(), "blocked", "policy_invalid")
    root = Path(spec["path"]).resolve()
    manifest = root / "manifest.json"
    check(manifest.is_file() and sha(manifest) == spec["manifestSha256"], "blocked", "package_mismatch")
    files = json.loads(manifest.read_bytes())["files"]
    check({"adapters/anthropic/fleet-anthropic", "adapters/integrations/fleet-integrations"} <= set(files) and all(
        ".." not in Path(f).parts and (root / f).is_file() and not (root / f).is_symlink()
        and sha(root / f) == row["sha256"] for f, row in files.items()), "blocked", "package_mismatch")
    return root


class Provision:
    def __init__(self, policy, provider, run, *, base=None, adapters=None, lab=WiredLab, locate=locate,
                 sleep=time.sleep):
        check(RUN.fullmatch(run), "blocked", "run_invalid")
        check(policy.get(provider), "blocked", "provider_not_configured")
        self.policy, self.provider, self.run_id, self.spec = policy, provider, run, policy[provider]
        self.profile = self.spec.get("profile", "openai-task")
        self.wired = self.profile == "wired"
        self.scope = "turn" if provider == "openai" else "session"
        self.base = Path(base or Path.home() / ".local/state/fleet").resolve()
        self.root = self.base / f"rc33-{run}-{provider}"
        self.name = "rc32-" + run if self.wired else self.root.name
        self.home = self.base / self.name  # the CLI's HOME
        self.rid = self.name + "-create"
        self.override = (adapters or {}).get(provider)
        self.make_lab, self.locate, self.sleep = lab, locate, sleep
        self.lab = self.journal = None
        self.warnings = []
        if self.root.exists():
            info = self.root.lstat()
            check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                  "blocked", "run_insecure")
            self.journal = Journal(self.root / "rc33.json")
            plan = self.journal.get("plan")
            check(plan, "blocked", "plan_incomplete")  # interrupted before any effect: use another RUN
            check(plan.get("profile") == self.profile and plan.get("fleet") == policy["fleet"]["sha256"],
                  "blocked", "policy_changed")
            if self.wired:
                self.lab = self.new_lab()

    # CLI and adapter

    def cli(self, *args):
        """One CLI call in the private HOME. Returns (data or None, reason codes)."""
        binary = tool_path(self.policy["fleet"], "fleet_mismatch")
        p = sp.Popen([str(binary), args[0], "--json", *map(str, args[1:])], cwd=self.home, stdin=sp.DEVNULL,
                     stdout=sp.PIPE, stderr=sp.DEVNULL,
                     env={"HOME": str(self.home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"})
        try:
            out, _ = p.communicate(timeout=1800)
        except sp.TimeoutExpired:
            p.terminate()  # the coordinator records the interruption itself
            p.communicate()
            raise Halt("uncertain", "cli_unanswered") from None
        try:
            doc = json.loads(out)
        except ValueError:
            raise Halt("uncertain", "cli_unanswered") from None
        return doc.get("data"), [r["code"] for r in doc.get("reasons") or []]

    def need(self, *args, reason="cli_refused"):
        data, _ = self.cli(*args)
        check(data is not None, "blocked", reason)
        return data

    def operation(self, rid):
        return self.cli("operation", "get", rid)[0]

    def machine(self):
        return self.need("status")["machines"].get(self.name)

    def adapter(self, request, timeout=420):
        """The same pinned adapter the CLI uses, for what the coordinator cannot ask."""
        spec = json.loads((self.home / ".config/fleet/policy.json").read_bytes())["providers"][self.provider]
        check(self.need("adapter", "digest", spec["path"]) == spec["sha256"], "blocked", "adapter_changed")
        try:
            p = sp.run([spec["path"]], input=json.dumps(request).encode(), capture_output=True, timeout=timeout,
                       check=False, cwd=Path(spec["path"]).parent,
                       env={"HOME": str(self.home), "PATH": PATH, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"})
            return json.loads(p.stdout)
        except (ValueError, sp.TimeoutExpired):
            raise Halt("uncertain", "adapter_unanswered") from None

    def facts(self):
        """What the adapter's own journal proves about this generation. Intent precedes every effect
        there, so `none` means that nothing was sent."""
        state = self.home / ".local/state/fleet" / self.provider
        out = dict.fromkeys(IDS, "") | {"sent": "none", "archived": False, "record": None}
        if self.provider == "anthropic":
            path = state / "machines" / (self.name + ".json")
            rec = json.loads(path.read_bytes())["generations"].get("1") if path.exists() else None
            if not rec:
                return out
            sent = any(o["action"] == "create" and o["phase"] in ("sending", "sent") for o in rec["ops"].values())
            ids, archived = rec, bool(rec.get("archived"))
        else:
            recs = [r for r in map(lambda p: json.loads(p.read_bytes()), (state / "requests").glob("*.json"))
                    if r["name"] == self.name and r["generation"] == 1]
            if not recs:
                return out
            check(len(recs) == 1, "failed", "journal_ambiguous")
            (rec,) = recs
            ids = {**(rec.get("prep") or {}), "externalId": rec.get("externalId")}
            sent, archived = rec["phase"] == "sending", rec.get("archive") == "done"
        out.update({k: ids.get(k) or "" for k in IDS}, record=rec, archived=archived)
        out["sent"] = "known" if out["externalId"] else "unconfirmed" if sent else "none"
        return out

    def idle(self):
        """Refuse to act beside a coordinator or adapter that an earlier interruption left running."""
        for rid, status in self.need("status")["operations"].items():
            if status == "running":
                until = dt.datetime.fromisoformat(self.operation(rid)["until"])
                check(until <= dt.datetime.now(dt.UTC), "blocked", "operation_running")
        state = self.home / ".local/state/fleet" / self.provider
        for path in (state / ".lock", state / "machines" / (self.name + ".lock")):
            if path.exists():
                with path.open("rb") as f:
                    try:
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        raise Halt("blocked", "adapter_running") from None

    def settle(self, rid, op):
        """Follow an operation through reads only. An effect with an unknown outcome is never repeated."""
        looked = False
        for _ in range(6):
            pending = (op.get("pending") or {}).get("action")
            if op["status"] == "uncertain" and not looked and pending in INSPECTABLE[self.provider]:
                looked = True
            elif op["status"] == "blocked" and op.get("reason") in WAITABLE[self.provider]:
                self.sleep(5)
            else:
                break
            op = self.need("operation", "resume", rid)
        return op

    # plan

    def new_lab(self):
        path = Path(self.spec["lab"])
        extra = {}
        if self.policy.get("package"):
            extra["verifier"] = package_root(self.policy["package"]) / "adapters/integrations/fleet-integrations"
        return self.make_lab(self.name, self.policy["fleet"]["path"], rc32_cloud.load_policy(path), base=self.base,
                             provider=self.tool(), **extra)

    def tool(self):
        """The adapter this run uses. Its copy in the run folder survives later edits to the checkout, so
        a close always speaks to the code that created the generation."""
        return self.override or self.root / "tools/adapters" / self.provider / ("fleet-" + self.provider)

    def freeze(self):
        if self.override:
            return
        check(shutil.which("uv", path=PATH), "blocked", "uv_missing")
        src, dst = package_root(self.policy.get("package")) / "adapters" / self.provider, self.tool().parent
        package = "fleet_" + self.provider
        (dst / package).mkdir(parents=True)
        for f in [src / self.tool().name, *(src / package).glob("*.py")]:
            shutil.copyfile(f, dst / f.relative_to(src))
        self.tool().chmod(0o700)

    def config(self, path):
        """The operator's adapter configuration, with what a first task and its close depend on."""
        src = private_file(Path(path))
        check(src.stat().st_mode & 0o077 == 0 and not src.is_relative_to(REPO), "blocked", "config_insecure")
        try:
            cfg = json.loads(src.read_bytes())
        except ValueError:
            raise Halt("blocked", "config_invalid") from None
        key = "macChromeMcp" if self.provider == "anthropic" else "chromeMcp"
        targets = cfg.get("targets") if isinstance(cfg, dict) else None
        check(isinstance(targets, dict) and "stateDir" not in cfg, "blocked", "config_invalid")
        name = "default" if self.provider == "anthropic" else cfg.get("defaultTarget")
        target = targets.get(name)
        check(isinstance(target, dict), "blocked", "target_missing")
        check(target.get("firstTask") == TASK, "blocked", "task_not_configured")
        if self.provider == "openai":
            with adapter_errors():
                fleet_openai.config.validate(cfg)
            check(target.get("archiveTask") is True, "blocked", "archive_required")
        chrome = Path(str(cfg.get(key, "~/.local/bin/mac-chrome-mcp"))).expanduser()
        check(chrome.is_absolute() and os.access(chrome, os.X_OK), "blocked", "chrome_relay_missing")
        return cfg, key, str(chrome)

    def relay(self, chrome=None):
        """Only the existing Chrome client sees the operator's HOME and the current thread."""
        chrome = chrome or self.journal.get("plan")["chrome"]
        path = self.home / "relay"
        thread = os.environ.get("T3CODE_THREAD_ID")
        path.write_text("#!/bin/sh\n" + (f"export T3CODE_THREAD_ID={shlex.quote(thread)}\n" if thread else "")
                        + f"export HOME={shlex.quote(str(Path.home()))}\nexec {shlex.quote(chrome)} \"$@\"\n")
        path.chmod(0o700)
        return path

    def others_active(self):
        """One open generation per provider. A new RUN never hides an earlier unknown one."""
        for other in self.base.glob(f"rc33-*-{self.provider}/rc33.json"):
            if other.parent != self.root:
                doc = json.loads(other.read_bytes())
                if doc["steps"].get("create") and not doc["close"].get("closed"):
                    return True
        return False

    def plan(self):
        """Local files and the CLI's own dry run. No adapter, network, browser or provider call."""
        check(not self.root.exists() and not self.home.exists(), "blocked", "run_exists")
        check(not self.others_active(), "blocked", "another_run_active")
        try:
            self.root.mkdir(mode=0o700)
            self.freeze()
            plan = self.plan_wired() if self.wired else self.plan_direct()
            steps, turns = plan["steps"], TURNS[self.profile]
            journal = Journal(self.root / "rc33.json")
            journal.set("plan", phase="done", profile=self.profile, fleet=self.policy["fleet"]["sha256"],
                        chrome=plan.get("chrome"),
                        steps=steps, costCents=plan["costCents"], turns={"run": turns[0], "close": turns[1]})
            self.journal = journal
        except BaseException:
            # Nothing outside these two new folders exists yet: the same RUN stays usable.
            shutil.rmtree(self.root, ignore_errors=True)
            shutil.rmtree(self.home, ignore_errors=True)
            raise
        return self.journal.get("plan")

    def plan_wired(self):
        pol = rc32_cloud.load_policy(Path(self.spec["lab"]))
        cfg = self.config(pol["anthropic"])[0]
        check(os.environ.get("T3CODE_THREAD_ID") or "macChromeMcp" in cfg, "blocked", "thread_required")
        # Pins the RC32 controller would only check after the session exists.
        rc32_cloud.Net(pol["controller"]["tailscale"]).path()
        tool_path(pol["controller"]["openssl"], "openssl_mismatch")
        tool_path(pol["desktop"]["runtime"], "desktop_runtime_mismatch")
        self.lab = self.new_lab()
        plan = self.lab.plan()
        # A driver is not an admission. Only grant() may enable the exact
        # verified generation and boot, and only for the first compute job.
        path = self.lab.config / "policy.json"
        policy = json.loads(path.read_bytes())
        driver = policy["providers"]["anthropic"]
        policy["workloads"] = {"compute": {k: driver[k] for k in ("path", "sha256", "mode", "limit")}
                               | {"supports": ["receipt-v1"]}, "targets": {}}
        if "authority" in self.policy:
            spec = self.policy["authority"]
            check(self.need("adapter", "digest", spec["path"]) == spec["sha256"], "blocked", "authority_mismatch")
            policy["workloads"]["authority"] = spec
        save(path, policy)
        with adapter_errors():
            fleet_anthropic.config.load(environ={}, home=self.home)
        return plan

    def plan_direct(self):
        cfg, key, chrome = self.config(self.spec["config"])
        folder = self.home / ".config/fleet"
        folder.mkdir(parents=True)
        (self.home / ".local/state/fleet").mkdir(parents=True)
        cfg[key] = str(self.relay(chrome))
        save(folder / (self.provider + ".json"), cfg)
        if self.provider == "anthropic":
            with adapter_errors():
                fleet_anthropic.config.load(environ={}, home=self.home)
        profiles = self.home / "profiles.yaml"
        shutil.copyfile(PROFILES, profiles)
        digest = self.need("adapter", "digest", self.tool(), reason="adapter_not_approved")
        driver = {"path": str(self.tool()), "sha256": digest, "mode": "automatic", "limit": 1}
        policy = {"version": 1, "budgetCents": 0,
                  "profiles": {self.profile: self.need("profile", "show", self.profile, "--file", profiles)["digest"]},
                  "providers": {self.provider: driver | {"costCents": 0, "supports": ["tool:git", "t3"]}}}
        if self.provider == "anthropic":
            policy["workloads"] = {"compute": driver | {"supports": ["receipt-v1"]}, "targets": {}}
        save(folder / "policy.json", policy)
        plan = self.need(*self.create_args(), "--dry-run")
        check(not plan["obstacles"] and not plan["warnings"], "blocked", "plan_obstacles")
        check(plan["generation"] == 1 and plan["costKnown"] and plan["costCents"] == 0
              and not plan["resolved"].get("peers") and not self.need("status")["machines"], "blocked", "plan_unexpected")
        return plan | {"chrome": chrome}

    def create_args(self):
        return ("create", self.provider, "--name", self.name, "--profile", self.profile, "--file",
                self.home / "profiles.yaml", "--request-id", self.rid)

    def check_adapter(self):
        """The adapter's read-only preflight. It may resolve its pinned SDK and asks the local Chrome relay."""
        args = self.lab.create_args() if self.wired else self.create_args()
        plan = self.need(*args, "--dry-run")
        r = self.adapter({"version": 1, "action": "preflight", "requestId": self.name + "-preflight",
                          "name": self.name, "generation": 1, "provider": self.provider, "target": "",
                          "externalId": "", "environmentId": "", "port": 19000, "profile": wire(plan["resolved"])})
        check(r["status"] == "ok", r["status"], r.get("reason") or "preflight_refused")

    # run

    @contextlib.contextmanager
    def location(self):
        """Select the Codex image for one create and put the operator's Location back."""
        cfg = json.loads((self.home / ".config/fleet/openai.json").read_bytes())
        new = cfg["targets"][cfg["defaultTarget"]]["environment"]
        old = self.spec.get("restoreLocation", new)
        if old == new:
            yield
            return
        self.journal.set("location", phase="pending", restore=old, selected=new)
        try:
            if self.locate(self.home, old, new) == "already":
                self.journal.set("location", phase="done")  # the operator's own choice: leave it
            yield
        finally:
            try:
                self.restore_location()
            except Halt as h:  # never hides the outcome of the create; close insists
                self.warnings.append(h.reason)

    def restore_location(self):
        s = self.journal.get("location")
        if s and s["phase"] != "done":
            self.locate(self.home, s["selected"], s["restore"])
            self.journal.set("location", phase="done")

    def create(self, adopt=None):
        s = self.journal.get("create")
        if s and s["phase"] == "done":
            return
        check(not self.others_active(), "blocked", "another_run_active")
        if self.wired:
            check(not adopt, "blocked", "adopt_unsupported")
            self.journal.set("create", phase="pending")
            self.lab.run()
        else:
            self.relay()
            op = self.operation(self.rid)
            self.journal.set("create", phase="pending")
            if adopt:
                self.adopt(op, adopt)
            unsent = self.facts()["sent"] == "none"
            with self.location() if unsent and self.provider == "openai" else contextlib.nullcontext():
                if op is None:
                    op = self.need(*self.create_args())
                elif op["status"] in ("queued", "blocked", "running") or adopt:
                    op = self.need("operation", "resume", self.rid)
                op = self.settle(self.rid, op)
            check(op["status"] == "completed", op["status"] if op["status"] in EXIT else "blocked",
                  op.get("reason") or "create_" + op["status"])
        self.journal.set("create", phase="done", **self.verified())

    def adopt(self, op, external):
        """Bind a Codex task whose UUID was lost. The adapter requires this request's challenge in its page."""
        pending = (op or {}).get("pending") or {}
        check(self.provider == "openai" and pending.get("action") == "create"
              and self.facts()["sent"] == "unconfirmed", "blocked", "adopt_unsupported")
        r = self.adapter({**self.request(pending), "externalId": external})
        # A wrong UUID changes nothing, so it never closes the run: the right one can still be given.
        check(r["status"] == "ok" and r.get("externalId") == external, "blocked",
              r.get("reason") or "reconcile_mismatch")

    def request(self, call, **fields):
        """The exact request Go sent for a call, so the adapter recognises its own request ID."""
        keys = ("version", "action", "requestId", "name", "generation", "provider", "externalId", "environmentId",
                "port")
        return {**{k: call[k] for k in keys}, "target": call.get("target", ""), "profile": wire(call["profile"]),
                **fields}

    def verified(self):
        """The coordinator, the adapter's journal and its receipts agree on one identity."""
        m, f = self.machine(), self.facts()
        check(m and m["name"] == self.name and m["generation"] == 1 and m["provider"] == self.provider
              and m["phase"] == ("task_verified" if self.scope == "turn" else "ready")
              and m["profile"]["name"] == self.profile, "failed", "machine_unexpected")
        check(f["sent"] == "known" and not f["archived"] and all(m[k] and m[k] == f[k] for k in IDS), "failed",
              "identity_mismatch")
        rec = f["record"]
        if self.provider == "anthropic":
            ops = [o for o in rec["ops"].values() if o["action"] in ("create", "bootstrap", "verify")]
            check({o["action"] for o in ops} == {"create", "bootstrap", "verify"} and all(
                o["phase"] == "done" and o["result"]["status"] == "ok" and o["result"]["externalId"] == m["externalId"]
                and o["result"].get("bootId", m["bootId"]) == m["bootId"] for o in ops), "failed", "receipts_missing")
        else:
            prep = rec["prep"]
            check(prep.get("uid", 0) > 0 and prep["t3"] and prep["tools"].get("git") and rec["firstTask"] == TASK,
                  "failed", "receipts_missing")
            with adapter_errors():
                fleet_openai.tasks.check(rec, prep)
            if window := prep.get("window"):
                check(window[1] - window[0] >= 10000, "failed", "window_short")
        return {**{k: m[k] for k in IDS}, "generation": 1, "verifiedAt": m["observedAt"]}

    # First task

    def task(self):
        s = self.journal.get("task")
        if s and s["phase"] == "done":
            return
        if self.scope == "turn":
            # It ran in the preparation turn and `verified` recomputed its receipt from the challenge.
            blob = self.facts()["record"]["prep"]["firstTask"]["blob"]
            self.journal.set("task", phase="done", proof=blob, within="preparation")
            return
        try:
            proof = self.wired_task() if self.legacy_task() else self.managed_task()
        except Halt as h:
            self.journal.set("task", phase=h.status, reason=h.reason)
            if h.status != "uncertain":
                self.revoke()
            raise
        self.revoke()
        self.journal.set("task", phase="done", proof=proof, within="session")

    def work_op(self, job):
        return self.facts()["record"]["ops"].get("work-" + job)

    def legacy_task(self):
        # An older run may already have submitted directly. Never convert
        # that admission to a second submission via the manager.
        if not self.wired:
            return False
        return "receiptId" in (self.journal.get("task") or {}) or "workloads" not in json.loads(
            (self.home / ".config/fleet/policy.json").read_bytes())

    def managed_task(self):
        """RC28: a Fleet job under a grant for this exact identity, removed as soon as it is settled."""
        s = self.journal.get("task") or {}
        n = s.get("attempt", 1)
        if not self.wired and s.get("phase") == "blocked" and (self.work_op(s["job"]) or {}).get("phase", "claimed") == "claimed":
            n += 1  # the refused job is final in the coordinator and its message was never sent
        job = f"{self.name}-job{n}"
        self.journal.set("task", phase="pending", attempt=n, job=job, reason="")
        self.grant()
        args = ("run", "--on", self.profile, "--name", self.name, "--request-id", job, "--", TASK)
        r, reasons = self.cli(*args)
        if not self.wired and r is None and "busy" in reasons and self.stale():
            self.refresh()
            r, _ = self.cli(*args)
        check(r is not None, "blocked", "verification_expired" if self.wired and "busy" in reasons and self.stale()
              else "task_refused")
        for _ in range(4):
            if r["status"] not in ("running", "uncertain"):
                break
            self.sleep(2)
            r = self.need("job", "status", job)
        status = "uncertain" if r["status"] == "running" else r["status"]
        check(status == "succeeded" and r["exitCode"] == 0, status if status in EXIT else "failed",
              r.get("reason") or "task_" + r["status"])
        proof = self.managed_proof(job, r)
        return proof

    def managed_proof(self, job, reply):
        proof = self.proof(job, reply)
        logs = self.need("job", "logs", job)
        check(logs.get("logs") == f"{TASK} {proof}" and logs.get("receiptId") == reply["receiptId"],
              "failed", "logs_mismatch")
        self.journal.set("task", managed=True, logsVerified=True)
        return proof

    def stale(self, *, margin_seconds=0):
        """Go only dispatches to a machine observed in the last five minutes."""
        seen = dt.datetime.fromisoformat(self.machine()["observedAt"])
        return dt.datetime.now(dt.UTC) - seen > dt.timedelta(seconds=300 - margin_seconds)

    def refresh(self):
        """One more verify turn, only for a task resumed late."""
        n = (self.journal.get("refresh") or {}).get("n", 0) + 1
        self.journal.set("refresh", phase="pending", n=n)
        rid = f"{self.name}-verify{n}"
        op = self.need("verify", self.name, "--generation", "1", "--request-id", rid, reason="task_refused")
        check(op["status"] == "completed", op["status"] if op["status"] in EXIT else "blocked",
              op.get("reason") or "verify_" + op["status"])
        self.journal.set("refresh", phase="done")

    def wired_task(self):
        """Only for the stand-in trial and existing pre-RC35 journals."""
        s = self.journal.get("task") or {}
        job = self.name + "-job1"
        c = self.journal.get("create")
        q = {"version": 1, "requestId": job, "name": self.name, "generation": 1, **{k: c[k] for k in IDS},
             "receiptId": s.get("receiptId") or secrets.token_hex(32)}
        self.journal.set("task", phase="pending", attempt=1, job=job, receiptId=q["receiptId"], reason="")
        r = self.adapter({**q, "action": "submit", "argv": [TASK]}, 120)
        for _ in range(4):
            if r["status"] != "uncertain":
                break
            self.sleep(2)
            r = self.adapter({**q, "action": "status"}, 120)
        check(all(r.get(k) == v for k, v in q.items()), "uncertain", "task_unconfirmed")
        check(r["status"] == "succeeded" and r["exitCode"] == 0, r["status"] if r["status"] in EXIT else "failed",
              r.get("reason") or "task_failed")
        return self.proof(job, r)

    def proof(self, job, reply):
        """Recompute the receipt here and require it in the adapter's journal."""
        op, c = self.work_op(job) or {}, self.journal.get("create")
        want = fleet_anthropic.work.expected(reply)
        check(op.get("phase") == "done" and op.get("answered") and op.get("receiptId") == reply["receiptId"]
              and op["result"]["proof"] == want and all(reply[k] == c[k] for k in IDS), "failed", "receipt_mismatch")
        return want

    def targets(self, change):
        path = self.home / ".config/fleet/policy.json"
        policy = json.loads(path.read_bytes())
        if self.wired:
            check(policy.get("workloads", {}).get("authority") == self.policy.get("authority"),
                  "blocked", "authority_mismatch")
        if "workloads" in policy and change(policy["workloads"]["targets"]):
            save(path, policy)

    def grant(self):
        want = {k: v for k, v in self.verified().items() if k != "verifiedAt"} | {"modes": ["compute"]}
        check(all(want[k] == self.journal.get("create")[k] for k in IDS), "failed", "identity_mismatch")

        def add(targets):
            check(set(targets) <= {self.name} and targets.get(self.name, want) == want, "failed", "grant_unexpected")
            targets[self.name] = want
            return True
        self.targets(add)

    def revoke(self):
        self.targets(lambda targets: targets.pop(self.name, None))

    def run(self, close=False, adopt=None):
        """Create, verify and run the first task, or resume exactly where this RUN stopped."""
        if self.journal is None:
            self.plan()
        check(not self.journal.data["close"], "blocked", "closing")
        self.idle()
        try:
            self.restore_location()
            self.create(adopt)
            self.task()
        except Halt as h:
            # A definite failure has nothing left to resume. The RC32 channel closes itself on any refusal.
            if h.status == "failed" or h.status == "blocked" and self.lab and self.lab.journal.data["close"]:
                try:
                    self.close()
                except Halt as c:
                    if c.status == "uncertain":
                        raise  # what may be left at the provider matters more than why the run stopped
                    self.warnings.append("close_" + c.reason)
            raise
        if close:
            self.close()

    # close

    def close(self, confirmed=None):
        """Settle the task, close the channel, then archive once. Repeatable; unknown effects stay unknown."""
        check(self.journal is not None, "blocked", "not_planned")
        c = self.journal.data["close"]
        if c.get("closed"):
            return
        self.idle()
        self.journal.close(requested=True)
        if not self.wired:
            self.relay()
        try:
            release = self.archive_all()
        except Halt as h:
            f = self.facts()
            if h.reason == "operator_id_mismatch" or confirmed is None or f["sent"] == "none":
                raise
            # A person looked at the provider. Recorded as that, after the automatic path had its turn.
            check(confirmed == (f["externalId"] or "none"), "blocked", "operator_id_mismatch")
            self.revoke()
            release = "operator_observed"
        assert release in RELEASE
        self.journal.close(closed=True, release=release)

    def archive_all(self):
        steps = self.journal.data["steps"]
        self.restore_location()
        if not steps.get("create"):
            return "none_created"
        self.settle_task()
        self.revoke()
        if self.wired:
            self.lab.close()
        f = self.facts()
        if f["sent"] == "unconfirmed":
            op = self.operation(self.rid)
            if op:
                self.settle(self.rid, op)  # a lost reply may already be in the adapter's journal
                f = self.facts()
            check(f["sent"] != "unconfirmed", "uncertain", "create_unconfirmed")
        if f["sent"] == "none":
            self.cli("operation", "cancel", self.rid)
            return "none_created"
        if not f["archived"]:
            self.archive()
        check(self.facts()["archived"], "uncertain", "archive_unconfirmed")
        self.finish_operation()
        return "unproven"

    def settle_task(self):
        """Read a submitted task's proof before removing the grant that allows reading it."""
        s = self.journal.get("task")
        if not s or s["phase"] not in ("pending", "uncertain") or self.scope == "turn":
            return
        if (self.work_op(s["job"]) or {}).get("phase", "claimed") == "claimed":
            return  # never sent
        if self.legacy_task():
            proof = self.wired_task()
        else:
            r = self.need("job", "status", s["job"])
            check(r["status"] not in ("running", "uncertain"), "uncertain", "task_unconfirmed")
            proof = self.managed_proof(s["job"], r) if r["status"] == "succeeded" else None
        if proof:
            self.journal.set("task", phase="done", proof=proof, within="session", reason="")

    def archive(self):
        s = self.journal.get("destroy") or {}
        n = s.get("attempt", 1)
        op = self.operation(f"{self.name}-destroy{n}")
        if op and op["status"] == "failed":
            n, op = n + 1, None  # a definite refusal by the VM: a new stop, never a repeated archive click
        rid = f"{self.name}-destroy{n}"
        self.journal.set("destroy", phase="pending", attempt=n)
        if op is None:
            op, _ = self.cli("destroy", self.name, "--generation", "1", "--request-id", rid)
        elif op["status"] in ("blocked", "queued") and op["stage"] != "cleanup_pending":
            op = self.need("operation", "resume", rid)
        if op and op.get("reason") == "workload_active":
            op = None  # recorded in Go but, as settle_task proved, never sent to the VM
        elif op and op["status"] == "blocked" and op.get("reason") == "archive_identity_missing":
            op = None  # a failed preparation: only the adapter recorded the T3 environment of the task
        if op:
            op = self.settle(rid, op)
            if op["stage"] == "cleanup_pending":
                return
            if op["status"] != "uncertain":
                raise Halt(op["status"] if op["status"] in EXIT else "blocked", op.get("reason") or "archive_refused")
        # Go will not destroy beside an uncertain creation, nor continue a stop whose proof came late. The
        # adapter does both from its journal: same request ID, no message or click sent twice.
        pending = (op or {}).get("pending")
        if pending:
            call = self.request(pending)
        else:
            m = self.machine()
            check(m, "uncertain", "archive_unconfirmed")
            created = self.operation(self.rid)
            call = self.request({**m, "version": 1, "action": "destroy", "requestId": self.name + "-retire",
                                 "profile": created["resolved"]}, **{k: self.facts()[k] for k in IDS[:2]})
        r = self.adapter(call)
        check(r["status"] == "ok" and r.get("reason") == "archived", r["status"] if r["status"] != "ok" else "uncertain",
              r.get("reason") or "archive_unconfirmed")

    def finish_operation(self):
        """Let the coordinator read the archive it was unsure about, and say so if it stays unsure."""
        n = (self.journal.get("destroy") or {}).get("attempt", 1)
        rid = f"{self.name}-destroy{n}"
        op = self.operation(rid)
        if op and op["stage"] != "cleanup_pending":
            op = self.settle(rid, op)
        self.journal.set("destroy", phase="done", manager="cleanup_pending" if op and op["stage"] == "cleanup_pending"
                         else "unsettled")

    # result

    def summary(self):
        """No credentials, URLs or page text. `server` says when it last answered, not that it answers now."""
        doc = self.journal.data if self.journal else {"steps": {}, "close": {}}
        steps, c = doc["steps"], doc["close"]
        create, task = steps.get("create") or {}, steps.get("task") or {}
        done = task.get("phase") == "done"
        phase = ("closed" if c.get("closed") else "closing" if c else "verified" if done else
                 "created" if create.get("phase") == "done" else "creating" if create else
                 "planned" if steps else "absent")
        out = {"version": 1, "run": self.run_id, "provider": self.provider, "profile": self.profile,
               "name": self.name, "home": str(self.home), "phase": phase,
               "server": {"scope": self.scope, "usable": self.scope == "session" and create.get("phase") == "done"
                          and not c, "verifiedAt": create.get("verifiedAt")},
               "task": {"id": TASK, "status": "verified" if done else task.get("phase", "not_started"),
                        **{k: task[k] for k in ("job", "within", "proof") if task.get(k)}},
               "release": c.get("release") or ("pending" if create else "none_created"),
               "warnings": self.warnings,
               "next": [] if phase in ("closed", "absent") else ["close"] if c or done else ["run", "close"]}
        if plan := steps.get("plan"):
            out["plan"] = {k: plan[k] for k in ("steps", "costCents", "turns")}
        if create.get("externalId"):
            out["identity"] = {k: create[k] for k in (*IDS, "generation")}
        if (steps.get("destroy") or {}).get("manager") == "unsettled":
            out["warnings"] = [*self.warnings, "manager_unsettled"]
        if (steps.get("location") or {"phase": "done"})["phase"] != "done":
            out["warnings"] = [*out["warnings"], "location_not_restored"]
        return out


def preflight(policy, providers, *, base=None, probe=False, **kw):
    """Plan each provider in a temporary folder that is removed afterwards. Never creates a session."""
    out = {}
    for provider in providers:
        row = {"status": "ok", "reason": "preflight_ready"}
        try:
            real = Provision(policy, provider, "0" * 10, base=base, **kw)
            check(not real.others_active(), "blocked", "another_run_active")
            with tempfile.TemporaryDirectory(prefix="rc33-") as tmp:
                p = Provision(policy, provider, secrets.token_hex(5), base=Path(tmp).resolve(), **kw)
                plan = p.plan()
                row |= {"profile": p.profile, "server": p.scope, **{k: plan[k] for k in ("steps", "costCents", "turns")}}
                if probe:
                    p.check_adapter()
        except Halt as h:
            row |= {"status": h.status, "reason": h.reason}
        out[provider] = row
    return out


@contextlib.contextmanager
def locked(base):
    """One controller at a time: both providers and the RC32 controller share the operator's Chrome."""
    with contextlib.ExitStack() as held:
        for name in ("rc33.lock", "rc32.lock"):
            f = held.enter_context(os.fdopen(os.open(base / name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w"))
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Halt("blocked", "controller_busy") from None
        yield


def emit(status, reason, **fields):
    print(json.dumps({"version": 1, "status": status, "reason": reason, **fields}, sort_keys=True))
    return EXIT[status]


def main(argv, **kw):
    parser = argparse.ArgumentParser(prog="rc33_provision.py")
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("provider", nargs="?", choices=["anthropic", "openai"])
    p.add_argument("--adapters", action="store_true")
    for action in ("plan", "run", "status", "close"):
        p = sub.add_parser(action)
        p.add_argument("provider", choices=["anthropic", "openai"])
        p.add_argument("run")
        if action == "run":
            p.add_argument("--close", action="store_true")
            p.add_argument("--adopt", metavar="TASK_UUID")
        if action == "close":
            p.add_argument("--operator-confirmed", metavar="EXTERNAL_ID")
    args = parser.parse_args(argv)
    os.environ.pop("CPA_POOL_KEY", None)
    os.umask(0o077)
    run = None
    try:
        policy = load_policy(os.environ.get("RC33_PROVISION_POLICY", ""))
        base = Path(kw.pop("base", None) or Path.home() / ".local/state/fleet")
        if args.action == "preflight":
            providers = [args.provider] if args.provider else [p for p in ("anthropic", "openai") if policy.get(p)]
            rows = preflight(policy, providers, base=base, probe=args.adapters, **kw)
            worst = max(rows.values(), key=lambda r: EXIT[r["status"]])
            return emit(worst["status"], worst["reason"], providers=rows)
        if args.action in ("plan", "run"):
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
        check(base.is_dir(), "blocked", "not_planned")
        with contextlib.nullcontext() if args.action == "status" else locked(base):
            run = Provision(policy, args.provider, args.run, base=base, **kw)
            if args.action == "plan":
                run.plan()
            elif args.action == "run":
                run.run(close=args.close, adopt=args.adopt)
            elif args.action == "close":
                run.close(confirmed=args.operator_confirmed)
            doc = run.summary()
        return emit("ok", doc["phase"], **doc)
    except Halt as h:
        return emit(h.status, h.reason, **({k: v for k, v in run.summary().items() if k != "version"} if run else {}))
    except Exception as exc:  # noqa: BLE001 - never print private subprocess arguments
        frames = []
        tb = exc.__traceback__
        while tb:
            frames.append(tb.tb_lineno)
            tb = tb.tb_next
        return emit("uncertain", "internal_error", type=type(exc).__name__, lines=frames)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
