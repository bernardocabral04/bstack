"""Cloud sessions of Claude Code as machines of the owner's T3 Code.

    fleet cloud create NAME PROFILE   open a session, enter the private network, link it to T3 and install the profile
    fleet cloud setup NAME [PROFILE]  send the profile and the pool keys again
    fleet cloud wake NAME             wake it now and repair what is missing
    fleet cloud mesh                  link every machine with every other, in both directions, with full access
    fleet cloud list                  what answers now
    fleet cloud off NAME              take back its access, stop keeping it and unlink it. The session stays in Claude
    fleet cloud keep                  one pass over every kept machine. Meant for a scheduler, once a minute
    fleet cloud gate                  the door of this T3 for machines with the tag of the cloud ones. Runs until stopped
    fleet cloud publish               send cloud_node.py to its private repository, and cloud_publish.py to the publishers
    fleet cloud deploy                install this controller in the machine named as `controller`, with its schedule

With `controller` in the configuration, everything but gate and deploy runs there by SSH, so that one machine has the state.
The sessions are opened and woken by the command line of Claude Code, with its own login. cloud_node.py runs in them, from a
private repository of the owner. Its hook answers these messages, so they reach no model. A profile is a Git bundle of an Agent
Home, with contexts, skills, plugins and, in config/cpa.json, its pools. `personal` is the one installed here. Git there acts
as this user of gh, whose key is sent again whenever it changes. ~/.config/fleet/cloud.json names everything. Secrets stay in
private files, and each machine has a private folder in ~/.local/state/fleet/cloud.
"""
import asyncio
import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pty
import re
import secrets
import select
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from . import cloud_gate

CONFIG, STATE = ".config/fleet/cloud.json", ".local/state/fleet/cloud"
API = "https://api.tailscale.com/api/v2"
FIELDS = {"version": int, "repository": str, "environmentId": str, "tag": str, "networkSecret": str, "poolHost": str, "keys": str, "profiles": str, "fleet": str, "machines": dict, "gate": list, "publishers": list, "controller": str, "login": str}
EVERY = 150
NAME = re.compile(r"[a-z][a-z0-9-]{2,30}")


class Problem(Exception):
    pass


def here():
    return Path.home() / STATE


def private_text(path):
    """A file of this user that nobody else can read."""
    path = Path(path).expanduser()
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Problem(f"{path.name} is not private")
    return path.read_text().strip()


def config():
    try:
        doc = json.loads(private_text(Path.home() / CONFIG))
        good = (set(doc) == set(FIELDS) and all(type(doc[name]) is kind for name, kind in FIELDS.items()) and doc["version"] == 1
                and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", doc["repository"]) and re.fullmatch(r"env_[A-Za-z0-9]{10,60}", doc["environmentId"])
                and re.fullmatch(r"tag:[a-z0-9-]{1,50}", doc["tag"]) and re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", doc["poolHost"]))
    except FileNotFoundError:
        raise Problem("missing ~/" + CONFIG) from None
    except (OSError, ValueError, KeyError, TypeError):
        good = False
    if not good:
        raise Problem("invalid ~/" + CONFIG)
    return doc


def program(name, *places):
    found = next((str(path) for path in places if path.is_file()), None) or shutil.which(name)
    return found or missing(name)


def missing(name):
    raise Problem(name + " is not installed")


def t3(*args, **more):
    return subprocess.run([program("t3", Path.home() / ".t3/bin/t3"), "environment", *args], capture_output=True, text=True, timeout=60, **more)


def private(path, text):
    fresh = path.with_name(path.name + ".new")
    with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write(text)
    os.replace(fresh, path)


def fetch(url, data=None, timeout=30, **headers):
    return json.loads(urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=timeout).read())


