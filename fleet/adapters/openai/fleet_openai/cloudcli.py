"""Codex Cloud through the official CLI: `codex exec --cloud --env` and `codex exec resume --cloud`.

The CLI has no command that reads a Cloud task without sending it another prompt. The event stream
of the client that sent the turn is therefore the only evidence, so that client is detached from
this process and writes its JSONL to a private file. Later actions only read that file.

The file is created exclusively and named after the turn's token, so a token is submitted at most
once. The client keeps a lock on it through its stdout. A free lock means the client has ended.
The original parent carries cancellation and records how it ended. New model turns are blocked.

What an ended client proves, from the source of the pinned version:
- It writes `thread.started` before it submits the prompt. An empty log means nothing was submitted.
- It drops the console output of Cloud commands. Only the agent's messages reach the log.
- After SIGINT it asks Cloud to interrupt the turn, then exits with 1 once Cloud reports the turn
  over. Any other failure ends with an `Error:` line.
"""
import asyncio
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from . import identity
from .protocol import EXTERNAL_ID, blocked, require_emitter, uncertain

NAME = "codex-cli"
# The requested model and effort are not provider receipts.
MODEL = "gpt-6-luna"
EFFORT = "low"
LEGACY_VERSION = "0.177.4"
EFFORT_VERSION = "0.180.0"
REVIEWED = (LEGACY_VERSION, EFFORT_VERSION)
WORKSPACE_PIN = re.compile(r'forced_chatgpt_workspace_id="[A-Za-z0-9][A-Za-z0-9-]{7,63}"')
START_WAIT = 90
CANCEL_WAIT = 90
CANCEL_GRACE = 60
ATTEND_WAIT = 5
POLL = 0.5
QUERY_TIMEOUT = 20
MAX_EVENTS = 8 << 20
MAX_ERROR = 64 << 10
# Nothing else reaches the client. API keys and access tokens in the caller's environment stay out.
ENVIRONMENT = ("HOME", "PATH", "LANG", "TMPDIR")
# The Cloud path of the reviewed version accepts both logins. Each one belongs to a ChatGPT workspace.
LOGGED_IN = {"Logged in using ChatGPT", "Logged in using personal access token"}
# Exact final messages of refusals raised before the CLI submits a turn. Anything else is uncertain.
REFUSALS = {
    "Error: Sign in with ChatGPT and reopen Codex to use Cloud.": "codex_login_required",
    "Error: Your ChatGPT credential expired. Reopen Codex to reconnect.": "codex_login_expired",
    "Error: This account is not supported by the cloud conversation preview.": "codex_account_unsupported",
    "Error: remote thread already has an active turn": "turn_running",
}
# The service refused to open the task of a follow-up, before the prompt was submitted.
ARCHIVED = re.compile(r"Error: thread/resume failed: Cloud conversation ([0-9a-f-]{36}) is archived\.(?: |$)")
# The turn stays open until somebody answers in an interactive client.
WAITING = " is waiting for approval or user input."
# What the official client offers without a browser. `conditional` needs the client of the turn alive
# on this machine, `interactive` needs a person at a terminal, `unproven` was never measured.
CAPABILITIES = {
    "create": "automatic", "lookup": "automatic", "result": "automatic", "resume": "automatic",
    "cancel": "conditional", "cancelDetached": "interactive", "rereadWithoutTurn": "interactive",
    "listTasks": "interactive", "listEnvironments": "interactive", "archive": "interactive",
    "commandOutput": "unavailable", "cost": "unavailable", "release": "unavailable",
    "serverBetweenTurns": "unproven",
}


class NotStarted(Exception):
    """The client process could not be started, so nothing was sent."""


