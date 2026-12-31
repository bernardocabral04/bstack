"""Embedded in the unprivileged probe. Reads Git objects of one approved commit and never runs them."""
import hashlib
import os
import re
import signal
import stat
import subprocess
import sys

OBJECTS, BYTES, SECONDS = 20000, 64 * 1024 * 1024, 30
# Git reports a damaged object on stderr and still exits with zero. Any other message is inconclusive.
DAMAGE = re.compile(r"error: (inflate: .*|unable to (unpack|parse) [0-9a-f]{40} header|object file .* is empty"
                    r"|garbage at end of loose object .*|corrupt loose object .*|bad object header"
                    r"|packed object [0-9a-f]{40} .* is corrupt)")


class Stop(Exception):
    """Nothing was proven. The probe reports a failure without a result."""


class Verdict(Exception):
    pass


def expired(*_):
    raise Stop("time")


def git(binary, *args, data=b""):
    env = dict(HOME="/nonexistent", PATH="/usr/bin:/bin", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_DEFAULT_HASH="sha1")
    done = subprocess.run([binary, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                           "-c", "protocol.allow=never", *args], cwd="/", env=env, input=data,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    errors = done.stderr.decode("utf-8", "replace").splitlines()
    if done.returncode or not all(DAMAGE.fullmatch(line) for line in errors):
        raise Stop("git")
    if errors:
        raise Verdict("objects_invalid")
    return done.stdout


def repository(root):
    """Only a proven absence is a result. A link, a worktree file or a denied read is not."""
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode) or os.path.realpath(root) != root:
            raise Stop("path")
        if not stat.S_ISDIR(os.lstat(root + "/.git").st_mode):
            raise Stop("path")
    except FileNotFoundError:
        raise Verdict("repository_missing") from None


def load(run, wanted, budget):
    """Read the objects and recompute every ID. Git itself does not notice a swapped loose object."""
    names = "".join(oid + "\n" for oid in wanted).encode()
    rows = [line.split() for line in run("cat-file", "--batch-check", data=names).decode().splitlines()]
    if [row[0] for row in rows] != wanted:
        raise Stop("git")
    if any(row[1:] == ["missing"] for row in rows):
        # A partial clone lacks objects by design and Git does not say so here.
        keys = run("config", "--list", "--name-only").decode().splitlines()
        if any(key == "extensions.partialclone" or re.fullmatch(r"remote\..*\.promisor", key) for key in keys):
            raise Stop("partial")
        return None
    budget[0] -= len(rows)
    budget[1] -= sum(int(row[2]) for row in rows)
    if min(budget) < 0:
        raise Stop("size")
    out, offset, found = run("cat-file", "--batch", data=names), 0, {}
    for oid, kind, size in rows:
        head = f"{oid} {kind} {size}\n".encode()
        start = offset + len(head)
        body = out[start:start + int(size)]
        offset = start + len(body) + 1
        if not out.startswith(head, start - len(head)) or len(body) != int(size):
            raise Stop("git")
        if hashlib.sha1(f"{kind} {size}\0".encode() + body).hexdigest() != oid:
            raise Verdict("objects_invalid")
        found[oid] = kind, body
    return found


def children(body):
    offset = 0
    while offset < len(body):
        entry = re.compile(rb"([0-7]{5,6}) [^\0/]+\0").match(body, offset)
        if not entry or entry.end() + 20 > len(body):
            raise Verdict("objects_invalid")
        offset = entry.end() + 20
        mode = int(entry[1], 8)
        if mode != 0o160000:  # A submodule commit does not belong to this repository.
            yield body[entry.end():offset].hex(), "tree" if mode == 0o40000 else "blob"


def inspect(binary, root, revision):
    repository(root)

    def run(*args, **kw):
        return git(binary, "--git-dir=" + root + "/.git", *args, **kw)

    budget = [OBJECTS, BYTES]
    found = load(run, [revision], budget)
    if found is None:
        raise Verdict("revision_missing")
    kind, body = found[revision]
    if kind != "commit":
        raise Verdict("revision_not_commit")
    first = re.match(rb"tree ([0-9a-f]{40})\n", body)
    if not first:
        raise Verdict("objects_invalid")
    tree = first[1].decode()
    level, seen = {tree: "tree"}, {}
    while level:
        found = load(run, sorted(level), budget)
        if found is None or any(found[oid][0] != kind for oid, kind in level.items()):
            raise Verdict("objects_invalid")
        seen.update(level)
        below = {}
        for oid, kind in level.items():
            for child, need in children(found[oid][1]) if kind == "tree" else ():
                if seen.get(child, need) != need or below.get(child, need) != need:
                    raise Verdict("objects_invalid")
                if child not in seen:
                    below[child] = need
        level = below
    if run("rev-parse", "--verify", revision + "^{tree}").decode().strip() != tree:
        raise Stop("git")
    return tree


def main(binary, root, revision, header):
    signal.signal(signal.SIGALRM, expired)
    signal.alarm(SECONDS)
    try:
        state, tree = "verified", inspect(binary, root, revision)
    except Verdict as verdict:
        state, tree = str(verdict), "-"
    text = f"{header} state={state} tree={tree}\n"
    blob = git(binary, "hash-object", "--stdin", data=text.encode()).decode().strip()
    code = dict(verified=0, repository_missing=10, revision_missing=11, revision_not_commit=12, objects_invalid=13)
    print(f"{blob} state={state} exit={code[state]} tree={tree}")


if __name__ == "__main__":
    main(*sys.argv[1:])
