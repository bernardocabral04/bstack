#!/usr/bin/env python3
"""Print the SHA-256 of a Bun project for the operator to approve. Reads only. See docs/cloud-bun.md.

    python3 -B scripts/rc34_bun.py /absolute/path/to/project
"""

from pathlib import Path
import os
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters/anthropic"))

from fleet_anthropic import project  # noqa: E402


def main(argv):
    if len(argv) != 1:
        print("usage: rc34_bun.py PATH", file=sys.stderr)
        return 2
    try:
        print(project.load(os.path.abspath(argv[0])).digest)
    except project.Refused as refused:
        print(f"{refused.reason} {refused.where!r}" if refused.where else refused.reason, file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
