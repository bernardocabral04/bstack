"""Keep this cloud session usable as a T3 Code machine of its owner. Standard library only.

    node.py install     download the pinned T3 Code and Tailscale (setup script, or the first start)
    node.py hook        Claude Code hook: start what is missing, and answer the messages below without the model
    node.py agent       small server for the owner's Mac: GET /status, POST /pair, and the way to the pools and to the other machines
                        POST /setup, /github, /peers, /link, /ssh and /leave

Messages: `fleet wake` starts what stopped. `fleet join NAME KEY DIGEST` enters the owner's private network once, with a
one-use key. DIGEST is the SHA-256 of the token that the Mac shows to the agent. Everything listens on 127.0.0.1 only and is
reached through the private network, whose rules let this machine answer the Mac and start nothing.
"""
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

HOME = Path.home() / ".fleet-node"
# T3, its agents and the owner's configuration live in a home of their own, apart from the one of this cloud session.
OWN = Path(os.environ.get("FLEET_NODE_HOME", "/home/agent"))
BIN = Path(os.environ.get("FLEET_NODE_BIN", "/opt/fleet-node"))
T3_PORT, AGENT_PORT, SOCKS_PORT = 19000, 18881, 18055
CODEX = "0.180.0"
PACKAGES = {
    "t3": ("https://github.com/pingdotgg/t3code/releases/download/v0.1.18/t3-0.1.18-linux-x64.tar.gz",
           "f0e117ca1fd9319a6161db432f99db7f51ef26d59e1efdb5dd3001eab97f75b2"),
    "tailscale": ("https://pkgs.tailscale.com/stable/tailscale_1.106.6_amd64.tgz", "c5913f5e0ffe507759df6bdc318c6668b808dd798dd48ccdb085403c3b702eb7"),
}
JOIN = re.compile(r"\s*fleet join ([a-z][a-z0-9-]{2,40}) (tskey-auth-[A-Za-z0-9-]{8,160}) ([0-9a-f]{64})\s*")
WAKE = re.compile(r"\s*fleet wake\b.*", re.S)
SOCKET = HOME / "tailscaled.sock"


def install():
    BIN.mkdir(mode=0o755, parents=True, exist_ok=True)
    for name, (url, digest) in PACKAGES.items():
        if (BIN / name / name).is_file():
            continue
        with tempfile.TemporaryDirectory(dir=BIN) as folder:
            packed, out = Path(folder) / "packed", Path(folder) / name
            with urllib.request.urlopen(url, timeout=120) as reply, packed.open("wb") as file:
                shutil.copyfileobj(reply, file)
            if hashlib.sha256(packed.read_bytes()).hexdigest() != digest:
                raise SystemExit(name + ": unexpected download")
            out.mkdir()
            with tarfile.open(packed) as tar:
                tar.extractall(out, filter="data")
            inner = [item for item in out.iterdir()]
            source = inner[0] if len(inner) == 1 and inner[0].is_dir() else out
            os.chmod(source, 0o755)
            source.rename(BIN / name)


def codex():
    """From the package registry, once. The machine works without it."""
    if not (BIN / "codex/bin/codex").exists() and shutil.which("npm"):
        subprocess.run(["npm", "install", "--global", "--prefix", BIN / "codex", "--no-fund", "--no-audit", "@openai/codex@" + CODEX], capture_output=True, timeout=200)


def update():
    """The repository of the session is this program. A new version comes with the next message."""
    root = Path(__file__).resolve().parent
    if (root / ".git").exists():
        for args in (("fetch", "-q", "origin", "main"), ("checkout", "-q", "FETCH_HEAD", "--", ".")):
            if subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=40).returncode:
                return


def tailscale(*args, timeout=100):
    return subprocess.run([BIN / "tailscale/tailscale", "--socket", SOCKET, *args], capture_output=True, text=True, timeout=timeout)