class Run:
    """What one client's event log proves.

    missing    there is no log for this token
    running    the client or its parent is still alive
    unsent     the client ended before submitting the prompt
    completed, failed    the Cloud's own terminal event
    stopped    an interruption ended the turn. `by` is cancel or limit
    waiting    the turn waits for a person in an interactive client
    lost       the client ended first. The Cloud turn may still be running. `admitted` tells whether
               Cloud had shown any activity of the turn"""

    def __init__(self, state, thread="", commands="", messages="", usage=None, refusal="", admitted=False, by="",
                 archived=""):
        self.state = state
        self.thread = thread
        self.commands = commands
        self.text = commands + "\n" + messages
        self.usage = usage or {}
        self.refusal = refusal
        self.admitted = admitted
        self.by = by
        self.archived = archived  # the task that the service named as archived


def environment(codex):
    env = {k: os.environ[k] for k in ENVIRONMENT if os.environ.get(k)}
    # A dedicated home holds its own login, so the operator's daily account is out of reach.
    return {**env, "CODEX_HOME": codex["home"]} if codex.get("home") else env


def reference(kind, value):
    """Opaque, stable name for a private identifier. Both are random IDs, so it cannot be reversed."""
    return kind + "-" + hashlib.sha256(f"fleet-openai-{kind}\0{value}".encode()).hexdigest()[:24]


def references(client, env_id):
    # A pinned user is part of the account: two people in one workspace are two accounts.
    account = "\0".join([client["workspace"], *([client["user"]] if client.get("user") else [])])
    return {"accountRef": reference("acct", account), "projectRef": reference("proj", env_id)}


def account(client):
    """CLI override that accepts only this ChatGPT workspace. Never use it without --cloud:
    a local `codex exec` with a mismatched pin deletes the saved login."""
    return ["-c", f'forced_chatgpt_workspace_id="{client["workspace"]}"']


def effort_args(version):
    if version not in REVIEWED:
        raise blocked("codex_version_unreviewed")
    if (MODEL, EFFORT) != ("gpt-6-luna", "low"):
        raise blocked("provider_turn_unconfirmed")
    return ["--effort", EFFORT] if version == EFFORT_VERSION else []


def create_args(env_id, client, *, version=LEGACY_VERSION):
    # Keep RC100's exact ordering when reconstructing a 0.177.4 request.
    return ["exec", "--cloud", "--env", env_id, "--json", "--skip-git-repo-check",
            *account(client), "--model", MODEL, *effort_args(version), "-"]


def resume_args(external_id, client, *, version=LEGACY_VERSION):
    # The CLI refuses --env and --model here. The task keeps its saved environment and model.
    if not isinstance(external_id, str) or not EXTERNAL_ID.fullmatch(external_id):
        raise blocked("provider_turn_unconfirmed")
    return ["exec", "resume", "--cloud", "--json", "--skip-git-repo-check", *account(client),
            *effort_args(version), external_id, "-"]


def verify_request(args, version):
    """Recheck the reviewed argument list before opening a journal or passing it to a double."""
    from . import config
    if not isinstance(args, list) or not all(isinstance(s, str) for s in args):
        raise blocked("provider_turn_unconfirmed")
    match args:
        case ["exec", "--cloud", "--env", env, "--json", "--skip-git-repo-check", "-c", pin,
              "--model", model, *flags, "-"]:
            valid = (model == MODEL and config.ENV_ID.fullmatch(env)
                     and env.rpartition("~")[2] not in config.DEFAULT_ENV_IDS)
        case ["exec", "resume", "--cloud", "--json", "--skip-git-repo-check", "-c", pin,
              *flags, thread, "-"]:
            valid = EXTERNAL_ID.fullmatch(thread)
        case _:
            raise blocked("provider_turn_unconfirmed")
    if not valid or not WORKSPACE_PIN.fullmatch(pin) or flags != effort_args(version):
        raise blocked("provider_turn_unconfirmed")


