"""Cloud sessions through the official Claude Code client, for targets with `cli`. Opens no browser.

The client only creates sessions in self-hosted environments and posts messages. Sessions hosted by
Anthropic come from a routine (routine.py) or from a person (handoff.py). It confirms that a message was
queued, never that it ran. Results come only from FLEET_ proofs in the private replies
folder, one <session_id>.txt per session, as in Anthropic's Stop hook recipe. Hosted sessions can
deliver theirs with a key of each message (delivery.py). With the receiver
(receiver.py), <session_id>.events also tells which messages arrived and how each turn ended.
Same interface as claude.Claude where the actions need it.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import time

from . import claude, delivery, guest, hosting, receiver, routine
from .protocol import Refused, Stop, blocked, uncertain

# Loads no project settings, MCP servers or Chrome integration from the machine that sends.
QUIET = ["--output-format", "json", "--setting-sources", "user", "--strict-mcp-config", "--no-chrome"]
SEND_TIMEOUT = 60
CHECK_TIMEOUT = 20
MAX_REPLY = 4 << 20
POLL_AGE = 60  # seconds, the lease of a runner on its sessions
REPLY = re.compile(r"(session_[A-Za-z0-9]{24})\.txt")
WRAPPER = re.compile(r"(?:Error: )?(?:failed to send message to cloud session \S+: )?")
# Messages that Anthropic documents, or client 2.1.346 printed offline, for a request it did not make
# or the service refused. Any other failure may have had an effect and stays uncertain.
REFUSALS = (
    (r"Cloud sessions (?:need|require) a claude\.ai (?:sign-in|login)", "blocked", "cli_login_required"),
    (r"Cloud sessions aren't available with this Console sign-in", "blocked", "cli_login_required"),
    (r"Claude login not accepted", "blocked", "cli_login_required"),
    (r"Cloud sessions are disabled by your organization's policy", "blocked", "cli_policy_disabled"),
    (r"Couldn't verify your organization's policy", "blocked", "cli_policy_unverified"),
    (r"Cloud sessions aren't available", "blocked", "cli_cloud_unavailable"),
    (r'The selected environment "[^"]*" requires a git source', "blocked", "cli_git_source_required"),
    (r"Session not found: ", "failed", "session_not_found"),
    (r"cloud session \S+ is archived and cannot accept new messages", "failed", "session_archived"),
)


def _session(value):
    """The session_ form of an ID printed by the client, or None."""
    if not isinstance(value, str):
        return None
    value = re.sub(r"^cse_", "session_", value)
    return value if claude.SESSION.fullmatch(claude.CLOUD + "/" + value) else None


def _refusal(stderr, doc):
    text = doc.get("error") if isinstance(doc, dict) else stderr
    if not isinstance(text, str):
        return
    text = text[WRAPPER.match(text).end():]
    for pattern, status, reason in REFUSALS:
        if re.match(pattern, text):
            raise Refused(status, reason)


class Client:
    """The pinned executable, always with an environment built here."""

    def __init__(self, cli, state_dir):
        self.cli = cli
        self.cwd = Path(state_dir) / "cli-empty"

    def environ(self):
        user = pwd.getpwuid(os.getuid()).pw_name
        # The folder is never the daily one, so on macOS it also selects a Keychain entry of its own.
        return {"HOME": str(self.cli.home), "USER": user, "LOGNAME": user, "LANG": "C.UTF-8",
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "DISABLE_AUTOUPDATER": "1",
                "CLAUDE_CONFIG_DIR": str(self.cli.configDir)}

    def run(self, args, *, text="", timeout=CHECK_TIMEOUT, cwd=None):
        if cwd is None:
            self.cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
            cwd = self.cwd
        return subprocess.run([str(self.cli.path), *args], input=text, capture_output=True, text=True,
                              errors="replace", timeout=timeout, cwd=cwd, env=self.environ(),
                              start_new_session=True)

    def check(self):
        """Exact client version, account and organization. Reads local state and sends no message."""
        self.installed()
        self.login()

    def installed(self):
        try:
            info = self.cli.path.stat()
            folder = self.cli.configDir.lstat()
        except OSError:
            blocked("cli_missing")
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022
                or not os.access(self.cli.path, os.X_OK) or not stat.S_ISDIR(folder.st_mode)
                or folder.st_uid != os.getuid() or folder.st_mode & 0o022):
            blocked("cli_insecure")
        try:
            version = self.run(["--version"])
            if version.returncode or version.stdout.strip() != f"{self.cli.version} (Claude Code)":
                blocked("cli_version_mismatch")
        except (OSError, subprocess.TimeoutExpired):
            blocked("cli_unavailable")

    def login(self):
        """The stored login is the configured account. Returns the days left, or None if unknown."""
        try:
            # Linux keeps the login in this file. macOS only when the Keychain cannot be written.
            if (self.cli.configDir / ".credentials.json").stat().st_mode & 0o077:
                blocked("cli_credentials_exposed")
        except OSError:
            pass
        try:
            status = self.run(["auth", "status", "--json"])
            doc = json.loads(status.stdout)
        except (OSError, subprocess.TimeoutExpired):
            blocked("cli_unavailable")
        except ValueError:
            blocked("cli_status_unexpected")
        if not isinstance(doc, dict) or not isinstance(doc.get("configDirectory"), str):
            blocked("cli_status_unexpected")
        if Path(doc["configDirectory"]).resolve() != self.cli.configDir:
            blocked("cli_config_mismatch")
        if status.returncode or doc.get("loggedIn") is not True or doc.get("authMethod") != "claude.ai" \
                or doc.get("apiProvider") != "firstParty":
            blocked("cli_login_required")
        if (str(doc.get("email", "")).casefold() != self.cli.account.casefold()
                or doc.get("orgId") != self.cli.organization):
            blocked("cli_account_mismatch")
        try:
            ends = datetime.fromisoformat(doc.get("loginExpiresAt"))
        except (TypeError, ValueError):
            return None  # absent before 2.1.318, or null when the client does not know it
        if not ends.tzinfo:
            return None
        left = ends - datetime.now(timezone.utc)
        if left.total_seconds() <= 0:
            blocked("cli_login_expired")
        return left.days

    def quota(self):
        """The plan can pay for a turn now. Reads the official `/usage` report, which uses no model.

        A spent quota says nothing about what the target can do, so it has reasons of its own."""
        try:
            done = self.run(["-p", "/usage", "--output-format", "stream-json", "--verbose",
                             "--no-session-persistence", *QUIET[2:]], timeout=SEND_TIMEOUT)
            found = [m["usage_report"] for m in map(json.loads, done.stdout.splitlines()) if m.get("usage_report")]
            limits, rows = found[0]["rate_limits"], found[0]["rate_limits"]["limits"]
            # Without rows the client is repeating an old answer. Rows with a scope limit one model only.
            used = [r["percent"] for r in rows if r.get("kind") and not r.get("scope")]
            credits = (limits.get("extra_usage") or {}).get("is_enabled")
            known = done.returncode == 0 and len(found) == 1 and used and all(
                type(p) in (int, float) and 0 <= p <= 100 for p in used)
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, subprocess.TimeoutExpired):
            blocked("quota_unconfirmed")
        if not known:
            blocked("quota_unconfirmed")
        if max(used) >= 100:
            blocked("quota_exhausted")
        if credits is not False:
            blocked("credits_available" if credits is True else "credits_unconfirmed")

    def repository(self):
        """The checkout that names the repository of a new session must still be the approved one."""
        new = self.cli.create
        try:
            info = new.checkout.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022 \
                    or not (new.checkout / ".git").exists():
                blocked("cli_checkout_invalid")
            found = subprocess.run(["git", "config", "--local", "--get-all", "remote.origin.url"],
                                   cwd=new.checkout, env=self.environ(), stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=CHECK_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            blocked("cli_checkout_invalid")
        if found.returncode or found.stdout.splitlines() != [new.origin]:
            blocked("cli_checkout_mismatch")

    def post(self, args, text, *, unconfirmed, timeout, cwd=None):
        """Run one request whose intent is already recorded. Only a documented refusal is retryable."""
        try:
            done = self.run([*args, *QUIET], text=text, timeout=timeout, cwd=cwd)
        except subprocess.TimeoutExpired:
            uncertain(unconfirmed)
        except OSError:
            raise Refused("blocked", "cli_unavailable") from None
        try:
            doc = json.loads(done.stdout)
        except ValueError:
            doc = None
        if done.returncode > 0 and (not done.stdout.strip() or isinstance(doc, dict) and doc.get("ok") is False):
            _refusal(done.stderr, doc)
        if done.returncode or not isinstance(doc, dict) or doc.get("ok") is not True:
            uncertain(unconfirmed)
        return doc


@dataclass(frozen=True)
class Turn:
    """What the runner reported about one message. No state means that nothing was reported."""
    state: str = ""
    reason: str = ""

    @property
    def over(self):
        """The session is not working on this message any more, whatever it did before."""
        return self.state in ("stop", "failed", "ended")


class Runners:
    """The operator's runners on this machine, read through their own loopback health port."""

    def __init__(self, ports):
        self.ports = ports

    @staticmethod
    def _get(port, path):
        link = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            link.request("GET", path)
            reply = link.getresponse()
            return reply.read(MAX_REPLY).decode("utf-8", "replace") if reply.status == 200 else ""
        except (OSError, http.client.HTTPException):
            return ""
        finally:
            link.close()

    def check(self, pool):
        """At least one runner, or the orchestrator that starts them, is in contact with Anthropic."""
        found = "runner_unavailable"
        for port in self.ports:
            try:
                doc = json.loads(self._get(port, "/healthz"))
                age = doc.get("last_poll_age_ms")
                live = doc.get("connected") is not False and (
                    doc.get("connected") is True or type(age) in (int, float) and age < POLL_AGE * 1000)
            except (ValueError, AttributeError):
                continue
            if not live:
                continue
            # Only the orchestrator names its environment. A runner's is proven by each session token.
            named = re.search(r'^claude_code_self_hosted_orchestrator_info\{[^}]*pool_id="([^"]*)"',
                              self._get(port, "/metrics"), re.M)
            if named and named[1] != pool:
                found = "runner_environment_mismatch"
                continue
            return
        blocked(found)

    def idle(self, session):
        """Seconds since the session went idle, 0 while it works, None if no runner here holds it."""
        for port in self.ports:
            for labels, value in re.findall(r"^claude_code_self_hosted_runner_session_idle_seconds"
                                            r"\{([^}]*)\} ([0-9.eE+]+)", self._get(port, "/metrics"), re.M):
                name = re.search(r'session_id="([^"]*)"', labels)
                if name and _session(name[1]) == session:
                    return float(value)
        return None


