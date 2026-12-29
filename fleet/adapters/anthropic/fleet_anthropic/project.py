"""A small Bun project approved by the operator, read from disk into memory and never executed here.

The SHA-256 covers the canonical content that the VM receives: every path and every byte. What is read
is what is hashed and what is sent, so a later change to the folder cannot slip in. Anything outside the
closed rules below refuses the whole project. Nothing is silently left out except IGNORED.

This module also runs from scripts/rc34_bun.py with the system Python (3.9).
"""

import base64
from collections import namedtuple
import hashlib
import json
import os
import re
import stat
import zlib

from .protocol import Stop

FORMAT = "fleet-bun-project-v1"
MAX_FILES = 24
MAX_DEPTH = 5
MAX_BYTES = 24 * 1024
# Characters of the compressed base64 argument. With it, the whole message stays below the BOOT
# message, which real sessions already accept (tests/cloud/rc33/README.md).
MAX_ENCODED = 6000
IGNORED = {".git", ".gitignore", ".DS_Store"}
SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
EXTENSIONS = re.compile(r"\.(?:[cm]?[jt]s|[jt]sx|json|md|txt|snap)\Z")
TESTS = re.compile(r"[._](?:test|spec)\.(?:[cm]?[jt]s|[jt]sx)\Z")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

PRIVATE_NAME = re.compile(r"(?i)\.env|\.npmrc|\.netrc|\.pypirc|.*\.(?:pem|key|p12|pfx|keystore|jks)\Z|id_(?:rsa|dsa|ecdsa|"
                          r"ed25519)|\.?(?:credentials?|secrets?|service[_-]?account)(?:[._-]|\Z)")
# A net for accidents. It does not prove the absence of secrets: the operator approves the content.
SECRET = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bgh[oprsu]_[A-Za-z0-9]{20}|\bgithub_pat_\w{20}|"
    r"\bglpat-[\w-]{16}|\bsk[-_][\w-]{20}|\bxox[a-z]-[\w-]{10}|\btskey-[\w-]{8}|\bAIza[\w-]{30}|\bnpm_[A-Za-z0-9]{30}|"
    r"\beyJ[\w-]{10,}\.eyJ[\w-]{10,}\.|_authToken\s*=|://[^\s/:@\"'`]+:[^\s/@\"'`]+@|"
    r"(?i:password|passwd|secret|token|api[_-]?key)[\"'`]?\s*[:=]\s*[\"'`][^\s\"'`]{16,}[\"'`]")

PACKAGE_KEYS = {"name", "version", "private", "type", "description", "license", "author", "main", "module",
                "types", "exports", "imports", "scripts", "engines", "sideEffects", "dependencies",
                "devDependencies", "peerDependencies", "optionalDependencies"}
INSTALL_SCRIPTS = {"preinstall", "install", "postinstall", "preprepare", "prepare", "postprepare", "prepublish",
                   "prepublishOnly", "publish", "postpublish", "prepack", "postpack", "preuninstall", "uninstall",
                   "postuninstall", "dependencies"}

Project = namedtuple("Project", "digest files data")


class Refused(Stop):
    """The project was refused before any effect. `where` is for the operator's own terminal only."""

    def __init__(self, reason, where=""):
        super().__init__("blocked", reason)
        self.where = where


def _package(text, where):
    def unique(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError
        return dict(pairs)
    try:
        doc = json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise Refused("project_package", where) from None
    if not isinstance(doc, dict) or not set(doc) <= PACKAGE_KEYS:
        raise Refused("project_package", where)
    if any(doc.get(k, {}) != {} for k in PACKAGE_KEYS if k.lower().endswith("dependencies")):
        raise Refused("project_dependencies", where)
    scripts = doc.get("scripts", {})
    if not isinstance(scripts, dict) or INSTALL_SCRIPTS & set(scripts):
        raise Refused("project_scripts", where)


def _name(name, where, info):
    if stat.S_ISLNK(info.st_mode):
        raise Refused("project_symlink", where)
    if PRIVATE_NAME.match(name):
        raise Refused("project_secret", where)
    if not SEGMENT.fullmatch(name):
        raise Refused("project_file", where)


def _read(name, where, folder, room):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        # A hard link may name a file that lives outside the project.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused("project_file", where)
        raw = f.read(room + 1)
    if len(raw) > room:
        raise Refused("project_too_large", where)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("project_text", where) from None
    if CONTROL.search(text):
        raise Refused("project_text", where)
    if SECRET.search(text):
        raise Refused("project_secret", where)
    return text, len(raw)


def _collect(root):
    files, total = {}, 0

    def unreadable(_):
        raise Refused("project_unreadable")
    for base, dirs, names, fd in os.fwalk(root, onerror=unreadable, follow_symlinks=False):
        rel = os.path.relpath(base, root)
        parts = [] if rel == "." else rel.split(os.sep)
        dirs[:] = sorted(d for d in dirs if d not in IGNORED)
        for name in dirs:
            where = "/".join([*parts, name])
            _name(name, where, os.stat(name, dir_fd=fd, follow_symlinks=False))
            if name == "node_modules":
                raise Refused("project_dependencies", where)
            if len(parts) + 1 >= MAX_DEPTH:
                raise Refused("project_too_large", where)
        for name in sorted(names):
            if name in IGNORED:
                continue
            where = "/".join([*parts, name])
            _name(name, where, os.stat(name, dir_fd=fd, follow_symlinks=False))
            if not EXTENSIONS.search(name):
                raise Refused("project_file", where)
            if len(files) >= MAX_FILES:
                raise Refused("project_too_large", where)
            files[where], size = _read(name, where, fd, MAX_BYTES - total)
            total += size
            if name == "package.json":
                _package(files[where], where)
    return files


def load(path):
    """Read, check and encode the project. Raises Refused. No writes, no execution, no network."""
    path = str(path)
    if not os.path.isabs(path) or not os.path.isdir(path):
        raise Refused("project_missing")
    if os.path.realpath(path) != path:
        raise Refused("project_symlink")
    try:
        files = _collect(path)
    except OSError:
        raise Refused("project_unreadable") from None
    if "package.json" not in files:
        raise Refused("project_package", "package.json")
    if not any(TESTS.search(name) for name in files):
        raise Refused("project_tests")
    raw = json.dumps({"format": FORMAT, "files": sorted(files.items())}, separators=(",", ":")).encode()
    data = base64.b64encode(zlib.compress(raw, 9)).decode()
    if len(data) > MAX_ENCODED:
        raise Refused("project_too_large")
    return Project(hashlib.sha256(raw).hexdigest(), tuple(sorted(files)), data)


def approved(project):
    """The configured project, only while its content still has the approved digest."""
    found = load(project.path)
    if found.digest != project.sha256:
        raise Refused("project_changed")
    return found
