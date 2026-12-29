"""Digest of this package. The operator pins it in the private file; Fleet pins the entry."""

import hashlib
import os
import stat
from pathlib import Path

from .common import Stop

PACKAGE = Path(__file__).resolve().parent


def package_digest(folder=PACKAGE):
    """Name- and length-framed SHA-256 of every .py file, sorted by name, like AdapterDigest."""
    h = hashlib.sha256()
    names = sorted(n for n in os.listdir(folder) if n.endswith(".py"))
    if not names:
        raise Stop("blocked", "package_unsafe")
    for name in names:
        f = os.path.join(str(folder), name)
        st = os.lstat(f)
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o022 or st.st_uid not in (0, os.getuid()):
            raise Stop("blocked", "package_unsafe")
        with open(f, "rb") as fh:
            data = fh.read()
        h.update(("%s\x00%d\x00" % (name, len(data))).encode())
        h.update(data)
    return h.hexdigest()
