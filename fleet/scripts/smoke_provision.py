"""RC27 offline: one `fleet create` from a profile to a ready machine, both sides checked.

Real: the CLI built from this checkout, the Go coordinator, the Anthropic and OpenAI
adapters (with their journals) and the integrations verifier with its fixed `sh` probe.
Synthetic: the two browser pages, the VM (a private HOME reached by a pinned `exec`
route), Tailscale, the Agent Home CLI, the CPA pool and the Desktop MCP, the last two
on a loopback HTTP server. No account, network, browser or real machine is used.

Usage: python3 -B scripts/smoke_provision.py [path/to/fleet]
"""

import asyncio
import hashlib
import http.server
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import ClassVar

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "adapters" / x / "tests") for x in ("anthropic", "openai")]

import test_adapter as codex
from support import TARGET, load
from test_actions import LIMITS, Adapter, Clock, FakeClaude, parse_request

INTEGRATIONS = ROOT / "adapters" / "integrations" / "fleet-integrations"
DESKTOP = "desktop-env-0001"
NODEKEY = "nodekey:" + "c" * 64
ADDRESS = "100.64.0.20"
TAILNET = "tail0.ts.net"
PROFILES = ROOT / "examples" / "provision.yaml"

RELAY = """#!/usr/bin/env python3
import socket, sys
with socket.socket(socket.AF_UNIX) as s:
    s.connect("test.sock")
    s.sendall(sys.stdin.buffer.read())
    s.shutdown(socket.SHUT_WR)
    sys.stdout.buffer.write(s.makefile("rb").read())
"""

# The pinned integrations driver. It runs the real verifier and can lose one reply,
# as a coordinator would after a crash between the effect and its receipt.
VERIFIER = """#!/bin/sh
out=$("{adapter}")
rc=$?
if [ -f "$HOME/drop-next-reply" ]; then rm -f "$HOME/drop-next-reply"; exit 0; fi
printf '%s\\n' "$out"
exit $rc
"""

# The pinned exec route: a shell inside the synthetic VM, as the operator's cloud shell would be.
ROUTE = """#!/bin/sh
VM="{vm}"
HOME="$VM"
CLAUDE_CODE_REMOTE_SESSION_ID=$(cat "$VM/session-id" 2>/dev/null)
export HOME CLAUDE_CODE_REMOTE_SESSION_ID
exec "$@"
"""

VM_TOOLS = {
    # The probe reads identity like on a Mac; these stand-ins answer for the synthetic VM.
    "uname": 'echo Darwin',
    "sysctl": 'cat "$HOME/boot-id"',
    "ioreg": 'printf \'  "IOPlatformUUID" = "%s"\\n\' "$(cat "$HOME/machine-id")"',
    "tailscale": "cat <<'EOF'\n" + json.dumps({
        "BackendState": "Running", "MagicDNSSuffix": TAILNET,
        "Self": {"DNSName": "vm-a." + TAILNET + ".", "TailscaleIPs": [ADDRESS, "fd7a:115c:a1e0::20"],
                 "Online": True, "PublicKey": NODEKEY}}) + "\nEOF",
}

AGENT_HOME = """#!/bin/sh
url=$(cat "$HOME/pool-url")
env=$(cat "$T3CODE_HOME/userdata/environment-id")
if [ "${2:-}" = --check ]; then
  printf '{"environmentId":"%s","ok":["claude-work"],"issues":[],"authUnknown":[]}' "$env"
else
  printf '{"claude-work":{"pool":"work","url":"%s"}}' "$url"
fi
"""

CONTROLLER_TAILSCALE = """#!/bin/sh
if [ "$1" = status ]; then
  printf '%s' '{status}'
else
  echo "pong from vm-a ({address}) via DERP in 1ms"
fi
"""


