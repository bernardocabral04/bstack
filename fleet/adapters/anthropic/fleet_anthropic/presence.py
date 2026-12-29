"""Short-lived checks of one verified T3 through the operator's delivery receiver.

The CLI and receiver are separate processes. The CLI owns the machine lock
and publishes one challenge. The receiver can only answer that challenge,
using the signed result of a fresh service check in the guest.
"""

import asyncio
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time

from . import claude, journal, protocol

PATH = "/v1/presence"
LIFE = 900
WAIT = 12
VALIDITY = 55


def binding(cli):
    return journal.digest([cli.account, cli.organization, cli.delivery.url, cli.delivery.port, str(cli.replies)])


def key(gen, name, generation, probe):
    # Domain separate from one-shot result delivery. Never retain a copy
    # of the message's one-shot key or write the derived key to disk.
    scope = ["fleet-presence-v1", name, generation, gen["target"], gen["sessionHash"],
             gen["environmentId"], gen["bootId"], gen["port"], probe["marker"],
             probe["until"], probe["binding"]]
    return hmac.digest(bytes.fromhex(gen["seal"]), journal.digest(scope).encode(), "sha256")


def enroll(cli, gen, name, generation, marker):
    if not gen.get("seal") or not gen.get("bootId"):
        protocol.blocked("service_unverified")
    probe = dict(marker=marker, verified=False, until=int(time.time()) + LIFE, binding=binding(cli))
    guest = dict(name=name, generation=generation, until=probe["until"], url=cli.delivery.url + PATH,
                 key=key(gen, name, generation, probe).hex(), boot=gen["bootId"])
    return probe, guest


def current(cli, gen):
    probe = gen.get("serviceProbe", {})
    return (not gen.get("archived") and gen.get("seal") and probe.get("until", 0) > time.time()
            and probe.get("binding") == binding(cli)
            and gen["sessionHash"] == claude.session_hash(gen["session"])
            and gen["externalId"] == "ant-" + gen["sessionHash"][:32]
            and not any(op.get("action") == "destroy" for op in gen["ops"].values()))


def signature(secret, fields):
    body = json.dumps(fields, separators=(",", ":")).encode()
    return hmac.new(secret, b"fleet-presence-v1:" + body, hashlib.sha256).hexdigest()


def fields(gen, name, generation, challenge):
    return [name, generation, gen["serviceProbe"]["marker"], gen["sessionHash"],
            gen["bootId"], gen["environmentId"], challenge]


def ticket(state, name):
    return Path(state) / "presence" / (name + ".json")


def accept(cli, state, data):
    """Authenticated poll or answer. An unsolicited poll never creates evidence."""
    values, mac = json.loads(data)
    name, number, marker, sid, boot, eid, challenge = values
    if (not protocol.NAME.fullmatch(name) or type(number) is not int or not 1 <= number <= 1_000_000
            or not protocol.SHA256.fullmatch(mac) or challenge != "" and not protocol.SHA256.fullmatch(challenge)):
        raise ValueError()
    gen = journal.peek(state, name, number)
    if not gen or not current(cli, gen) or values != fields(gen, name, number, challenge):
        raise ValueError()
    secret = key(gen, name, number, gen["serviceProbe"])
    if not hmac.compare_digest(mac, signature(secret, values)):
        raise ValueError()
    try:
        # A late reply can only change its original inode, even if the
        # observer times out and a second observer publishes a new ticket.
        with ticket(state, name).open("r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            q = json.load(f)
            if (q["deadline"] > time.time() and q["marker"] == marker and
                    q["generation"] == number and not q.get("mac")):
                if not challenge:
                    return q["challenge"]
                if challenge == q["challenge"]:
                    f.seek(0)
                    json.dump(dict(q, mac=mac), f)
                    f.truncate()
    except FileNotFoundError:
        pass
    return ""


async def observe(cli, state, gen, req, *, verifying=False):
    probe = gen.get("serviceProbe", {})
    if not current(cli, gen) or not (verifying or probe["verified"]):
        protocol.blocked("observe_unavailable")
    if req.environmentId != gen["environmentId"] or req.port != gen["port"]:
        protocol.blocked("identity_mismatch")
    # Include the coordinator's request ID. A retry of that ID has a new
    # nonce too, so no successful observation can be replayed.
    nonce = journal.digest([req.requestId, secrets.token_hex(32)])
    secret = key(gen, req.name, req.generation, probe)
    expected = signature(secret, fields(gen, req.name, req.generation, nonce))
    start = time.time()
    deadline = time.monotonic() + WAIT
    expires = min(start + VALIDITY, probe["until"])
    path = ticket(state, req.name)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    journal._write(path, dict(challenge=nonce, marker=probe["marker"],
                              generation=req.generation, deadline=min(start + WAIT, expires)))
    try:
        while time.monotonic() < deadline:
            with path.open() as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                q = json.load(f)
            if q["challenge"] != nonce or not start <= time.time() < q["deadline"]:
                break
            if hmac.compare_digest(q.get("mac", ""), expected):
                result = protocol.response("ok", "verified", verified=True, externalId=gen["externalId"],
                                           environmentId=gen["environmentId"], bootId=gen["bootId"])
                return dict(result, probeId=req.requestId, expiresAt=datetime.fromtimestamp(
                    expires, timezone.utc).isoformat())
            await asyncio.sleep(.05)
    finally:
        path.unlink(missing_ok=True)
    protocol.blocked("observe_unavailable")