class Replies:
    """Replies written by the operator's receiver. This module only reads them."""

    def __init__(self, folder):
        self.folder = folder

    def check(self):
        try:
            info = self.folder.lstat()
        except OSError:
            blocked("replies_missing")
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            blocked("replies_insecure")

    def events(self, session):
        """What the runner reported, in order. Only the receiver writes this file, after checking
        that Anthropic issued the sender's token for this session and environment."""
        out = []
        for line in self._read(f"{session}.events").splitlines():
            try:
                event = json.loads(line)
                out.append((event["event"], event.get("marker"), event.get("reason", "")))
            except (ValueError, KeyError, TypeError, AttributeError):
                uncertain("events_invalid")
        return out

    def machines(self, session):
        """The machine that each reported event came from, or None where the runner named none."""
        return [json.loads(line).get("machine") for line in self._read(f"{session}.events").splitlines()]

    def turn(self, session, marker):
        turn, current = Turn(), None
        for name, about, reason in self.events(session):
            if name == "prompt":
                current = about
                if current == marker:
                    turn = Turn("busy")
            elif name == "ended":
                if turn.state in ("busy", "permission"):
                    turn = Turn("ended", reason)
                current = None
            elif current == marker:
                turn = Turn(name, reason)
        return turn

    def read(self, session):
        return self._read(f"{session}.txt")

    def _read(self, name):
        """Complete lines only, so a reply that is still being written never looks like a proof."""
        try:
            fd = os.open(self.folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return ""
        except OSError:
            uncertain("reply_insecure")
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o022):
                uncertain("reply_insecure")
            skip = max(0, info.st_size - MAX_REPLY)
            f.seek(skip)
            data = f.read(MAX_REPLY)
        if skip:
            data = data[data.find(b"\n") + 1:]
        return data[:data.rfind(b"\n") + 1].decode("utf-8", "replace")

    def find(self, marker):
        """The session that received a create, or None. A proof must name the session of its file. A
        reported message needs no proof: the session's own token already names it."""
        hits = set()
        for path in sorted(self.folder.iterdir()):
            if path.name.endswith(".events") and self.turn(path.name[:-7], marker).state:
                hits.add(path.name[:-7])
            name = REPLY.fullmatch(path.name)
            if name and (p := guest.proof(self.read(name[1]), "ID", marker)):
                if p.sid != claude.session_hash(name[1]):
                    uncertain("session_crossed")
                hits.add(name[1])
        if len(hits) > 1:
            uncertain("session_crossed")
        return hits.pop() if hits else None


