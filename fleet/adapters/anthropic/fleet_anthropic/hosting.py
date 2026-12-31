"""The machines of a self-hosted environment: one container per session, on this host.

In a ccpool_ environment the operator is the compute provider. Anthropic's orchestrator runs our
spawn-runner hook here, outside every container, once per work order. A work order with a session
registers exactly one runner bound to that session, so the ledger written by the hook ties each
container to a session without asking the container:
https://code.claude.com/docs/en/self-hosted-environments-configuration#the-spawn-runner-hook

Closing writes a tombstone before it removes anything. The hook reads it under the same lock, so no
later message can give the session another machine and the set of its containers is final. Only then
does the engine's complete list, without any of them, prove the release. An archive, a finished turn,
an exit reported by the session or an engine that does not answer never does.
"""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import time

from . import claude, journal
from .protocol import Stop, blocked

NAME = re.compile(r"fleet-m-[0-9a-f]{32}")
ORDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
CID = re.compile(r"[0-9a-f]{64}")
LISTED = re.compile(r"([0-9a-f]{64}) (\S+)")
SECRET = "SELF_HOSTED_RUNNER_ENVIRONMENT_SECRET"
HOOKS = "/etc/fleet/runner-hooks"  # baked into the image, from runner-kit
QUICK, START = 15, 30  # seconds for a read, and for a start inside the hook's 60
GRACE = 45  # the runner ends its session and sends the last evidence before the kill
SETTLE = 600  # an interrupted start may still appear in the engine for this long
UNUSED = 10  # minutes until a runner that never got its session exits