def join_text(name):
    """A one-use key for one ephemeral machine that can start no connection in the network."""
    tag, secret = config()["tag"], private_text(config()["networkSecret"])
    form = {"client_id": secret.split("-")[2], "client_secret": secret, "grant_type": "client_credentials"}
    token = fetch(API + "/oauth/token", urllib.parse.urlencode(form).encode())["access_token"]
    body = {"capabilities": {"devices": {"create": {"reusable": False, "ephemeral": True, "preauthorized": True, "tags": [tag]}}}, "expirySeconds": 900, "description": name}
    doc = fetch(API + "/tailnet/-/keys", json.dumps(body).encode(), Authorization="Bearer " + token, **{"Content-Type": "application/json"})
    made = doc["capabilities"]["devices"]["create"]
    if made["tags"] != [tag] or not made["ephemeral"] or made["reusable"]:
        raise Problem("the key is wider than asked")
    path = here() / name / "token"
    if not path.exists():
        private(path, secrets.token_urlsafe(32))
    return f"fleet join {name} {doc['key']} {hashlib.sha256(path.read_text().encode()).hexdigest()}"


def held(name):
    return json.loads((here() / name / "machine.json").read_text())


def save(name, **changes):
    path = here() / name / "machine.json"
    private(path, json.dumps({**(json.loads(path.read_text()) if path.exists() else {}), **changes}, indent=2) + "\n")


def log(name, text):
    with open(here() / name / "log", "a") as file:
        file.write(time.strftime("%F %T ") + text + "\n")
    print(name + ": " + text, flush=True)


def ask(name, path="/status", method="GET", timeout=8):
    token = (here() / name / "token").read_text()
    return fetch(f"http://{held(name)['address']}:18881{path}", timeout=timeout, Authorization="Bearer " + token) if method == "GET" else json.loads(
        urllib.request.urlopen(urllib.request.Request(f"http://{held(name)['address']}:18881{path}", method=method, headers={"Authorization": "Bearer " + token}), timeout=60).read())


def answers(name):
    for _ in range(2):
        try:
            return ask(name)
        except (OSError, ValueError, KeyError):
            time.sleep(2)
    return None


def host(address):
    """The name in the private network. T3 accepts it without https because the network encrypts."""
    done = subprocess.run([program("tailscale"), "status", "--json"], capture_output=True, text=True, timeout=20)
    return next(peer["DNSName"].rstrip(".") for peer in json.loads(done.stdout)["Peer"].values() if address in peer["TailscaleIPs"])


def claude(*args):
    """The command line of Claude Code with the login of these sessions, and nothing of another account."""
    login = Path(config()["login"]).expanduser()
    if not login.is_dir():
        raise Problem("no login for the command line")
    env = {"HOME": str(Path.home()), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "USER": os.environ.get("USER", ""), "TERM": "xterm-256color", "CLAUDE_CONFIG_DIR": str(login)}
    return [program("claude", Path.home() / ".local/bin/claude"), *args], env


def message(name, text="fleet wake"):
    """One message to the session, by stdin, so that a key never shows in the list of processes."""
    argv, env = claude("-p", "--cloud", held(name)["session"].rsplit("/", 1)[-1], "--output-format", "json")
    done = subprocess.run(argv, input=text, env=env, cwd=here(), capture_output=True, text=True, timeout=60)
    try:
        sent = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        sent = {"error": done.stderr[-200:]}
    if sent.get("ok") is not True:
        raise Problem("command line: " + re.sub(r"tskey-\S+", "KEY", str(sent.get("error")))[:200])


def begin():
    """A new session in the chosen environment. The command needs a terminal and a checkout, which stays empty here."""
    cfg, folder = config(), here() / "checkout"
    if not (folder / ".git").exists():
        # Without files, nothing of that repository can run in this machine.
        output("git", "clone", "-q", "--no-checkout", f"https://github.com/{output('gh', 'api', 'user', '-q', '.login')}/{cfg['repository']}.git", str(folder))
    argv, env = claude("--cloud", "fleet wake", "--model", "haiku", "--settings", json.dumps({"remote": {"defaultEnvironmentId": cfg["environmentId"]}}))
    # A new login would stop at the welcome screens.
    welcome = Path(env["CLAUDE_CONFIG_DIR"]) / ".claude.json"
    doc = json.loads(welcome.read_text()) if welcome.exists() else {}
    if not doc.get("hasCompletedOnboarding"):
        private(welcome, json.dumps({**doc, "hasCompletedOnboarding": True}))
    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(folder)
        os.execvpe(argv[0], argv, env)
    seen, trusted, end = "", False, time.monotonic() + 90
    try:
        while time.monotonic() < end:
            if select.select([terminal], [], [], 0.5)[0]:
                # The end is an empty read or an error, depending on the system.
                try:
                    part = os.read(terminal, 65536)
                except OSError:
                    part = b""
                if not part:
                    break
                seen += part.decode(errors="replace")
            # Terminals draw the spaces in different ways.
            if not trusted and "Yes,Itrustthisfolder" in re.sub(r"\x1b\[[0-9;?<>=]*[A-Za-z]|\s", "", seen):
                trusted = True
                for key in (b"\x1b[B", b"\r"):
                    time.sleep(0.7)
                    os.write(terminal, key)
            if found := re.search(r"claude\.ai/code/(session_[A-Za-z0-9]{10,})[^A-Za-z0-9]", seen):
                return "https://claude.ai/code/" + found[1]
    finally:
        # It is the leader of its own group, and the session already lives in the cloud.
        try:
            os.killpg(pid, 9)
        except (ProcessLookupError, PermissionError):
            pass
        os.close(terminal)
        os.waitpid(pid, 0)
    raise Problem("no session: " + re.sub(r"\x1b\[[0-9;?<>=]*[A-Za-z]|\s+", " ", seen)[-200:])


