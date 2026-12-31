"""Pack the locked Bun dependencies of a clean copy for a Linux machine without network. Runs no package code.

build(COPY, OUT, WITHOUT) reads the repository of `session-copy prepare`, with package.json and bun.lock at its root, and the package.json of each
workspace of the lock. Bun downloads in a temporary folder that has only those files, with no login of this user. It checks each package against the SHA-512 of the lock.
Each name of WITHOUT, such as vite or @biomejs/*, stays out. The caller says that the command does not need it.
"""
from fnmatch import fnmatchcase
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile

from . import check_kit

NAME = check_kit.ARCHIVE
MOST_PACKED, MOST_OPEN, MOST_FILES = 90 << 20, 600 << 20, 80_000  # GitHub refuses a file of 100 MiB.
# The hosted machine has glibc. The locks seen do not say which of the two a package is for, so Bun installs both.
OTHER_LINUX = "*-musl"
PATTERN = re.compile(r"(?:@[a-z0-9._-]+/)?[A-Za-z0-9._*-]+")
ENTRY = re.compile(r"(?:@[a-z0-9~][a-z0-9._~-]*/)?[A-Za-z0-9~][A-Za-z0-9._~-]*@\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?")
FOLDER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*){0,5}")
INSTALL = ["install", "--frozen-lockfile", "--ignore-scripts", "--os", "linux", "--cpu", "x64", "--libc", "glibc", "--linker", "hoisted",
           "--backend", "copyfile", "--registry", "https://registry.npmjs.org/", "--no-progress"]


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def locked(text):
    """(packages, workspaces). Only exact versions from the public registry, each with its SHA-512, and own workspaces."""
    try:
        # The text format allows a comma before a closing bracket. Strings are matched first, so they stay whole.
        doc = json.loads(re.sub(r'("(?:[^"\\]|\\.)*")|,(?=\s*[}\]])', lambda found: found[1] or "", text))
        packages, workspaces = doc["packages"], doc["workspaces"]
        need(doc["lockfileVersion"] in (1, 2), "lock_unsupported")
        need("" in workspaces and all(FOLDER.fullmatch(name) and "node_modules" not in name.split("/") for name in workspaces if name),
             "workspaces_unsupported")
        own = {f"{item['name']}@workspace:{name}" for name, item in workspaces.items() if name}
        outside = 0
        need(not doc.get("patchedDependencies"), "patches_unsupported")
        for entry in packages.values():
            if len(entry) == 1 and entry[0] in own:
                continue
            outside += 1
            need(len(entry) == 4 and ENTRY.fullmatch(entry[0]) and entry[1] == "" and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", entry[3]),
                 "package_not_from_registry")
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        raise ValueError("lock_unreadable") from None
    need(outside, "no_dependencies")
    return outside, sorted(name for name in workspaces if name)


