"""Preflight the native Codex client used only for the explicit eligibility diagnostic."""
import hashlib
import os
from pathlib import Path
import platform
import stat

from . import cloudcli
from .protocol import blocked


# SHA-256 of the native executable inside the reviewed @openai/codex archives.
# Never accept a digest supplied by the profile that selects the executable.
REVIEWED = {
    ("0.177.4", "Linux", "x86_64"): ("x86_64-unknown-linux-musl", 300694200,
                                    "3a06dba71debee8e224a2456767df20081b94478eae5341af05a8ba5f132885f"),
    ("0.177.4", "Darwin", "arm64"): ("aarch64-apple-darwin", 287628112,
                                    "6d04966587a2a8e4673cb93d1e2ea42c750b272b30abfa03c69e70a32012dd53"),
    ("0.180.0", "Linux", "x86_64"): ("x86_64-unknown-linux-musl", 317412152,
                                    "046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b"),
    ("0.180.0", "Darwin", "arm64"): ("aarch64-apple-darwin", 302923248,
                                    "80203a1d83c9e8ec14ae4089f33adc3cd0d9df1007498cb129f14b2fe811316c"),
}


def require(check):
    if not check:
        raise blocked("codex_digest_unconfirmed")


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def protected(info):
    return info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o022


def parents(path, home):
    require(path.is_absolute() and home in path.parents and ".." not in path.parts)
    for parent in path.parents:
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and protected(info))
        if parent == home:
            return
    raise blocked("codex_digest_unconfirmed")


def resolve(path, home, triple):
    alias = home / ".local/share/fleet-clients/codex"
    parents(path, home)
    link = path.lstat()
    if stat.S_ISLNK(link.st_mode):
        require(path == alias and link.st_uid == os.geteuid())
        binary = Path(os.readlink(path))
        parents(binary, home)
    else:
        binary = path
    require(binary == alias or binary.parts[-4:] == ("vendor", triple, "bin", "codex"))
    require(home / ".codex" not in binary.parents)
    info = binary.lstat()
    require(stat.S_ISREG(info.st_mode) and protected(info) and info.st_nlink == 1
            and os.access(binary, os.X_OK) and not info.st_mode & (stat.S_ISUID | stat.S_ISGID))
    return binary, identity(link), identity(info)


def checksum(stream, size):
    digest = hashlib.sha256()
    while size > 0:
        body = stream.read(min(size, 1 << 20))
        require(body)
        digest.update(body)
        size -= len(body)
    require(not stream.read(1))
    return digest.hexdigest()


def verify(codex, previous=None, *, rehash=True):
    """Hash before each launch. Recheck both identities on return."""
    try:
        version = codex["version"]
        require(version in cloudcli.REVIEWED)
        triple, size, approved = REVIEWED[version, platform.system(), platform.machine()]
        home, entry = Path.home().resolve(strict=True), Path(codex["path"])
        record = (*resolve(entry, home, triple), version)
        if previous is not None:
            require(previous == record)
            if not rehash:
                return record
        binary, _, expected, _ = record
        require(expected[2] == size)
        fd = os.open(binary, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            require(identity(os.fstat(stream.fileno())) == expected)
            require(checksum(stream, size) == approved)
            require(identity(os.fstat(stream.fileno())) == expected)
        require((*resolve(entry, home, triple), version) == record)
        return record
    except (OSError, KeyError, TypeError, RuntimeError, ValueError):
        raise blocked("codex_digest_unconfirmed") from None
