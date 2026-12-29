"""Durable per-machine journal. Intent is written before any external effect.

Layout: <stateDir>/machines/<name>.json, mode 0600, one exclusive lock per name.
The file holds the private session reference. It never leaves the operator's HOME.
<stateDir>/claims/ binds each remote session and T3 environment to one machine generation, across
machines, so two concurrent sessions can never share an identity.
"""

from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets

from .protocol import blocked, failed

# Operation phases. Only "claimed" may be retried with a new send.
CLAIMED, SENDING, SENT, DONE = "claimed", "sending", "sent", "done"
CLAIM_KINDS = ("session", "environment")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


class Machine:
    """One machine record under an exclusive lock. Call save() after every transition."""

    def __init__(self, path, data):
        self.path = path
        self.data = data

    def generation(self, number, *, create=False):
        gens = self.data.setdefault("generations", {})
        key = str(number)
        if key not in gens:
            if not create:
                return None
            gens[key] = {"ops": {}}
        return gens[key]

    def number(self, gen):
        return next(int(key) for key, value in self.data["generations"].items() if value is gen)

    def save(self):
        _write(self.path, self.data)

    def operation(self, gen, request):
        """Return the op for this requestId, creating it in phase claimed. Refuse changed arguments."""
        ops = gen.setdefault("ops", {})
        fingerprint = digest(request.digest_fields())
        op = ops.get(request.requestId)
        if op is None:
            op = {"action": request.action, "digest": fingerprint, "phase": CLAIMED,
                  "marker": secrets.token_hex(8)}
            ops[request.requestId] = op
            self.save()
        elif op["digest"] != fingerprint:
            failed("request_mismatch")
        return op

    def advance(self, op, phase, **extra):
        op["phase"] = phase
        op.update(extra)
        self.save()


@contextmanager
def machine(state_dir, name):
    root = Path(state_dir)
    folder = root / "machines"
    for d in (root, folder):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    path = folder / f"{name}.json"
    lock = os.open(folder / f"{name}.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                blocked("machine_busy")
            raise
        data = json.loads(path.read_text()) if path.exists() else {"name": name, "generations": {}}
        if data.get("name") != name:
            failed("journal_corrupt")
        yield Machine(path, data)
    finally:
        os.close(lock)


def peek(state_dir, name, number):
    """One generation as last saved, without the lock, or None. For commands that must act while
    another process waits for a turn of the same machine. The caller changes nothing here."""
    try:
        data = json.loads((Path(state_dir) / "machines" / f"{name}.json").read_text())
    except FileNotFoundError:
        return None
    return data["generations"].get(str(number)) if data.get("name") == name else None


def try_browser(state_dir):
    """The browser lock's descriptor, or None while another adapter process holds it."""
    path = Path(state_dir) / "browser.lock"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        os.close(fd)
        if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            return None
        raise
    return fd


@contextmanager
def browser_slot(state_dir):
    """Only one adapter process drives the operator's Chrome profile at a time."""
    fd = try_browser(state_dir)
    if fd is None:
        blocked("browser_busy")
    try:
        yield
    finally:
        os.close(fd)


def _claim_path(state_dir, kind, value):
    return Path(state_dir) / "claims" / f"{kind}-{hashlib.sha256(value.encode()).hexdigest()[:40]}.json"


def free(state_dir, kind, value, name, generation):
    """No other machine generation holds this identity. Reserves nothing."""
    try:
        owner = json.loads(_claim_path(state_dir, kind, value).read_text())
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False
    return owner == {"kind": kind, "name": name, "generation": generation}


def claim(state_dir, kind, value, name, generation):
    """Bind an identity to one machine generation, once. True if it is, or already was, ours.

    The claim file appears atomically with its content through link(2). Claims outlive archiving
    so an archived session or environment can never be bound again.
    """
    assert kind in CLAIM_KINDS and value
    folder = Path(state_dir) / "claims"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    owner = {"kind": kind, "name": name, "generation": generation}
    path = _claim_path(state_dir, kind, value)
    tmp = folder / f".{path.stem}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(owner, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            try:
                return json.loads(path.read_text()) == owner
            except (OSError, ValueError):
                return False
    finally:
        os.unlink(tmp)
    dfd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return True
