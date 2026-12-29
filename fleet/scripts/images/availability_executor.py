#!/usr/bin/env -S python3 -IB
"""Fleet availability executor for a private Codex image. Built by with_availability.py.

  fleet-availability version                    policy and digest of this file
  fleet-availability check                      try the tools of this machine. No network, nothing is kept
  fleet-availability start NAME N SECONDS       run one reserved generation. Its one-use proof comes on stdin

The image fixes the relays, the operator's public key and the guest program, so a launch can only
reach the approved destinations. The file holds no secret and nothing here starts by itself:
Codex Cloud documents no way to run a program in a new task without a turn.
See tests/cloud/rc64/openai/README.md.
"""

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import types
from pathlib import Path

# with_availability.py replaces both lines. GUEST is scripts/availability/guest.py, unchanged.
POLICY = None
GUEST = None

HEX = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


class Refused(Exception):
    pass


def need(ok, code):
    if not ok:
        raise Refused(code)


def load():
    need(POLICY and GUEST, "not_built")
    need(hashlib.sha256(GUEST.encode()).hexdigest() == POLICY["guest"], "executor_mismatch")
    guest = types.ModuleType("fleet_availability_guest")
    exec(compile(GUEST, "guest.py", "exec"), guest.__dict__)
    return guest


def launch(name, generation, seconds, proof):
    return {"version": 1, "name": name, "generation": generation, "seconds": seconds, "proof": proof,
            **{k: POLICY[k] for k in ("provider", "relays", "public")}}


def check(guest):
    """The real enrolment and Git job, in a folder that is then removed. Nobody can open this key."""
    with tempfile.TemporaryDirectory(prefix="fleet-availability-check-") as d:
        state = guest.enroll(launch("image-check", 1, 60, os.urandom(32).hex()), Path(d, "home"))
        me = json.loads((state / "identity.json").read_bytes())
        reply = guest.answer(state, {
            "trial": "0" * 16, "index": 0, "challenge": os.urandom(16).hex(),
            "workers": [{k: me[k] for k in guest.IDENTITY}], "expiresAt": (time.time() + 60) * 1000})
    need(reply["status"] == "done", "check_failed")
    print("FLEET_AVAILABILITY ready", POLICY["image"], flush=True)


def start(guest, name, number, seconds, proof):
    need(NAME.fullmatch(name) and re.fullmatch("[1-9][0-9]{0,5}", number) and HEX.fullmatch(proof), "launch_invalid")
    need(re.fullmatch("[1-9][0-9]{0,5}", seconds) and int(seconds) <= guest.LIMIT, "launch_invalid")
    # Publishing an environment copies its files. A key made in another machine must not run again in this one.
    limit = Path.home() / ".fleet-availability" / f"{name}-g{number}" / "limit.json"
    if os.path.lexists(limit):
        need(json.loads(limit.read_bytes())["boot"] == guest.boot(), "boot_changed")
    # From here on it is the reviewed program: enrol, say so, leave the turn and poll.
    document = json.dumps(launch(name, int(number), int(seconds), proof)).encode()
    sys.stdin = io.TextIOWrapper(io.BytesIO(document))
    guest.main(["enroll"])


def main(args):
    os.umask(0o077)
    try:
        if args in ([], ["autostart"]):
            raise Refused("autostart_unsupported")
        guest = load()
        if args == ["version"]:
            print(json.dumps({**POLICY, "executor": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}, sort_keys=True))
        elif args == ["check"]:
            check(guest)
        elif len(args) == 4 and args[0] == "start":
            start(guest, *args[1:], sys.stdin.read(128).strip())
        else:
            raise Refused("arguments")
        return 0
    except Refused as e:
        code = str(e)
    except Exception:  # never print a traceback: it can hold launch data
        code = "failed"
    print("FLEET_AVAILABILITY denied", code)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
