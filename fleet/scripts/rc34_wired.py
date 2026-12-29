"""RC34: the whole `wired` path on Anthropic from one private operator file, without manual steps.

    python3 -B scripts/rc34_wired.py preflight            every check, no VM, nothing left behind
    python3 -B scripts/rc34_wired.py run    RUN           preflight, create, ready, first task, close, archive
    python3 -B scripts/rc34_wired.py trial  RUN HOOK      real VM with a stand-in key issuer; never `ready`
    python3 -B scripts/rc34_wired.py status RUN
    python3 -B scripts/rc34_wired.py close  RUN           repeatable

RUN is 10 hexadecimal characters. RC34_WIRED_POLICY is the absolute path of the operator file. This
controller only writes the private files the RC32 and RC33 controllers need for one run, lends them the
tailnet and Work credentials while they work, and drives them to a settled end. Adapters, verifier and
CLI come from an installed release pinned by its manifest. See docs/cloud-bootstrap.md.
"""

import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import rc33_provision as rc33
from rc32_cloud import save
from rc32_cloud_hooks import SHA, TAG, Halt, Net, check, private_file, sha, tool_path

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / "adapters/lab/fleet-lab"
API = "https://api.tailscale.com/api/v2"
SCOPES = {"auth_keys", "devices:core"}
KEYS = {"version", "state", "package", "anthropic", "tailnet", "tailscale", "work", "controller", "desktop"}
PORTS = {"rpcPort": 18881, "catalogPort": 18913}
MODEL = "claude-haiku-5-5"
VERSION = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}")
# What the VM must reach: the pinned release and the control plane. Relayed traffic also needs the DERP hosts.
DOMAINS = {"pkgs.tailscale.com", "controlplane.tailscale.com"}
RESUMES = 3


def load_operator(path):
    """The operator file: absolute, owned, 0600, outside the checkout. It names credentials, never holds them."""
    check(path and Path(path).is_absolute() and Path(path).is_file(), "blocked", "policy_missing")
    path = private_file(Path(path))
    check(not path.is_relative_to(REPO) and path.stat().st_mode & 0o077 == 0, "blocked", "policy_insecure")
    try:
        op = json.loads(path.read_bytes())
        t, w, ts = op["tailnet"], op["work"], op["tailscale"]
        good = (op["version"] == 1 and set(op) - {"recoveryProbe", "authority"} == KEYS
                and type(op.get("recoveryProbe", False)) is bool
                and set(t) == {"tag", "suffix", "credential", "tagConfined"} and TAG.fullmatch(t["tag"])
                and type(t["tagConfined"]) is bool and set(w) - {"inference"} == {"host", "key"}
                and type(w.get("inference", False)) is bool
                and set(ts) == {"version", "domains"} and VERSION.fullmatch(ts["version"])
                and isinstance(ts["domains"], list) and set(op["controller"]) == {"tailscale", "openssl"}
                and set(op["desktop"]) == {"runtime"} and Path(op["state"]).is_absolute())
    except (ValueError, KeyError, TypeError):
        good = False
    check(good, "blocked", "policy_invalid")
    if "authority" in op:
        rc33.validate_authority(op["authority"])
    return op


def private_folder(path):
    path = Path(path)
    check(path.is_dir() and path.resolve() == path and path.stat().st_uid == os.getuid()
          and path.stat().st_mode & 0o077 == 0 and not any((p / ".git").exists() for p in (path, *path.parents)),
          "blocked", "state_insecure")
    return path


def secret(path, reason):
    """One private credential file of the operator. The content only goes to its own service."""
    path = Path(str(path))
    check(path.is_absolute() and path.is_file(), "blocked", reason + "_missing")
    check(private_file(path).stat().st_mode & 0o077 == 0, "blocked", reason + "_insecure")
    return path.read_text().strip()


