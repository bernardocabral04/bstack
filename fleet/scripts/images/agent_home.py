"""Build a one-revision, offline Agent Home distribution for the Work plan only.

Never clone the personal repository or include its Git history. Read explicit
source blobs at an approved commit, then synthesize an empty local inventory.
"""

import argparse
import json
import os
import re
import subprocess as sp
from pathlib import Path

SOURCE = "59fb8d0cbd486e0da50bbc632cb0ea668f1b3df2"
MODULES = (
    "agent-home",
    "capabilities.py",
    "installation.py",
    "plugins.py",
    "context_paths.py",
    "skill_sources.py",
    "plugin_admin.py",
    "harness.mjs",
    "plugin_runtime.py",
    "native_plugins.py",
    "workspace_adapter.py",
    "agent-home-claude",
)
FILES = tuple("bin/" + n for n in MODULES) + ("harnesses/claude/harness.json",)
FORBIDDEN = re.compile(
    rb"(?i)(?:/Users/|/home/[^/]+/|tskey-|ghp_|github_pat_|BEGIN [A-Z ]*PRIVATE KEY|\bsk-[a-zA-Z0-9_-]{18,}|[\w.+-]+@[\w.-]+\.[a-z]{2,})"
)


def build(source, folder, port):
    if not (
        1024 <= port <= 65535
        and folder.is_absolute()
        and folder.resolve() == folder
        and not folder.exists()
    ):
        raise ValueError("use a new absolute destination and a private proxy port")
    if any((p / ".git").exists() for p in folder.parents):
        raise ValueError("destination inside checkout")
    folder.mkdir(mode=0o700)
    env = {
        "HOME": str(folder),
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Fleet",
        "GIT_COMMITTER_NAME": "Fleet",
        "GIT_AUTHOR_EMAIL": "lab@example.invalid",
        "GIT_COMMITTER_EMAIL": "lab@example.invalid",
        "GIT_AUTHOR_DATE": "2001-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z",
    }

    def git(repo, *args):
        return sp.check_output(
            ["git", "-C", repo, "-c", "core.hooksPath=/dev/null", *args],
            env=env,
            timeout=12,
            stderr=sp.DEVNULL,
        )

    for name in FILES:
        raw = git(source, "show", SOURCE + ":" + name)
        if not raw or len(raw) > 100000 or FORBIDDEN.search(raw) or b"\0" in raw:
            raise ValueError("source rejected: " + name)
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        if name in ("bin/agent-home", "bin/agent-home-claude"):
            path.chmod(0o700)
    generated = {
        "contexts/index.json": {},
        "skills-lock.json": {"version": 2, "skills": {}},
        "pools/work.json": {"port": port, "label": "Work", "accentColor": "#2266cc"},
        "fleet/machines.json": {},
        "fleet/devices.json": {},
        "config.json": {
            "active": ["claude"],
            "harnesses": {"claude": {}},
            "providers": {"cpa": {"origin": "http://127.0.0.1", "pools": ["work"]}},
        },
    }
    for name, obj in generated.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, sort_keys=True) + "\n")
    git(folder, "init", "-b", "main", "--quiet")
    git(folder, "add", "--", *FILES, *generated)
    tree = git(folder, "write-tree").decode().strip()
    rev = (
        git(folder, "commit-tree", tree, "-m", "Fleet cloud runtime " + SOURCE)
        .decode()
        .strip()
    )
    git(folder, "update-ref", "refs/heads/main", rev, "0" * 40)
    if set(git(folder, "ls-files").decode().splitlines()) != set(FILES) | set(
        generated
    ):
        raise ValueError("unexpected files")
    return rev


if __name__ == "__main__":
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    ap = argparse.ArgumentParser()
    ap.add_argument("destination", type=Path)
    ap.add_argument("--port", type=int, required=True)
    opt = ap.parse_args()
    print(build(Path.home() / ".agents", opt.destination, opt.port))
