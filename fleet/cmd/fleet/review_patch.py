"""Check one hand-received diff against an exact local revision. Offline. Never runs, sends or approves anything.

  --repo DIR --revision COMMIT --path src/a.py [--path ...] [--test tests/test_a.py ...] --out NEW_DIR < received.diff
  --new src/b.py and --new-test tests/test_b.py, also repeatable, authorise files that the diff creates.

Exit 3: exported, and a person still has to review it. Exit 2: refused. A check never exits 0.
Fleet embeds this file and runs it with `python3 -IBS -c`, so it needs only the standard library and no `__file__`.
"""
import argparse
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import unicodedata

GIT = "/usr/bin/git"
MAX_DIFF, MAX_FILE, MAX_PATHS = 1 << 20, 1 << 20, 50
CODE = {".c", ".cc", ".cjs", ".cpp", ".go", ".h", ".java", ".js", ".jsx", ".kt", ".mjs", ".py", ".rs", ".sh",
        ".swift", ".ts", ".tsx"}
# Configuration, dependencies and fixtures are never accepted, neither as code nor as tests.
CONFIG = {"build.rs", "conftest.py", "gulpfile.js", "noxfile.py", "package.swift", "setup.py"}
NEVER_NAME = re.compile(r"\.conf(ig)?\.|\.setup\.|^setuptests\.|^global[._-]?(setup|teardown)\.|^fixtures?\.", re.I)
NEVER_FOLDER = re.compile(r"(^|[._-])fixtures?([._-]|$)|^(__mocks__|__snapshots__|node_modules|site-packages"
                          r"|test[_-]?data|third_party|vendor)$", re.I)
# Every other code file is either a test, only for --test, or code, only for --path.
TEST_NAME = re.compile(r"(?i:(^|[._-])tests?[._-]|[._-]spec[._])|Tests?\.")
TEST_FOLDER = re.compile(r"(?i:(^|[._-])tests?([._-]|$)|^(e2e|specs?)$)|Tests?$")
OPERATIONS = (b"old mode ", b"new mode ", b"new file mode ", b"deleted file mode ", b"similarity index ",
              b"dissimilarity index ", b"rename ", b"copy ", b"GIT binary patch", b"Binary files ")
INDEX = re.compile(rb"index ([0-9a-f]{7,40})\.\.([0-9a-f]{7,40})(?: ([0-7]{6}))?\n")
HUNK = re.compile(rb"@@ -(\d{1,7})(?:,(\d{1,7}))? \+(\d{1,7})(?:,(\d{1,7}))? @@")
# The only form that `git diff` writes for a new file. It leaves out a count of 1.
NEW_MODE = "100644"
NEW_INDEX = re.compile(rb"index (0{7,40})\.\.([0-9a-f]{7,40})\n")
NEW_HUNK = re.compile(rb"@@ -0,0 \+1(?:,(?!1 )([1-9]\d{0,6}))? @@\n")
NO_NEWLINE = b"\\ No newline at end of file\n"


class Refused(Exception):
    """Carries only a fixed code, never text from the diff, Git or the file system."""


def need(condition, code):
    if not condition:
        raise Refused(code)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def object_id(kind, data):
    return hashlib.sha1(b"%s %d\0" % (kind, len(data)) + data).hexdigest()


def split(data):
    return re.findall(rb"[^\n]*\n|[^\n]+", data)  # splitlines() would also split on a lone \r.


def outside_git(folder):
    for path in (folder, *folder.parents):
        need(not os.path.lexists(path / ".git") and not ((path / "HEAD").exists() and (path / "objects").is_dir()),
             "destination_refused")


def destination(name):
    out = Path(name)
    need(out.is_absolute() and out.name not in ("", ".."), "destination_refused")
    try:
        out = out.parent.resolve(strict=True) / out.name
    except (OSError, RuntimeError):
        raise Refused("destination_refused") from None
    need(out.parent.is_dir() and not os.path.lexists(out), "destination_refused")
    outside_git(out.parent)
    return out