class Hosting:
    """The operator's Docker or Podman, and the private ledger of what this host started in it."""

    def __init__(self, cli, state_dir, *, clock=time.time, sleep=time.sleep):
        self.spec = cli.machines
        self.pool = cli.create.environmentId
        self.account, self.receiver = cli.account, cli.receiver
        self.home = cli.home
        # Each environment has its own ledger, whatever the target is called.
        self.folder = Path(state_dir) / "hosting" / hashlib.sha256(self.pool.encode()).hexdigest()[:16]
        self.path = self.folder / "ledger.json"
        self.clock, self.sleep = clock, sleep

    # Ledger

    def read(self):
        """Replaced atomically by its writers, so reading needs no lock."""
        try:
            doc = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {"version": 1, "canary": "", "machines": {}, "retired": {}}
        except (OSError, ValueError):
            blocked("machine_ledger_invalid")
        if not isinstance(doc, dict) or doc.get("version") != 1:
            blocked("machine_ledger_invalid")
        return doc

    @contextmanager
    def locked(self, seconds):
        for folder in (self.folder.parent, self.folder):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.folder / "lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            end = time.monotonic() + seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        blocked("machine_ledger_busy")
                    time.sleep(0.05)
            doc = self.read()
            yield doc, lambda: journal._write(self.path, doc)
        finally:
            os.close(fd)

    # Engine

    def engine(self, *args, timeout=QUICK, secret=None):
        """One command of the pinned engine. Any failure is an answer that proves nothing."""
        env = {"HOME": str(self.home), "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "C.UTF-8"}
        runtime = f"/run/user/{os.getuid()}"
        if os.path.isdir(runtime):
            env["XDG_RUNTIME_DIR"] = runtime  # rootless engines
        if secret is not None:
            env[SECRET] = secret  # by name in the arguments, so it is never in a process list
        try:
            done = subprocess.run([str(self.spec.engine), *args], stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, errors="replace", timeout=timeout, env=env, cwd=self.home,
                                  start_new_session=True)
        except (OSError, subprocess.TimeoutExpired):
            blocked("machine_engine_unavailable")
        if done.returncode:
            blocked("machine_engine_unavailable")
        return done.stdout.splitlines()

    def same_engine(self, doc):
        """A volume created with the first machine. Another engine or a wiped one would list none of
        our containers, which must not look like their removal."""
        if not doc["canary"]:
            blocked("machine_unknown")
        if doc["canary"] not in self.engine("volume", "ls", "--quiet"):
            blocked("machine_engine_changed")

    def listed(self):
        """Every container of the engine, running or not, by name. An unreadable line is a failure."""
        out = {}
        for line in self.engine("ps", "--all", "--no-trunc", "--format", "{{.ID}} {{.Names}}"):
            if not line.strip():
                continue
            if not (found := LISTED.fullmatch(line.strip())) or found[2] in out:
                blocked("machine_engine_unexpected")
            out[found[2]] = found[1]
        return out

    def check(self):
        """What a new session needs from this host. Starts nothing."""
        try:
            info = self.spec.engine.stat()
        except OSError:
            blocked("machine_engine_missing")
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022:
            blocked("machine_engine_insecure")
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        doc = self.read()
        if doc["machines"]:
            self.same_engine(doc)
        if self.room(self.listed(), doc) <= 0:
            blocked("machine_limit")
        try:
            self.engine("image", "inspect", self.spec.image)
        except Stop:
            blocked("machine_image_missing")

    def room(self, listed, doc):
        recorded = {n: self.recorded(n, m) for n, m in doc["machines"].items()}
        ids = set(recorded.values()) - {""}
        # A lost ID can hide a renamed runner. Keep its slot even after SETTLE.
        unresolved = sum(1 for name, cid in recorded.items() if not cid and name not in listed)
        occupied = sum(1 for name, cid in listed.items() if NAME.fullmatch(name) or cid in ids)
        return self.spec.limit - occupied - unresolved

    # The spawn-runner hook

    def spawn(self, env):
        """Start the container of one work order. Raises Stop: `failed` must not be offered again,
        `blocked` may be. Nothing from the order is printed or stored except its session."""
        order, session = env.get("CLAUDE_RUNNER_ORDER_ID", ""), env.get("CLAUDE_RUNNER_SESSION_ID", "")
        session = re.sub(r"^cse_", "session_", session)
        if not ORDER.fullmatch(order) or env.get("CLAUDE_RUNNER_POOL_ID") != self.pool:
            raise Stop("failed", "order_environment")
        if not claude.SESSION.fullmatch(claude.CLOUD + "/" + session):
            raise Stop("failed", "order_unbound")  # a standby runner would take any session
        email = env.get("CLAUDE_RUNNER_ACCOUNT_EMAIL", "")
        if email and email.casefold() != self.account.casefold():
            raise Stop("failed", "order_account")
        try:
            secret = Path(env["CLAUDE_RUNNER_WORK_ORDER_FILE"]).read_text().strip()
        except (KeyError, OSError, ValueError):
            blocked("order_unreadable")
        name = "fleet-m-" + hashlib.sha256(order.encode()).hexdigest()[:32]
        with self.locked(10) as (doc, save):
            if session in doc["retired"]:
                raise Stop("failed", "session_retired")
            known = doc["machines"].get(name)
            if known and (known["session"] != session or known["container"]):
                if known["session"] != session:
                    raise Stop("failed", "order_reused")
                return  # delivered again. One order never starts two machines
            if not known and os.path.lexists(self.folder / (name + ".cid")):
                blocked("machine_identity_changed")
            if doc["machines"]:
                self.same_engine(doc)
            listed = self.listed()
            if known:
                # The hook may have died after starting the container. A name alone
                # cannot establish ownership, especially after an engine-side rename.
                cid = self.recorded(name, known)
                if cid:
                    known["container"] = cid
                    save()
                    if listed.get(name, cid) != cid:
                        blocked("machine_identity_changed")
                    return
                blocked("machine_unsettled")
            if name in listed:
                raise Stop("failed", "order_reused")  # not ours, or from a ledger that was lost
            if self.room(listed, doc) <= 0:
                blocked("machine_limit")
            if not doc["machines"]:
                doc["canary"] = "fleet-canary-" + secrets.token_hex(16)
                self.engine("volume", "create", doc["canary"])
            machine = doc["machines"][name] = {"session": session, "at": int(self.clock()), "container": ""}
            save()
            try:
                reply = self.engine(*self.arguments(name), timeout=START, secret=secret)
            except Stop:
                cid = self.recorded(name, machine)
                if cid:
                    machine.update(container=cid, recovered=True)
                    save()
                if cid and self.listed().get(name) == cid:
                    self.discard(cid)
                raise
            if len(reply) != 1 or not CID.fullmatch(reply[0]):
                blocked("machine_engine_unexpected")
            cid = reply[0]
            machine["container"] = cid
            save()
            if self.recorded(name) not in ("", cid):
                blocked("machine_identity_changed")
            if self.listed().get(name, cid) != cid:
                blocked("machine_identity_changed")

    def recorded(self, name, machine=None):
        """Only the engine may supply the ID, never a later occupant of this name."""
        if not NAME.fullmatch(name):
            blocked("machine_ledger_invalid")
        cid = machine["container"] if machine is not None else ""
        if cid == "gone":  # ledger from a runner already absent at startup
            return ""
        if not cid:
            try:
                cid = (self.folder / (name + ".cid")).read_text().strip()
            except FileNotFoundError:
                return ""
            except (OSError, ValueError):
                blocked("machine_identity_changed")
        if not CID.fullmatch(cid):
            blocked("machine_identity_changed")
        return cid

    def arguments(self, name):
        """One runner for one session. The idle limit is an explicit 0: without it Anthropic may send
        its own, and the machine with its T3 would go away between two turns."""
        spec = self.spec
        return ["run", "--detach", "--rm", "--init", "--pull", "never", "--name", name,
                "--cidfile", str(self.folder / (name + ".cid")),
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "2048",
                "--memory", f"{spec.memoryMiB}m", "--cpus", str(spec.cpus),
                "--env", SECRET, "--env", "FLEET_MACHINE=" + name, *self.network(), spec.image,
                "claude", "self-hosted-runner", "--capacity", "1", "--drain-grace-sec", "0",
                # Keep the image's workspace policy. Forcing trust off also drops project hooks
                # and the repository's ban on Auto mode. Enforce the independent guard instead.
                "--confine-repo-settings", "enforce", "--nested-model-access", "false",
                "--release-idle-session-min", "0", "--exit-if-unused-min", str(UNUSED), "--kill-session-after-min", str(spec.maxMinutes),
                "--hooks-dir", HOOKS, "--health-port", "0", "--client-label", name]

    def network(self):
        """With pasta (rootless Podman) the container's 127.0.0.1 leads to our receiver and to no other
        loopback port of the host. With any other network the kit needs an https:// name."""
        if self.spec.network == "pasta":
            return ["--network", f"pasta:-T,{self.receiver}"]
        return ["--network", self.spec.network] if self.spec.network else []

    def discard(self, cid):
        try:
            self.engine("rm", "--force", cid)
        except Stop:
            pass  # absent, or unknown. The ledger keeps counting it

    # Closing

    def retired(self, session):
        return session in self.read()["retired"]

    def retire(self, session):
        """End the session's machine for good. Safe to repeat. Returns only once nothing is left.

        The order matters: the tombstone closes the set of machines, and only then are they removed.
        A session that is still queued gets its tombstone too, although there is nothing to remove."""
        with self.locked(START + QUICK * 4) as (doc, save):
            if session not in doc["retired"]:
                doc["retired"][session] = int(self.clock())
                save()
            # Podman removes --cidfile with the container. Save any recovered
            # identities under the ledger lock before the first stop or rm.
            ids = set()
            for name in self.names(doc, session):
                machine = doc["machines"][name]
                cid = self.recorded(name, machine)
                if cid:
                    ids.add(cid)
                    if not machine["container"]:
                        machine.update(container=cid, recovered=True)
                        save()
        self.same_engine(doc)
        for cid in ids & set(self.listed().values()):
            try:
                self.engine("stop", "-t", str(GRACE), cid, timeout=GRACE + QUICK)
            except Stop:
                pass  # it may have ended by itself. The list below decides
        for _ in range(20):
            left = ids & set(self.listed().values())
            if not left:
                break
            for cid in left:
                self.discard(cid)
            self.sleep(0.5)
        self.absent(doc, session)

    @staticmethod
    def names(doc, session):
        return {name for name, m in doc["machines"].items() if m["session"] == session}

    def absent(self, doc, session):
        """The session is retired and the same engine no longer has any machine started for it."""
        names = self.names(doc, session)
        if session not in doc["retired"]:
            blocked("machine_not_retired")
        if not names:
            blocked("machine_unknown")
        self.same_engine(doc)
        ids = {self.recorded(n, doc["machines"][n]) for n in names}
        listed = self.listed()
        if names & set(listed) or ids & set(listed.values()):
            blocked("machine_present")  # by name, or by id if somebody renamed it
        for name in names:
            m = doc["machines"][name]
            if (not m["container"] or m.get("recovered")) and self.clock() - m["at"] < SETTLE:
                blocked("machine_unsettled")
        if "" in ids:
            blocked("machine_identity_changed")
        return names

    def released(self, session, reported):
        """Read-only proof. `reported` is the machine that each piece of evidence of the session came
        from. A turn on a runner that this host did not start would not be in the ledger, so one
        unnamed or foreign machine is enough to refuse."""
        names = self.absent(self.read(), session)
        if not reported or not set(reported) <= names:
            blocked("machine_unreported")

    def summary(self):
        """Every machine that exists now, and those of a retired session that should not."""
        doc = self.read()
        if doc["machines"]:
            self.same_engine(doc)
        out = []
        for name in sorted(n for n in self.listed() if NAME.fullmatch(n)):
            m = doc["machines"].get(name)
            out.append({"machine": name, "state": "foreign" if m is None else
                        "retired" if m["session"] in doc["retired"] else "running",
                        **({} if m is None else {"externalId": external(m["session"]),
                                                 "minutes": int(self.clock() - m["at"]) // 60})})
        return out


def external(session):
    return "ant-" + claude.session_hash(session)[:32]
