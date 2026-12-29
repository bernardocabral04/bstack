"""stdin: one JSON request. stdout: one JSON response. Exit 0 whenever a response was written.

With arguments it is the operator's tool instead: see commands.py."""

import asyncio
import json
import os
import signal
import sys

from . import config
from .actions import Adapter
from .protocol import Stop, parse_request, response


def handle(data, *, environ=None, home=None, adapter_factory=Adapter):
    try:
        if len(data) <= 65536:
            try:
                raw = json.loads(data)
            except ValueError:
                raw = None
            if isinstance(raw, dict) and raw.get("action") in ("submit", "status", "logs"):
                from .work import compute
                cfg = config.load(environ=environ, home=home)
                return asyncio.run(compute(adapter_factory(cfg), raw))
        request = parse_request(data)
        cfg = config.load(environ=environ, home=home)
    except Stop as stop:
        return response(stop.status, stop.reason)
    except Exception:
        return response("failed", "internal_error")
    return asyncio.run(adapter_factory(cfg).run(request))


def main():
    os.umask(0o077)
    if len(sys.argv) > 1:
        from .commands import run
        return run(sys.argv[1:])
    # A coordinator timeout still gets a response. The outcome of an interrupted action is unknown.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    out = sys.stdout
    # Nothing but the response may reach stdout. Diagnostics are not written anywhere.
    sys.stdout = sys.stderr
    try:
        result = handle(sys.stdin.buffer.read(1 << 20))
    except BaseException:
        result = response("uncertain", "interrupted")
    out.write(json.dumps(result, separators=(",", ":")) + "\n")
    out.flush()
    return 0
