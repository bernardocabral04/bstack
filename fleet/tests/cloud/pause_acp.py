"""Hold the first ACP handoff after N characters until the T3 pipe closes."""

import os
import select
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "adapters/inference"))
import fleet_acp

length, fleet, data, name, generation = sys.argv[1:]
data = Path(data)
send = fleet_acp.emit


def pause(**obj):
    if obj.get("method") == "session/update" and not (data / "paused").exists():
        (data / "paused").touch(exist_ok=False)
        content = obj["params"]["update"]["content"]
        content["text"] = content["text"][: int(length)]
        send(**obj)
        select.select([sys.stdin], [], [], 30)
        raise SystemExit(0)
    send(**obj)


fleet_acp.emit = pause
fleet_acp.serve(
    SimpleNamespace(
        parent=os.getppid(), fleet=fleet, data=data, name=name, generation=generation
    )
)
