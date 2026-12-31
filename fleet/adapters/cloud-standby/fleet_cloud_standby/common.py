"""Shared checks. Every value that leaves this package is a closed code, never free text."""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

HEX64 = re.compile(r"[0-9a-f]{64}")
REQUEST = re.compile(r"[0-9a-f]{24}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
REASON = re.compile(r"[a-z][a-z0-9_]{0,47}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
STABLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,63}")
TAG = re.compile(r"tag:[a-z0-9][a-z0-9-]{0,62}")
FLEET_ENV_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class Stop(Exception):
    """Ends a call. `uncertain` means an effect may exist; never retry it under a new identity."""

    def __init__(self, status, reason):
        assert status in ("blocked", "failed", "uncertain") and REASON.fullmatch(reason), reason
        super().__init__(reason)
        self.status = status
        self.reason = reason


def require(ok, status, reason):
    if not ok:
        raise Stop(status, reason)


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def strict_json(raw):
    """Parse one JSON document. Duplicate keys and NaN are refused, as in Fleet's jsoncheck."""

    def bad_constant(_):
        raise ValueError("constant")

    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=bad_constant)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    return sha256_bytes(text.encode())


def _owned(st):
    return st.st_uid in (0, os.getuid())


def safe_program(path):
    """A pinned executable: absolute, real path, regular, not writable by group or others."""
    p = Path(path)
    if not p.is_absolute() or os.path.realpath(path) != str(p):
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_mode & 0o022 == 0 and _owned(st) and st.st_size <= 64 << 20


def file_digest(path):
    """SHA-256 of one pinned file (tailscale, openssl, fleet)."""
    if not safe_program(path):
        raise Stop("blocked", "program_unsafe")
    with open(path, "rb") as f:
        return sha256_bytes(f.read())


def stray_python(path):
    """Importable code at `path` or below it, like strayPython in internal/control/policy.go."""
    name = os.path.basename(path)
    if name.startswith(".") or name in ("__pycache__", "tests"):
        return False
    if name.endswith((".py", ".pyc", ".so")):
        return True
    try:
        return stat.S_ISDIR(os.stat(path).st_mode) and any(stray_python(os.path.join(path, n)) for n in os.listdir(path))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def adapter_digest(path):
    """Same value as `fleet adapter digest` (internal/control/policy.go AdapterDigest)."""
    path = str(path)
    if not os.path.isabs(path) or os.path.realpath(path) != path:
        raise Stop("blocked", "adapter_unsafe")
    files = [path]
    base = os.path.basename(path)
    if base in ("fleet-host",):
        d = os.path.dirname(path)
        files += [os.path.join(d, "fleet_host.py"), os.path.join(d, "probe.sh")]
    elif base in ("fleet-openai", "fleet-anthropic"):
        folder = os.path.dirname(path)
        pkg = os.path.join(folder, base.replace("-", "_"))
        try:
            names = sorted(os.listdir(pkg))
            beside = [os.path.join(folder, n) for n in os.listdir(folder)]
        except OSError:
            raise Stop("blocked", "adapter_unsafe")
        files += [os.path.join(pkg, n) for n in names if n.endswith(".py")]
        others = [f for f in beside if f != pkg] + [os.path.join(pkg, n) for n in names if not n.endswith(".py")]
        # uv would choose the dependencies from the lock file.
        require(not os.path.lexists(path + ".lock") and not any(map(stray_python, others)), "blocked", "adapter_unsafe")
        if len(files) == 1:
            raise Stop("blocked", "adapter_unsafe")
    h = hashlib.sha256()
    for i, f in enumerate(files):
        try:
            st = os.lstat(f)
        except OSError:
            raise Stop("blocked", "adapter_unsafe")
        if (not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022 or (i == 0 and st.st_mode & 0o111 == 0)
                or st.st_size > 64 << 20 or os.path.realpath(f) != f or not _owned(st)):
            raise Stop("blocked", "adapter_unsafe")
        with open(f, "rb") as fh:
            data = fh.read()
        if len(files) > 1:
            h.update(("%s\x00%d\x00" % (os.path.basename(f), len(data))).encode())
        h.update(data)
    return h.hexdigest()


def inside_git(path):
    for parent in [Path(path)] + list(Path(path).parents):
        if (parent / ".git").exists():
            return True
    return False


def private_file(path, *, directory_mode=0o700):
    """Operator files: regular, owned by this user, 0600 at most, in a 0700 folder, outside Git."""
    p = Path(path)
    try:
        st = os.lstat(p)
        dst = os.lstat(p.parent)
    except OSError:
        raise Stop("blocked", "config_missing")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o177:
        raise Stop("blocked", "config_insecure")
    if not stat.S_ISDIR(dst.st_mode) or dst.st_uid != os.getuid() or dst.st_mode & 0o777 & ~directory_mode:
        raise Stop("blocked", "config_insecure")
    if os.path.realpath(p) != str(p) or inside_git(p.parent):
        raise Stop("blocked", "config_insecure")
    return p


def private_dir(path):
    """Create or check a 0700 state folder owned by this user, outside Git."""
    p = Path(path)
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(p)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise Stop("blocked", "state_insecure")
    if os.path.realpath(p) != str(p) or inside_git(p):
        raise Stop("blocked", "state_insecure")
    return p


def atomic_write(path, data):
    """Durable replace: temporary file, fsync, rename, fsync of the folder."""
    path = Path(path)
    tmp = path.with_name(".%s.%d.tmp" % (path.name, os.getpid()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def load_object(path):
    p = Path(path)
    if p.stat().st_size > 1 << 20:
        raise Stop("blocked", "config_invalid")
    try:
        value = strict_json(p.read_bytes())
    except ValueError:
        raise Stop("blocked", "config_invalid")
    if not isinstance(value, dict):
        raise Stop("blocked", "config_invalid")
    return value


def keys(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= set(obj) or not set(obj) <= set(required) | set(optional):
        raise Stop("blocked", "config_invalid")
    return obj


def pinned(obj, *, adapter=False):
    """{"path": ..., "sha256": ...} checked against the file now."""
    keys(obj, ("path", "sha256"))
    require(isinstance(obj["path"], str) and isinstance(obj["sha256"], str) and HEX64.fullmatch(obj["sha256"]),
            "blocked", "config_invalid")
    actual = adapter_digest(obj["path"]) if adapter else file_digest(obj["path"])
    require(actual == obj["sha256"], "blocked", "program_digest_mismatch")
    return obj["path"]