def object_store(name):
    """The object folder of a plain clone or bare repository. Its configuration is never loaded."""
    try:
        root = Path(name).resolve(strict=True)
    except (OSError, RuntimeError):
        raise Refused("base_layout") from None
    folder = root / ".git" if os.path.lexists(root / ".git") else root
    store = folder / "objects"
    need(not folder.is_symlink() and (folder / "HEAD").is_file() and store.is_dir() and not store.is_symlink()
         and not os.path.lexists(store / "info/alternates"), "base_layout")
    return store


def listed_path(name, test):
    parts = name.split("/")
    need(len(name) <= 200 and all(re.fullmatch(r"[A-Za-z0-9_@+()\[\]-][A-Za-z0-9_@+()\[\].-]*", p) for p in parts),
         "path_invalid")
    *folders, last = parts
    accepted = (Path(last).suffix in CODE and last.lower() not in CONFIG and not NEVER_NAME.search(last)
                and not any(NEVER_FOLDER.search(p) for p in folders))
    is_test = bool(TEST_NAME.search(last) or any(TEST_FOLDER.search(p) for p in folders))
    need(accepted and is_test == test, "path_not_test" if test else "path_not_code")
    return name.encode()


class Git:
    """Plumbing in one private bare repository, with no user, system or origin configuration."""

    def __init__(self, folder, interrupted=None):
        self.folder = folder
        self.interrupted = interrupted
        (folder / "empty").mkdir()
        self.env = dict(PATH="/usr/bin:/bin", HOME=str(folder / "empty"), TMPDIR=str(folder), LC_ALL="C",
                        GIT_DIR=str(folder / "git"), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_ATTR_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
                        GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1")
        self.run("init", "--quiet", "--bare", "--template=", "--object-format=sha1", str(folder / "git"))

    def run(self, *args, data=b"", code="git_failed", **env):
        if self.interrupted:
            need(not self.interrupted(), "check_unconfirmed")
        proc = subprocess.run([GIT, "-c", "core.hooksPath=/dev/null", *args], input=data, capture_output=True,
                              cwd=self.folder / "empty", env={**self.env, **env}, timeout=60)
        if self.interrupted:
            need(not self.interrupted(), "check_unconfirmed")
        need(proc.returncode == 0, code)
        return proc.stdout

    def entries(self, tree, **env):
        """{path: (mode, object)} and the raw listing, which `update-index` accepts as it is."""
        raw = self.run("ls-tree", "-r", "-z", "--full-tree", tree, code="base_unusable", **env)
        found = {}
        for item in raw.split(b"\0")[:-1]:
            meta, path = item.split(b"\t", 1)
            mode, _, oid = meta.decode().split(" ")
            found[path] = (mode, oid)
        return found, raw

    def apply(self, name, listing, tree, patch):
        """Apply to a fresh index of the exact base and return the new tree. No file is checked out."""
        index = dict(GIT_INDEX_FILE=str(self.folder / name))
        self.run("update-index", "-z", "--index-info", data=listing, code="base_unusable", **index)
        # The isolated store holds only the listed files, so the other blobs are missing on purpose.
        need(self.run("write-tree", "--missing-ok", code="base_unusable", **index).decode().strip() == tree,
             "base_unusable")
        self.run("apply", "--cached", "--whitespace=nowarn", "-", data=patch, code="git_refused_patch", **index)
        return self.run("write-tree", "--missing-ok", **index).decode().strip()

    def diff(self, name, tree, paths=()):
        """The recalculated patch from the base to that index, for all the changes or only for these paths."""
        return self.run("diff-index", "--cached", "-p", "--full-index", "--text", "--no-renames", "--no-ext-diff",
                        "--no-textconv", "--no-color", "--src-prefix=a/", "--dst-prefix=b/", "-U3", tree, "--",
                        *map(os.fsdecode, paths), GIT_INDEX_FILE=str(self.folder / name))


def prefixes(path):
    """Every folder above the path, from the root down, and then the path itself."""
    parts = path.split(b"/")
    return [b"/".join(parts[:n]) for n in range(1, len(parts) + 1)]


def name_key(path):
    """Equal for two names that a file system or a reader could take for the same one."""
    text = unicodedata.normalize("NFKC", path.decode(errors="surrogateescape")).casefold()
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def check_new(entries, paths):
    """A new file needs a folder of the base, and a name unlike any file or folder there or any other new file."""
    present, similar = {name for path in entries for name in prefixes(path)}, {}
    for name in (*present, *paths):
        similar.setdefault(name_key(name), set()).add(name)
    for path in paths:
        need(path not in present, "path_in_base")
        need(all(similar.get(name_key(name), {name}) == {name} for name in prefixes(path)), "path_collision")
        need(all(name in present and name not in entries for name in prefixes(path)[:-1]), "folder_not_in_base")


def read_base(git, store, revision, paths, new=()):
    """Two read-only Git commands use the origin's objects. Alternates would touch their timestamps on a write."""
    origin = dict(GIT_OBJECT_DIRECTORY=str(store))
    commit = git.run("cat-file", "commit", revision, code="base_unusable", **origin)
    # The digest also rejects a tag, which Git would silently follow to its commit.
    need(object_id(b"commit", commit) == revision, "base_unusable")
    tree = re.match(rb"tree ([0-9a-f]{40})\n", commit)[1].decode()
    entries, listing = git.entries(tree, **origin)
    base = {}
    for path in paths:
        need(path in entries, "path_not_in_base")
        mode, oid = entries[path]
        need(mode in ("100644", "100755"), "path_not_regular")
        size = int(git.run("cat-file", "-s", oid, code="base_unusable", **origin))
        need(size <= MAX_FILE, "base_file_too_large")
        data = git.run("cat-file", "blob", oid, code="base_unusable", **origin)
        need(object_id(b"blob", data) == oid, "base_unusable")
        need(b"\0" not in data, "path_not_code")
        need(git.run("hash-object", "-w", "--no-filters", "--stdin", data=data).decode().strip() == oid, "git_failed")
        base[path] = (mode, oid, data)
    if new:
        check_new(entries, new)
        base.update({path: (NEW_MODE, None, b"") for path in new})
    return tree, entries, listing, base


def visible(line, crlf):
    """An added line must show everything it contains: no escapes, bidirectional or zero-width characters."""
    try:
        text = line.decode().removesuffix("\n")
    except UnicodeDecodeError:
        raise Refused("hidden_text") from None
    if crlf:
        text = text.removesuffix("\r")
    need(not any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Zl", "Zp") for c in text if c != "\t"), "hidden_text")


def parse(diff, base):
    """{path: new content}. Accepts only content hunks, at their exact position, in the listed files.

    A listed file with no object in the base has to be created, and one with an object cannot be.
    """
    headers = {b"diff --git a/%s b/%s\n" % (path, path): path for path in base}
    lines, result = deque(split(diff)), {}

    def take():
        need(lines, "malformed_diff")
        return lines.popleft()

    def create(path):
        line = take()
        need(line == b"new file mode %s\n" % NEW_MODE.encode(),
             "operation_refused" if line.startswith(OPERATIONS) else "malformed_diff")
        index = NEW_INDEX.fullmatch(take())
        need(index and len(index[1]) == len(index[2]), "malformed_diff")
        need(lines and not lines[0].startswith(b"diff --git "), "new_file_empty")
        line = take()
        need(not line.startswith(OPERATIONS), "operation_refused")
        need(line == b"--- /dev/null\n" and take() == b"+++ b/%s\n" % path, "malformed_diff")
        hunk, added = NEW_HUNK.fullmatch(take()), []
        need(hunk, "malformed_diff")
        for _ in range(int(hunk[1] or 1)):
            line = take()
            need(line.startswith(b"+"), "malformed_diff")
            visible(line[1:], False)
            added.append(line[1:])
        if lines and lines[0] == NO_NEWLINE:
            take()
            added[-1] = added[-1][:-1]
            need(added[-1], "malformed_diff")  # Git never writes an empty last line this way.
        need(not lines or lines[0].startswith(b"diff --git "), "malformed_diff")
        new = b"".join(added)
        need(new.strip(), "new_file_empty")
        need(object_id(b"blob", new).startswith(index[2].decode()), "result_mismatch")
        return new

    need(lines, "empty_diff")
    while lines:
        line = take()
        need(line.startswith(b"diff --git "), "malformed_diff")
        need(line in headers, "path_not_allowed")
        path = headers[line]
        mode, oid, old = base[path]
        need(path not in result, "malformed_diff")
        if oid is None:
            result[path] = create(path)
            continue
        line, index = take(), None
        if match := INDEX.fullmatch(line):
            index = [g.decode() for g in match.groups(b"")]
            need(oid.startswith(index[0]) and index[2] in ("", mode), "base_mismatch")
            line = take()
        need(not line.startswith(OPERATIONS), "operation_refused")
        need(line == b"--- a/%s\n" % path and take() == b"+++ b/%s\n" % path, "malformed_diff")
        need(lines and lines[0].startswith(b"@@ "), "malformed_diff")
        before, after, at = split(old), [], 0
        while lines and lines[0].startswith(b"@@ "):
            match = HUNK.match(take())
            need(match, "malformed_diff")
            start, gone, _, come = (1 if g is None else int(g) for g in match.groups())
            start -= gone > 0  # With no old lines, the number is that of the line before.
            removed, added = [], []
            while len(removed) < gone or len(added) < come:
                line = take()
                kind, text = (b" ", line) if line == b"\n" else (line[:1], line[1:])
                need(kind in (b" ", b"-", b"+"), "malformed_diff")
                if lines and lines[0] == NO_NEWLINE:
                    take()
                    text = text[:-1]
                if kind == b"+":
                    visible(text, b"\r\n" in old)
                if kind != b"+":
                    removed.append(text)
                if kind != b"-":
                    added.append(text)
            need(len(removed) == gone and len(added) == come, "malformed_diff")
            need(at <= start and before[start:start + gone] == removed, "context_mismatch")
            after += before[at:start] + added
            at = start + gone
        new = b"".join(after + before[at:])
        need(new != old, "no_change")
        need(index is None or object_id(b"blob", new).startswith(index[1]), "result_mismatch")
        result[path] = new
    return result


def check(repo, revision, paths, diff, tests=(), new=(), new_tests=(), interrupted=None):
    """The recalculated patches and their report. Reads the origin and writes only to a private temporary folder."""
    need(re.fullmatch("[0-9a-f]{40}", revision), "revision_not_exact")
    listed = [*paths, *tests, *new, *new_tests]
    need((paths or new) and len(listed) <= MAX_PATHS, "path_invalid")
    need(len(set(listed)) == len(listed), "path_duplicate")
    paths, tests, new, new_tests = (sorted(listed_path(p, test) for p in group) for group, test in
                                    ((paths, False), (tests, True), (new, False), (new_tests, True)))
    need(len(diff) <= MAX_DIFF, "diff_too_large")
    received = sha256(diff)
    if diff and not diff.endswith(b"\n"):
        diff += b"\n"  # A copied diff often loses only this byte.
    store = object_store(repo)
    temporary = Path(tempfile.gettempdir()).resolve()
    outside_git(temporary)
    with tempfile.TemporaryDirectory(prefix="supervised-patch-", dir=temporary) as folder:
        git = Git(Path(folder), interrupted)
        tree, entries, listing, base = read_base(git, store, revision, [*paths, *tests], [*new, *new_tests])
        changed = parse(diff, base)
        code = [p for p in (*paths, *new) if p in changed]
        need(code, "no_code_change")

        def expected(names):
            return {**entries, **{p: (base[p][0], object_id(b"blob", changed[p])) for p in names}}

        # Git applies the original text on its own. Every entry of its tree must match what was parsed here.
        want, new_tree = expected(changed), git.apply("received", listing, tree, diff)
        need(git.entries(new_tree)[0] == want, "unexpected_tree")
        patches = {"changes.patch": git.diff("received", tree)}
        need(git.apply("exported", listing, tree, patches["changes.patch"]) == new_tree, "unexpected_tree")
        report = dict(version=1, status="review_required", humanReviewRequired=True, verified=False,
                      providerVerified=False, executed=False, approved=False, canSend=False,
                      revision=revision, baseTree=tree, tree=new_tree, receivedSha256=received,
                      patchSha256=sha256(patches["changes.patch"]), patchBytes=len(patches["changes.patch"]),
                      allowedPaths=[p.decode() for p in paths])
        if len(code) < len(changed):
            # The code alone, so that it can be tried against the tests of the base.
            patch = patches["code.patch"] = git.diff("received", tree, code)
            code_tree = git.apply("code", listing, tree, patch)
            need(git.entries(code_tree)[0] == expected(code), "unexpected_tree")
            report.update(codeTree=code_tree, codePatchSha256=sha256(patch), codePatchBytes=len(patch))
    files = [dict(path=p.decode(), mode=want[p][0], baseBlob=base[p][1], blob=want[p][1], sha256=sha256(data))
             for p, data in sorted(changed.items())]
    # Each option adds its own fields, so a check without it keeps the earlier report.
    for name, group in (("testPaths", tests), ("newPaths", new), ("newTestPaths", new_tests)):
        if group:
            report[name] = [p.decode() for p in group]
    for file in files:
        path = file["path"].encode()
        if tests or new or new_tests:
            file["kind"] = "test" if path in tests or path in new_tests else "code"
        if new or new_tests:
            file["new"] = path in new or path in new_tests
    return patches, dict(report, files=files)


def export(out, patches, report):
    """The report goes last, so a folder without it is incomplete."""
    try:
        out.mkdir(mode=0o700)
        folder = os.open(out, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Refused("destination_refused") from None
    try:
        for name, data in (*patches.items(), ("report.json", json.dumps(report, indent=2).encode() + b"\n")):
            handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            with os.fdopen(handle, "wb") as file:
                file.write(data)
    except OSError:
        raise Refused("export_incomplete") from None
    finally:
        os.close(folder)


class Parser(argparse.ArgumentParser):
    def error(self, message):  # The default message repeats the arguments.
        raise Refused("arguments_invalid")


def main():
    os.umask(0o077)
    # A terminal interrupt may arrive twice, directly and through Fleet.
    # While the private copy exists, stop at the next Git boundary instead
    # of raising inside TemporaryDirectory.cleanup and stranding its objects.
    stopped = in_review = False

    def interrupt(*_):
        nonlocal stopped
        if not stopped:
            stopped = True
            if not in_review:
                raise KeyboardInterrupt

    parser = Parser(prog="review_patch", allow_abbrev=False,
                    description="Check a hand-received diff. Never approves it.")
    parser.add_argument("--repo", required=True, help="local clone or bare repository, only read")
    parser.add_argument("--revision", required=True, help="full approved commit, 40 hexadecimal digits")
    parser.add_argument("--path", default=[], action="append", help="existing code file that may change")
    parser.add_argument("--test", default=[], action="append", help="existing test file that may also change")
    parser.add_argument("--new", default=[], action="append", help="code file to create in an existing folder")
    parser.add_argument("--new-test", default=[], action="append", help="test file to create in an existing folder")
    parser.add_argument("--out", required=True, help="absolute path of a new folder outside any repository")
    try:
        signal.signal(signal.SIGINT, interrupt)
        signal.signal(signal.SIGTERM, interrupt)
        args = parser.parse_args()
        need(args.path or args.new, "arguments_invalid")
        out = destination(args.out)
        diff = sys.stdin.buffer.read(MAX_DIFF + 1)
        in_review = True
        patches, report = check(args.repo, args.revision, args.path, diff, args.test, args.new, args.new_test,
                                interrupted=lambda: stopped)
        in_review = False
        need(not stopped, "check_unconfirmed")
        export(out, patches, report)
    except (Exception, KeyboardInterrupt) as error:  # A traceback could show private paths or text from the diff.
        reason = "check_unconfirmed" if stopped else str(error) if isinstance(error, Refused) else "internal_error"
        print(json.dumps(dict(version=1, status="refused", reason=reason, humanReviewRequired=True, verified=False)))
        return 2
    print(json.dumps(report, indent=2))
    return 3


if __name__ == "__main__":
    sys.exit(main())
