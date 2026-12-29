"""One OpenAI launch for RC61, on one trusted observer. No automatic resend.

  dispatch.py review|status FOLDER       spend nothing and contact no relay
  dispatch.py send FOLDER [--wait S]     one turn, then follow its start
  dispatch.py startup FOLDER [--wait S]  follow that start again, without a turn

Code 0 after `send` or `startup` means signed work. A finished turn alone never does.
See tests/cloud/rc64/startup/README.md.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT / "scripts/clients"), str(ROOT / "adapters/openai")]
import lab
import window
import installed
from window import av
from fleet_openai import cloudcli, config
from fleet_openai.protocol import Outcome
from destinations import Destinations

NAME = "rc61-openai"
HOURS = 1.5
ENROLMENT_SECONDS = 900
STOP_MARGIN_SECONDS = 600
WINDOW_SECONDS = 3600 + 300  # the hour, and the time to check and start it
STATE = lab.HOME / ".local/state/fleet/rc61-openai"
need = av.need
sha = av.observer.sha


def binding(folder, reserved=False):
    """Bind the operator's review to one private target, two destinations and the executable."""
    state = window.plan(folder, "openai")["state"]
    need(state == ("reconcile_only" if reserved else "no_launch"), "reconcile_only")
    need((folder / "launches").is_dir(), "channel_not_initialized")
    av.private(folder / "launches")
    cfg = config.load(av.private(lab.FILES["openai"]))
    target = cfg["targets"][cfg["defaultTarget"]]
    codex = cfg["codex"]
    need(codex == {"home": str(lab.FOLDERS["openai"]), "path": str(lab.client("openai")),
                   "version": lab.VERSIONS["openai"]} and target["client"].get("user")
         and not target["firstTask"] and not target["recoverTurn"] and target["turnLimit"] == lab.WINDOW_LIMIT,
         "dedicated_client_required")
    refs = cloudcli.references(target["client"], target["environment"])
    files = [lab.FILES["openai"], lab.client("openai"), folder / "channel.json", folder.parent / "destinations.json",
             folder / "key.pem", av.HERE / "guest.py"]
    av.private(folder / "key.pem")
    av.private(folder.parent / "destinations.json")
    pins = {str(f): sha(f) for f in files}
    target["availabilityExecutor"] = installed.selection(folder, target["cli"], pins)
    digest = hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()
    return {**refs, "digest": digest}, codex, target


def check_client(review):
    current = lab.plan("openai")
    need(current["reason"] == "ready_for_window" and current["turns"] == 1
         and current["budget"]["reason"] == "included_allowance"
         and current["budget"].get("autoPurchase") == "off"
         and all(current[k] == review[k] for k in ("accountRef", "projectRef")), "client_mismatch")


def check_lifetime(pair, op):
    """A Worker can pass a short poll but expire before the end of the observation."""
    external = [url for url, destination in pair.all.items() if "external" in destination]
    if not external:
        return
    status = op.everywhere("status", {})
    minimum = time.time() + ENROLMENT_SECONDS + HOURS * 3600 + STOP_MARGIN_SECONDS
    for url in external:
        item = status.get(url) or {}
        until = item.get("until")
        need(item.get("mode") == "active" and item.get("origin") == url
             and type(until) in (int, float) and math.isfinite(until) and until >= minimum,
             "destination_lifetime_unproven")


def message(op, executor=None):
    """Reserve before sending. Only send an exact rendering of our own fresh reservation."""
    ticket = op.prepare(NAME, "1", wait=ENROLMENT_SECONDS, hours=HOURS)
    need(ticket["fresh"] is True and ticket["uncertain"] is False
         and ticket["relays"] == dict.fromkeys(op.c["relays"], "expected"), "ticket_unconfirmed")
    path, ident = op.launch(NAME, "1")
    _, record = av.private_json(path / "launch.json", "reservation_invalid")
    need(record["hours"] == HOURS and all(record[k] == v for k, v in ident.items())
         and av.relay_operator.HEX.fullmatch(record["proof"]), "reservation_invalid")
    script = op.launch_text(ident, record["proof"], HOURS)
    need(av.private(path / "launch.sh").read_bytes() == script.encode(), "script_changed")
    if executor:
        return installed.image.start_message(executor, record, op)
    return ("Run the following shell script once in the private cloud environment. Wait for it to exit. "
            "Do not repeat, modify or print the script, inspect files or perform any other work. "
            "Report only the exit status.\n\n```sh\n" + script + "```\n")


def validate_review(folder, review):
    _, proof = av.private_json(folder / "review.json", "review_required")
    stamp = proof.get("checkedAt")
    expected = {
        **review, "checkedAt": stamp, "autoPurchaseDisabled": True, "includedOnly": True,
        "privateEnvironmentConfirmed": True, "maxTurns": 1, "maxCostCents": 0}
    need(type(stamp) is int and 0 <= time.time() - stamp <= 600 and proof.keys() == expected.keys()
         and all(type(proof[k]) is type(v) and proof[k] == v for k, v in expected.items()), "review_invalid")


