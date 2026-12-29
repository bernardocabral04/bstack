#!/usr/bin/env python3
"""Reference probe. Carries challenges through a private folder and reads the replies.

  spool_probe.py SPOOL PROVIDER    one JSON request on stdin, one JSON reply on stdout

Whatever moves SPOOL/requests into the VM and SPOOL/replies back is the channel under
test. This file opens no connection, starts no session and never judges a receipt.
SPOOL/channel.json is optional and written by the channel: transport, http,
lifecycle and usage, with "at" in Unix seconds.
"""

import contextlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

STALE = 180


def put(path, value):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f)
            f.flush()
            os.fsync(f.fileno())
        with contextlib.suppress(FileExistsError):
            os.link(tmp, path)
    finally:
        os.unlink(tmp)


def main(spool, provider):
    os.umask(0o077)
    q = json.load(sys.stdin)
    if q["action"] == "describe":
        effects = {"createsSessions": False, "schedules": False, "turnsPerSlot": 0}
        return {"version": 1, "provider": provider, "effects": effects}
    spool = Path(spool)
    deadline = time.monotonic() + q["deadline"]
    workers = q["workers"]
    request = spool / "requests" / f"{q['trial']}-{q['index']}.json"
    put(
        request,
        {
            **{k: q[k] for k in ("trial", "index", "challenge", "workers")},
            "expiresAt": (time.time() + q["deadline"]) * 1000,
        },
    )

    folder = spool / "replies"
    expected = [folder / f"{request.stem}-{w['name']}-g{w['generation']}.json" for w in workers]

    def replies(index):
        # Includes a generation that was replaced after answering.
        files = folder.glob(f"{q['trial']}-{index}-*.json")
        return [json.loads(f.read_bytes()) for f in files]

    try:
        while not all(f.exists() for f in expected) and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        with contextlib.suppress(FileNotFoundError):
            request.unlink()
    got = replies(q["index"])
    for old in q["lookup"]:
        got += replies(old["index"])
    out = {
        "version": 1,
        "transport": "ok" if got else "unknown",
        "http": None,
        "receipts": [r["receipt"] for r in got if "receipt" in r],
        "notes": sorted({r["status"] for r in got} - {"done", "known"}),
        "lifecycle": [],
        "usage": None,
    }
    channel = spool / "channel.json"
    if channel.exists():
        doc = json.loads(channel.read_bytes())
        if doc.get("usage") is not None:
            out["usage"] = doc["usage"]
        if time.time() - doc["at"] < STALE:
            out.update({k: doc[k] for k in ("transport", "http", "lifecycle") if k in doc})
    return out


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:])))
