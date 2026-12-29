"""Operator side of the channel: signing key and one configuration per generation.

The private key never leaves the operator. See docs/image-channel.md.
"""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also under python3 -I
import channel

FIELDS = channel.FIELDS - {"version", "kind", "provider", "executor", "issued", "expires", "key"}


def tool(openssl, *args):
    r = subprocess.run([openssl, *args], capture_output=True, timeout=60, check=False, stdin=subprocess.DEVNULL,
                       env={"PATH": "/usr/bin:/bin"})
    if r.returncode:
        raise ValueError("openssl failed: OpenSSL 3 is required")
    return r.stdout


def public(path, openssl="openssl"):
    st = path.lstat()
    if path.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("the signing key must be a private file of this user")
    der = tool(openssl, "pkey", "-in", str(path), "-pubout", "-outform", "DER")
    if len(der) != 44 or not der.startswith(channel.ED25519):
        raise ValueError("the signing key must be Ed25519")
    return der[12:].hex()


def authority(path, openssl="openssl"):
    """Create the signing key. Only the public half goes into images."""
    pem = tool(openssl, "genpkey", "-algorithm", "ED25519")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return public(path, openssl)


def issue(request, entry, key, openssl="openssl", ttl=channel.WINDOW):
    """Sign the configuration of one generation for one image. Refuses what the VM would refuse.

    `entry` is scripts.<provider>.channel in deployed.json. `request` has the fields in FIELDS,
    `publicKey` from FLEET_CHANNELKEY, optionally `standby`, and the flags in channel.FLAGS.
    """
    if not isinstance(request, dict) or not FIELDS | {"publicKey"} <= set(request):
        raise ValueError("incomplete request")
    doc = {k: v for k, v in request.items() if k != "publicKey"}
    now = time.time_ns() // 1_000_000
    policy = entry["policy"]
    doc.update(version=1, kind="fleet-channel", provider=policy["provider"], executor=entry["sha256"],
               issued=now, expires=now + ttl,
               key=hashlib.sha256(base64.b64decode(request["publicKey"], validate=True)).hexdigest())
    channel.check(doc, policy, entry["sha256"], now)
    if public(key, openssl) != policy["authority"]:
        raise ValueError("this key does not match the image")
    body = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    with tempfile.TemporaryDirectory() as d:
        data = Path(d, "body")
        data.write_bytes(channel.DOMAIN + body)
        sig = tool(openssl, "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(data))
    text = b".".join(base64.urlsafe_b64encode(v).rstrip(b"=") for v in (body, sig)).decode()
    if len(text) > channel.LIMIT:
        raise ValueError("configuration too large")
    return text


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description="Signing key and per-generation channel configuration.")
    p.add_argument("--openssl", default="openssl", help="OpenSSL 3 executable")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("authority", help="create the private signing key and print the public one")
    a.add_argument("key", type=Path)
    i = sub.add_parser("issue", help="read a JSON request from stdin and print the signed configuration")
    i.add_argument("key", type=Path)
    i.add_argument("--manifest", type=Path, required=True, help="deployed.json written by with_channel.py")
    i.add_argument("--provider", choices=("anthropic", "openai"), required=True)
    i.add_argument("--ttl", type=int, default=channel.WINDOW // 1000, help="seconds, at most 900")
    o = p.parse_args(argv)
    try:
        if o.cmd == "authority":
            print(authority(o.key, o.openssl))
        else:
            entry = json.loads(o.manifest.read_bytes())["scripts"][o.provider]["channel"]
            print(issue(channel.strict(sys.stdin.read()), entry, o.key, o.openssl, o.ttl * 1000))
        return 0
    except (ValueError, KeyError, OSError, channel.Refused) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
