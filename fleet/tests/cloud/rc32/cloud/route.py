#!/usr/bin/env -S python3 -IB
"""One pinned Fleet probe through the private channel, no retry. Endpoint: [host, port, token]."""

import base64
import http.client
import json
import sys
from pathlib import Path


def main():
    root = Path(__file__).parent
    if not (root / "endpoint").is_file():
        return 3
    host, port, token = json.loads((root / "endpoint").read_bytes())
    data = {
        "args": sys.argv[1:],
        "body": base64.b64encode(sys.stdin.buffer.read(131073)).decode(),
    }
    c = http.client.HTTPConnection(host, port, timeout=22)
    try:
        c.request(
            "POST", "/probe", json.dumps(data), {"Authorization": "Bearer " + token}
        )
        with c.getresponse() as r:
            if r.status != 200:
                return 3
            sys.stdout.buffer.write(r.read(300000))
            return 0
    finally:
        c.close()


if __name__ == "__main__":
    sys.exit(main())