def script(path, body, mode=0o700):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body if body.startswith("#!") else "#!/bin/sh\n" + body + "\n")
    path.chmod(mode)
    return path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Services(http.server.BaseHTTPRequestHandler):
    """Loopback stand-ins: the CPA pool answers 401 without credentials; the Desktop T3 speaks MCP."""
    linked: ClassVar[set[str]] = set()
    token = "desktop-session-value"

    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(401 if self.path == "/v1/models" else 404)

    def do_DELETE(self):
        self.reply(200)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/mcp" or self.headers.get("Authorization") != "Bearer " + self.token:
            return self.reply(401)
        if body["method"] == "initialize":
            return self.reply(200, b"{}", [("mcp-session-id", "s1")])
        if body["method"].startswith("notifications/"):
            return self.reply(202)
        args = body["params"]["arguments"]
        env = args.get("environmentId", DESKTOP)
        if env != DESKTOP and env not in self.linked:
            result = {"isError": True, "content": [{"type": "text", "text": "environment not linked"}]}
        else:
            result = {"structuredContent": {"environmentId": env}}
        self.reply(200, json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode())


def build(tmp):
    if len(sys.argv) > 1:
        return Path(sys.argv[1]).resolve()
    out = tmp / "fleet"
    subprocess.run(["go", "build", "-o", str(out), "./cmd/fleet"], cwd=ROOT, check=True)
    return out


def exercise(tmp):
    fleet = build(tmp)
    home, vm = tmp / "home", tmp / "vm"
    home.mkdir(mode=0o700)
    vm.mkdir(mode=0o700)
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}

    def cli(*args, expected=0):
        proc = subprocess.run([fleet, *args, "--json"], env=env, cwd=home, timeout=120,
                              check=False, capture_output=True)
        doc = json.loads(proc.stdout)
        if expected is None:
            return proc.returncode, doc
        if proc.returncode != expected:
            raise RuntimeError((args, proc.returncode, doc.get("status"), doc.get("reasons"), doc.get("data")))
        return doc["data"]

    # --- synthetic VM: tools, Agent Home clone, identity files filled from the fake Claude
    for name, body in VM_TOOLS.items():
        script(vm / ".local" / "bin" / name, body)
    agents = vm / ".agents"
    script(agents / "bin" / "agent-home", AGENT_HOME)
    git = {"HOME": str(vm), "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}
    for argv in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                 ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-q", "-m", "x"]):
        subprocess.run(argv, cwd=agents, env=git, check=True, stdout=subprocess.DEVNULL)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=agents, env=git, check=True,
                              capture_output=True, text=True).stdout.strip()
    (vm / "machine-id").write_text("0123456789abcdef0123456789abcdef")

    web, chrome = FakeClaude(), codex.FakeChrome()
    journal = codex.Journal(home / "openai")
    openai = codex.Adapter(load_config=lambda: codex.config.validate(codex.CONFIG), journal=journal,
                           browser=chrome.browser, log=lambda *a: None)
    actions = []

    def sync_vm():
        """What the VM itself would show the probe: its session, boot and T3 environment."""
        if len(web.sessions) != 1:
            return
        (session,) = web.sessions.values()
        (vm / "session-id").write_text("cse_" + session.id.removeprefix("session_"))
        (vm / "boot-id").write_text(session.vm.boot)
        if session.vm.state:
            (vm / ".local/share/fleet/vm-a-g1/t3" / "userdata").mkdir(parents=True, exist_ok=True)
            (vm / ".local/share/fleet/vm-a-g1/t3" / "userdata" / "environment-id").write_text(session.vm.eid)

    class Driver(socketserver.StreamRequestHandler):
        def handle(self):
            raw = self.rfile.read()
            req = json.loads(raw)
            actions.append((req["provider"], req["action"]))
            if req["provider"] == "anthropic":
                clock = Clock()
                adapter = Adapter(load(home), browser=web.factory, ready=lambda cfg: None,
                                  sleep=clock.sleep, clock=clock, limits=LIMITS)
                out = json.dumps(asyncio.run(adapter.run(parse_request(raw))))
                sync_vm()
            else:
                out = codex.main(raw, openai)
                if req["action"] == "create" and json.loads(out)["status"] == "ok":
                    rec = journal.get(req["requestId"])
                    startup = " startup=100,200" if rec.get("startupProbe") else ""
                    chrome.result = f"FLEET_PREP {rec['nonce']} {codex.BOOT} 1000 t3=1 env={codex.ENV_ID} tools=git:1{startup}"
            self.wfile.write(out.encode())

    # --- operator side: CLI policy, adapter configs, pinned tools
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Services) as services:
        threading.Thread(target=services.serve_forever, daemon=True).start()
        port = services.server_address[1]
        pool = f"http://127.0.0.1:{port}"
        (vm / "pool-url").write_text(pool)

        config = home / ".config" / "fleet"
        config.mkdir(parents=True, mode=0o700)
        (config / "anthropic.json").write_text(json.dumps({"version": 1, "targets": {"default": TARGET}}))
        tools = home / "tools"
        relay = script(home / "relay", RELAY)
        verifier = script(home / "fleet-integrations", VERIFIER.format(adapter=INTEGRATIONS))
        route = script(tools / "vm-shell", ROUTE.format(vm=vm))
        desktop_auth = script(tools / "desktop-auth", f"echo {Services.token}")
        ts_status = json.dumps({"BackendState": "Running", "MagicDNSSuffix": TAILNET,
                                "Peer": {"n1": {"PublicKey": NODEKEY, "TailscaleIPs": [ADDRESS]}}})
        controller_ts = script(tools / "tailscale", CONTROLLER_TAILSCALE.format(status=ts_status, address=ADDRESS))

        profiles_file = home / "fleet.yaml"
        profiles_file.write_text(PROFILES.read_text())
        digest = lambda path: cli("adapter", "digest", path)
        driver = {"path": str(relay), "sha256": digest(relay), "mode": "automatic", "costCents": 0, "limit": 2,
                  "supports": ["tool:git", "agent:claude", "t3"]}
        policy = {
            "version": 1, "budgetCents": 0, "revision": revision,
            "providers": {"anthropic": driver, "openai": driver},
            "integrations": {"path": str(verifier), "sha256": digest(verifier), "mode": "automatic", "limit": 1,
                             "costCents": 0, "supports": ["agentHome", "transport:tailscale", "cpa:work", "desktop"]},
            "profiles": {p: cli("profile", "show", p, "--file", profiles_file)["digest"]
                         for p in ("wired", "task-cpa", "task")},
        }
        (config / "policy.json").write_text(json.dumps(policy))
        integ = config / "integrations"
        integ.mkdir(mode=0o700)
        template = {"provider": "anthropic", "route": {"kind": "exec", "argv": [str(route)], "sha256": sha(route)},
                    "transport": {"tailnet": TAILNET, "dnsName": "vm-a." + TAILNET}, "desktopPairing": "operator"}
        integrations = {
            "version": 1, "machines": {}, "provision": {"vm-a": template},
            "controller": {"tailscale": {"path": str(controller_ts), "sha256": sha(controller_ts)}},
            "desktop": {"environmentId": DESKTOP, "mcpUrl": f"http://127.0.0.1:{port}/mcp",
                        "tokenCommand": {"argv": [str(desktop_auth)], "sha256": sha(desktop_auth)}},
            "pools": {},
        }

        def write_integrations():
            path = integ / "config.json"
            path.write_text(json.dumps(integrations))
            path.chmod(0o600)

        write_integrations()
        receipts = home / ".local" / "state" / "fleet" / "integrations"
        with socketserver.UnixStreamServer(str(home / "test.sock"), Driver) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                run(cli, web, chrome, actions, integrations, write_integrations, receipts, profiles_file, home)
            finally:
                server.shutdown()
        services.shutdown()


