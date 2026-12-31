"""Offline cross-process CLI test. Only the two browser interfaces are synthetic."""

import asyncio
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "adapters" / x / "tests") for x in ("anthropic", "openai")]

import test_adapter as codex
from support import TARGET, load
from test_actions import LIMITS, Adapter, Clock, FakeClaude, parse_request

RELAY = """#!/usr/bin/env python3
import socket, sys
with socket.socket(socket.AF_UNIX) as s:
    s.connect("test.sock")
    s.sendall(sys.stdin.buffer.read())
    s.shutdown(socket.SHUT_WR)
    sys.stdout.buffer.write(s.makefile("rb").read())
"""


def exercise(home):
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
    config = home / ".config/fleet"
    config.mkdir(parents=True)
    (config / "anthropic.json").write_text(
        json.dumps({"version": 1, "targets": {"default": TARGET}})
    )
    web, chrome = FakeClaude(), codex.FakeChrome()
    journal = codex.Journal(home / "openai")
    openai = codex.Adapter(
        load_config=lambda: codex.config.validate(codex.CONFIG),
        journal=journal,
        browser=chrome.browser,
        log=lambda *args: None,
    )

    class Driver(socketserver.StreamRequestHandler):
        def handle(self):
            raw = self.rfile.read()
            if json.loads(raw)["provider"] == "anthropic":
                clock = Clock()
                adapter = Adapter(
                    load(home),
                    browser=web.factory,
                    ready=lambda cfg: None,
                    sleep=clock.sleep,
                    clock=clock,
                    limits=LIMITS,
                )
                out = json.dumps(asyncio.run(adapter.run(parse_request(raw))))
            else:
                out = codex.main(raw, openai)
                if json.loads(raw)["action"] == "create":
                    rec = journal.get(json.loads(raw)["requestId"])
                    startup = " startup=100,200" if rec.get("startupProbe") else ""
                    chrome.result = f"FLEET_PREP {rec['nonce']} {codex.BOOT} 1000 t3=1 env={codex.ENV_ID} tools=git:1{startup}"
            self.wfile.write(out.encode())

    def cli(*args, expected=0):
        proc = subprocess.run(
            [(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "bin/fleet"), *args, "--json"],
            env=env,
            cwd=home,
            timeout=25,
            check=False,
            capture_output=True,
        )
        doc = json.loads(proc.stdout)
        if proc.returncode != expected:
            raise RuntimeError((doc["command"], doc["status"], doc["reasons"]))
        return doc["data"]

    relay = home / "relay"
    relay.write_text(RELAY)
    relay.chmod(0o700)
    pilot = home / "pilot.yaml"
    pilot.write_text((ROOT / "examples/pilot.yaml").read_text() +
                     "\n  recovery:\n    extends: pilot\n    lifecycle: {autoRecover: true}\n")
    providers = {"anthropic": "recovery", "openai": "openai-task"}
    driver = {
        "path": str(relay),
        "sha256": cli("adapter", "digest", relay),
        "mode": "automatic",
        "costCents": 0,
        "limit": 1,
        "supports": ["tool:git", "t3", "recover"],
    }
    policy = {
        "version": 1,
        "budgetCents": 0,
        "providers": dict.fromkeys(providers, driver),
        "profiles": {
            p: cli("profile", "show", p, "--file", pilot)["digest"]
            for p in providers.values()
        },
    }
    (config / "policy.json").write_text(json.dumps(policy))
    with socketserver.UnixStreamServer(str(home / "test.sock"), Driver) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for name, profile in providers.items():
                request = [
                    "create",
                    name,
                    "--name",
                    name,
                    "--request-id",
                    name,
                    "--file",
                    pilot,
                    "--profile",
                    profile,
                ]
                op = cli(*request)
                assert op["status"] == "completed" and cli(*request) == op
                m = cli("inspect", name, "--managed")
                if name == "anthropic":
                    assert m["phase"] == "ready" and web.sends == 3
                    (session,) = web.sessions.values()
                    session.vm.serving = False
                    cli("recover", name, "--request-id", "repair")
                    assert session.vm.serving
                    session.vm.boot = "11111111-2222-3333-4444-555555555555"
                    session.vm.serving = False
                    before = web.sends
                    wake = ["wake", name, "--request-id", "wake-after-reboot"]
                    result = cli(*wake)
                    assert result["status"] == "completed" and result["bootChanged"]
                    assert result["steps"] == ["wake", "recover", "verify", "mesh"]
                    assert cli(*wake) == result and web.sends == before + 3
                    current = cli("inspect", name, "--managed")
                    assert current["phase"] == "ready" and current["bootId"] == session.vm.boot
                    assert current["environmentId"] == m["environmentId"] and session.vm.serving
                    print("PASS offline anthropic wake, recover, verify, replay")
                else:
                    assert m["phase"] == "task_verified" and chrome.sent == 1
                retire = "retire-" + name
                result = cli(
                    "destroy",
                    name,
                    "--generation",
                    "1",
                    "--request-id",
                    retire,
                    expected=3,
                )
                assert result["stage"] == "cleanup_pending"
                cli(
                    "operation",
                    "confirm-release",
                    retire,
                    "--generation",
                    "1",
                    "--external-id",
                    m["externalId"],
                )
                print(
                    "PASS offline",
                    name,
                    "create, bootstrap, verify, replay, retirement",
                )
            assert session.archived and not session.vm.serving
            assert not cli("list", "--managed")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp).resolve())