def addresses(name):
    """Where the private network has a machine with this name."""
    done = subprocess.run([program("tailscale"), "status", "--json"], capture_output=True, text=True, timeout=20)
    return {ip for peer in (json.loads(done.stdout)["Peer"] or {}).values() if peer["HostName"] == name for ip in peer["TailscaleIPs"] if "." in ip}


def connect(name):
    """Enter the private network with a new key. Nobody reads the answer: the machine shows up in the network."""
    before, end = addresses(name), time.monotonic() + 120
    message(name, join_text(name))
    while time.monotonic() < end:
        for address in addresses(name) - before or addresses(name):
            save(name, address=address)
            if answers(name):
                return log(name, "in the private network")
        time.sleep(1)
    raise Problem("the machine did not enter the private network")


def settle(name):
    """Link with T3. Only what is missing."""
    now = {"address": held(name)["address"]}
    environment = fetch(f"http://{now['address']}:19000/.well-known/t3/environment")["environmentId"]
    # After a long sleep the machine comes back with another address, or as another T3.
    if any(other != name and held(other).get("keep") and (held(other).get("link") or [""])[0] == environment for other in machines()):
        raise Problem("another machine has the same T3 identity")
    where = host(now["address"])
    if held(name).get("link") != [environment, where]:
        if held(name).get("link"):
            t3("unlink", held(name)["link"][0])
        code = ask(name, "/pair", "POST")["credential"]
        done = t3("link", "--from", "-", "--access", "full-access", input=f"http://{where}:19000 {code}\n")
        if done.returncode:
            raise Problem("link: " + (done.stdout + done.stderr).replace(code, "CODE")[:300])
        save(name, link=[environment, where])
        log(name, "linked to T3")


def output(*argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=True).stdout.strip()


def packed_profile(profile):
    """The Git bundle of a profile, from its private repository or from a folder of bundles. The personal one is made from here."""
    where = config()["profiles"]
    if profile != "personal" and not where.startswith("https://"):
        path = Path(where).expanduser() / (profile + ".bundle")
        if not path.is_file():
            raise Problem("no bundle of the profile " + profile)
        return path
    if profile != "personal":
        path, source = here() / (profile + ".bundle"), here() / "profiles" / profile
        if not source.exists():
            output("git", "clone", "-q", "--bare", "--branch", "main", where.replace("{}", profile), str(source))
        output("git", "-C", str(source), "fetch", "-q", "origin", "+main:main")
        output("git", "-C", str(source), "bundle", "create", "-q", str(path), "main")
        return path
    path = here() / "personal.bundle"
    source = str(Path.home() / ".agents")
    output("git", "-C", source, "bundle", "create", "-q", str(path), "main")
    return path


def call(name, path, doc=None, timeout=120):
    """One of the POST requests of cloud_node.py."""
    asked = urllib.request.Request(f"http://{held(name)['address']}:18881{path}", data=json.dumps(doc or {}).encode(), headers={"Authorization": "Bearer " + (here() / name / "token").read_text()})
    try:
        return json.loads(urllib.request.urlopen(asked, timeout=timeout).read())
    except urllib.error.HTTPError as error:
        raise Problem(f"{name} {path}: " + error.read().decode(errors="replace")[:300]) from None