def run(cli, web, chrome, actions, integrations, write_integrations, receipts, profiles_file, home):
    create = ["create", "anthropic", "--name", "vm-a", "--profile", "wired", "--file", profiles_file,
              "--request-id", "a1"]

    # 1. The operator side cannot prove the CPA pool: refused before any session exists.
    op = cli(*create, expected=3)
    assert (op["status"], op["reason"]) == ("blocked", "cpa_pool_unapproved"), op
    assert "integrations:cpa_pool_unapproved" in op["obstacles"]
    assert web.sends == 0 and not cli("list", "--managed")
    # The relay sees only provider calls; the verifier runs as its own pinned process.
    assert actions == [("anthropic", "preflight")], actions
    print("PASS refused before creating: integrations:cpa_pool_unapproved, 0 sessions")

    # 2. Fixed policy. One resume creates, configures and verifies both sides. The new
    #    environment is admitted from the template; the Desktop link waits for the operator.
    integrations["pools"] = {"work": {"url": (home.parent / "vm" / "pool-url").read_text()}}
    write_integrations()
    op = cli("operation", "resume", "a1", expected=3)
    assert (op["status"], op["reason"], op["stage"]) == ("blocked", "desktop_link_missing", "integrations"), op
    assert web.sends == 3, web.sends
    (receipt,) = [json.loads(r.read_text()) for r in (receipts / "receipts").iterdir()]
    proofs = {k: (v["status"], v["reason"]) for k, v in receipt["requirements"].items()}
    assert proofs == {"identity": ("ok", "identity_verified"), "agentHome": ("ok", "revision_applied"),
                      "transport": ("ok", "transport_verified"), "cpa": ("ok", "cpa_profiles_verified"),
                      "desktop": ("blocked", "desktop_link_missing")}, proofs
    assert receipt["requirements"]["cpa"]["evidence"]["http"] == "401"
    assert receipt["requirements"]["identity"]["evidence"]["machine"] == "admitted"
    admitted = json.loads((receipts / "admitted.json").read_text())["vm-a"]
    m = cli("inspect", "vm-a", "--managed")
    assert (admitted["externalId"], admitted["environmentId"], admitted["address"]) == \
        (m["externalId"], m["environmentId"], ADDRESS), (admitted, m)
    print("PASS one session, identity admitted from the template:", m["externalId"][:12], ADDRESS)

    # 3. Operator pairs the Desktop. The verified reply is then lost once: the coordinator
    #    keeps the step pending, repeats it under the same request ID and creates nothing.
    Services.linked.add(m["environmentId"])
    (home / "drop-next-reply").write_text("")
    op = cli("operation", "resume", "a1", expected=5)
    assert (op["status"], op["reason"]) == ("uncertain", "invalid_receipt"), op
    op = cli("operation", "resume", "a1")
    assert op["status"] == "completed", op
    m = cli("inspect", "vm-a", "--managed")
    assert m["phase"] == "ready" and web.sends == 3, (m["phase"], web.sends)
    step = [p for p in receipts.joinpath("receipts").iterdir()]
    assert len(step) == 1 and json.loads(step[0].read_text())["attempt"] == 3, step
    assert json.loads(step[0].read_text())["status"] == "ok"
    print("PASS ready after pairing; lost receipt repeated with the same ID, still one session")

    # 4. Replay of the same command is status-only; the same ID with other content conflicts.
    before = len(actions)
    assert cli(*create)["status"] == "completed" and len(actions) == before
    code, doc = cli(*(create[:5] + ["task"] + create[6:]), expected=None)
    assert code != 0 and "request_conflict" in json.dumps(doc) and len(actions) == before, (code, doc)
    print("PASS replay without effects; same ID with another profile refused")

    # 5. A name without a template is refused before creating, and can be cancelled.
    op = cli("create", "anthropic", "--name", "vm-b", "--profile", "wired", "--file", profiles_file,
             "--request-id", "b1", expected=3)
    assert (op["status"], op["reason"]) == ("blocked", "machine_unapproved"), op
    assert cli("operation", "cancel", "b1")["status"] == "cancelled" and web.sends == 3
    print("PASS unknown name refused before creating and cancelled")

    # 6. Codex is turn-scoped: a profile needing integrations is refused without a task;
    #    a task profile passes the adapter's own preflight and is verified for the turn.
    op = cli("create", "openai", "--name", "vm-c", "--profile", "task-cpa", "--file", profiles_file,
             "--request-id", "c1", expected=3)
    assert "integration_turn_scoped" in op["obstacles"] and chrome.sent == 0, op
    before = len(actions)
    op = cli("create", "openai", "--name", "vm-d", "--profile", "task", "--file", profiles_file,
             "--request-id", "d1")
    assert op["status"] == "completed" and chrome.sent == 1
    assert [a for _, a in actions[before:]][:2] == ["preflight", "create"], actions[before:]
    assert cli("inspect", "vm-d", "--managed")["phase"] == "task_verified"
    print("PASS Codex turn scope respected: refused before a task, task verified only for its turn")


if __name__ == "__main__":
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    with tempfile.TemporaryDirectory() as tmp:
        exercise(Path(tmp).resolve())
