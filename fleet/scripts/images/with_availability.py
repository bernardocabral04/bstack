"""Add the availability executor to a reviewed Codex image, and render the command that starts it. Offline.

  with_availability.py build IMAGES OUT --channel FOLDER --guest-sha256 SHA256
  with_availability.py overlay ORIGINAL_SCRIPT OUT --authority PUBLIC_HEX --guest-sha256 SHA256
  with_availability.py render OUT --channel FOLDER NAME N MESSAGE

Opt-in: build.py and with_channel.py write the same files as before. `build` reads the output of
`build.py --split --check-build` or of `with_channel.py --staged-fleet`. `render` needs the generation
already reserved by relay_operator.py. Neither one contacts a relay or a provider, and neither sends.
See tests/cloud/rc64/openai/README.md and tests/cloud/rc65/openai/README.md.
"""

import argparse
import base64
import json
import lzma
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "availability")]  # also under python3 -I
sys.dont_write_bytecode = True
import build
import availability_signed
import channel_config
import relay_operator
import with_channel
from relay_operator import Refused, need, private
from with_channel import sha

DEST = str(Path(build.DEST["openai"]).with_name("fleet-availability"))
GUEST = Path(relay_operator.__file__).with_name("guest.py")
SCRIPT, MANIFEST, SKILL = "openai-availability.sh", "availability.json", "start-skill.md"
MARK = b"\n# Fleet availability executor."
INSTALL = """
# Fleet availability executor. Public policy only. Installed and tried, never started, by this image.
test ! -e "$HOME/.fleet-availability" || { echo "FLEET_AVAILABILITY denied state_in_image"; exit 3; }
python3 -IB - <<'PY'
import base64,hashlib,lzma,os
d=lzma.decompress(base64.b85decode(b\"\"\"@@DATA@@\"\"\".replace(b"\\n",b"")))
assert hashlib.sha256(d).hexdigest()=="@@SHA@@"
p="@@DEST@@"
try:fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o555)
except FileExistsError:
    assert not os.path.islink(p) and open(p,"rb").read()==d
else:
    with os.fdopen(fd,"wb") as f:f.write(d);os.fchmod(fd,0o555)
PY
@@DEST@@ check
echo "FLEET_AVAILABILITY_INSTALLED @@VERSION@@ @@SHA@@ @@DEST@@"
"""
# The proof goes through a shell builtin, so it does not stay in the process list.
COMMAND = "echo '{sha}  {path}' | sha256sum --check --quiet - && echo {proof} | {path} start {name} {generation} {seconds}"
MESSAGE = """Run this one command once in this private cloud environment and wait for it to exit:

```sh
{command}
```

The program is already installed here. The command checks its digest and starts it in the background.
Do not repeat or change the command, install anything or do any other work. Report its exit status and output.
"""
START = """The Fleet availability program is installed at `{path}`.

Start it only when the task message gives a command that checks its digest and calls `{path} start`.
Run that command once, exactly as given. Report the exit status and the program's output.
`FLEET_AVAILABILITY started` confirms process launch only. The operator verifies registration and signed work.
Without such a command, do not start it. There is no automatic start.
"""


def executor(policy):
    """One file with the policy and the guest. Its SHA-256 identifies both."""
    template = "availability_signed.py" if "authority" in policy else "availability_executor.py"
    text = (HERE / template).read_text()
    for name, value in (("POLICY", policy), ("GUEST", GUEST.read_text())):
        line = f"\n{name} = None\n"
        if text.count(line) != 1:
            raise ValueError("executor template")
        text = text.replace(line, f"\n{name} = {value!r}\n")
    compile(text, "fleet-availability", "exec")
    return text.encode()


def installer(data, version):
    packed = base64.b85encode(lzma.compress(data, filters=build.FILTERS)).decode()
    packed = "\n".join(packed[i:i + 160] for i in range(0, len(packed), 160))
    return (INSTALL.replace("@@VERSION@@", version).replace("@@SHA@@", sha(data)).replace("@@DEST@@", DEST)
            .replace("@@DATA@@", packed)).encode()


def fixed(op):
    """What the image takes from the operator's channel."""
    need(op.c["provider"] == "openai", "provider_unsupported")
    return {"provider": "openai", "relays": list(op.c["relays"]), "public": op.public(), "guest": sha(GUEST.read_bytes())}