def own(peer, *args, text=None):
    """T3 of a machine of the owner: this one, or another by SSH."""
    ssh = config()["machines"][peer].get("ssh")
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh, "PATH=$HOME/.t3/bin:$HOME/.local/bin:$PATH t3 " + shlex.join(args)] if ssh else [program("t3", Path.home() / ".t3/bin/t3"), *args]
    done = subprocess.run(argv, input=text, capture_output=True, text=True, timeout=90)
    if done.returncode:
        raise Problem(f"{peer}: T3 refused {args[0]} {args[1]}")
    return done.stdout


def ports():
    """A local port for each peer, the same in every machine and never reused."""
    path = here() / "peers.json"
    known = json.loads(path.read_text()) if path.exists() else {}
    for peer in [*config()["machines"], *machines()]:
        known.setdefault(peer, 21000 + len(known))
    private(path, json.dumps(known))
    return known


PUBLISHER, CONTROLLER = ".local/bin/fleet-cloud-publish", ".local/share/fleet/cloud-controller"
LAUNCHER = """#!/bin/sh
PATH="$HOME/.local/bin:$HOME/.t3/bin:$PATH" exec python3 -IB -c 'import os, sys
sys.path.insert(0, os.path.expanduser("~/{0}"))
from fleet_anthropic import cloud_machines
sys.exit(cloud_machines.main(sys.argv[1:]))' "$@"
""".replace("{0}", CONTROLLER)
SERVICE = """[Unit]
Description=Keep the owner's cloud machines awake and linked
[Service]
Type=oneshot
ExecStart=%h/.local/bin/fleet-cloud keep
TimeoutStartSec=600
"""
TIMER = """[Unit]
Description=Every minute
[Timer]
OnBootSec=60
OnUnitInactiveSec=45
[Install]
WantedBy=timers.target
"""


def at(peer, script, text=None):
    """A shell line in a machine of the owner: this one, or another by SSH."""
    alias = config()["machines"][peer].get("ssh")
    done = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", alias, script] if alias else ["/bin/sh", "-c", script], input=text, capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise Problem(f"{peer}: " + done.stderr.strip()[-200:])
    return done.stdout


def ssh(name, others):
    """SSH between this machine and every other one, in both directions, and GitHub through the publisher."""
    cfg = config()
    hosts = [[peer, spec["address"], spec["user"]] for peer, spec in cfg["machines"].items()] + [[other, held(other)["address"], "root"] for other in others]
    local = next(peer for peer, spec in cfg["machines"].items() if not spec.get("ssh"))
    want = hashlib.sha256(json.dumps([hosts, cfg["publishers"], local]).encode()).hexdigest()
    if held(name).get("ssh") == want:
        return
    key = call(name, "/ssh", {"name": name, "hosts": hosts, "doors": cfg["publishers"]}, timeout=360)["key"]
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{60,80} fleet-cloud-" + name, key):
        raise Problem("unexpected key")
    for peer in cfg["machines"]:
        at(peer, FORGET.format(name) + "; cat >> ~/.ssh/authorized_keys", f'from="100.64.0.0/10" {key}\n')
    save(name, ssh=want)
    log(name, "SSH with every machine")


# The file is rewritten in place, with its mode and owner.
FORGET = "f=~/.ssh/authorized_keys; t=$(mktemp) && grep -v ' fleet-cloud-{}$' $f > $t; cat $t > $f; rm -f $t"


def goes_to(name, peer, there, mint, local):
    """The agents of `name` may work in `peer`. The first visit can take longer than T3 waits, so there are two tries."""
    goes = held(name).get("goes", {})
    if goes.get(peer) == there:
        return
    for left in (1, 0):
        code = mint()
        try:
            call(name, "/link", {"local": local, "credential": code, "replaces": (goes.get(peer) or [None])[0]})
            break
        except Problem:
            if not left:
                raise
    save(name, goes={**goes, peer: there})
    log(name, "may work in " + peer)


