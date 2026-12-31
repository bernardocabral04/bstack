"""Publish to GitHub what a cloud machine pushes. Runs in the owner's machine chosen as `publisher`, called over SSH.

    cloud_publish.py receive OWNER/REPO     the other end of `git push`
    cloud_publish.py gh OWNER/REPO ARGS...  gh as the owner, for that repository. `-` when there is none

The push goes first to a private mirror here. Its hook sends each branch to GitHub, and a refusal there refuses it here too.
Standard library only.
"""
import os
from pathlib import Path
import re
import subprocess
import sys

NAME = re.compile(r"[A-Za-z0-9-]{1,39}/(?!\.)[A-Za-z0-9._-]{1,100}")
HOOK = """#!/bin/sh
# Every branch goes to GitHub before it changes here.
set -e
unset GIT_QUARANTINE_PATH
while read -r old new ref; do
  case "$ref" in refs/heads/*|refs/tags/*) ;; *) echo "only branches and tags" >&2; exit 1;; esac
  case "$new" in *[!0]*) git push --force-with-lease="$ref:$(echo "$old" | sed 's/^0*$//')" github "$new:$ref" >&2;; *) git push github ":$ref" >&2;; esac
done
"""


def mirror(name):
    folder = Path.home() / ".local/share/fleet/cloud-git" / (name + ".git")

    def git(*args):
        return subprocess.run(["git", "-C", folder, *args], stdout=sys.stderr, check=True, timeout=600)
    if not (folder / "HEAD").exists():
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        git("init", "-q", "--bare")
        git("remote", "add", "github", f"https://github.com/{name}.git")
        for kind in ("heads", "tags"):
            git("config", "--add", "remote.github.fetch", f"+refs/{kind}/*:refs/{kind}/*")
    hook = folder / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(HOOK)
    hook.chmod(0o700)
    # What GitHub has now, so that the pusher compares with it and sends only what is missing.
    git("fetch", "-q", "--prune", "github")
    return folder


def main(args):
    os.umask(0o077)
    os.environ["PATH"] = f"{Path.home()}/.local/bin:" + os.environ.get("PATH", "/usr/bin:/bin")
    if len(args) < 2 or not (NAME.fullmatch(args[1]) or args[:2] == ["gh", "-"]):
        raise SystemExit(__doc__)
    if args[0] == "receive" and len(args) == 2:
        os.execvp("git-receive-pack", ["git-receive-pack", str(mirror(args[1].removesuffix(".git")))])
    if args[0] == "gh":
        if args[1] != "-":
            os.environ["GH_REPO"] = args[1].removesuffix(".git")
        os.chdir(Path.home())
        os.execvp("gh", ["gh", *args[2:]])
    raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
