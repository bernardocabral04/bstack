import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet_anthropic import config  # noqa: E402

TARGET = {"operatorAccount": "Bernardo", "environment": "Fleet Test", "model": "Haiku 5.5"}


def make_home(extra=None, mode=0o600):
    home = Path(tempfile.mkdtemp(prefix="fleet-anthropic-")).resolve()
    folder = home / ".config/fleet"
    folder.mkdir(parents=True)
    data = {"version": 1, "targets": {"default": TARGET}, **(extra or {})}
    path = folder / "anthropic.json"
    path.write_text(json.dumps(data))
    os.chmod(path, mode)
    return home


def load(home):
    return config.load(environ={}, home=home)


def request(action, **fields):
    base = {"version": 1, "action": action, "requestId": "req-" + action, "name": "lab-1",
            "generation": 1, "provider": "anthropic", "target": "", "externalId": "",
            "environmentId": "", "profile": {"tools": {"git": "required"}, "agents": {"claude": "optional"},
                                             "server": "required"}, "port": 0}
    base.update(fields)
    return json.dumps(base).encode()