def comes_from(name, peer, me):
    """The agents of `peer`, another machine of the owner, may work in `name`."""
    comes = held(name).get("comes", {})
    if comes.get(peer) == me:
        return
    known = own(peer, "environment", "list")
    if me[0] in known and me[1] not in known:
        own(peer, "environment", "unlink", me[0])
    if me[1] not in known:
        own(peer, "environment", "link", "--from", "-", "--access", "full-access", text=f"http://{me[1]}:19000 {call(name, '/pair')['credential']}\n")
    save(name, comes={**comes, peer: me})
    log(name, "opened to " + peer)


def mesh():
    """Every kept machine that answers, with every other one. Only the missing links are made, and one failure stops no other."""
    fixed, local, failed = config()["machines"], ports(), []

    def attempt(name, peer, work):
        try:
            work()
        except (Problem, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            failed.append(f"{name} and {peer}")
            log(name, f"no link with {peer}: " + str(error)[:160].replace("\\n", " "))

    alive = [name for name in machines() if held(name).get("keep") and answers(name)]
    for name in alive:
        others = [other for other in alive if other != name]
        call(name, "/peers", {"peers": [[local[peer], spec["address"], spec["port"]] for peer, spec in fixed.items()]
                              + [[local[other], held(other)["address"], 19000] for other in others]})
        me = held(name)["link"]
        for peer, spec in fixed.items():
            attempt(name, peer, lambda: goes_to(name, peer, [spec["environment"], me[0]], lambda: json.loads(
                own(peer, "auth", "pairing", "create", "--ttl", "5m", "--label", name, "--json"))["credential"], local[peer]))
            # The controller has its own link since the machine was created.
            if spec.get("ssh"):
                attempt(name, peer, lambda: comes_from(name, peer, me))
        attempt(name, "SSH", lambda: ssh(name, others))
        for other in others:
            attempt(name, other, lambda: goes_to(name, other, [held(other)["link"][0], me[0]], lambda: call(other, "/pair")["credential"], local[other]))
    if failed:
        raise Problem("no link between " + ", ".join(failed))


def off(name):
    """Take back every access before letting the session go."""
    doc = held(name)
    save(name, keep=False)
    try:
        call(name, "/leave", {"environments": [there[0] for there in doc.get("goes", {}).values()]})
    except (Problem, OSError, ValueError) as error:
        log(name, "did not close its side: " + str(error)[:200])
    for peer in config()["machines"] if doc.get("ssh") else ():
        at(peer, FORGET.format(name))
    for peer in doc.get("comes", {}):
        own(peer, "environment", "unlink", doc["link"][0])
    for other in machines():
        if name in held(other).get("goes", {}):
            goes = held(other)["goes"]
            goes.pop(name)
            save(other, goes=goes)
    if doc.get("link"):
        t3("unlink", doc["link"][0])
        save(name, link=None, goes={}, comes={})


def gate():
    """T3 of this machine for the cloud ones. The other machines of the owner run cloud_gate.py by themselves."""
    address, port = config()["gate"]
    asyncio.run(cloud_gate.main(address, port, config()["tag"]))


def publish():
    """The program of the machines, in the private repository that they start from, and the one of the publishers."""
    for peer in config()["publishers"]:
        at(peer, f"umask 077; mkdir -p ~/.local/bin && cat > ~/{PUBLISHER}.new && chmod 700 ~/{PUBLISHER}.new && mv ~/{PUBLISHER}.new ~/{PUBLISHER}",
           "#!/usr/bin/env python3\n" + Path(__file__).with_name("cloud_publish.py").read_text())
    program_file = Path(__file__).with_name("cloud_node.py")
    with tempfile.TemporaryDirectory() as folder:
        def git(*args):
            return output("git", "-C", folder, *args)
        output("git", "clone", "-q", "--depth=1", f"https://github.com/{output('gh', 'api', 'user', '-q', '.login')}/{config()['repository']}.git", folder)
        shutil.copyfile(program_file, Path(folder) / "node.py")
        if not git("status", "--porcelain"):
            return print("already published")
        git("-c", "user.name=Fleet", "-c", "user.email=fleet@example.invalid", "commit", "-qam", "Update from Fleet")
        git("push", "-q")
        print("published " + git("rev-parse", "--short", "HEAD"))


def deploy():
    """This very version in the controller. Its configuration and its secrets are the owner's to put there."""
    peer = config()["controller"]
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as tar:
        for path in sorted(Path(__file__).parent.glob("cloud_*.py")) + [Path(__file__).with_name("__init__.py")]:
            tar.add(path, "fleet_anthropic/" + path.name)
    at(peer, f"umask 077; rm -rf ~/{CONTROLLER}.new && mkdir -p ~/{CONTROLLER}.new ~/.local/bin ~/.config/systemd/user && base64 -d | tar -x -C ~/{CONTROLLER}.new && rm -rf ~/{CONTROLLER} && mv ~/{CONTROLLER}.new ~/{CONTROLLER}",
       base64.b64encode(packed.getvalue()).decode())
    for path, text in ((".local/bin/fleet-cloud", LAUNCHER), (".config/systemd/user/fleet-cloud-keep.service", SERVICE), (".config/systemd/user/fleet-cloud-keep.timer", TIMER)):
        at(peer, f"cat > ~/{path}", text)
    at(peer, "chmod 700 ~/.local/bin/fleet-cloud && systemctl --user daemon-reload && systemctl --user enable -q --now fleet-cloud-keep.timer")
    print("installed in " + peer)


def account():
    """The owner in GitHub, as gh and git know them here."""
    return {"key": output("gh", "auth", "token"), "user": output("gh", "api", "user", "-q", ".login"),
            "name": output("git", "config", "--global", "user.name"), "email": output("git", "config", "--global", "user.email")}


def pools(bundle, profile):
    """(pools, agents) that the profile itself declares, read from its last commit."""
    with tempfile.TemporaryDirectory() as folder:
        def git(*args):
            return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, timeout=30, check=True).stdout
        git("init", "-q", "--bare")
        git("fetch", "-q", str(bundle), "main:main")
        named = "profile.json" in git("ls-tree", "--name-only", "main").split()
        if (json.loads(git("show", "main:profile.json"))["profile"] if named else "personal") != profile:
            raise Problem("the bundle is of another profile")
        found = json.loads(git("show", "main:config/cpa.json"))["pools"]
        active = [agent for agent in ("claude", "codex") if agent in json.loads(git("show", "main:config.json"))["active"]]
    out = {name: {"title": pool["label"], "port": pool["port"], "color": pool["accentColor"]} for name, pool in found.items()}
    if not all(NAME.fullmatch(name) and type(pool["port"]) is int and 0 < pool["port"] < 65536 and re.fullmatch(r"[A-Za-z0-9 .-]{1,30}", pool["title"])
               and re.fullmatch(r"#[0-9a-fA-F]{6}", pool["color"]) for name, pool in out.items()):
        raise Problem("unexpected pools in the profile")
    return out, active


