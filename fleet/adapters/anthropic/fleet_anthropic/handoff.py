"""Sessions that a person creates in their own terminal, for targets where the client requires one.

prepare() writes the fixed first message and the exact command. The person runs it once and adopt() ties
the new session to the machine. `create` then binds that session and sends nothing. The adapter never
opens a terminal and never runs the command itself.
"""

import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess

from . import turns
from . import claude, claude_code, guest, journal, receiver
from .config import ORIGIN
from .journal import DONE, SENDING, SENT
from .protocol import blocked, failed


def _sent(gen):
    """The create that may have made a session without telling us which."""
    return next((op for op in gen["ops"].values() if op["action"] == "create" and op["phase"] in (SENDING, SENT)), None)


def _checkout(value, env):
    """The client clones the current folder's repository and may upload it, so it must hold no local work."""
    path = Path(value).expanduser().absolute()

    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=path, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=claude_code.CHECK_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            blocked("checkout_invalid")
    head, origin = git("rev-parse", "--verify", "HEAD"), git("config", "--local", "--get-all", "remote.origin.url")
    changes = git("status", "--porcelain")
    if head.returncode or changes.returncode or not ORIGIN.fullmatch(origin.stdout.strip()):
        blocked("checkout_invalid")
    if changes.stdout.strip():
        blocked("checkout_dirty")
    return path


def _write(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as f:
        f.write(text)
    os.replace(draft, path)


def prepare(cfg, target_name, name, generation, checkout, *, emitter=None):
    """Repeating it gives the same message, so a lost command never becomes a second identity."""
    sender = turns.require(emitter)
    target = cfg.target(target_name)
    cli = target.cli
    if cli is None:
        blocked("cli_target_required")
    if cli.create or cli.routine:
        blocked("handoff_unnecessary")
    client = claude_code.Client(cli, cfg.stateDir, emitter=emitter)
    folder = _checkout(checkout, client.environ())
    client.check()
    client.quota(for_turn=True)
    with journal.machine(cfg.stateDir, name) as m:
        gen = m.generation(generation, create=True)
        if gen.get("externalId"):
            failed("generation_exists")
        if _sent(gen):
            blocked("create_unconfirmed")
        handoff = gen.setdefault("handoff", {"marker": secrets.token_hex(8), "target": target_name or "default"})
        if handoff["target"] != (target_name or "default"):
            failed("target_mismatch")
        if handoff.get("session"):
            blocked("handoff_adopted")
        prompt = Path(cfg.stateDir) / "handoffs" / f"{name}-g{generation}.txt"
        sender.handoff(cli, prompt, guest.prompt("ID", handoff["marker"], {"mode": "id"}))
        m.save()
    # The same clean environment as every other call, so no key or proxy of that terminal reaches the client.
    env = " ".join(f"{k}={shlex.quote(v)}" for k, v in client.environ().items())
    command = (f"cd {shlex.quote(str(folder))} && env -i TERM=\"$TERM\" {env} {shlex.quote(str(cli.path))} "
               f"--cloud \"$(cat {shlex.quote(str(prompt))})\"")
    return {"status": "ok", "reason": "handoff_prepared", "marker": handoff["marker"], "command": command}


def adopt(cfg, name, generation, value=""):
    """Record which session a person created, or found for a create that lost its answer. Sends nothing.

    The client cannot read a session, so the binding rests on the person until the first proof: that
    line carries the session's own hash, and another session's never matches."""
    with journal.machine(cfg.stateDir, name) as m:
        gen = m.generation(generation)
        if not gen:
            failed("not_found")
        if gen.get("externalId"):
            failed("generation_exists")
        op, handoff = _sent(gen), gen.get("handoff")
        if not op and not handoff:
            failed("not_found")
        cli = cfg.target(gen.get("target") or handoff["target"]).cli
        if cli is None or not cli.hosted:
            blocked("adopt_unavailable")  # a self-hosted environment has evidence of its own
        marker = op["marker"] if op else handoff["marker"]
        if not value:
            return {"status": "blocked", "reason": "session_required", "marker": marker}
        session = re.sub(r"^cse_", "session_", value.removeprefix(claude.CLOUD + "/"))
        if not claude.SESSION.fullmatch(f"{claude.CLOUD}/{session}"):
            failed("invalid_request")
        if not journal.free(cfg.stateDir, "session", claude.session_hash(session), name, generation):
            blocked("session_crossed")
        claude_code.Client(cli, cfg.stateDir).check()
        gen["handoff"] = {**(handoff or {"target": gen["target"]}), "marker": marker, "session": session}
        m.save()
    return {"status": "ok", "reason": "session_adopted", "externalId": "ant-" + claude.session_hash(session)[:32]}


def reply(cfg, name, generation, text):
    """Store the FLEET_ lines that a person copied from a hosted session. The client cannot read them.

    Same strength as the Chrome route: the text is the session's own page. A line must answer a message
    of this generation and carry the hash of its session."""
    with journal.machine(cfg.stateDir, name) as m:
        gen = m.generation(generation)
        if not gen or not gen.get("session"):
            failed("not_found")
        cli = cfg.target(gen["target"]).cli
        if cli is None or not cli.hosted:
            blocked("reply_unavailable")
        markers = {item["marker"] for op in gen["ops"].values() for item in (op, op.get("stop")) if item}
        lines = [line for line in map(str.strip, text.splitlines())
                 if receiver.LINE.fullmatch(line) and line.split()[1] in markers]
        proofs = [p for line in lines if (p := guest.PROOF.fullmatch(line))]
        if not proofs:
            blocked("proof_missing")
        if any(p["sid"] != gen["sessionHash"] for p in proofs):
            failed("identity_mismatch")
        claude_code.Replies(cli.replies).check()
        path = cli.replies / f"{gen['session']}.txt"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("".join(line + "\n" for line in lines))
            f.flush()
            os.fsync(f.fileno())
    return {"status": "ok", "reason": "reply_stored"}