def base_image(folder):
    """The reviewed Codex script, its variables and the files that travel with it."""
    file = next(f for f in (folder / "deployed.json", folder / "images.json") if f.exists())
    raw = file.read_bytes()
    record = json.loads(raw)
    if record.get("kind") != "fleet-images" or not record.get("buildChecked"):
        raise ValueError("use build.py --split --check-build")
    entry = record["scripts"]["openai"]
    script, extra, parts = (folder / entry["file"]).read_bytes(), {}, {}
    if sha(script) != entry["sha256"] or MARK in script:
        raise ValueError("payload differs from image manifest")
    if entry.get("envParts"):
        if "channel" in entry:
            raise ValueError("no room beside the channel and its sources: use with_channel.py --staged-fleet")
        env = (folder / "sources.env").read_bytes()
        if sha(env) != entry["envSha256"]:
            raise ValueError("payload differs from image manifest")
        parts = dict(line.split("=", 1) for line in env.decode().splitlines())
        script, parts = with_channel.recut(script, parts, record["sourceSha256"])
        extra["sources.env"] = "".join(f"{k}={v}\n" for k, v in parts.items()).encode()
    elif "artifact" in entry:
        name = entry["artifact"]["file"]
        extra[name] = (folder / name).read_bytes()
        if sha(extra[name]) != entry["artifact"]["sha256"]:
            raise ValueError("payload differs from image manifest")
    return sha(raw), record, script, parts, extra


def make(folder, op, guest, laboratory=False):
    need(op.c["laboratory"] is laboratory, "laboratory_mismatch")
    policy = fixed(op)
    if policy["guest"] != guest:
        raise ValueError(f"guest.py is {policy['guest']}, not the reviewed {guest}")
    base, record, script, parts, out = base_image(folder)
    policy = {"version": 1, "image": record["version"], "laboratory": laboratory, **policy}
    data = executor(policy)
    script += installer(data, record["version"])
    if len(script) > build.LIMIT:
        raise ValueError(f"openai setup script has {len(script)} bytes, limit {build.LIMIT}")
    subprocess.run(["bash", "-n"], input=script, check=True)
    out[SCRIPT] = script
    out[SKILL] = START.format(path=DEST).encode()
    # Not a `fleet-images` manifest: it covers one provider and must not replace the one of a release.
    out[MANIFEST] = (json.dumps({
        "format": 1, "kind": "fleet-availability-image", "version": record["version"], "baseManifestSha256": base,
        "fleetSha256": record["fleetSha256"], "profile": record["profile"], "envParts": len(parts),
        "files": {n: {"size": len(d), "sha256": sha(d)} for n, d in sorted(out.items())},
        "executor": {"path": DEST, "sha256": sha(data), "policy": policy},
        "start": {"mode": "command", "turns": 1, "autonomous": "autostart_unsupported"},
    }, indent=2, sort_keys=True) + "\n").encode()
    return out


APPROVAL = Path.home() / ".local/state/fleet/rc65-openai/approval.pem"
BASE_SHA = "1e1dcf947d2aa486681b96464bb93738edd5985dd15eda58502f1f0a26377e77"
BASE_FLEET = "7b118578537b0c050d412a42c747258c8a7cfb8285595e9d0cd5b206f2c2a02e"
BASE_PROFILE = "sha256:551048dbecdc4435de065a54bc255395a53c40c43fa7e4d9700ddff31e3a3e40"


def signed_policy(authority, laboratory=False):
    need(re.fullmatch("[0-9a-f]{64}", authority), "authority_invalid")
    return {"version": 2, "image": "rc65", "provider": "openai", "laboratory": laboratory,
            "guest": sha(GUEST.read_bytes()), "authority": authority}


def overlay(base, authority, guest):
    """Update only the approved private lab. Preserve its exact CLI and embedded sources."""
    need(sha(base) == BASE_SHA and guest == sha(GUEST.read_bytes()), "base_mismatch")
    policy = signed_policy(authority)
    data = executor(policy)
    layer = installer(data, policy["image"])
    out = {}
    out[SCRIPT] = base + layer
    subprocess.run(["bash", "-n"], input=out[SCRIPT], check=True)
    out[SKILL] = ("The Fleet CLI is installed at " + build.DEST["openai"] + ".\n" + START.format(path=DEST)).encode()
    manifest = {"format": 1, "kind": "fleet-availability-image", "version": policy["image"],
                "baseScriptSha256": BASE_SHA, "fleetSha256": BASE_FLEET, "profile": BASE_PROFILE,
                "envParts": 0, "files": {n: {"size": len(d), "sha256": sha(d)} for n, d in out.items()},
                "executor": {"path": DEST, "sha256": sha(data), "policy": policy},
                "start": {"mode": "command", "turns": 1, "autonomous": "autostart_unsupported"}}
    out[MANIFEST] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    return out


def checked_executor(record, op):
    """Reconstruct the pin locally. The manifest supplies neither shell syntax nor a path to execute."""
    need(record["format"] == 1 and record["kind"] == "fleet-availability-image"
         and build.VERSION.fullmatch(record["version"]), "image_invalid")
    need(isinstance(record["executor"]["policy"], dict), "image_mismatch")
    signed = record["executor"]["policy"].get("version") == 2
    if signed:
        need(op.c["provider"] == "openai" and len(op.c["relays"]) == 2, "wrong_channel")
        policy = signed_policy(channel_config.public(APPROVAL), op.c["laboratory"])
        need(policy["image"] == record["version"], "image_mismatch")
    else:
        policy = {"version": 1, "image": record["version"], "laboratory": op.c["laboratory"], **fixed(op)}
    digest = sha(executor(policy))
    need(record["executor"] == {"policy": policy, "path": DEST, "sha256": digest}
         and record["start"] == {"mode": "command", "turns": 1, "autonomous": "autostart_unsupported"},
         "image_mismatch")
    return (digest, policy["authority"]) if signed else digest