def setup(name, profile):
    """Contexts, skills, plugins, projects and pools. Everything crosses only the private network."""
    cfg = config()
    bundle, owner = packed_profile(profile), account()
    given, active = pools(bundle, profile)
    doc = json.dumps({"machine": name, "profile": profile, "host": cfg["poolHost"], "pools": given, "agents": active, "github": owner, "controller": next(peer for peer, spec in cfg["machines"].items() if not spec.get("ssh")),
                      **({"inventory": json.loads(output(os.environ.get("FLEET_CLI", "fleet"), "inventory", "export", "--json"))["data"]} if profile == "personal" else {})}).encode()
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as tar:
        def add(path, data, mode):
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), mode
            tar.addfile(info, io.BytesIO(data))
        add("setup.json", doc, 0o600)
        add("profile.bundle", bundle.read_bytes(), 0o600)
        add("fleet", Path(cfg["fleet"]).expanduser().read_bytes(), 0o700)
        for pool in given:
            add("keys/" + pool, private_text(Path(cfg["keys"]).expanduser() / pool).encode(), 0o600)
    token = (here() / name / "token").read_text()
    asked = urllib.request.Request(f"http://{held(name)['address']}:18881/setup", data=packed.getvalue(), headers={"Authorization": "Bearer " + token})
    try:
        said = json.loads(urllib.request.urlopen(asked, timeout=300).read())
    except urllib.error.HTTPError as error:
        raise Problem("setup: " + error.read().decode(errors="replace")[:500]) from None
    save(name, profile=profile, pools=sorted(given), github=hashlib.sha256(owner["key"].encode()).hexdigest())
    log(name, f"profile {said['profile']}, pools {', '.join(said['pools'])}")


