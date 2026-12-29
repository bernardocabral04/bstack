"""Synthetic stand-in for the T3 v0.1.16 CLI subcommands that fleet-mesh calls.

State lives in world.json next to each environment's --base-dir. Only for offline tests.
"""

import datetime as dt
import fcntl
import json
import secrets
import sys
from pathlib import Path


def fail(msg="error"):
    print(msg, file=sys.stderr)
    sys.exit(1)


def main(argv):
    if "--base-dir" not in argv:
        fail("missing base dir")
    i = argv.index("--base-dir")
    base = Path(argv[i + 1])
    args = argv[:i] + argv[i + 2:]
    world_path = base.parent / "world.json"
    with open(world_path.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        world = json.loads(world_path.read_text())
        me = next(eid for eid, e in world["envs"].items() if e["baseDir"] == str(base))
        try:
            out = run(world, me, args)
        finally:
            world_path.write_text(json.dumps(world))
    if out is not None:
        print(out)


def run(world, me, args):
    env = world["envs"][me]
    if not env["online"]:
        fail("connection refused")
    match args:
        case ["environment", "list", "--json"]:
            return json.dumps(env["links"])
        case ["auth", "session", "list", "--json"]:
            if world.get("sessionListDown"):
                # One-shot fault: the answer after a link is lost, as on a dropped connection.
                world["sessionListDown"] -= 1
                fail("connection reset")
            return json.dumps([{"sessionId": s["sessionId"], "role": "client"} for s in env["sessions"]])
        case ["auth", "pairing", "create", "--ttl", _, "--label", _, "--json"]:
            pairing = {"id": "pair-" + secrets.token_hex(4), "credential": "PAIR-SECRET-" + secrets.token_hex(8)}
            env["pairings"].append(pairing)
            return json.dumps(pairing)
        case ["auth", "pairing", "revoke", pid]:
            env["pairings"] = [p for p in env["pairings"] if p["id"] != pid]
            return "revoked"
        case ["auth", "session", "revoke", sid]:
            env["sessions"] = [s for s in env["sessions"] if s["sessionId"] != sid]
            return "revoked"
        case ["environment", "link", "--from", "-", "--access", access]:
            url, code = sys.stdin.readline().split()
            dst_id, dst = next(((k, e) for k, e in world["envs"].items() if e.get("url") == url), (None, None))
            if dst is None or not dst["online"]:
                fail("unreachable")
            if any(link["environmentId"] == dst_id for link in env["links"]):
                return "already linked"
            if world.get("breakLink") or code not in [p["credential"] for p in dst["pairings"]]:
                fail("pairing rejected")
            dst["pairings"] = [p for p in dst["pairings"] if p["credential"] != code]
            sid = "sess-" + secrets.token_hex(6)
            dst["sessions"].append({"sessionId": sid, "client": me})
            expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=world.get("linkDays", 30))
            env["links"].append({"environmentId": dst_id, "status": "reachable", "access": access,
                                 "expiresAt": expires.isoformat().replace("+00:00", "Z")})
            if world.pop("dropAfterLink", False):
                world["sessionListDown"] = 1
            return "linked"
        case ["environment", "unlink", eid]:
            if world.get("unlinkIgnored"):
                return "Unlinked here."
            env["links"] = [link for link in env["links"] if link["environmentId"] != eid]
            dst = world["envs"].get(eid)
            if dst and dst["online"] and not world.get("unlinkKeepsSession"):
                dst["sessions"] = [s for s in dst["sessions"] if s.get("client") != me]
                return "Unlinked; ended its session there."
            return "Unlinked here."
        case ["project", "remove", pid, "--force"]:
            if pid not in env["projects"]:
                fail("no project")
            del env["projects"][pid]
            return "removed"
    fail("unsupported " + " ".join(args))


if __name__ == "__main__":
    main(sys.argv[1:])
