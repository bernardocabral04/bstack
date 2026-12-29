#!/usr/bin/env -S python3 -IB
"""Codex availability executor with an operator-signed, short-lived launch.
Only the public approval key and the reviewed guest are installed. No network during setup.
"""
import base64
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

POLICY = None
GUEST = None
DOMAIN = b"fleet-availability-launch-v1\0"
ED25519 = bytes.fromhex("302a300506032b6570032100")
TTL = 900


def require(ok):
    if not ok:
        raise ValueError("invalid")


def openssl(*args, data=b""):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin"}).stdout


def verify(raw, digest, guest):
    match = re.fullmatch(rb"([A-Za-z0-9_-]{1,8000})\.([A-Za-z0-9_-]{86})\n?", raw)
    require(match)
    body, signature = [base64.b64decode(v + b"=" * (-len(v) % 4), altchars=b"-_", validate=True)
                       for v in match.groups()]
    with tempfile.TemporaryDirectory() as d:
        for name, value in (("body", DOMAIN + body), ("key", ED25519 + bytes.fromhex(POLICY["authority"])),
                            ("sig", signature)):
            Path(d, name).write_bytes(value)
        openssl("pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-inkey", d + "/key",
                "-rawin", "-in", d + "/body", "-sigfile", d + "/sig")
    doc = json.loads(body)
    require(set(doc) == {"issued", "executor", "version", "name", "generation", "seconds", "proof",
                         "provider", "relays", "public"})
    issued = doc.pop("issued")
    require(type(issued) is int and -30 <= time.time() - issued <= TTL)
    require(doc.pop("executor") == digest and doc["provider"] == "openai" and doc["version"] == 1)
    require(re.fullmatch("[a-z0-9][a-z0-9-]{0,39}", doc["name"]) and re.fullmatch("[a-f0-9]{64}", doc["proof"]))
    require(type(doc["generation"]) is int and 1 <= doc["generation"] <= 999999)
    require(type(doc["seconds"]) is int and 1 <= doc["seconds"] <= guest.LIMIT)
    origins = doc["relays"]
    pattern = guest.LOCAL if POLICY["laboratory"] else guest.STABLE
    require(isinstance(origins, list) and len(origins) == len(set(origins)) == 2)
    require(all(pattern.fullmatch(h) and len(h) <= 261 and not h.endswith(".trycloudflare.com") for h in origins))
    return doc


def check(guest):
    # Exercise enrolment entirely offline with an ephemeral public key, then discard the whole generation.
    pem = openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048")
    public = openssl("pkey", "-pubout", "-outform", "DER", data=pem)
    doc = dict(version=1, name="image-check", generation=1, seconds=60, provider="openai",
               proof=os.urandom(32).hex(), public=base64.b64encode(public).decode(),
               relays=["https://a.invalid", "https://b.invalid"])
    with tempfile.TemporaryDirectory() as d:
        state = guest.enroll(doc, Path(d, "home"))
        me = json.loads((state / "identity.json").read_bytes())
        reply = guest.answer(state, {
            "trial": "0" * 16, "index": 0, "challenge": os.urandom(16).hex(),
            "workers": [{k: me[k] for k in guest.IDENTITY}], "expiresAt": (time.time() + 60) * 1000})
        require(reply["status"] == "done")
    print("FLEET_AVAILABILITY ready", POLICY["image"])


def main(args):
    os.umask(0o077)
    try:
        require(POLICY and hashlib.sha256(GUEST.encode()).hexdigest() == POLICY["guest"])
        digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        guest = types.ModuleType("fleet_availability_guest")
        exec(compile(GUEST, "guest.py", "exec"), guest.__dict__)
        if args == ["version"]:
            print(json.dumps({**POLICY, "executor": digest}, sort_keys=True))
        elif args == ["check"]:
            check(guest)
        elif args == ["start"]:
            doc = verify(sys.stdin.buffer.read(8193), digest, guest)
            folder = Path.home() / ".fleet-availability" / f"{doc['name']}-g{doc['generation']}"
            require(not os.path.lexists(folder))
            sys.stdin = io.TextIOWrapper(io.BytesIO(guest.canonical(doc)))
            guest.main(["enroll"])
        else:
            raise ValueError("arguments")
        return 0
    except Exception:
        print("FLEET_AVAILABILITY denied", "invalid_launch" if args == ["start"] else "check_failed")
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