def create(name, profile):
    if (here() / name / "machine.json").exists():
        raise Problem("this name is in use")
    pools(packed_profile(profile), profile)
    begun = time.monotonic()
    (here() / name).mkdir(mode=0o700, exist_ok=True)
    save(name, session=begin(), keep=True, created=int(time.time()))
    connect(name)
    settle(name)
    setup(name, profile)
    mesh()
    save(name, said=int(time.time()))
    log(name, f"ready in {time.monotonic() - begun:.0f} s")


def wake(name):
    """A message, and a new key only when it does not come back to the private network by itself."""
    begun = time.monotonic()
    message(name)
    while not answers(name) and time.monotonic() - begun < 60:
        time.sleep(1)
    if not answers(name):
        connect(name)
    settle(name)
    save(name, said=int(time.time()))
    log(name, f"awake in {time.monotonic() - begun:.0f} s")


def machines():
    return sorted(path.parent.name for path in here().glob("*/machine.json"))


def renew(name):
    """The GitHub key of this Mac lasts hours. The machine gets the new one as soon as it changes."""
    if held(name).get("github") and hashlib.sha256(output("gh", "auth", "token").encode()).hexdigest() != held(name)["github"]:
        owner = account()
        asked = urllib.request.Request(f"http://{held(name)['address']}:18881/github", data=json.dumps(owner).encode(),
                                       headers={"Authorization": "Bearer " + (here() / name / "token").read_text()})
        urllib.request.urlopen(asked, timeout=60).read()
        save(name, github=hashlib.sha256(owner["key"].encode()).hexdigest())


def keep():
    for name in machines():
        doc = held(name)
        if not doc.get("keep"):
            continue
        if now := answers(name):
            # A session pauses about five minutes after its last message, and what was running stops with it.
            if time.time() - max(doc.get("said", 0), now.get("heard", 0)) > EVERY:
                try:
                    message(name)
                    renew(name)
                    save(name, said=int(time.time()), failures=0)
                except (Problem, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                    log(name, "message not confirmed: " + str(error)[:200])
            continue
        # After repeated failures try less often, up to once an hour.
        if time.time() < doc.get("tried", 0) + min(3600, 60 * 2 ** doc.get("failures", 0)):
            continue
        save(name, tried=int(time.time()))
        log(name, "silent, waking")
        try:
            wake(name)
            save(name, failures=0)
            # It may be back with another address or as a new T3.
            if (held(name).get("link") or None) != doc.get("link"):
                mesh()
        except (Problem, OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as error:
            save(name, failures=doc.get("failures", 0) + 1)
            log(name, "not awake: " + str(error)[:300])


def run(args):
    if args == ["deploy"]:
        return deploy() or 0
    if args != ["gate"] and (peer := config()["controller"]):
        alias = config()["machines"][peer]["ssh"]
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", alias, shlex.join([".local/bin/fleet-cloud", *args])], stdin=subprocess.DEVNULL).returncode
    if args == ["list"]:
        for name in machines():
            now, doc = answers(name), held(name)
            print(name, doc.get("profile", "-"), "answers, up " + str(now["uptime"] // 60) + " min" if now else "silent", "" if doc.get("keep") else "(not kept)")
        return 0
    if args == ["gate"]:
        return gate()
    if args == ["publish"]:
        return publish() or 0
    if not all(NAME.fullmatch(part) for part in args[1:]):
        raise SystemExit(__doc__)
    with open(here() / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if args == ["keep"] else 0))
        except BlockingIOError:
            return 0
        match args:
            case ["create", name, profile]:
                create(name, profile)
            case ["setup", name, *profile] if len(profile) < 2:
                setup(name, profile[0] if profile else held(name)["profile"])
            case ["wake", name]:
                wake(name)
            case ["keep"]:
                keep()
            case ["mesh"]:
                mesh()
            case ["off", name]:
                off(name)
            case _:
                raise SystemExit(__doc__)
    return 0


def main(args):
    os.umask(0o077)
    here().mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        return run(args)
    except Problem as problem:
        print("problem: " + str(problem), file=sys.stderr)
    except (OSError, ValueError, KeyError, StopIteration, subprocess.SubprocessError) as error:
        print("problem: " + type(error).__name__, file=sys.stderr)
    return 2
