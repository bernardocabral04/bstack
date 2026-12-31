#!/usr/bin/env -S python3 -IBS
"""Disposable launcher for coordinator tests. Copy it into an empty test HOME."""
import os
from pathlib import Path
import sys

ROOT = Path("@REPO@") / "adapters/openai"
RELEASE = None
SOURCE = (Path(RELEASE) / "adapters/openai" if RELEASE else ROOT).resolve(strict=True)
HOME = Path.home()
if (len(sys.argv) != 1 or not ROOT.is_absolute() or HOME.resolve() != HOME
        or Path(__file__).resolve().parent != HOME or (HOME / ".codex").exists()):
    raise SystemExit(64)

os.umask(0o077)
os.environ.clear()
os.environ.update(HOME=str(HOME), PATH="/usr/bin:/bin", LANG="C.UTF-8", FLEET_CLI_ONLY="1")
sys.path[:0] = [str(SOURCE), str(ROOT / "tests")]
import fleet_openai  # noqa: E402
if Path(fleet_openai.__file__).resolve().parent.parent != SOURCE:
    raise SystemExit(65)

from test_adapter import Adapter, FakeEmitter, config, main  # noqa: E402


def fixture():
    cfg = config.load(HOME / ".config/fleet/openai.json")
    client = cfg["codex"]
    if (client.get("home") or set(cfg["targets"]) != {"cloud"}
            or client["path"] != str(HOME / "bin/codex")):
        raise SystemExit(65)
    FakeEmitter.client(client)
    return cfg


def no_browser(_):
    raise AssertionError("a simulated CLI must never open Chrome")


adapter = Adapter(load_config=fixture, browser=no_browser, log=lambda *_: None)
sys.stdout.write(main(sys.stdin.buffer.read(65 * 1024), adapter) + "\n")
