"""Operator commands for Anthropic. Each prints one JSON object.

session-project                session-project-v1 on stdin. Reconcile or quarantine, new sends blocked
session-evidence               read the recorded events of one session on stdin. Offline, never allows a send
session-request                keep one cloud request to one send, from plan to evidence. JSON on stdin, never sends
session-copy                   make a disposable copy of chosen files, or read back its one commit as a diff. Offline
session-send                   check a recorded request on the page, on stdin. Sending needs an emitter, not supplied here
cloud-check status|run|finish  run an authorised project check in a hosted session. See check_auto.py
cloud create|wake|list|keep    hosted sessions as machines of T3 Code. See cloud_machines.py
eligibility [TARGET]           diagnostic only. Never grants a turn or starts a cloud session
check [TARGET]                 creation gate, currently blocked. Use eligibility for read-only diagnostics
receive [TARGET]               run the receiver in the foreground, for own runners or for `delivery`
runner-kit FOLDER URL          write the runner's hooks into a new folder. Installs nothing
evidence NAME GENERATION       what is proven about the closing of a machine, from local records
orchestrator-kit FOLDER [TARGET]  write the spawn-runner hook into a new folder. Starts nothing
handoff NAME GENERATION CHECKOUT [TARGET]  the production adapter refuses to generate a new prompt
adopt NAME GENERATION [SESSION]  tie that session, or one found after a lost answer. `create` then only binds it
reply NAME GENERATION          store the FLEET_ lines of a hosted session, copied by a person to stdin
machines [TARGET]              the containers that exist now. Exit 0 when none is left over
cancel NAME GENERATION         end the machine now, even during a turn. The session gets no other
cancel MACHINE [TARGET]        the same for a container without a known name
machine-spawn TARGET           the hook itself. Only the official orchestrator runs it
"""

import json
import os
from pathlib import Path
import shlex
import sys
import urllib.parse

from . import turns
from . import claude_code, config, delivery, handoff, hosting, journal, receiver
from .session_copy import command as session_copy
from .session_evidence import command as session_evidence
from .session_projects import command as session_project
from .session_requests import command as session_request
from .session_send import command as session_send
from .protocol import NAME, Stop, blocked, failed

HOOKS = {"UserPromptSubmit": 10, "PermissionRequest": 10, "Stop": 30, "StopFailure": 30}


def _target(args):
    cfg = config.load()
    target = cfg.target(args[0] if args else "")
    if target.cli is None:
        blocked("cli_target_required")
    return cfg, target.cli


def check(args, *, emitter=None):
    cfg, cli = _target(args)
    turns.require(emitter)
    checks, days = claude_code.Remote(cli, cfg.stateDir, emitter=emitter).survey()
    # A send works without the receiver and the runner checks, so they are reported and not required.
    create = "own_environment" if cli.create else "routine" if cli.routine else "person"
    ready = create != "person" and all(v in ("ok", "not_configured") for v in checks.values())
    # Without `delivery`, a hosted session has no reader: a person copies each result with `reply`.
    out = {"status": "ok" if ready else "blocked", "checks": checks, "create": create,
           "results": "runner" if not cli.hosted else "delivery" if cli.delivery else "person"}
    if days is not None:
        out["loginDays"] = days
    return out


def receive(args):
    cfg, cli = _target(args)
    if not cli.receiver and not cli.delivery:
        blocked("receiver_not_configured")
    claude_code.Replies(cli.replies).check()
    if cli.delivery:
        delivery.serve(cli, cfg.stateDir)
    else:
        receiver.serve(cli)
    return {"status": "ok", "reason": "receiver_stopped"}


def runner_kit(args):
    folder, url = Path(args[0]).absolute(), urllib.parse.urlsplit(args[1])
    if not (url.scheme == "https" and url.hostname or url.scheme == "http" and url.hostname == "127.0.0.1") \
            or url.username or url.query or url.fragment or url.path not in ("", "/") or '"' in args[1]:
        blocked("url_invalid")
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        blocked("folder_exists")
    source = Path(__file__).with_name("runner_hook.py").read_text()
    source = source.replace("@FLEET_RECEIVER_URL@", f"{url.scheme}://{url.netloc}{receiver.PATH}")
    for name in ("claude/hooks/fleet-session", "runner-hooks/post-session"):
        path = folder / name
        path.parent.mkdir(mode=0o700, parents=True)
        path.write_text(source)
        path.chmod(0o500)
    hook = {"type": "command", "command": '"$CLAUDE_CONFIG_DIR/hooks/fleet-session"'}
    settings = {"hooks": {name: [{"hooks": [{**hook, "timeout": seconds}]}] for name, seconds in HOOKS.items()}}
    (folder / "claude/settings.json").write_text(json.dumps(settings, indent=2) + "\n")
    return {"status": "ok", "reason": "kit_written"}


def _machine(args):
    if not NAME.fullmatch(args[0]) or not args[1].isascii() or not args[1].isdigit() or not int(args[1]):
        failed("invalid_request")
    return args[0], args[1]


def hand_over(args, *, emitter=None):
    name, number = _machine(args)
    return handoff.prepare(config.load(), args[3] if len(args) > 3 else "", name, int(number), args[2], emitter=emitter)


