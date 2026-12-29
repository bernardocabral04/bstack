#!/usr/bin/env python3
"""Exercise the hybrid adapter across processes with a scripted activity panel."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

root = Path("@REPO@") / "adapters/openai"
sys.path[:0] = [str(root / "tests"), str(root)]
from test_toolproof import Activity
from fleet_openai.adapter import Adapter, main

home = Path.home()
directory = home / "bin"
archive = directory / "archive.jsonl"


def calls():
    return [json.loads(row) for row in (directory / "calls.jsonl").read_text().splitlines()]


ui = Activity(SimpleNamespace(bin=directory, calls=calls))
ui.archived = archive.exists()
if (home / "mismatch").exists():
    ui.change = lambda page: page.replace("]: Success", "]: Failed")
result = main(sys.stdin.buffer.read(), Adapter(browser=ui.browser, log=lambda *args: None))
if ui.archive_count:
    with archive.open("a") as out:
        out.write('{}\n' * ui.archive_count)
print(result)
