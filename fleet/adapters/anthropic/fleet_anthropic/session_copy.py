"""Give a session a disposable copy instead of the project, and turn what comes back into a diff to review. Offline.

    prepare {repo, revision, paths, out}      write out/repository, one commit without history, and out/copy.json
    collect {copy, returned, commit, out}     write out/proposal.diff from the one commit made on top of that copy

`paths` names each file, or a folder with a final slash. One refused file refuses the copy: nothing is left out in
silence. The project is read from its Git objects, so uncommitted work never goes. Nothing is published, executed,
approved or applied here. `fleet patch check` reviews the diff against the original revision, and then a person does.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import session_evidence as evidence
from .project import CONTROL, PRIVATE_NAME, SECRET
from .protocol import Stop, blocked, failed, uncertain

SCOPE = "session-copy-v1"
GIT = "/usr/bin/git"
MAX_FILES, MAX_FILE, MAX_TOTAL, MAX_DIFF = 500, 1 << 20, 4 << 20, 1 << 20
FIELDS = {"prepare": {"repo", "revision", "paths", "out"}, "collect": {"copy", "returned", "commit", "out"}}
COMMIT = re.compile("[0-9a-f]{40}")
SEGMENT = re.compile(r"[A-Za-z0-9_@+()\[\]-][A-Za-z0-9_@+()\[\].-]{0,99}")
# A dot name is hidden configuration, automation or a hook. These have the same effect without the dot.
AUTOMATION = re.compile(r"(?i)(claude(\.local)?|agents|gemini)\.md|jenkinsfile.*|azure-pipelines.*|(vercel|netlify|railway|fly|render)\."
                        r"(json|toml|ya?ml)|cloudbuild\.ya?ml|bitbucket-pipelines\.yml|node_modules|vendor|site-packages")
WHO = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in
       (("NAME", "Fleet"), ("EMAIL", "fleet@example.invalid"), ("DATE", "2026-01-01T00:00:00+0000"))}


class Git:
    """Plumbing in a private repository. The configuration, hooks and attributes of the others are never loaded."""

    def __init__(self, folder):
        (folder / "home").mkdir()
        self.folder, self.env = folder, {
            "PATH": "/usr/bin:/bin", "HOME": str(folder / "home"), "LC_ALL": "C", "GIT_DIR": str(folder / "git"),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1", "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", **WHO}
        self.run("init", "--quiet", "--bare", "--template=", "--object-format=sha1", str(folder / "git"))

    def run(self, *args, data=b"", reason="git_failed", **env):
        try:
            done = subprocess.run([GIT, "-c", "core.hooksPath=/dev/null", *args], input=data, capture_output=True, timeout=30,
                                  cwd=self.folder / "home", env={**self.env, **env})
        except (OSError, subprocess.TimeoutExpired):
            uncertain("git_failed")
        if done.returncode:
            blocked(reason)
        return done.stdout

    def commit(self, revision, **origin):
        """(tree, parents) of exactly this commit. A tag or an abbreviation is refused."""
        raw = self.run("cat-file", "commit", revision, reason="commit_missing", **origin)
        if self.run("hash-object", "-t", "commit", "--stdin", data=raw).decode().strip() != revision:
            blocked("commit_missing")
        head = raw.split(b"\n\n", 1)[0].decode(errors="replace").split("\n")
        return head[0].removeprefix("tree "), [row.removeprefix("parent ") for row in head if row.startswith("parent ")]

    def files(self, tree, **origin):
        """{path: (mode, object, size)}, with paths as text or refused."""
        found = {}
        for row in self.run("ls-tree", "-r", "-l", "-z", "--full-tree", tree, reason="tree_unreadable", **origin).split(b"\0")[:-1]:
            meta, path = row.split(b"\t", 1)
            mode, _, oid, size = meta.decode().split()
            found[path.decode(errors="surrogateescape")] = (mode, oid, int(size) if size.isdigit() else 0)
        return found


def store(name):
    """The object folder of a plain clone or bare repository."""
    root = Path(name)
    if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
        blocked("repository_refused")
    folder = root / ".git" if os.path.lexists(root / ".git") else root
    objects = folder / "objects"
    if (folder.is_symlink() or not (folder / "HEAD").is_file() or objects.is_symlink() or not objects.is_dir()
            or os.path.lexists(objects / "info/alternates")):
        blocked("repository_refused")
    return {"GIT_OBJECT_DIRECTORY": str(objects)}


def new_folder(name):
    out = Path(name)
    if not out.is_absolute() or os.path.lexists(out) or not out.parent.is_dir() or out.parent.resolve() != out.parent:
        blocked("destination_refused")
    # Inside a repository, the copy could be added to it by accident.
    if any(os.path.lexists(folder / ".git") for folder in out.parents):
        blocked("destination_refused")
    out.mkdir(mode=0o700)
    return out


def name_allowed(path):
    parts = path.split("/")
    return len(path) <= 200 and all(SEGMENT.fullmatch(part) and not PRIVATE_NAME.match(part) and not AUTOMATION.fullmatch(part)
                                    for part in parts)


def chosen(entries, paths):
    """Every file of the request. The refusal names the first bad path for the operator."""
    out = []
    for path in paths:
        found = [name for name in entries if name.startswith(path)] if path.endswith("/") else [path] if path in entries else []
        if not found:
            return None, "path_missing", path
        out += found
    for name in sorted(set(out)):
        mode, _, size = entries[name]
        if not name_allowed(name):
            return None, "path_refused", name
        if mode not in ("100644", "100755"):
            return None, "file_not_regular", name
        if size > MAX_FILE:
            return None, "copy_too_large", name
    names = sorted(set(out))
    if len({name.casefold() for name in names}) != len(names):
        return None, "path_refused", "names that differ only in case"
    if len(names) > MAX_FILES or sum(entries[name][2] for name in names) > MAX_TOTAL:
        return None, "copy_too_large", ""
    return names, "", ""


def prepare(q):
    origin = store(q["repo"])
    with tempfile.TemporaryDirectory(prefix="fleet-copy-") as folder:
        git = Git(Path(folder).resolve())
        tree, _ = git.commit(q["revision"], **origin)
        entries = git.files(tree, **origin)
        names, reason, where = chosen(entries, q["paths"])
        if reason:
            return {"status": "blocked", "reason": reason, "where": where}
        listing = []
        contents = {}
        for name in names:
            mode, oid, _ = entries[name]
            data = git.run("cat-file", "blob", oid, reason="tree_unreadable", **origin)
            if git.run("hash-object", "-w", "--no-filters", "--stdin", data=data).decode().strip() != oid:
                blocked("tree_unreadable")
            try:
                text = data.decode()
            except UnicodeDecodeError:
                return {"status": "blocked", "reason": "file_not_text", "where": name}
            if CONTROL.search(text.replace("\r\n", "\n")):
                return {"status": "blocked", "reason": "file_not_text", "where": name}
            if SECRET.search(text):
                return {"status": "blocked", "reason": "secret_suspected", "where": name}
            listing.append(f"{mode} {oid}\t{name}\0")
            contents[name] = (mode, data)
        index = {"GIT_INDEX_FILE": str(git.folder / "index")}
        git.run("update-index", "-z", "--index-info", data="".join(listing).encode(), **index)
        copied = git.run("write-tree", **index).decode().strip()
        commit = git.run("commit-tree", copied, "-m", "Fleet copy").decode().strip()
        out = new_folder(q["out"])
        repository = out / "repository"
        for name, (mode, data) in contents.items():
            path = repository / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o755 if mode == "100755" else 0o644)
        # A fresh repository holds only the copied objects. Its history starts and ends in this commit.
        place = {"GIT_DIR": str(repository / ".git"), "GIT_WORK_TREE": str(repository)}
        git.run("init", "--quiet", "--template=", "--object-format=sha1", "-b", "main", str(repository), GIT_DIR=str(repository / ".git"))
        git.run("fetch", "--quiet", "--no-tags", git.env["GIT_DIR"], commit, reason="git_failed", **place)
        git.run("update-ref", "refs/heads/main", commit, **place)
        git.run("read-tree", commit, **place)
        os.unlink(repository / ".git/FETCH_HEAD")
        doc = {"version": 1, "revision": q["revision"], "commit": commit, "tree": copied, "paths": names}
        # The record goes last, so a folder without it is incomplete.
        (out / "copy.json").write_text(json.dumps(doc, indent=2) + "\n")
    return {"status": "ok", "reason": "copy_ready", "commit": commit, "files": len(names),
            "bytes": sum(len(data) for _, data in contents.values())}


def collect(q):
    try:
        doc = json.loads((Path(q["copy"]) / "copy.json").read_bytes(), object_pairs_hook=evidence.unique)
        sent, tree, names = doc["commit"], doc["tree"], set(doc["paths"])
        if doc["version"] != 1 or not all(COMMIT.fullmatch(value) for value in (sent, tree, doc["revision"])):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        blocked("copy_unreadable")
    origin = store(q["returned"])
    with tempfile.TemporaryDirectory(prefix="fleet-copy-") as folder:
        git = Git(Path(folder).resolve())
        after, parents = git.commit(q["commit"], **origin)
        if parents != [sent] or git.commit(sent, **origin) != (tree, []):
            blocked("history_unexpected")
        old, new = git.files(tree, **origin), git.files(after, **origin)
        changed = sorted(name for name in new if new[name] != old.get(name))
        folders = {name.rpartition("/")[0] for name in names}
        if set(old) != names:
            blocked("copy_unreadable")
        if set(old) - set(new):
            blocked("file_removed")
        for name in changed:
            if not name_allowed(name) or name.rpartition("/")[0] not in folders:
                blocked("path_refused")
            if new[name][0] != old.get(name, ("100644",))[0]:
                blocked("mode_refused")
        if not changed:
            blocked("no_change")
        if len(changed) > MAX_FILES or sum(new[name][2] for name in changed) > MAX_TOTAL:
            blocked("copy_too_large")
        # The form that `fleet patch check` reads. It recalculates everything against the original project.
        diff = git.run("diff-tree", "-r", "-p", "--full-index", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color",
                       "--src-prefix=a/", "--dst-prefix=b/", tree, after, reason="tree_unreadable", **origin)
        if len(diff) > MAX_DIFF:
            blocked("copy_too_large")
    out = new_folder(q["out"])
    (out / "proposal.diff").write_bytes(diff)
    return {"status": "ok", "reason": "review_required", "revision": doc["revision"], "approved": False, "executed": False,
            "changed": [name for name in changed if name in old], "created": [name for name in changed if name not in old]}


def validate(q):
    if (type(q) is not dict or type(q.get("version")) is not int or q["version"] != 1 or type(q.get("action")) is not str
            or q["action"] not in FIELDS or set(q) != {"version", "action", *FIELDS[q["action"]]}):
        failed("invalid_request")
    for name, value in q.items():
        if name == "paths":
            if type(value) is not list or not 1 <= len(value) <= MAX_FILES or any(type(path) is not str or path in ("", "/") for path in value):
                failed("invalid_request")
        elif name != "version" and type(value) is not str or name in ("revision", "commit") and not COMMIT.fullmatch(value):
            failed("invalid_request")


def command(args):
    """One JSON exchange for the operator's own terminal. It names paths of the project, never their content."""
    info = {"scope": SCOPE, "canSend": False}
    try:
        q = evidence.receive(sys.stdin.buffer)
        validate(q)
        return {**info, **(prepare if q["action"] == "prepare" else collect)(q)}
    except Stop as stop:
        return {**info, "status": stop.status, "reason": stop.reason}
    except Exception:
        return {**info, "status": "uncertain", "reason": "copy_unconfirmed"}
