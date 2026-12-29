"""Replica transport for Protection.Next.Path: forwards `fleet replica-io` to the bound guest only.

Fleet runs this with HOME and PATH=/usr/bin:/bin and kills it after min(25 s, failoverSeconds).
The request bytes are forwarded unchanged. The guest's fleet binary decides and answers.
"""

import time

from . import channel, provision
from .common import Stop, require, strict_json
from .receipts import Journal

LIMIT = (16 << 20) + 1024


def handle(cfg, raw, clock=time.monotonic):
    require(len(raw) <= LIMIT, "failed", "invalid_request")
    try:
        q = strict_json(raw)
    except ValueError:
        raise Stop("failed", "invalid_request")
    require(isinstance(q, dict) and set(q) <= {"manager", "id", "failoverSeconds", "data"}
            and {"manager", "id", "failoverSeconds"} <= set(q), "failed", "invalid_request")
    plan = cfg.plan_for_pair(q["manager"], q["id"], q["failoverSeconds"])
    journal = Journal(cfg.state / "receipts", plan.scope())
    with journal.locked(exclusive=False, wait=5):
        rec = journal.load()
    stages = rec["stages"]
    create, configure = stages.get("create"), stages.get("configure")
    # No replica bytes leave this host before the guest has accepted the pair's template.
    require(create is not None and create.get("phase") == "bound" and configure is not None
            and configure.get("phase") == "done", "failed", "pair_not_configured")
    deadline = provision.Deadline(max(2, min(24, plan.seconds - 1)), clock)
    reply = provision.prove(cfg, plan, create, deadline, {"op": "replica", "payload": channel.b64(raw)}, 22)
    require(reply.get("ok") is True and type(reply.get("exit")) is int, "uncertain", "guest_reply_invalid")
    out = channel.unb64(reply.get("stdout", ""))
    require(len(out) <= 16 << 10, "uncertain", "guest_reply_invalid")
    return reply["exit"], out