class Remote:
    """One target's sessions. Reading replies never needs the client or a valid login."""

    def __init__(self, cli, state_dir, *, sleep=asyncio.sleep, clock=time.monotonic, limits=None, deadline=None):
        self.cli = cli
        self.state_dir = state_dir
        self.client = Client(cli, state_dir)
        self.replies = Replies(cli.replies)
        self.runners = Runners(cli.runners)
        self.hosting = hosting.Hosting(cli, state_dir) if cli.machines else None
        self.marker = None  # the message that wait() is about. Its end also ends the wait.
        self.sleep = sleep
        self.clock = clock
        self.limits = {**claude.LIMITS, **(limits or {})}
        self.deadline = deadline
        self.session = None

    def check(self, *, create=False):
        self.replies.check()
        if self.cli.receiver:
            receiver.check(self.cli)
        if self.cli.delivery:
            delivery.check(self.cli)
        self.client.check()
        if create and self.cli.create:
            self.client.repository()
        if create and self.cli.routine:
            routine.token(self.cli.routine)
        if create and self.cli.hosted:
            self.client.quota()
        if self.cli.runners:
            self.runners.check(self.cli.create.environmentId)
        if self.hosting and create:
            self.hosting.check()

    def survey(self):
        """Every check of preflight by name, each with its own answer. Sends nothing."""
        out, days = {}, None
        for name, run in (("replies", self.replies.check),
                          ("receiver", (lambda: receiver.check(self.cli)) if self.cli.receiver else None),
                          ("client", self.client.installed), ("login", self.client.login),
                          ("checkout", self.client.repository if self.cli.create else None),
                          ("runner", (lambda: self.runners.check(self.cli.create.environmentId))
                           if self.cli.runners else None),
                          *([("machines", self.hosting.check)] if self.hosting else []),
                          *([("routine", lambda: routine.token(self.cli.routine) and None)] if self.cli.routine else []),
                          *([("delivery", lambda: delivery.check(self.cli))] if self.cli.delivery else []),
                          *([("quota", self.client.quota)] if self.cli.hosted else [])):
            try:
                value = run() if run else None
                out[name] = "ok" if run else "not_configured"
                days = value if name == "login" else days
            except Stop as stop:
                out[name] = stop.reason
        return out, days

    def until(self, seconds):
        end = self.clock() + seconds
        return end if self.deadline is None else min(end, self.deadline)

    def budget(self):
        left = SEND_TIMEOUT if self.deadline is None else self.deadline - self.clock()
        if left < 5:
            blocked("budget_exhausted")
        return min(left, SEND_TIMEOUT)

    async def open(self, url):
        self.session = claude.SESSION.fullmatch(url)[1]
        self.replies.check()

    async def snapshot(self):
        return self.replies.read(self.session)

    async def new_session(self, text, mark, marker=None):
        """Create one session, in the configured self-hosted environment or by the routine. Returns its id."""
        self.check(create=True)
        if self.cli.routine:
            self.session = await routine.fire(self.cli.routine, marker, mark, self.budget())
            return self.session
        new, timeout = self.cli.create, self.budget()
        await mark()
        doc = self.client.post(["-p", "--environment", new.environmentId, "--ref", new.ref], text,
                               unconfirmed="create_unconfirmed", timeout=timeout, cwd=new.checkout)
        session = _session(doc.get("session_id"))
        if session is None:
            uncertain("create_unconfirmed")
        self.session = session
        if doc.get("pool_id") != new.environmentId:
            uncertain("environment_unconfirmed")
        return session

    def deliverable(self, params, name, generation, marker):
        """The same command, with a new key to deliver its result when the target asks for it."""
        if not self.cli.delivery:
            return params
        return {**params, "deliver": delivery.grant(self.state_dir, self.cli, name, generation, marker)}

    async def send(self, text, marker, mark):
        """Queue one message in the open session. Success proves delivery only."""
        if self.hosting and self.hosting.retired(self.session):
            blocked("machine_retired")  # no machine would ever read it
        self.check()
        timeout = self.budget()
        await mark()
        doc = self.client.post(["-p", "--cloud", self.session], text, unconfirmed="send_unconfirmed",
                               timeout=timeout)
        if _session(doc.get("session_id")) != self.session:
            uncertain("send_unconfirmed")

    async def delivered(self, marker):
        """After a lost acknowledgement, only evidence that carries the marker proves the delivery."""
        return bool(await self.wait(lambda s: marker in s or self.turn(marker).state, self.limits["confirm"]))

    def turn(self, marker):
        return self.replies.turn(self.session, marker)

    def unproven(self, marker):
        """No proof after waiting. Say what the runner reported. The turn may still have had effects."""
        turn = self.turn(marker)
        uncertain({"permission": "permission_required", "stop": "proof_missing", "ended": "session_ended",
                   "failed": "turn_failed_" + (turn.reason or "unknown")}.get(turn.state, "result_pending"))

    def state(self):
        """The session now, or as its runner last reported it. None if neither says anything."""
        idle = self.runners.idle(self.session)
        last = (self.replies.events(self.session) or [("", None, "")])[-1][0]
        if idle is None:
            return "session_released" if last == "ended" else None
        if idle == 0:
            return "busy"
        return "permission_required" if last == "permission" else "idle"

    async def wait(self, parse, timeout):
        end = self.until(timeout)
        while True:
            # Read before the reply: the receiver stores the proof before the end of its turn.
            over = bool(self.marker) and self.turn(self.marker).over
            if found := parse(self.replies.read(self.session)):
                return found
            if over or self.clock() >= end:
                return None
            await self.sleep(self.limits["step"])
