"""Offline stand-in for the Docker/Podman commands that hosting.py uses. Starts no process.

The containers are lines of a JSON file. `on_stop`, when set, is a command that plays the runner's
drain: it runs with the container's environment before the container goes away.
"""

import json
import sys

IMAGE = "sha256:" + "1" * 64

ENGINE = r'''#!%s -I
import fcntl, hashlib, json, os, subprocess, sys
from pathlib import Path
here = Path(__file__).resolve().parent
args = sys.argv[1:]
lock = open(here / "engine.lock", "w")
def load():
    return json.loads((here / "engine.json").read_text())
def save(s):
    (here / "engine.tmp").write_text(json.dumps(s))
    os.replace(here / "engine.tmp", here / "engine.json")
def fail(text, code=1):
    print(text, file=sys.stderr)
    os._exit(code)
fcntl.flock(lock, fcntl.LOCK_EX)
s = load()
s["calls"].append(args)
save(s)
if s.get("down") or args[0] in s.get("broken", []):
    fail("Cannot connect to the engine")
if args[:2] == ["volume", "create"]:
    s["volumes"].append(args[2]); save(s); print(args[2])
elif args[:2] == ["volume", "ls"]:
    print("\n".join(["other", *s["volumes"]]))
elif args[:2] == ["image", "inspect"]:
    if args[2] != s["image"]:
        fail("No such image")
    print("[{}]")
elif args[0] == "ps":
    print(s["garbage"] if "garbage" in s else "\n".join(c["id"] + " " + n for n, c in s["containers"].items()))
elif args[0] == "run":
    name = args[args.index("--name") + 1]
    if name in s["containers"]:
        fail("name in use", 125)
    env = {}
    for flag, value in zip(args, args[1:]):
        if flag == "--env":
            key, _, given = value.partition("=")
            env[key] = given if "=" in value else os.environ[key]
    cid = hashlib.sha256((name + str(len(s["calls"]))).encode()).hexdigest()
    Path(args[args.index("--cidfile") + 1]).write_text(cid)
    s["containers"][name] = {"id": cid, "env": env}
    save(s)
    if s.get("run_fails"):
        fail("start failed", 126)
    print(cid)
elif args[0] in ("stop", "rm"):
    name = args[-1]
    name = next((n for n, c in s["containers"].items() if c["id"] == name), name)
    if name not in s["containers"]:
        fail("no such container")
    if args[0] == "stop":
        if s.get("stuck"):
            fail("did not stop")
        if s.get("on_stop"):
            fcntl.flock(lock, fcntl.LOCK_UN)
            subprocess.run(s["on_stop"], env={**os.environ, **s["containers"][name]["env"]})
            fcntl.flock(lock, fcntl.LOCK_EX)
            s = load()
    if args[0] == "rm" and s.get("immortal"):
        fail("cannot remove")
    s["containers"].pop(name, None)
    save(s)
    print(name)
else:
    fail("unknown command")
'''


class FakeEngine:
    def __init__(self, home):
        self.folder = home / "engine"
        self.folder.mkdir(mode=0o700)
        self.path = self.folder / "podman"
        self.path.write_text(ENGINE % sys.executable)
        self.path.chmod(0o700)
        self.write({"calls": [], "volumes": [], "containers": {}, "image": IMAGE})

    def write(self, state):
        (self.folder / "engine.json").write_text(json.dumps(state))

    @property
    def state(self):
        return json.loads((self.folder / "engine.json").read_text())

    def save(self, **changes):
        self.write({**self.state, **changes})

    def clear(self, *names):
        self.write({k: v for k, v in self.state.items() if k not in names})

    def settings(self, **changes):
        return {"engine": str(self.path), "image": IMAGE, "limit": 6, "maxMinutes": 120, "memoryMiB": 4096,
                "cpus": 2, **changes}
