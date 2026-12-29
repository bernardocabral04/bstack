"""Real, isolated T3 restart. The only model endpoint is a loopback fixture."""

import contextlib
import hashlib
import json
import os
import signal
import sqlite3
import subprocess as sp
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from smoke_host import ROOT, smoke

TEXT = "Texto de ensaio. Olá 🌿\n"
AGENT = ROOT / "adapters/inference/fleet_acp.py"
sys.path.insert(0, str(AGENT.parent))
from fleet_acp import snapshot


class CPA(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        assert (
            self.path == "/v1/responses"
            and self.headers["Authorization"] == "Bearer fixture"
        )
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "fixture" and body["stream"] and not body["store"]
        self.server.calls += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(kind, **extra):
            self.wfile.write(
                ("data: " + json.dumps(dict(type=kind, **extra)) + "\n\n").encode()
            )
            self.wfile.flush()

        event("response.output_text.delta", delta=TEXT[:7])
        self.server.active.set()
        if self.server.drop:
            self.server.release.wait(10)
            return
        assert self.server.release.wait(35)
        event("response.output_text.delta", delta=TEXT[7:])
        event(
            "response.completed",
            response={
                "id": "reply",
                "model": "fixture",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": TEXT}],
                    }
                ],
            },
        )


def lose_client(home, env, fleet, server, original):
    server.active.clear()
    server.release.clear()
    server.drop = True
    payload = json.dumps({**original, "runId": "fixture-client-loss"}).encode()
    cmd = [fleet, "inference", "start", "trial", "--generation", "1", "--json"]
    with sp.Popen(
        cmd, cwd=home, env=env, stdin=sp.PIPE, stdout=-3, stderr=-3
    ) as client:
        client.stdin.write(payload)
        client.stdin.close()
        assert server.active.wait(5)
        client.kill()
        assert client.wait(5) == -signal.SIGKILL
    server.release.set()
    result = sp.run(
        cmd,
        input=payload,
        cwd=home,
        env=env,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 5 and json.loads(result.stdout)["status"] == "uncertain"
    assert server.calls == 2
    print(
        "PASS CPA client SIGKILL, retry returned uncertain without a second HTTP call"
    )


def test(home, t3, fleet, server, prefix):
    data = home / ".t3/userdata"
    data.mkdir(parents=True)
    args = [str(fleet), str(data), "trial", "1"]
    command = (
        [str(AGENT), "serve"]
        if not prefix
        else [str(ROOT / "tests/cloud/pause_acp.py"), str(prefix)]
    )
    cfg = {
        "source": "local",
        "commandPath": sys.executable,
        "commandArgs": ["-IB", *command, *args],
    }
    settings = {
        "providerInstances": {
            "external": {
                "driver": "acpRegistry",
                "displayName": "Fleet",
                "enabled": True,
                "config": cfg,
            }
        }
    }
    (data / "settings.json").write_text(json.dumps(settings))

    def exercise(old, env, policy, path):
        eid = policy["hosts"]["trial"]["environmentId"]
        key = home / "fixture.key"
        key.write_text("fixture")
        policy["inference"] = {
            "trial": {
                "environmentId": eid,
                "generation": 1,
                "pool": "fixture",
                "model": "fixture",
                "address": f"127.0.0.1:{server.server_port}",
                "keyFile": str(key),
            }
        }
        path.write_text(json.dumps(policy))
        work = home / "work"
        work.mkdir()
        sp.run(
            [t3, "project", "add", "--title", "Trial", work, "--base-dir", data.parent],
            env=env,
            cwd=work,
            stdout=-3,
            stderr=-3,
            check=True,
            timeout=30,
        )
        client = sp.Popen(
            [
                t3,
                "thread",
                "start",
                work,
                "Synthetic question",
                "--provider",
                "external",
                "--model",
                "default",
                "--title",
                "Trial",
                "--wait",
                "--json",
                "--base-dir",
                data.parent,
            ],
            env=env,
            cwd=work,
            stdout=-3,
            stderr=-3,
        )
        new = None
        try:
            for _ in range(250):
                if server.active.wait(0.1) or client.poll() is not None:
                    break
            assert server.active.is_set(), "no CPA request"
            before = snapshot(data)[0]
            if prefix:
                server.release.set()
                with contextlib.closing(
                    sqlite3.connect(
                        (data / "statev2.sqlite").as_uri() + "?mode=ro", uri=True
                    )
                ) as db:
                    for _ in range(150):
                        rows = list(
                            db.execute(
                                "select json_extract(payload_json,'$.text'),streaming "
                                "from orchestration_v2_projection_messages where role='assistant'"
                            )
                        )
                        if rows == [(TEXT[:prefix], 1)]:
                            break
                        time.sleep(0.05)
                    else:
                        raise RuntimeError("no persisted prefix")
            old.kill()
            assert old.wait(10) == -signal.SIGKILL
            server.release.set()
            time.sleep(1)
            new = sp.Popen(
                old.args,
                cwd=home,
                env=env,
                start_new_session=True,
                stdin=-3,
                stdout=-3,
                stderr=-3,
            )
            for _ in range(300):
                try:
                    after, _, continuation = snapshot(data, final=True)
                    break
                except (ValueError, sqlite3.Error):
                    time.sleep(0.1)
            else:
                raise RuntimeError("no completed continuation")
            assert (
                continuation
                and after.pop("persisted") == TEXT
                and before.pop("persisted") == ""
            )
            assert before == after and server.calls == 1
            status = {k: before[k] for k in ("environmentId", "threadId", "runId")}
            for _ in range(20):
                current = sp.check_output(
                    [
                        fleet,
                        "inference",
                        "status",
                        "trial",
                        "--generation",
                        "1",
                        "--json",
                    ],
                    env=env,
                    cwd=home,
                    input=json.dumps(status).encode(),
                    timeout=10,
                )
                if json.loads(current)["status"] == "confirmed":
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("no automatic confirmation")
            reply = sp.check_output(
                [sys.executable, "-IB", AGENT, "confirm", *args],
                env=env,
                cwd=home,
                timeout=10,
            )
            saved = json.loads(reply)
            assert (
                saved["status"] == "confirmed"
                and saved["answerSha256"] == hashlib.sha256(TEXT.encode()).hexdigest()
            )
            print(
                f"PASS T3 restart after {prefix} characters, original run, 1 CPA request, exact persisted text and confirmation"
            )
            if not prefix:
                lose_client(home, env, fleet, server, before)
            return new
        except BaseException:
            if new and new.poll() is None:
                new.terminate()
                new.wait(10)
            raise
        finally:
            server.release.set()
            if client.poll() is None:
                client.terminate()
                client.wait(10)

    smoke(home, t3, fleet, exercise)


if __name__ == "__main__":
    os.umask(0o077)
    with HTTPServer(("127.0.0.1", 0), CPA) as server:
        server.active, server.release, server.calls = (
            threading.Event(),
            threading.Event(),
            0,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for prefix in (0, 8, len(TEXT)):
                server.drop = False
                server.active.clear()
                server.release.clear()
                server.calls = 0
                with tempfile.TemporaryDirectory() as tmp:
                    test(
                        Path(tmp).resolve(),
                        Path(sys.argv[1]).resolve(),
                        ROOT / "bin/fleet",
                        server,
                        prefix,
                    )
        finally:
            server.release.set()
            server.shutdown()
            thread.join()