def observer_ready():
    need(not av.host_blockers(), "observer_unavailable")
    trial = av.trial_of({"requestId": window.request_id("openai")})
    paths = (av.STATE / trial, av.STATE / "finished" / (trial + ".json"),
             av.STATE / "claims/openai-lab-openai.json")
    need(not any(os.path.lexists(p) for p in paths), "observer_already_used")


def startup_digest(folder):
    return av.startup_binding(folder / "launches" / (NAME + "-g1"))


def dispatch(action, folder):
    marker = STATE / "reservation.json"
    runs = cloudcli.Runs(STATE)
    need(STATE.resolve() == STATE, "unsafe_state")
    if STATE.exists():
        av.private(STATE)
    if os.path.lexists(marker):
        next_step = "startup" if (STATE / "startup-binding.json").is_file() else "reconcile"
        return {"state": "reconcile_only", "client": runs.read(NAME).state, "canSend": False, "next": next_step}
    if action == "status":
        return {"state": "no_local_reservation", "canSend": False}
    need(folder.name == "openai" and folder.is_absolute(), "wrong_channel")
    review, codex, target = binding(folder)
    if action == "review":
        check_client(review)
        return {**review, "state": "review_required", "canSend": False}
    need(action == "send", "unknown_action")
    validate_review(folder, review)
    observer_ready()
    pair = Destinations(folder.parent)
    op = av.relay_operator.Operator(folder)
    checked = pair.verify("openai")
    need(checked["ready"] is True and checked["publicPath"] == "proven" and checked["shared"] == [],
         "independent_https_unproven")
    check_lifetime(pair, op)
    check_client(review)
    need(binding(folder)[0] == review, "configuration_changed")
    validate_review(folder, review)
    observer_ready()
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    av.private(STATE)
    # Exclusive even if two invocations use different channels. A crash leaves this spent.
    av.write_new(marker, {**review, "at": time.time()})
    prompt = message(op, target["availabilityExecutor"])
    check_lifetime(pair, op)
    check_client(review)
    validate_review(folder, review)
    need(binding(folder, reserved=True)[0] == review, "configuration_changed")
    av.write_new(STATE / "startup-binding.json", {"digest": startup_digest(folder)})
    runs.launch(codex, cloudcli.create_args(target["environment"], target["client"]), prompt, NAME,
                target["turnLimit"], lambda: av.write_new(STATE / "attempt.json", {"at": time.time()}))
    return {"state": "await_enrolment", "canSend": False}


def turn():
    """What the client of this launch saw. The reviewed client drops the output of the commands, so
    `commandOutput: false` is normal and says nothing about the executor."""
    runs = cloudcli.Runs(STATE)
    try:
        run = runs.read(NAME)
        ended = max(0, time.time() - runs.events(NAME).stat().st_mtime) if run.state in av.ENDED else None
    except (Outcome, OSError):
        return {"state": "unreadable", "commandOutput": False, "endedAgo": None}
    return {"state": run.state, "commandOutput": bool(run.commands), "endedAgo": ended and round(ended)}


def startup(folder, wait):
    """Relays and the signed job decide. Whatever they say, this turn stays spent."""
    need(os.path.lexists(STATE / "reservation.json"), "no_local_reservation")
    av.private(STATE)
    _, saved = av.private_json(STATE / "startup-binding.json", "startup_binding_missing")
    need(saved == {"digest": startup_digest(folder)}, "startup_binding_changed")
    found = av.startup(folder, NAME, "1", wait, WINDOW_SECONDS, turn)
    state = "operational" if found["state"] == "operational" else "reconcile_only"
    return {"state": state, "canSend": False, "startup": found}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("review", "send", "startup", "status"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--wait", type=float, help="seconds, by default the life of the ticket after send and 0 in startup")
    args = parser.parse_args()
    # Use one checkout for both the lab's client check and the submission.
    lab.ADAPTERS = ROOT / "adapters"
    clean = lab.environ()
    os.environ.clear()
    os.environ.update(clean)
    try:
        wait = (ENROLMENT_SECONDS if args.action == "send" else 0) if args.wait is None else args.wait
        need(0 <= wait <= av.relay_operator.ENROLL, "request_invalid")  # before anything is spent
        if args.action == "startup":
            result = startup(args.folder, wait)
        else:
            result = dispatch(args.action, args.folder)
            if result["state"] == "await_enrolment":
                result = startup(args.folder, wait)
        print(json.dumps(result))
        return 5 if result["state"] == "reconcile_only" else 0
    except Exception as exc:
        # Remote errors, client logs, paths and the enrolment proof never appear on stdout.
        spent = os.path.lexists(STATE / "reservation.json")
        reason = "check_failed"
        if isinstance(exc, (av.Refused, Outcome)):
            reason = str(exc)
        elif isinstance(exc, lab.Stop):
            reason = exc.out["reason"]
        print(json.dumps({"state": "reconcile_only" if spent else "blocked", "reason": reason, "canSend": False}))
        return 5 if spent else 3


if __name__ == "__main__":
    sys.exit(main())