def start_message(digest, record, op=None):
    if isinstance(digest, tuple):
        digest, authority = digest
        need(op and channel_config.public(APPROVAL) == authority, "wrong_signer")
        need(0 <= time.time() - record["at"] < availability_signed.TTL, "reservation_expired")
        doc = {"version": 1, "executor": digest, "provider": "openai", "issued": int(record["at"]),
               "relays": list(op.c["relays"]), "public": op.public(), "seconds": int(record["hours"] * 3600),
               **{k: record[k] for k in ("name", "generation", "proof")}}
        body = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d, "body")
            data.write_bytes(availability_signed.DOMAIN + body)
            sig = channel_config.tool("openssl", "pkeyutl", "-sign", "-inkey", str(APPROVAL), "-rawin", "-in", str(data))
        token = ".".join(base64.urlsafe_b64encode(v).rstrip(b"=").decode() for v in (body, sig))
        need(len(token) <= 8087 and re.fullmatch("[0-9a-f]{64}", digest), "launch_invalid")
        command = f"echo '{digest}  {DEST}' | sha256sum --check --quiet - && echo {token} | {DEST} start"
        return MESSAGE.format(command=command)

    need(re.fullmatch("[0-9a-f]{64}", digest) and re.fullmatch("[0-9a-f]{64}", record["proof"])
         and relay_operator.NAME.fullmatch(record["name"]) and type(record["generation"]) is int
         and 1 <= record["generation"] <= 999999, "launch_invalid")
    seconds = int(record["hours"] * 3600)
    need(0 < seconds <= relay_operator.LIFE, "launch_invalid")
    command = COMMAND.format(sha=digest, path=DEST, proof=record["proof"], name=record["name"],
                             generation=record["generation"], seconds=seconds)
    return MESSAGE.format(command=command)


def render(image, op, name, number):
    """The message for one reserved generation. Refuses an image made for another channel or program."""
    record = json.loads((image / MANIFEST).read_bytes())
    need(record["kind"] == "fleet-availability-image" and sha((image / SCRIPT).read_bytes()) ==
         record["files"][SCRIPT]["sha256"], "image_invalid")
    digest = checked_executor(record, op)
    path, ident = op.launch(name, number)
    need((path / "launch.json").exists(), "launch_missing")
    kept = json.loads(private(path / "launch.json").read_bytes())
    need(all(kept[k] == v for k, v in ident.items()) and re.fullmatch("[0-9a-f]{64}", kept["proof"]), "launch_invalid")
    return start_message(digest, kept, op).encode()


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="action", required=True)
    b = sub.add_parser("build")
    b.add_argument("images", type=Path)
    b.add_argument("output", type=Path, help="another private folder outside the checkout")
    b.add_argument("--guest-sha256", required=True, help="reviewed digest of scripts/availability/guest.py")
    b.add_argument("--laboratory", action="store_true", help="accept a channel of local relays, for tests")
    b.add_argument("--start", choices=("command", "autonomous"), default="command")
    v = sub.add_parser("overlay", help="add signed launch to the original 7b118578 lab installer")
    v.add_argument("base", type=Path)
    v.add_argument("output", type=Path)
    v.add_argument("--authority", required=True, help="public Ed25519 key, 64 hex digits")
    v.add_argument("--guest-sha256", required=True)
    r = sub.add_parser("render")
    r.add_argument("output", type=Path, help="folder written by build")
    r.add_argument("name")
    r.add_argument("generation")
    r.add_argument("message", type=Path, help="new private file. It holds a one-use secret")
    for x in (b, r):
        x.add_argument("--channel", type=Path, required=True, help="operator folder of this provider")
    a = p.parse_args(argv)
    try:
        # Refused before reading anything. The provider documents no start without a turn.
        need(a.action != "build" or a.start == "command", "autostart_unsupported")
        out = build.private_dir(a.output)
        if a.action != "overlay":
            op = relay_operator.Operator(a.channel)
        if a.action == "render":
            data = render(out, op, a.name, a.generation)
            build.private_dir(a.message.absolute().parent)
            with os.fdopen(os.open(a.message, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(data)
            print(json.dumps({"message": str(a.message), "sha256": sha(data), "sent": False, "next": "startup"}))
            return 0
        files = (overlay(a.base.read_bytes(), a.authority, a.guest_sha256) if a.action == "overlay"
                 else make(a.images, op, a.guest_sha256, a.laboratory))
        if any(os.path.lexists(out / name) for name in files):
            raise ValueError("output files already exist")
        for name, data in files.items():
            with (out / name).open("xb") as f:
                f.write(data)
            print(name, len(data), sha(data))
        return 0
    except Refused as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    except (ValueError, KeyError, TypeError, StopIteration, OSError, lzma.LZMAError, subprocess.SubprocessError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
