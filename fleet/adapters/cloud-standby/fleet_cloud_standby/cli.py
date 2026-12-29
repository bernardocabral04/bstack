"""Roles behind the three pinned entries. Fleet discards stderr; the journal keeps the reasons."""

import json
import sys

from . import config, guest, provision, transport, wire
from .common import Stop


def _fail(e):
    sys.stderr.write("cloud-standby: %s %s\n" % (e.status, e.reason))
    return 5 if e.status == "uncertain" else 3


def main(role, args):
    try:
        if role == "provision":
            if args == ["--check"]:
                print(json.dumps(config.check()))
                return 0
            if args:
                return 2
            raw = sys.stdin.buffer.read(wire.MAX_INPUT + 1)
            out = provision.handle(config.Config(), raw)
            sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
            return 0
        if role == "copy":
            if args:
                return 2
            raw = sys.stdin.buffer.read(transport.LIMIT + 1)
            code, out = transport.handle(config.Config(), raw)
            sys.stdout.buffer.write(out)
            return 0 if code == 0 else 5
        if role == "guest":
            if args == ["--check"]:
                guest.GuestConfig()
                print(json.dumps({"version": 1, "status": "ok"}))
                return 0
            if args:
                return 2
            guest.main()
            return 0
    except Stop as e:
        return _fail(e)
    return 2
