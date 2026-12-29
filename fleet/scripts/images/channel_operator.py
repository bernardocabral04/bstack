"""Operator side of one generation: sign, register at both destinations and close.

Joins channel_config.py (signature), receiver.py (destinations) and the command that a provider session runs.
The same steps serve the Anthropic and Codex images. It never contacts a provider. See docs/image-channel.md.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]  # also under python3 -I
import channel
import channel_config
from channel import HEX, Refused, match, need
from rc32_cloud_hooks import Halt, encrypt, tool_path

# What ssh needs to reach a receiver. Nothing else of the operator's environment is passed on.
ENV = ("HOME", "PATH", "USER", "LOGNAME", "SSH_AUTH_SOCK")
RUN = """set -e
f={path}
echo "{sha}  $f" | sha256sum --check --quiet -
"$f" run -{detach} <<'FIM'
{config}
FIM
"""


class Lost(Exception):
    """A destination did not answer. The effect is unknown. Every operation can be repeated."""


class Destination:
    def __init__(self, argv):
        need(isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv), "destination_invalid")
        self.argv = argv

    def __call__(self, op, **q):
        try:
            r = subprocess.run([*self.argv, op], input=json.dumps(q).encode(), capture_output=True, timeout=30,
                               check=False, env={k: os.environ[k] for k in ENV if k in os.environ})
            doc = json.loads(r.stdout)
            code = doc.get("refused") if r.returncode == 3 else None
            if r.returncode not in (0, 3) or r.returncode == 3 and not isinstance(code, str):
                raise ValueError
        except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
            raise Lost from None
        if code:
            raise Refused(code)
        return doc


def answers(text, marker):
    """The two lines that `fleet-channel key` prints in the VM."""
    found = {}
    for line in text.splitlines():
        words = line.split()
        if words[:1] and words[0] in ("FLEET_CHANNELKEY", "FLEET_CHANNEL") and words[1:2] == [marker]:
            need(words[0] not in found, "key_output_invalid")
            found[words[0]] = words[2:]
    need(len(found) == 2 and len(found["FLEET_CHANNELKEY"]) == 2 and len(found["FLEET_CHANNEL"]) == 4,
         "key_output_invalid")
    sha, public = found["FLEET_CHANNELKEY"]
    session, boot, environment, code = found["FLEET_CHANNEL"]
    try:
        der = base64.b64decode(public, validate=True)
    except ValueError:
        raise Refused("key_output_invalid") from None
    need(code == "ok" and hashlib.sha256(der).hexdigest() == sha, "key_output_invalid")
    return public, "" if session == "-" else session, boot, environment


class Operator:
    """`config` has manifest, signingKey, openssl {path, sha256} and destinations {origin: command}."""

    def __init__(self, config, provider):
        need(isinstance(config, dict) and set(config) == {"version", "manifest", "signingKey", "openssl", "destinations"}
             and config["version"] == 1, "operator_invalid")
        manifest = channel.strict(Path(config["manifest"]).read_bytes())
        self.entry = manifest["scripts"][provider]["channel"]
        policy = self.entry["policy"]
        channel.check_policy(policy)
        need(policy["provider"] == provider and policy["image"] == manifest["version"]
             and match(HEX, self.entry["sha256"]), "image_mismatch")
        self.key, self.openssl = Path(config["signingKey"]), config["openssl"]
        self.hosts = self.entry["policy"]["destinations"]
        need(set(config["destinations"]) == set(self.hosts), "destination_denied")
        self.reach = {origin: Destination(argv) for origin, argv in config["destinations"].items()}

    def check(self, q):
        """Check the administrative path without reserving or starting a generation."""
        need(q == {}, "request_invalid")
        openssl = tool_path(self.openssl, "openssl_mismatch")
        policy = self.entry["policy"]
        need(channel_config.public(self.key, str(openssl)) == policy["authority"], "authority_mismatch")
        free = []
        for origin, dest in self.reach.items():
            reply = dest("check")
            need(reply.get("version") == 1 and reply.get("origin") == origin, "receiver_mismatch")
            need(type(reply.get("free")) is int and reply["free"] > 0, "capacity")
            free.append(reply["free"])
        return {"state": "receivers_checked", "provider": policy["provider"], "image": policy["image"],
                "destinations": len(free), "minFree": min(free)}

    def route(self, q):
        """Primary and reserve. Without an explicit choice, the first two destinations of the image."""
        url, standby = q.get("url", self.hosts[0]), q.get("standby", "" if "url" in q else self.hosts[1])
        need(url in self.reach and url != standby and (standby == "" or standby in self.reach), "destination_denied")
        return url, standby

    def open(self, q):
        """Create the keys, sign, and register at each destination. Only then return the command for the VM."""
        names = {"name", "generation", "requestId", "externalId", "seal", "port", "marker", "output"}
        need(names <= set(q) <= names | {"url", "standby", "ttl", "detach"}
             and match(re.compile("[0-9a-f]{16}"), q["marker"]), "request_invalid")
        url, standby = self.route(q)
        public, session, boot, environment = answers(q["output"], q["marker"])
        job = {"version": 1, "environmentId": environment, "bootId": boot,
               **{k: q[k] for k in ("name", "generation", "requestId", "externalId")}}
        keys = {k: secrets.token_hex(32) for k in ("read", "close", "ack", *(["standby"] if standby else []))}
        request = {"job": job, "session": session, "seal": q["seal"], "port": q["port"], "url": url,
                   "cipher": encrypt(self.openssl, public, keys), "publicKey": public}
        if standby:
            request.update(standby=standby, **dict.fromkeys(channel.FLAGS, True))
        config = channel_config.issue(request, self.entry, self.key, self.openssl["path"], q.get("ttl", 900) * 1000)
        body = config.split(".")[0]
        expires = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["expires"]
        shared = {"job": job, "url": url, "standby": standby, "expires": expires}
        # The reserve first: a primary without a reserve could start what nobody can finish.
        if standby:
            self.reach[standby]("open", **shared, keys={"standby": keys.pop("standby")})
        self.reach[url]("open", **shared, keys=keys)
        return {"job": job, "url": url, "standby": standby, "expires": expires, "command": RUN.format(
            path=self.entry["path"], sha=self.entry["sha256"], config=config, detach=" --detach" if q.get("detach") else "")}

    def look(self, origin, ident):
        try:
            return self.reach[origin]("status", **ident) if origin else None
        except Lost:
            return None

    def ask(self, q):
        """Ask the VM to report the result of one receipt."""
        url, _ = self.route(q)
        return self.reach[url]("ask", **{k: q[k] for k in ("name", "generation", "receipt", "result") if k in q})

    def finish(self, q, wait=60):
        """Close after an authenticated result. Repeat it freely: there is one decision and one stop."""
        return self.conclude(q, "stop", wait)

    def cancel(self, q, wait=60):
        """Close a generation that was never asked for work. The primary fences it before the reserve decides."""
        url, standby = self.route(q)
        need(standby, "reserve_required")
        ident = {k: q[k] for k in ("name", "generation")}
        try:
            self.reach[url]("fence", **ident, receipt=q["receipt"])
        except Refused as e:
            if str(e) != "generation_closed":  # a repeated request still gets its proof below
                raise
        return self.conclude(q, "cancel", wait)

    def conclude(self, q, kind, wait):
        url, standby = self.route(q)
        ident = {k: q[k] for k in ("name", "generation")}
        final, end, order, sent = standby or url, time.monotonic() + wait, None, False
        need(match(HEX, q["receipt"]), "request_invalid")
        while True:
            seen = {o: self.look(o, ident) for o in (url, standby)}
            proof = seen[final]
            if proof and proof["state"] in ("closed", "unconfirmed", "revoked", "expired"):
                need(proof["receipt"] in (None, q["receipt"]), "work_mismatch")
                need(proof["kind"] in (None, kind), "decision_mismatch")
                if proof["state"] == "closed":
                    need(proof["receipt"] == q["receipt"] and proof["kind"] == kind, "work_mismatch")
                    need(match(HEX, proof["result"]) and q.get("result", proof["result"]) == proof["result"],
                         "result_mismatch")
                return {"state": proof["state"], "result": proof["result"], "kind": proof["kind"], "via": proof["via"]}
            # The reserve also learns the result from the VM when the primary is lost.
            result = next((s["result"] for s in seen.values() if s and s["received"] and s["receipt"] == q["receipt"]), None)
            need(not result or q.get("result", result) == result, "result_mismatch")
            if (result or kind == "cancel") and not sent:
                try:
                    if standby and not order:
                        extra = {"result": result} if kind == "stop" else {}
                        order = self.reach[standby]("decide", **ident, kind=kind, receipt=q["receipt"], **extra)["order"]
                    self.reach[url]("close", **ident, **({"order": order} if standby else {}))
                    sent = True
                except Lost:
                    pass  # after the decision, the VM can fetch the same order from the reserve
                except Refused:
                    # The primary may still lack the result that the reserve has. Offer it the order again.
                    if not order:
                        raise
            if time.monotonic() >= end:
                return {"state": "waiting", "result": result, "kind": kind, "via": None}
            time.sleep(0.3)

    def revoke(self, q):
        """Every known destination, one by one. One that is lost does not prevent the others."""
        ident, done = {k: q[k] for k in ("name", "generation")}, {}
        for origin, destination in self.reach.items():
            try:
                done[origin] = destination("revoke", **ident)["state"]
            except Lost:
                done[origin] = "unreachable"
        return {"state": "uncertain" if "unreachable" in done.values() else "revoked", "destinations": done}

    def status(self, q):
        ident, seen = {k: q[k] for k in ("name", "generation")}, {}
        for origin in self.reach:
            try:
                seen[origin] = self.look(origin, ident) or {"state": "unreachable"}
            except Refused as e:  # a generation can use only one of the destinations
                seen[origin] = {"state": str(e)}
        return seen


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description="Open, follow and close the channel of one generation.")
    p.add_argument("config", type=Path, help="private operator file")
    p.add_argument("provider", choices=("anthropic", "openai"))
    p.add_argument("op", choices=("check", "open", "ask", "finish", "cancel", "revoke", "status"))
    a = p.parse_args(argv)
    try:
        st = a.config.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077, "operator_insecure")
        q = channel.strict(sys.stdin.read())
        need(isinstance(q, dict), "request_invalid")
        out = getattr(Operator(channel.strict(a.config.read_bytes()), a.provider), a.op)(q)
        print(json.dumps(out, sort_keys=True))
        return 5 if out.get("state") == "uncertain" else 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    except Halt as e:
        print(json.dumps({"refused": e.reason}))
        return 3
    except Lost:
        print(json.dumps({"uncertain": "destination_unreachable"}))
        return 5
    except (OSError, ValueError, KeyError, TypeError):
        print(json.dumps({"failed": a.op}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