def adopt(args):
    name, number = _machine(args)
    return handoff.adopt(config.load(), name, int(number), *args[2:])


def reply(args):
    name, number = _machine(args)
    return handoff.reply(config.load(), name, int(number), sys.stdin.read(1 << 20))


def evidence(args):
    name, number = _machine(args)
    cfg = config.load()
    if not (cfg.stateDir / "machines" / f"{name}.json").exists():
        failed("not_found")
    with journal.machine(cfg.stateDir, name) as m:
        gen = m.generation(int(number))
        if not gen or not gen.get("externalId"):
            failed("not_found")
        cli = cfg.target(gen["target"]).cli
        if cli is None:
            blocked("cli_target_required")
        ui = claude_code.Remote(cli, cfg.stateDir)
        ui.session = gen["session"]
        ui.replies.check()
        stopped = any(op.get("stopped") for op in gen["ops"].values())
        machine = {}
        if ui.hosting:
            try:
                ui.hosting.released(gen["session"], ui.replies.machines(gen["session"]))
                machine = {"machine": "released"}
            except Stop as stop:
                machine = {"machine": stop.reason}
        # The archive and the end of any billing are never visible from here.
        return {"status": "ok", "externalId": gen["externalId"],
                "t3": "stopped" if stopped else "unproven" if "port" in gen else "not_started",
                "session": ui.state() or "unknown", "archive": "archived" if gen.get("archived") else "unproven", **machine}


def _hosting(args):
    cfg, cli = _target(args)
    if not cli.machines:
        blocked("machines_not_configured")
    return cfg, hosting.Hosting(cli, cfg.stateDir)


def orchestrator_kit(args):
    _hosting(args[1:])
    folder, target = Path(args[0]).absolute(), args[1] if len(args) > 1 else "default"
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        blocked("folder_exists")
    path = folder / "spawn-runner"
    tool = Path(__file__).resolve().parents[1] / "fleet-anthropic-cli"
    path.write_text(f"#!/bin/sh\nexec {shlex.quote(str(tool))} machine-spawn {shlex.quote(target)}\n")
    path.chmod(0o500)
    return {"status": "ok", "reason": "kit_written"}


def machines(args):
    _, host = _hosting(args)
    found = host.summary()
    # A session that was closed must not have a container, and this host must know all of them.
    clean = all(m["state"] == "running" for m in found)
    return {"status": "ok" if clean else "blocked", "machines": found}


def cancel(args):
    if hosting.NAME.fullmatch(args[0]):
        _, host = _hosting(args[1:])
        known = host.read()["machines"].get(args[0])
        if not known:
            failed("not_found")
        session = known["session"]
    else:
        if not NAME.fullmatch(args[0]) or len(args) != 2 or not args[1].isascii() or not args[1].isdigit():
            failed("invalid_request")
        cfg = config.load()
        gen = journal.peek(cfg.stateDir, args[0], args[1])
        if not gen or not gen.get("session"):
            failed("not_found")
        _, host = _hosting([gen["target"]])
        session = gen["session"]
    host.retire(session)
    return {"status": "ok", "reason": "machine_removed", "externalId": hosting.external(session)}


def spawn(args):
    """Exit codes of the orchestrator: 0 started, 1 offer it again, 2 never. Only a code goes to stderr,
    because the orchestrator forwards the end of it to Anthropic."""
    try:
        _hosting(args)[1].spawn(os.environ)
    except Stop as stop:
        print(stop.reason, file=sys.stderr)
        return 2 if stop.status == "failed" else 1
    except Exception:
        print("internal_error", file=sys.stderr)
        return 1
    return 0


COMMANDS = {"session-project": (session_project, 0, 0), "session-evidence": (session_evidence, 0, 0), "session-request": (session_request, 0, 0), "session-send": (session_send, 0, 0), "session-copy": (session_copy, 0, 0), "check": (check, 0, 1), "receive": (receive, 0, 1), "runner-kit": (runner_kit, 2, 2),
            "evidence": (evidence, 2, 2), "handoff": (hand_over, 3, 4),
            "adopt": (adopt, 2, 3), "reply": (reply, 2, 2), "orchestrator-kit": (orchestrator_kit, 1, 2),
            "machines": (machines, 0, 1), "cancel": (cancel, 1, 2)}


def run(args):
    if args[0] == "eligibility":
        from . import eligibility
        code, result = eligibility.run(args[1:])
        print(json.dumps(result, separators=(",", ":")))
        return code
    if args[0] == "cloud-check":
        from . import check_auto
        return check_auto.main(args[1:])
    if args[0] == "cloud":
        from . import cloud_machines
        return cloud_machines.main(args[1:])
    if args[0] == "machine-spawn" and len(args) == 2:
        return spawn(args[1:])
    command, low, high = COMMANDS.get(args[0], (None, 0, 0))
    if command is None or not low <= len(args) - 1 <= high:
        print(__doc__.strip(), file=sys.stderr)
        return os.EX_USAGE
    try:
        out = command(args[1:])
    except Stop as stop:
        out = {"status": stop.status, "reason": stop.reason}
    print(json.dumps({"version": 1, **out}))
    return 0 if out["status"] == "ok" else 1