def network():
    """(state, address) of this machine in the private network."""
    try:
        doc = json.loads(tailscale("status", "--json", "--peers=false", timeout=15).stdout)
        return doc["BackendState"], next((ip for ip in doc["Self"].get("TailscaleIPs") or [] if "." in ip), None)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return "stopped", None


def answers(port, path):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        link.request("GET", path)
        return link.getresponse().status < 500
    except (OSError, http.client.HTTPException):
        return False
    finally:
        link.close()


def spawn(name, argv, env=None, cwd=None):
    with open(HOME / (name + ".log"), "ab") as log:
        done = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, cwd=cwd or Path.home(), env=env)
    (HOME / (name + ".pid")).write_text(str(done.pid))


def clean():
    """What T3 and its agents see: nothing of the account of this cloud session."""
    passed = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO")
    path = [str(OWN / ".local/bin"), str(OWN / ".t3/bin"), str(BIN / "codex/bin"), os.environ.get("PATH", "/usr/bin:/bin")]
    return {"HOME": str(OWN), "PATH": ":".join(path), "LANG": "C.UTF-8", "TERM": "xterm-256color", "SHELL": "/bin/bash", "IS_SANDBOX": "1", "DISABLE_TELEMETRY": "1",
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost", **{name: os.environ[name] for name in passed if os.environ.get(name)}}


def links():
    """The programs that the owner's configuration looks for."""
    for folder, names in ((".local/bin", {"claude": shutil.which("claude")}), (".t3/bin", {"t3": BIN / "t3/t3"})):
        (OWN / folder).mkdir(mode=0o700, parents=True, exist_ok=True)
        for name, target in names.items():
            if target and not os.path.lexists(OWN / folder / name):
                (OWN / folder / name).symlink_to(target)


def until(check, seconds):
    end = time.monotonic() + seconds
    while not (good := check()) and time.monotonic() < end:
        time.sleep(0.3)
    return good


VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


def agent_alive():
    """Only this version counts. An older one is stopped, and the next start is this one."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://127.0.0.1:{AGENT_PORT}/", timeout=3) as reply:
            if json.loads(reply.read()).get("version") == VERSION:
                return True
        os.kill(int((HOME / "agent.pid").read_text()), 15)
        time.sleep(0.5)
    except (OSError, ValueError, AttributeError):
        pass
    return False


SERVICES = {
    "tailscaled": (lambda: network()[0] != "stopped", lambda: spawn("tailscaled", [
        BIN / "tailscale/tailscaled", "--tun=userspace-networking", "--port=0", f"--socks5-server=127.0.0.1:{SOCKS_PORT}", "--statedir", HOME / "tailscale",
        "--state", HOME / "tailscale/state", "--socket", SOCKET])),
    "t3": (lambda: answers(T3_PORT, "/"), lambda: spawn("t3", [
        BIN / "t3/t3", "serve", "--no-browser", "--base-dir", OWN / ".t3", "--host", "127.0.0.1", "--port", str(T3_PORT)], clean(), OWN)),
    "agent": (agent_alive, lambda: spawn("agent", [sys.executable, "-I", os.path.abspath(__file__), "agent"])),
}


def relay(local, target):
    """127.0.0.1:local to target, [host, port], through the private network."""
    def pump(source, target):
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        finally:
            for end in (source, target):
                try:
                    end.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def serve(near):
        with near:
            try:
                far = socket.create_connection(("127.0.0.1", SOCKS_PORT), timeout=20)
                far.sendall(b"\x05\x01\x00")
                far.recv(2)
                host, port = target
                far.sendall(b"\x05\x01\x00\x01" + socket.inet_aton(host) + port.to_bytes(2, "big"))
                if far.recv(10)[1:2] != b"\x00":
                    return
                far.settimeout(None)
            except OSError:
                return
            with far:
                other = threading.Thread(target=pump, args=(near, far), daemon=True)
                other.start()
                pump(far, near)
                other.join(5)

    def listen():
        with socket.create_server(("127.0.0.1", local), backlog=64) as server:
            while True:
                threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
    threading.Thread(target=listen, daemon=True).start()


WRAPPER = """#!/bin/sh
# {title}. T3 starts this program. The key stays in a private file.
export {name}="$(cat {secret})"{more}
exec {program} "$@"
"""


def github(doc):
    """Git and gh of the agents as the owner. The Mac sends a new key when the old one changes."""
    folder = OWN / ".config/gh"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = folder / "hosts.new"
    with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write(f"github.com:\n    oauth_token: {doc['key']}\n    user: {doc['user']}\n    git_protocol: https\n")
    os.replace(fresh, folder / "hosts.yml")
    for name, value in (("user.name", doc["name"]), ("user.email", doc["email"]), ("init.defaultBranch", "main"),
                        ("credential.https://github.com.helper", "!gh auth git-credential")):
        subprocess.run(["git", "config", "--global", name, value], env=clean(), check=True, timeout=20)


def adapters(personal):
    """({driver: program}, environment) of the installed Agent Home."""
    folder = OWN / ".agents/bin"
    if personal:
        plan = json.loads(subprocess.run([folder / "agent-home", "harness"], cwd=OWN / ".agents", env=clean(), capture_output=True, text=True, timeout=60, check=True).stdout)
        rows = {{"claudeAgent": "claude", "codex": "codex"}.get(row["driver"]): row for row in plan.values() if row.get("provider") == "cpa"}
        return {driver: Path(row["config"]["binaryPath"]) for driver, row in rows.items() if driver}, {name: value for row in rows.values() for name, value in row["environment"].items()}
    if not folder.is_dir():
        return {}, {}
    return ({driver: folder / f"agent-home-{driver}" for driver in ("claude", "codex")},
            {"AGENT_HOME_DIR": str(OWN / ".agents"), "CLAUDE_CODE_PLUGIN_CACHE_DIR": str(OWN / ".local/share/agent-home/claude-catalog")})


def providers(pools, active, personal):
    """Claude and Codex of T3 through each pool, and the account of this cloud session switched off."""
    folder = HOME / "bin"
    folder.mkdir(mode=0o700, exist_ok=True)
    programs, environment = adapters(personal)
    shared = [{"name": key, "value": value, "sensitive": False} for key, value in environment.items()]
    instances = {}
    for name, pool in pools.items():
        base = f"http://127.0.0.1:{pool['port']}"
        for driver, kind, label, variable, more in (("claude", "claudeAgent", "Claude", "ANTHROPIC_AUTH_TOKEN", f"\nexport ANTHROPIC_BASE_URL={base}"),
                                                    ("codex", "codex", "Codex", "CPA_POOL_KEY", "")):
            if driver not in active:
                continue
            program = programs.get(driver, Path(driver))
            path = folder / f"{driver}-{name}"
            path.write_text(WRAPPER.format(title=f"{label}, {pool['title']}", name=variable, secret=HOME / "keys" / name, more=more, program=program))
            path.chmod(0o700)
            instances[f"{driver}-{name}"] = {"driver": kind, "displayName": f"{label} \u00b7 {pool['title']}", "accentColor": pool["color"], "enabled": True,
                                             "environment": shared, "config": {"binaryPath": str(path)}}
        table = f'model_providers.pool_{name}={{name="Pool {name}",base_url="{base}/v1",env_key="CPA_POOL_KEY",wire_api="responses"}}'
        if "codex" in active:
            instances[f"codex-{name}"]["config"]["launchArgs"] = f"-c model_provider=pool_{name} -c '{table}'"
    settings = OWN / ".t3/userdata/settings.json"
    doc = json.loads(settings.read_text()) if settings.exists() else {}
    held = {key: value for key, value in doc.get("providerInstances", {}).items() if not re.match(r"(claude|codex)-", key)}
    doc["providerInstances"] = {**held, **instances, "claudeAgent": {"driver": "claudeAgent", "enabled": False}, "codex": {"driver": "codex", "enabled": False}}
    fresh = settings.with_name("settings.json.fleet")
    fresh.write_text(json.dumps(doc, indent=2))
    fresh.chmod(0o600)
    os.replace(fresh, settings)


PROJECTS = """
import sys; sys.dont_write_bytecode = True; sys.path.insert(0, "bin")
from pathlib import Path
import context_projects as c
rows = c.run(Path.home() / ".agents", apply=True, **({} if sys.argv[1:] == ["personal"] else {"restricted": True}))
print("projects", len(rows))
"""


CATALOG = """
import sys; sys.dont_write_bytecode = True; sys.path.insert(0, "bin")
import workspace_adapter as w
w.claude_catalog(set(), True)
"""


# The launchers of Claude and Codex that this Agent Home keeps outside its checkout.
LAUNCHERS = """
import { existsSync } from 'node:fs'
import { join } from 'node:path'
const bin = join(process.cwd(), 'bin')
const { adapterPlan } = await import(join(bin, 'harness.mjs'))
const { installBinary } = await import(join(bin, 'harness-add.mjs'))
for (const name of process.argv.slice(1)) {
  const task = adapterPlan(name)
  if (!existsSync(task.dest)) installBinary({ ...task, original: {} })
}
"""


def renew(bundle, go):
    """The new revision. A bundle with another history takes the place of a checkout that nobody changed here."""
    go("git", "fetch", "-q")
    if subprocess.run(["git", "merge-base", "--is-ancestor", "HEAD", "origin/main"], cwd=OWN / ".agents", env=clean(), capture_output=True, timeout=30).returncode == 0:
        return go("git", "merge", "-q", "--ff-only", "origin/main")
    if go("git", "status", "--porcelain"):
        raise RuntimeError("the profile was changed in this machine")
    with tempfile.TemporaryDirectory(dir=OWN) as aside:
        (OWN / ".agents").rename(Path(aside) / "old")
        go("git", "clone", "-q", "-b", "main", str(bundle), str(OWN / ".agents"))


def profile(folder, doc):
    """The owner's Agent Home, from a Git bundle, installed and checked by its own programs."""
    def go(*argv, **more):
        done = subprocess.run(argv, cwd=OWN / ".agents" if (OWN / ".agents").is_dir() else OWN, env=clean(), capture_output=True, text=True, timeout=240, **more)
        if done.returncode:
            raise RuntimeError(f"{Path(argv[0]).name} {argv[1]}: " + (done.stderr or done.stdout).strip()[-400:])
        return done.stdout.strip()

    fleet, bundle = OWN / ".local/opt/fleet-cli/fleet", OWN / ".local/share/agent-home-profile.bundle"
    for path in (bundle.parent, fleet.parent, OWN / ".config"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(folder / "fleet", fleet.with_name("fleet.new"))
    fleet.with_name("fleet.new").chmod(0o700)
    os.replace(fleet.with_name("fleet.new"), fleet)
    command("fleet", FLEET, real=fleet, controller=doc["controller"])
    os.replace(shutil.copyfile(folder / "profile.bundle", bundle.with_name("profile.new")), bundle)
    environment = (OWN / ".t3/userdata/environment-id").read_text().strip()
    machine = {"host": socket.gethostname(), "ssh": socket.gethostname(), "environment": environment, "agentHomeProfile": doc["profile"],
               "limits": {"free_disk_gib": 5, "jobs": 3, "load_per_cpu": 0.75, "reserve_gib": 2}}
    if not (OWN / ".config/fleet-profile").exists():
        # A restricted profile knows only its own machine. The personal one knows the others too.
        known = doc.get("inventory") or {"machines": {}, "devices": {}, "roles": {}}
        inventory = HOME / "inventory.json"
        with open(os.open(inventory, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
            json.dump({**known, "machines": {**known["machines"], doc["machine"]: machine}}, file)
        go(str(fleet), "inventory", "init", str(inventory))
        go(str(fleet), "inventory", "activate")
        (OWN / ".config/fleet-profile").write_text(doc["profile"])
    if doc["profile"] == "personal":
        if not (OWN / ".agents").exists():
            go("git", "clone", "-q", "-b", "main", str(bundle), str(OWN / ".agents"))
        else:
            renew(bundle, go)
        go("bin/agent-home", "install", "--apply", *doc["agents"])
        go("python3", "-IB", "-c", CATALOG)
        go("node", "--input-type=module", "-e", LAUNCHERS, *doc["agents"])
        go("bin/agent-home", "install", "--check", *doc["agents"])
        return "personal " + go("git", "rev-parse", "--short", "HEAD") + ", " + go("python3", "-IB", "-c", PROJECTS, "personal").splitlines()[-1]
    if not (OWN / ".agents").exists():
        go("git", "clone", "-q", "-b", "main", str(bundle), str(OWN / ".agents"))
    else:
        renew(bundle, go)
    go("bin/profile-sync", "--apply", "--offline")
    said = go("bin/profile-sync", "--check", "--offline").splitlines()[-1]
    return said + ", " + go("python3", "-IB", "-c", PROJECTS).splitlines()[-1]


def setup(stream):
    """What the owner's Mac sends: setup.json, one key for each pool, and the profile with the Fleet that checks it."""
    with tempfile.TemporaryDirectory(dir=HOME) as name:
        folder = Path(name)
        with tarfile.open(fileobj=stream, mode="r|gz") as tar:
            tar.extractall(folder, filter="data")
        doc = json.loads((folder / "setup.json").read_text())
        (HOME / "keys").mkdir(mode=0o700, exist_ok=True)
        for pool in doc["pools"]:
            (folder / "keys" / pool).chmod(0o600)
            os.replace(folder / "keys" / pool, HOME / "keys" / pool)
        codex()
        if doc.get("github"):
            github(doc["github"])
        said = profile(folder, doc) if doc.get("profile") else "no profile"
        providers(doc["pools"], doc["agents"], doc.get("profile") == "personal")
        relays("pools", [[pool["port"], doc["host"], pool["port"]] for pool in doc["pools"].values()])
    return {"profile": said, "pools": sorted(doc["pools"]), "codex": (BIN / "codex/bin/codex").exists()}


RELAYS = {}


def relays(kind=None, rows=()):
    """Open what is written, and what is given now. A machine that changed its address keeps its local port."""
    path = HOME / "relays.json"
    held = json.loads(path.read_text()) if path.exists() else {}
    if kind:
        held[kind] = list(rows)
        path.write_text(json.dumps(held))
    for local, host, port in (row for part in held.values() for row in part):
        if local in RELAYS:
            RELAYS[local][:] = [host, port]
        else:
            RELAYS[local] = [host, port]
            relay(local, RELAYS[local])


def t3(*args, **more):
    return subprocess.run([BIN / "t3/t3", "environment", args[0], "--base-dir", OWN / ".t3", *args[1:]], capture_output=True, text=True, timeout=90, env=clean(), **more)


def link(doc):
    """This machine's agents may work in another machine of the owner."""
    if doc.get("replaces"):
        t3("unlink", doc["replaces"])
    done = t3("link", "--from", "-", "--access", "full-access", input=f"http://127.0.0.1:{doc['local']} {doc['credential']}\n")
    if done.returncode:
        raise RuntimeError((done.stdout + done.stderr).replace(doc["credential"], "CODE")[:300])
    return {}


DOOR = """#!/bin/sh
# The first machine of the owner that answers. The connection stays open for what comes next.
for host in {doors}; do ssh -n "$host" true 2>/dev/null && echo "$host" && exit 0; done
echo "none of the owner's machines answers: {doors}" >&2; exit 1
"""
REMOTE = """#!/bin/sh
# git push of a GitHub repository, through a machine of the owner that publishes. $2 is its address.
while read -r line; do
  case "$line" in
    capabilities) printf 'connect\\n\\n' ;;
    "connect git-receive-pack") door=$(fleet-cloud-door) || exit 1; echo; exec ssh "$door" fleet-cloud-publish receive "$(printf %s "$2" | sed -E 's#^https://github.com/##; s#/+$##; s#[.]git$##')" ;;
    connect*) echo fallback ;;
    *) exit 1 ;;
  esac
done
"""
GH = '''#!/usr/bin/env python3
"""gh as the owner. The network of this session limits the GitHub API, so the commands run in a machine of the owner."""
import os, re, shlex, subprocess, sys

args, real = sys.argv[1:], "{real}"
if not args or args[0] in ("auth", "config", "version", "--version", "help", "--help", "completion") or args[:2] == ["pr", "checkout"]:
    os.execv(real, [real, *args])
git = lambda *more: subprocess.run(["git", *more], capture_output=True, text=True).stdout.strip()
found = re.fullmatch(r"(?:https://github[.]com/|git@github[.]com:)([^/]+/[^/]+?)(?:[.]git)?/?", git("config", "remote.origin.url"))
branch = git("branch", "--show-current")
if args[0] == "pr" and len(args) > 1 and branch:
    if args[1] == "create" and not {"--head", "-H"} & set(args) and not any(part.startswith("--head=") for part in args):
        args += ["--head", branch]
    elif args[1] in ("view", "diff", "checks", "merge", "close", "edit", "ready", "comment", "reopen") and (len(args) == 2 or args[2].startswith("-")):
        args.insert(2, branch)
if args[0] in ("pr", "issue", "release"):
    # A file of this machine does not exist there.
    for name, text in (("--body-file", "--body"), ("--notes-file", "--notes")):
        for at in [at for at, part in enumerate(args[:-1]) if part == name and args[at + 1] != "-"]:
            args[at:at + 2] = [text, open(args[at + 1]).read()]
door = subprocess.run(["fleet-cloud-door"], stdout=subprocess.PIPE, text=True).stdout.strip() or sys.exit(1)
os.execvp("ssh", ["ssh", door, shlex.join(["fleet-cloud-publish", "gh", found[1] if found else "-", *args])])
'''


FLEET = '''#!/usr/bin/env python3
"""Fleet in a cloud machine. Groups and other machines are asked to a machine of the owner, which knows them all."""
import os, shlex, subprocess, sys

args, real = sys.argv[1:], "{real}"
own = args[:args.index("--")] if "--" in args else args
away = args[:1] in (["pool"], ["route"], ["inspect"]) or args[:1] == ["run"] and any(part.split("=")[0] in ("--pool", "--machine") for part in own)
if args[:1] == ["cloud"]:
    os.execvp("ssh", ["ssh", "{controller}", shlex.join([".local/bin/fleet-cloud", *args[1:]])])
if not away:
    os.execv(real, [real, *args])
if args[0] == "run" and "--home" not in own:
    sys.exit("This folder does not exist in the other machines. Add --home, and give full paths or a repository to the command.")
door = subprocess.run(["fleet-cloud-door"], stdout=subprocess.PIPE, text=True).stdout.strip() or sys.exit(1)
os.execvp("ssh", ["ssh", door, "PATH=$HOME/.local/bin:$PATH " + shlex.join(["fleet", *args])])
'''


def command(name, text, **values):
    path = OWN / ".local/bin" / name
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    path.unlink(missing_ok=True)
    path.write_text(text)
    path.chmod(0o700)


def ssh(doc):
    """SSH to every other machine and from them, and GitHub and the groups of machines through `doors`. Returns the public key."""
    if not shutil.which("ssh"):
        for args in (("update", "-qq"), ("install", "-y", "-qq", "openssh-client")):
            subprocess.run(["apt-get", *args], capture_output=True, timeout=150, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    folder = Path.home() / ".ssh"
    folder.mkdir(mode=0o700, exist_ok=True)
    key = folder / "fleet"
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "fleet-cloud-" + doc["name"], "-f", key], check=True, timeout=30)
    rows = ["# Written by Fleet"]
    for name, address, user in doc["hosts"]:
        rows += [f"Host {name}", f"  HostName {address}", f"  User {user}"]
    rows += ["Host *", f"  ProxyCommand {BIN}/tailscale/tailscale --socket {SOCKET} nc %h %p", f"  IdentityFile {key}", "  StrictHostKeyChecking accept-new",
             "  ConnectTimeout 8", "  ServerAliveInterval 20", "  ControlMaster auto", f"  ControlPath {folder}/open-%C", "  ControlPersist 120"]
    (folder / "config").write_text("\n".join(rows) + "\n")
    tailscale("set", "--ssh")
    if doc.get("doors"):
        real = next((path for path in ("/usr/local/bin/gh", "/usr/bin/gh") if os.path.exists(path)), "gh")
        command("fleet-cloud-door", DOOR, doors=" ".join(doc["doors"]))
        command("git-remote-fleet", REMOTE)
        command("gh", GH, real=real)
        subprocess.run(["git", "config", "--global", "url.fleet::https://github.com/.pushInsteadOf", "https://github.com/"], env=clean(), check=True, timeout=20)
    return {"key": key.with_suffix(".pub").read_text().strip()}


def leave(doc):
    """End the access to the other machines, forget every key and go out of the private network."""
    for environment in doc["environments"]:
        t3("unlink", environment)
    for path in (HOME / "keys", OWN / ".config/gh", Path.home() / ".ssh/fleet", HOME / "relays.json"):
        shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
    threading.Timer(2, tailscale, ("logout",)).start()
    return {}


def own():
    """A new session can start from a saved disk of another one, and two machines must never share an identity."""
    session = os.environ.get("CLAUDE_CODE_REMOTE_SESSION_ID", "")
    mark = HOME / "owner"
    if not session or mark.exists() and mark.read_text() == session:
        return
    # A machine that entered the network before this mark existed is its own.
    if HOME.exists() and any(HOME.iterdir()) and (mark.exists() or not (HOME / "node.json").exists()):
        for path in HOME.glob("*.pid"):
            try:
                if str(HOME).encode() in Path(f"/proc/{int(path.read_text())}/cmdline").read_bytes() or path.name == "agent.pid":
                    os.killpg(int(path.read_text()), 9)
            except (OSError, ValueError):
                pass
        time.sleep(0.5)
        shutil.rmtree(HOME)
        shutil.rmtree(OWN, ignore_errors=True)
    HOME.mkdir(mode=0o700, exist_ok=True)
    mark.write_text(session)


def ensure():
    """Start what is not answering. Returns what had to be started."""
    own()
    HOME.mkdir(mode=0o700, exist_ok=True)
    (HOME / "tailscale").mkdir(mode=0o700, exist_ok=True)
    install()
    links()
    started = [name for name, (alive, _) in SERVICES.items() if not alive()]
    for name in started:
        SERVICES[name][1]()
    missing = [name for name in started if not until(SERVICES[name][0], 40)]
    if "tailscaled" in started and "tailscaled" not in missing:
        until(lambda: network()[0] in ("Running", "NeedsLogin"), 20)
    return started, missing


def boot():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def status():
    state, address = network()
    heard = HOME / "heard"
    joined = json.loads((HOME / "node.json").read_text()) if (HOME / "node.json").exists() else {}
    return {"name": joined.get("name"), "network": state, "address": address, "boot": boot(), "uptime": int(float(Path("/proc/uptime").read_text().split()[0])),
            "t3": answers(T3_PORT, "/"), "load": os.getloadavg()[0], "at": int(time.time()), "heard": int(heard.stat().st_mtime) if heard.exists() else 0}


def join(name, key, digest):
    held = HOME / "node.json"
    # The network forgets a machine that slept for long. It may come back with a new key, under the same name only.
    if held.exists() and (network()[0] == "Running" or json.loads(held.read_text())["name"] != name):
        return "already joined"
    secret = HOME / "key"
    with open(os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write(key)
    try:
        done = tailscale("up", f"--auth-key=file:{secret}", "--hostname=" + name, "--accept-dns=false", "--accept-routes=false", "--timeout=90s", timeout=120)
    finally:
        secret.unlink(missing_ok=True)
    if done.returncode:
        return "network refused: " + done.stderr.replace(key, "KEY").strip()[-300:]
    held.write_text(json.dumps({"name": name, "token": digest}))
    subprocess.run([BIN / "t3/t3", "environment", "name", "--base-dir", OWN / ".t3", name], capture_output=True, timeout=60, env=clean())
    return "joined"


def hook():
    doc = json.load(sys.stdin)
    prompt = doc.get("prompt", "") if doc["hook_event_name"] == "UserPromptSubmit" else None
    asked = prompt is not None and (JOIN.fullmatch(prompt) or WAKE.fullmatch(prompt))
    if prompt is not None and not asked:
        return
    try:
        if prompt is not None:
            update()
        started, missing = ensure()
        if asked:
            (HOME / "heard").touch()
        line = {"started": started, "missing": missing}
        if asked and asked.re is JOIN:
            line["join"] = join(*asked.groups())
        text = "FLEET_NODE " + json.dumps({**line, **status()})
    except (Exception, SystemExit) as error:
        text = "FLEET_NODE " + json.dumps({"error": type(error).__name__ + ": " + re.sub(r"tskey-\S+", "KEY", str(error))[:300], "at": int(time.time())})
    # A blocked message never reaches the model: it costs nothing and leaves no key in the conversation.
    print(json.dumps({"decision": "block", "reason": text}) if asked else text)


class Agent(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def answer(self, code, doc):
        data = json.dumps(doc).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        try:
            held = json.loads((HOME / "node.json").read_text())["token"]
        except (OSError, ValueError, KeyError):
            return False
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), held)

    def do_GET(self):
        if self.path == "/":
            return self.answer(200, {"version": VERSION})
        if self.path != "/status" or not self.allowed():
            return self.answer(403, {})
        self.answer(200, status())

    def do_POST(self):
        simple = {"/github": github, "/peers": lambda doc: relays("peers", doc["peers"]), "/link": link, "/ssh": ssh, "/leave": leave}
        if self.path not in ("/pair", "/setup", *simple) or not self.allowed():
            return self.answer(403, {})
        if self.path in simple:
            try:
                doc = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1 << 16)))
                return self.answer(200, simple[self.path](doc) or {})
            except Exception as error:
                return self.answer(500, {"error": f"{type(error).__name__}: {error}"[:400]})
        if self.path == "/setup":
            with tempfile.TemporaryFile(dir=HOME) as file:
                left = min(int(self.headers.get("Content-Length") or 0), 1 << 27)
                while left > 0 and (part := self.rfile.read(min(left, 1 << 20))):
                    file.write(part)
                    left -= len(part)
                file.seek(0)
                try:
                    return self.answer(200, setup(file))
                except Exception as error:
                    return self.answer(500, {"error": f"{type(error).__name__}: {error}"[:600]})
        done = subprocess.run([BIN / "t3/t3", "auth", "pairing", "create", "--base-dir", OWN / ".t3", "--ttl", "5m", "--label", "fleet", "--json"],
                              capture_output=True, text=True, timeout=60, env=clean())
        try:
            self.answer(200, {"credential": json.loads(done.stdout)["credential"]})
        except (ValueError, KeyError):
            self.answer(500, {"exit": done.returncode})


if __name__ == "__main__":
    os.umask(0o077)
    match sys.argv[1:]:
        case ["install"]:
            os.umask(0o022)
            install()
        case ["hook"]:
            hook()
        case ["agent"]:
            relays()
            ThreadingHTTPServer(("127.0.0.1", AGENT_PORT), Agent).serve_forever()
        case _:
            raise SystemExit(__doc__)