def install(copy, folder, workspaces=()):
    bun = shutil.which("bun")
    need(bun, "bun_missing")
    work = folder / "work"
    work.mkdir()
    for name in ("package.json", "bun.lock", *(name + "/package.json" for name in workspaces)):
        need((copy / name).is_file(), "workspace_missing" if "/" in name else "lock_missing")
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(copy / name, work / name)
    before = (work / "bun.lock").read_bytes()
    (folder / "home").mkdir()
    # Without the home of this user there is no .npmrc, no token and no shared cache.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(folder / "home"), "TMPDIR": str(folder), "BUN_INSTALL_CACHE_DIR": str(folder / "cache"), "CI": "1"}
    try:
        done = subprocess.run([bun, *INSTALL], cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise ValueError("install_failed") from None
    if done.returncode:
        raise ValueError("lock_outdated" if "frozen" in done.stderr else "integrity_mismatch" if re.search("integrity", done.stderr, re.I) else "install_failed")
    need((work / "bun.lock").read_bytes() == before, "lock_outdated")
    return work


def left_out(work, workspaces, without):
    """The folders of the packages to skip. A name that matches nothing is a mistake worth stopping for."""
    found, matched = set(), set()
    for owner in ("", *workspaces):
        modules = work / owner / "node_modules"
        for folder in sorted(modules.iterdir()) if modules.is_dir() else ():
            for path in sorted(folder.iterdir()) if folder.name.startswith("@") else [folder]:
                name = path.relative_to(modules).as_posix()
                hits = {pattern for pattern in without if fnmatchcase(name, pattern)}
                matched |= hits
                if hits or fnmatchcase(name, OTHER_LINUX):
                    found.add(path.resolve())
    need(matched == set(without), "without_unmatched")
    return found


def rows(work, workspaces=(), without=()):
    """(name, path, kind) of everything to pack. A link must stay in its own node_modules, or be one to a workspace."""
    seen, out = {}, left_out(work, workspaces, without)
    for name in ("", *workspaces):
        if (work / name / "node_modules").is_dir():
            yield from folder_rows(work, work / name / "node_modules", {(work / other).resolve() for other in workspaces}, seen, out)


def folder_rows(work, modules, workspaces, seen, out):
    root = modules.resolve()
    for folder, folders, files in os.walk(modules):
        folders[:] = sorted(name for name in folders if name != ".cache" and (Path(folder) / name).resolve() not in out)
        for name in sorted(folders + files):
            path = Path(folder) / name
            mode = path.lstat().st_mode
            kind = "link" if stat.S_ISLNK(mode) else "file" if stat.S_ISREG(mode) else "folder" if stat.S_ISDIR(mode) else ""
            need(kind, "file_unexpected")
            if kind == "link" and any(path.resolve().is_relative_to(gone) for gone in out):
                continue
            if kind == "link":
                need(not os.path.isabs(os.readlink(path)) and path.exists() and (path.resolve().is_relative_to(root) or path.resolve() in workspaces),
                     "link_outside")
            title = path.relative_to(work).as_posix()
            # The Mac would have merged two such names already. Linux would not.
            need(seen.setdefault(title.casefold(), title) == title, "names_collide")
            yield title, path, kind


def pack(work, out, workspaces=(), without=()):
    """The same content always gives the same bytes."""
    files = size = 0
    with out.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as packed, \
            tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for title, path, kind in sorted(rows(work, workspaces, without)):
            info = tarfile.TarInfo(title)
            info.mode = 0o755 if kind == "folder" or path.lstat().st_mode & 0o100 else 0o644
            if kind == "file":
                info.size = path.stat().st_size
                files, size = files + 1, size + info.size
                need(files <= MOST_FILES and size <= MOST_OPEN, "dependencies_too_large")
                with path.open("rb") as data:
                    tar.addfile(info, data)
                continue
            info.type = tarfile.SYMTYPE if kind == "link" else tarfile.DIRTYPE
            info.linkname = os.readlink(path) if kind == "link" else ""
            tar.addfile(info)
    need(out.stat().st_size <= MOST_PACKED, "dependencies_too_large")
    return files, size


def build(copy, out, without=()):
    copy, out, without = Path(copy).absolute(), Path(out).absolute(), sorted(set(without))
    need(all(PATTERN.fullmatch(name) and name != "*" for name in without), "without_invalid")
    try:
        packages, workspaces = locked((copy / "bun.lock").read_text())
    except (OSError, UnicodeDecodeError):
        raise ValueError("lock_missing") from None
    with tempfile.TemporaryDirectory(prefix="fleet178-") as name:
        try:
            files, size = pack(install(copy, Path(name).resolve(), workspaces), out, workspaces, without)
        except ValueError:
            out.unlink(missing_ok=True)
            raise
    return {"packages": packages, "workspaces": workspaces, "without": without, "files": files, "bytes": size, "packedBytes": out.stat().st_size,
            "sha256": hashlib.sha256(out.read_bytes()).hexdigest()}