def query(codex, *args):
    # This helper only has two read-only call sites. It must not be a second
    # general-purpose invocation path for a client with access to Cloud.
    if args != ("--version",) and not (
            len(args) == 4 and args[:2] == ("login", "-c") and args[3] == "status"
            and isinstance(args[2], str)
            and WORKSPACE_PIN.fullmatch(args[2])):
        raise blocked("provider_turn_unconfirmed")
    try:
        return subprocess.run([codex["path"], *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              errors="replace", env=environment(codex), cwd="/", timeout=QUERY_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        raise blocked("codex_unavailable") from None


def read_version(codex):
    version = query(codex, "--version")
    if version.returncode:
        raise blocked("codex_unavailable")
    for known in REVIEWED:
        if version.stdout.strip() == "codex-cli " + known:
            return known
    raise blocked("codex_version_mismatch")


def check_version(codex, client=None):
    if codex["version"] not in REVIEWED:
        raise blocked("codex_version_unreviewed")
    if read_version(codex) != codex["version"]:
        raise blocked("codex_version_mismatch")


def check_login(codex, client):
    """A saved login in the pinned workspace. Local: it does not tell whether ChatGPT still accepts it."""
    login = query(codex, "login", *account(client), "status")
    if login.returncode or not LOGGED_IN & set(login.stderr.splitlines()):
        raise blocked("codex_login_required")


def check_user(codex, client):
    """Whose login it is, in a workspace that ChatGPT still accepts."""
    identity.check(codex, client, environment(codex))


def check(codex, client):
    """Everything that can be known about the account before a prompt is sent. Sends none."""
    check_version(codex)
    check_login(codex, client)
    if client.get("user"):
        check_user(codex, client)
    elif codex.get("home"):
        # Somebody set up a laboratory login without saying whose. Never guess before a send.
        raise blocked("user_unpinned")


def reread(token):
    """Ask for the line a finished turn already printed. It carries no script and not the receipt's own challenge."""
    return ("Do not run any command, call any tool or change anything. Earlier in this conversation I asked you to run "
            "one Bash block once. Do not run it again. If it already ran and printed a final line starting with "
            "FLEET_PREP, FLEET_STATE or FLEET_FAIL, return only that exact line in a code block. If you cannot see "
            f"such a printed line above, return only FLEET_NONE {token}")


def parse(raw):
    """Fold complete JSONL lines into (thread, terminal, commands, messages, usage)."""
    thread, terminal, commands, messages, usage = "", "", [], [], {}
    for line in raw.split(b"\n")[:-1]:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            kind = event["type"]
            if kind == "thread.started":
                if thread or not EXTERNAL_ID.fullmatch(event["thread_id"]):
                    raise ValueError
                thread = event["thread_id"]
            elif kind in ("turn.completed", "turn.failed"):
                if terminal or not thread:
                    raise ValueError
                terminal = kind[5:]
                usage = {k: v for k, v in (event.get("usage") or {}).items() if type(v) is int}
            elif kind == "item.completed":
                item = event["item"]
                if item["type"] == "command_execution":
                    commands.append(str(item["aggregated_output"]))
                elif item["type"] == "agent_message":
                    messages.append(str(item["text"]))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise uncertain("client_output_invalid") from None
    return thread, terminal, "\n".join(commands), "\n".join(messages), usage


class Runs:
    def __init__(self, root):
        self.root = Path(root)

    def events(self, token):
        return self.root / (token + ".jsonl")

    def errors(self, token):
        return self.root / (token + ".err")

    def notes(self, token):
        return self.root / (token + ".run")

    def cancellation(self, token):
        return self.root / (token + ".cancel")

    def launch(self, codex, args, message, token, limit, mark, *, emitter=None):
        """Create the log, call mark(), then start one detached client. The prompt is complete by then.

        The log comes first: a journal that says "sent" always has one, so its absence stays suspicious."""
        sender = require_emitter(emitter)
        verify_request(args, codex["version"])
        cwd = self.root / "cwd"
        cwd.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.root, 0o700)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with tempfile.TemporaryFile(dir=self.root) as prompt:
            prompt.write(message.encode())
            prompt.seek(0)
            out = os.open(self.events(token), flags | os.O_APPEND, 0o600)
            try:
                fcntl.flock(out, fcntl.LOCK_EX)
                err = os.open(self.errors(token), flags, 0o600)
                try:
                    sender.launch(mark, self.root / token, limit, CANCEL_GRACE, [codex["path"], *args],
                                  stdin=prompt, stdout=out, stderr=err, env=environment(codex), cwd=cwd,
                                  start_new_session=True)
                except OSError:
                    raise NotStarted from None
                finally:
                    os.close(err)
            finally:
                os.close(out)

    @staticmethod
    def held(path):
        """(exists, locked by a live process)."""
        try:
            with open(path, "rb") as log:
                try:
                    fcntl.flock(log, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    return True, False
                except BlockingIOError:
                    return True, True
        except FileNotFoundError:
            return False, False

    def read(self, token):
        # Test the locks before reading: once they are free the content is final. The parent locks
        # its notes before it lets go of the log, so the log goes first.
        exists, running = self.held(self.events(token))
        if not exists:
            return Run("missing")
        running = running or self.held(self.notes(token))[1]
        with open(self.events(token), "rb") as log:
            raw = log.read(MAX_EVENTS + 1)
        if len(raw) > MAX_EVENTS:
            raise uncertain("client_output_invalid")
        thread, terminal, commands, messages, usage = parse(raw)
        if terminal or running:
            return Run(terminal or "running", thread, commands, messages, usage)
        errors = self.last_errors(token)
        if not raw:
            last = errors[-1] if errors else ""
            archived = ARCHIVED.match(last)
            return Run("unsent", refusal=REFUSALS.get(last, ""), archived=archived[1] if archived else "")
        admitted = raw.count(b"\n") > 1
        state, by = "lost", self.interrupted(token)
        if any(line.startswith("Error:") for line in errors):
            by = ""
        if thread and by:
            state = "stopped"
        elif thread and errors and errors[-1].startswith("Error: Cloud thread " + thread + WAITING):
            state = "waiting"
        return Run(state, thread, commands, messages, usage, admitted=admitted, by=by)

    def last_errors(self, token):
        try:
            with open(self.errors(token), "rb") as log:
                lines = log.read(MAX_ERROR).decode(errors="replace").split("\n")
        except FileNotFoundError:
            return []
        return [line for line in lines if line.strip()]

    def interrupted(self, token):
        """Who interrupted the client, if it then ended by itself with the exit code of an ended turn."""
        by, code = "", None
        try:
            for line in self.notes(token).read_text().splitlines():
                note = json.loads(line)
                if note["event"] == "interrupt":
                    by = note["by"]
                elif note["event"] == "exit":
                    code = note["code"]
        except (OSError, ValueError, KeyError, TypeError):
            return ""
        return by if code == 1 and by in ("cancel", "limit") else ""

    async def cancel(self, token, seconds):
        """Ask the client's parent to interrupt the turn. Returns (run, whether a parent could act)."""
        run = self.read(token)
        if run.state != "running":
            return run, False
        os.close(os.open(self.cancellation(token), os.O_WRONLY | os.O_CREAT, 0o600))
        attended = False
        started = time.monotonic()
        while run.state == "running" and time.monotonic() < started + seconds:
            attended = self.held(self.notes(token))[1]
            # A parent that has just been started needs a moment to lock its notes.
            if not attended and time.monotonic() >= started + ATTEND_WAIT:
                break
            await asyncio.sleep(POLL)
            run = self.read(token)
        return run, attended

    async def wait(self, token, seconds, until=lambda run: False):
        """Read until the turn ends, until(run) holds or time is up."""
        deadline = time.monotonic() + seconds
        while True:
            run = self.read(token)
            if run.state != "running" or until(run) or time.monotonic() >= deadline:
                return run
            await asyncio.sleep(POLL)