def fetch(url, *, data=None, token=None, limit=1 << 21, timeout=20):
    req = urllib.request.Request(url, data=data, headers={"Authorization": "Bearer " + token} if token else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(limit)
    check(len(raw) < limit, "failed", "response_too_large")
    return raw


class Issuer:
    """A one-hour API token for exactly one tag and two scopes, from an OAuth client the operator made.
    Nothing here creates clients, tags or rules."""

    def __init__(self, tailnet, fetch=fetch):
        self.t, self.fetch = tailnet, fetch

    def token(self):
        try:
            c = json.loads(secret(self.t["credential"], "tailnet_credential"))
            form = {"client_id": c["clientId"], "client_secret": c["clientSecret"],
                    "grant_type": "client_credentials", "scope": " ".join(sorted(SCOPES)), "tags": self.t["tag"]}
        except (ValueError, KeyError, TypeError):
            raise Halt("blocked", "tailnet_credential_invalid") from None
        try:
            doc = json.loads(self.fetch(API + "/oauth/token", data=urllib.parse.urlencode(form).encode()))
        except urllib.error.HTTPError as exc:
            exc.close()
            raise Halt("blocked", "tailnet_credential_refused") from None  # also when the tag is not the client's
        except (OSError, ValueError):
            raise Halt("blocked", "tailnet_unreachable") from None
        check(set(doc.get("scope", " ".join(SCOPES)).split()) <= SCOPES, "blocked", "tailnet_credential_too_broad")
        check(isinstance(doc.get("access_token"), str) and 0 < doc.get("expires_in", 0) <= 3600, "blocked",
              "tailnet_credential_invalid")
        return doc["access_token"]

    def probe(self):
        """Read-only: the token lists devices and no lab node was left behind."""
        try:
            rows = json.loads(self.fetch(f"{API}/tailnet/{self.t['suffix']}/devices", token=self.token(),
                                         limit=1 << 24))["devices"]
        except (OSError, ValueError, KeyError):
            raise Halt("blocked", "tailnet_unreachable") from None
        check(not any(str(r.get("hostname")).startswith("rc32-") for r in rows), "blocked", "lab_node_present")


def release_pins(version, cache, fetch=fetch):
    """The official static release, checked against the checksum published next to it. Cached privately."""
    url = f"https://pkgs.tailscale.com/stable/tailscale_{version}_amd64.tgz"
    path = cache / url.rsplit("/", 1)[1]
    try:
        want = fetch(url + ".sha256").decode().strip()
        check(SHA.fullmatch(want), "failed", "archive_checksum_invalid")
        if not path.is_file() or sha(path) != want:
            path.write_bytes(fetch(url, limit=200 << 20, timeout=180))
    except OSError:
        raise Halt("blocked", "archive_unavailable") from None
    check(sha(path) == want, "failed", "archive_mismatch")
    pins = {}
    with tarfile.open(fileobj=io.BytesIO(path.read_bytes()), mode="r:gz") as tar:
        for m in tar.getmembers():  # read in memory, never extracted
            name = m.name.rsplit("/", 1)[-1]
            if m.isfile() and name in ("tailscale", "tailscaled") and m.name.count("/") == 1:
                pins[name] = {"sha256": hashlib.sha256(tar.extractfile(m).read()).hexdigest()}
    check(len(pins) == 2, "failed", "archive_incomplete")
    return {"archive": {"url": url, "sha256": want}, **pins}


class Wired:
    def __init__(self, op, run, *, issuer=Issuer, pins=release_pins, state=None, sleep=time.sleep, **kw):
        check(rc33.RUN.fullmatch(run), "blocked", "run_invalid")
        self.op, self.run_id, self.pins, self.sleep, self.kw = op, run, pins, sleep, kw
        self.state = private_folder(state or op["state"])
        self.folder = self.state / ("rc34-" + run)
        self.hook = self.folder / "hook"
        self.issuer = issuer(op["tailnet"])
        self.warnings = []

    # one run's private files

    def prepare(self, tailnet_hook=None):
        """Everything RC32 and RC33 read for this run. No credential, no contact with a provider."""
        check(not self.folder.exists(), "blocked", "run_exists")
        op, t = self.op, self.op["tailnet"]
        cache = Path(op["state"]) / "cache"
        cache.mkdir(mode=0o700, exist_ok=True)
        channel = PORTS | self.pins(op["tailscale"]["version"], cache)
        try:
            self.hook.mkdir(parents=True, mode=0o700)
            name = "rc32-" + self.run_id
            inference = {"inference": True} if op["work"].get("inference") and not tailnet_hook else {}
            recovery = {"recoveryProbe": True} if op.get("recoveryProbe") and not tailnet_hook else {}
            save(self.hook / "config.json", {"name": name, "tag": t["tag"], "tailnet": t["suffix"],
                                             "workHost": op["work"]["host"], **inference})

            def pinned_copy(src, dst, *args):
                shutil.copyfile(src, dst)
                dst.chmod(0o700)
                return {"argv": [str(dst), *args], "sha256": sha(dst)}
            real = self.folder / "fleet-lab"
            cpa = pinned_copy(HOOK, real, str(self.hook), "cpa")
            tailnet = (pinned_copy(tailnet_hook, self.folder / "tailnet-standin", op["controller"]["tailscale"]["path"])
                       if tailnet_hook else {**cpa, "argv": [str(real), str(self.hook), "tailnet"]})
            environment = json.loads(Path(op["anthropic"]).read_bytes())["targets"]["default"]["environment"]
            save(self.folder / "lab.json", {
                "version": 1, "anthropic": op["anthropic"], "environment": environment, "channel": channel,
                "tailnet": {"hook": tailnet, "tag": t["tag"], "suffix": t["suffix"], "maxTtlSeconds": 1800, **recovery},
                "cpa": {"hook": cpa, "pool": "work", "model": MODEL, "maxCatalog": 3, **inference},
                "controller": op["controller"], "desktop": op["desktop"]})
            fleet = Path(op["package"]["path"]) / "bin/fleet"
            save(self.folder / "provision.json", {
                "version": 1, "task": rc33.TASK, "package": op["package"],
                **({"authority": op["authority"]} if "authority" in op else {}),
                "fleet": {"path": str(fleet), "sha256": sha(fleet)},
                "anthropic": {"profile": "wired", "lab": str(self.folder / "lab.json"), "costCents": 0}})
        except BaseException:
            shutil.rmtree(self.folder, ignore_errors=True)
            raise

    def provision(self):
        check((self.folder / "provision.json").is_file(), "blocked", "not_planned")
        policy = rc33.load_policy(self.folder / "provision.json")
        check(policy["package"] == self.op["package"], "blocked", "package_changed")
        check(policy.get("authority") == self.op.get("authority"), "blocked", "authority_mismatch")
        return rc33.Provision(policy, "anthropic", self.run_id,
                              base=self.state, **self.kw)

    @contextlib.contextmanager
    def lent(self):
        """The hook's two credential files exist only while a controller works. The token lasts an hour."""
        files = {"tailscale.token": self.issuer.token, "work.key": lambda: secret(self.op["work"]["key"], "work_key")}
        try:
            for name, read in files.items():
                fd = os.open(self.hook / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(read())
            yield
        finally:
            for name in files:
                (self.hook / name).unlink(missing_ok=True)

    # preflight

    def controller(self):
        t = self.op["tailnet"]
        net = Net(self.op["controller"]["tailscale"])
        check("target" in net.spec, "blocked", "tailscale_wrapper_unpinned")
        ts = net.status()
        check(ts.get("BackendState") == "Running", "blocked", "controller_transport_unavailable")
        check(str(ts.get("MagicDNSSuffix", "")).rstrip(".") == t["suffix"], "blocked", "tailnet_mismatch")
        check((ts.get("CurrentTailnet") or {}).get("MagicDNSEnabled") is True, "blocked", "magicdns_disabled")
        check(not any(p.get("HostName", "").startswith("rc32-") for p in (ts.get("Peer") or {}).values()),
              "blocked", "lab_node_present")
        tool_path(self.op["controller"]["openssl"], "openssl_mismatch")
        tool_path(self.op["desktop"]["runtime"], "desktop_runtime_mismatch")

    def confined(self):
        # With an open policy, a tagged VM reaches every machine of the tailnet. The token cannot read the
        # policy, so the operator declares it after limiting the tag.
        check(self.op["tailnet"]["tagConfined"], "blocked", "tag_not_confined")

    def network(self):
        """The environment's allowed hosts as the operator read them. Never changed from here."""
        have = self.op["tailscale"]["domains"]
        ok = lambda host: any(d == host or d.startswith("*.") and host.endswith(d[1:]) for d in have)
        check(all(map(ok, DOMAINS)), "blocked", "environment_network_closed")

    def work(self):
        key = secret(self.op["work"]["key"], "work_key")
        try:
            rows = json.loads(fetch(f"http://{self.op['work']['host']}:8318/v1/models", token=key))["data"]
        except (OSError, ValueError, KeyError):
            raise Halt("blocked", "work_catalog_unavailable") from None
        check(any(r.get("id") == MODEL for r in rows), "blocked", "work_model_missing")

    def plan(self):
        """The real plan of every later step, in a folder that is removed. Contacts only the Chrome relay."""
        with tempfile.TemporaryDirectory(prefix="rc34-") as tmp:
            twin = Wired(self.op, self.run_id, pins=self.pins, state=Path(tmp).resolve())
            twin.prepare()
            policy = rc33.load_policy(twin.folder / "provision.json")
            row = rc33.preflight(policy, ["anthropic"], base=self.state, probe=True, **self.kw)["anthropic"]
            check(row["status"] == "ok", row["status"], row["reason"])

    def preflight(self):
        """Every check runs, so one answer names everything that is missing."""
        rows = {}
        for name, fn in (("package", lambda: rc33.package_root(self.op["package"])), ("controller", self.controller),
                         ("plan", self.plan), ("issuer", self.issuer.probe), ("tag", self.confined),
                         ("network", self.network), ("work", self.work)):
            try:
                fn()
                rows[name] = "ok"
            except Halt as h:
                rows[name] = h.reason
        return rows

    # effects

    def settle(self, fn):
        """Resume a run whose last reply was lost. The controllers below never repeat a message, a click or an
        upload with an unknown outcome, so a resume only reads or continues."""
        for n in range(RESUMES + 1):
            try:
                return fn()
            except Halt as h:
                if h.status != "uncertain" or n == RESUMES:
                    raise
                self.warnings.append("resumed_" + h.reason)
                self.sleep(20)

    def run(self):
        if not self.folder.exists():
            rows = self.preflight()
            if any(v != "ok" for v in rows.values()):
                raise Refused(rows)
            self.prepare()
        elif (j := self.provision().journal) and j.data["close"]:
            return self.close()  # it already ran: finish the close, never a second task

        def work():
            spec = json.loads((self.folder / "lab.json").read_bytes())
            check(spec["cpa"].get("inference", False) == self.op["work"].get("inference", False)
                  and spec["tailnet"].get("recoveryProbe", False) == self.op.get("recoveryProbe", False),
                  "blocked", "policy_changed")
            with self.lent():
                self.provision().run()
        failure = None
        try:
            self.settle(work)
        except Halt as h:
            failure = h
        # Whatever happened, a session that may exist is closed. An unknown effect keeps its own reason.
        if self.provision().journal is not None:
            self.close()
        if failure:
            raise failure

    def close(self):
        p = self.provision()
        if p.journal is None or p.journal.data["close"].get("closed"):
            return
        standin = (self.folder / "tailnet-standin").exists()

        def work():
            with contextlib.nullcontext() if standin else self.lent():
                self.provision().close()
        self.settle(work)

    def trial(self, hook):
        """The real controller, adapter, VM, model turns, first task and archive, with a stand-in issuer whose
        key was never valid. The channel must fail inside the VM and clean up: this can never reach `ready`."""
        rows = self.preflight()
        bad = {k: v for k, v in rows.items() if v != "ok" and k not in ("issuer", "tag", "network", "work")}
        if bad:
            raise Refused(rows)
        self.prepare(private_file(Path(hook)))
        p = self.provision()
        p.plan()
        p.journal.set("create", phase="pending")
        stopped = None
        try:
            self.settle(p.lab.run)
        except Halt as h:
            stopped = h
        check(stopped, "failed", "trial_reached_ready")
        ok = stopped.reason in ("archive_unavailable", "tailscale_up_failed") and p.lab.journal.data["close"].get("closed")
        g = p.lab.gen() if (p.lab.state / "anthropic/machines").exists() else {}
        if ok:
            # Recorded as blocked, never as created: the first task is proved outside `ready`.
            p.journal.set("create", phase="blocked", reason=stopped.reason, generation=1,
                          **{k: g[k] for k in rc33.IDS})
            try:
                p.journal.set("task", phase="done", proof=p.wired_task(), within="session")
            except Halt as h:
                p.journal.set("task", phase=h.status, reason=h.reason)
                ok, stopped = False, h
        else:
            p.journal.set("create", phase=stopped.status, reason=stopped.reason)
        self.close()
        check(ok, stopped.status, stopped.reason)
        return stopped.reason

    def job(self, action, job):
        """Only completed local evidence. No re-grant, adapter call or browser after retirement."""
        p = self.provision()
        task = p.journal and p.journal.get("task")
        check(task and task.get("managed") and task.get("job") == job and task["phase"] == "done"
              and task.get("logsVerified"), "blocked", "job_not_verified")
        result = p.need("job", "status", job, reason="job_missing")
        check(result["requestId"] == job and result["name"] == p.name and result["generation"] == 1
              and result["status"] == "succeeded" and result["exitCode"] == 0
              and p.proof(job, result) == task["proof"], "failed", "receipt_mismatch")
        row = {"requestId": job, "status": result["status"], "generation": 1, "exitCode": 0}
        if action == "logs":
            row["logs"] = f"{rc33.TASK} {task['proof']}"
        return row

    def summary(self):
        if not (self.folder / "provision.json").is_file():
            return {"run": self.run_id, "phase": "absent"}
        p = self.provision()
        doc = p.summary()
        doc.pop("home")
        doc["warnings"] = [*doc["warnings"], *self.warnings]
        if p.lab and p.lab.journal:
            doc["channel"] = {k: v for k, v in p.lab.summary().items() if k in ("machine", "steps", "close")}
            link = p.lab.journal.get("link") or {}
            if link.get("phase") == "done":
                doc["channel"]["catalog"] = link["catalog"]
                if link.get("inference"):
                    doc["channel"]["inference"] = link["inference"]
        if p.journal and (p.journal.get("task") or {}).get("managed"):
            doc["task"]["managed"] = True
        return doc


class Refused(Halt):
    def __init__(self, rows):
        super().__init__("blocked", next(v for v in rows.values() if v != "ok"))
        self.rows = rows


@contextlib.contextmanager
def exclusive(state):
    """This state folder and the shared RC32/RC33 locks: one controller at a time uses the operator's Chrome."""
    shared = Path.home() / ".local/state/fleet"
    paths = [p for p in (shared / "rc33.lock", shared / "rc32.lock") if p.exists() and shared != state]
    with contextlib.ExitStack() as held:
        for path in (*paths, state / "rc34.lock"):
            f = held.enter_context(os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w"))
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Halt("blocked", "controller_busy") from None
        yield


def main(argv, **kw):
    os.environ.pop("CPA_POOL_KEY", None)
    os.umask(0o077)
    wired, extra = None, {}
    try:
        policy = os.environ.get("RC34_WIRED_POLICY", "")
        if policy and Path(policy).is_file():
            path = private_file(Path(policy))
            check(not path.stat().st_mode & 0o077, "blocked", "policy_insecure")
            try:
                candidate = json.loads(path.read_bytes())
            except ValueError:
                raise Halt("blocked", "policy_invalid") from None
            if isinstance(candidate, dict) and "receiptRecovery" in candidate:
                from receipt import provision
                return provision.main(argv, candidate, private_folder(candidate["state"]), exclusive)
        if argv and argv[0] == "job":
            check(len(argv) == 3 and argv[1] in ("status", "logs") and
                  re.fullmatch(r"rc32-[0-9a-f]{10}-job1", argv[2]), "failed", "invalid_arguments")
            op = load_operator(os.environ.get("RC34_WIRED_POLICY", ""))
            lab = Wired(op, argv[2].split("-")[1], **kw)
            return rc33.emit("ok", "job_" + argv[1], job=lab.job(argv[1], argv[2]))
        check(argv and argv[0] in ("preflight", "run", "trial", "status", "close")
              and len(argv) == {"preflight": 1, "trial": 3}.get(argv[0], 2), "failed", "invalid_arguments")
        op = load_operator(os.environ.get("RC34_WIRED_POLICY", ""))
        wired = Wired(op, secrets.token_hex(5) if argv[0] == "preflight" else argv[1], **kw)
        with contextlib.nullcontext() if argv[0] == "status" else exclusive(wired.state):
            if argv[0] == "preflight":
                rows = wired.preflight()
                if any(v != "ok" for v in rows.values()):
                    raise Refused(rows)
                extra["checks"] = rows
            elif argv[0] == "trial":
                extra["channelStoppedAt"] = wired.trial(argv[2])
                extra["standIn"] = "tailnet_issuer"
            elif argv[0] != "status":
                getattr(wired, argv[0])()
            return rc33.emit("ok", argv[0], **extra, **(wired.summary() if argv[0] != "preflight" else {}))
    except Halt as h:
        if isinstance(h, Refused):
            extra["checks"] = h.rows
        elif wired:
            with contextlib.suppress(Exception):
                extra |= wired.summary()
        extra = {k: v for k, v in extra.items() if k not in ("version", "status", "reason")}
        return rc33.emit(h.status, h.reason, **extra)
    except Exception as exc:  # noqa: BLE001 - never print private arguments or credentials
        frames, tb = [], exc.__traceback__
        while tb:
            frames.append(tb.tb_lineno)
            tb = tb.tb_next
        return rc33.emit("uncertain", "internal_error", type=type(exc).__name__, lines=frames)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
