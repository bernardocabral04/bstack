"""Add the channel executor to a reviewed pair of split images. Offline. See docs/image-channel.md.

Reads the output of build.py --split --check-build and writes new files elsewhere. The Fleet
sources, the binary and the base manifest stay the same. More source bytes move to the image
variables, which leaves room for the executor in the 64 000 byte setup scripts.
"""

import argparse
import base64
import contextlib
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also under python3 -I
import build
import channel
import first_use
import with_t3

GUEST = build.ROOT / "scripts/receipt/guest42.py"
CUT = 38000  # bytes of packed source kept in the script. build.py keeps 46000.
DEST = {name: str(Path(path).with_name("fleet-channel")) for name, path in build.DEST.items()}
INSTALL = """
# Fleet channel executor. Public policy only. Installed, never started, by this image.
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
@@DEST@@ version >/dev/null
echo "FLEET_CHANNEL_INSTALLED @@SHA@@ @@DEST@@"
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def protocol(source):
    """The receipt and polling code of the VM, verbatim. channel.py replaces the preamble and the shutdown."""
    marks = ("\ndef result(rid):\n", "\nidentity()\n", '\nphase, value, bound = "ready", "", ""\n')
    if any(source.count(m) != 1 for m in marks):
        raise ValueError("guest protocol changed: review the slices")
    a, b, c = (source.index(m) for m in marks)
    if not a < b < c:
        raise ValueError("guest protocol changed: review the slices")
    parts = source[a + 1:b + 1], source[c + 1:]
    if any("trycloudflare" in p or "argv" in p or "import " in p for p in parts):
        raise ValueError("guest protocol changed: review the slices")
    return parts


def executor(policy, guest=None):
    """One file with the policy and the protocol. Its SHA-256 identifies all three."""
    channel.check_policy(policy)
    text = Path(channel.__file__).read_text()
    for name, value in (("POLICY", dict(sorted(policy.items()))), ("PROTOCOL", protocol(guest or GUEST.read_text()))):
        line = f"\n{name} = None\n"
        if text.count(line) != 1:
            raise ValueError("executor template")
        text = text.replace(line, f"\n{name} = {value!r}\n")
    compile(text, "fleet-channel", "exec")
    return text.encode()


def installer(data, dest):
    packed = base64.b85encode(lzma.compress(data, filters=build.FILTERS)).decode()
    packed = "\n".join(packed[i:i + 160] for i in range(0, len(packed), 160))
    return (INSTALL.replace("@@SHA@@", sha(data)).replace("@@DEST@@", dest).replace("@@DATA@@", packed)).encode()


def recut(script, parts, source_sha, cut=CUT):
    """Undo build.split_script, prove it by repeating it, then split again at another point."""
    marker = b'base64.b85decode(b"""'
    head, body = script.split(marker, 1)
    data, tail = body.split(b'"""', 1)
    packed = base64.b85decode(data.replace(b"\n", b""))
    if parts:
        rest = "".join(parts[k] for k in sorted(parts))
        packed += base64.urlsafe_b64decode(rest + "=" * (-len(rest) % 4))
        head, n = re.subn(rb"import os\nparts=.*\nsuffix=.*\n", b"", head)
        if n != 1 or tail.count(b"+suffix)") != 1:
            raise ValueError("unexpected split script")
        tail = tail.replace(b"+suffix)", b")", 1)
    raw = lzma.decompress(packed)
    if sha(raw) != source_sha:
        raise ValueError("sources differ from the manifest")
    for name in ("go.mod", "go.sum"):  # first_use.py reads these two from the checkout
        if json.loads(raw)[name] != (build.ROOT / name).read_text():
            raise ValueError(f"{name} changed since the images were built")
    full = base64.b85encode(packed)
    full = head + marker + b"\n".join(full[i:i + 160] for i in range(0, len(full), 160)) + b'"""' + tail
    if parts and build.split_script(full) != (script, parts):
        raise ValueError("unexpected split script")
    return build.split_script(full, cut=cut)


def read_images(folder):
    base = (folder / "images.json").read_bytes()
    record = json.loads(base)
    if record.get("kind") != "fleet-images" or not record.get("buildChecked"):
        raise ValueError("use build.py --split --check-build")
    env = (folder / "sources.env").read_bytes()
    scripts = {n: (folder / f"{n}.sh").read_bytes() for n in build.DEST}
    for name, script in scripts.items():
        if sha(script) != record["scripts"][name]["sha256"] or sha(env) != record["scripts"][name]["envSha256"]:
            raise ValueError("payload differs from image manifest")
    return base, record, scripts, dict(line.split("=", 1) for line in env.decode().splitlines())


def add_t3(script):
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
        source, dest = Path(d, "in"), Path(d, "out")
        source.write_bytes(script)
        with_t3.build(source, dest, sha(script))
        return dest.read_bytes()


def staged_installer(provider, record, payload):
    """Keep the original verification and atomic install, without the Go toolchain."""
    build.check_pins(record["version"], record["fleetSha256"], record["profile"])
    template = (build.HERE / "install.sh.in").read_text()
    # Read the private artifact into the temporary build directory. Never run
    # anything from the checkout or extract a tar archive supplied by the VM.
    before, marker, tail = template.partition('cd "$stage"\n')
    _, end, after = tail.partition('    verify "$stage/fleet"\n')
    if not marker or not end:
        raise ValueError("unexpected installer template")
    setup = before + '''test "$#" -le 1
artifact=${1:-./fleet-linux-amd64.gz}
test ! -L "$dest"
if [ ! -e "$dest" ]; then
    test -f "$artifact" && test ! -L "$artifact"
    cp -- "$artifact" "$stage/fleet.gz"
    cd "$stage"
    echo "@@ARTIFACT@@  fleet.gz" | sha256sum --check --quiet -
    gzip -dc fleet.gz >fleet
    chmod 700 fleet
''' + end + after
    return (setup.replace("@@VERSION@@", record["version"]).replace("@@DEST@@", build.DEST[provider])
            .replace("@@PROFILE@@", record["profile"]).replace("@@FLEET@@", record["fleetSha256"])
            .replace("@@ARTIFACT@@", sha(payload))).encode()


def make(folder, authority, destinations, t3=False, staged_fleet=None):
    """Return the files to write, including a manifest that fleet_install.py release accepts."""
    base, record, scripts, parts = read_images(folder)
    out, chunks = {}, None
    if staged_fleet is not None:
        binary = staged_fleet.read_bytes()
        if not build.elf_amd64(staged_fleet) or sha(binary) != record["fleetSha256"]:
            raise ValueError("staged binary differs from the verified Linux build")
        out["fleet-linux-amd64.gz"] = gzip.compress(binary, mtime=0)
    for name, script in scripts.items():
        policy = {"version": 1, "image": record["version"], "provider": name, "authority": authority,
                  "destinations": destinations}
        if staged_fleet is None:
            script, more = recut(script, parts, record["sourceSha256"])
            if chunks is not None and chunks != more:
                raise ValueError("source chunks differ")
            chunks, entry = more, dict(record["scripts"][name])
            if name == "anthropic":
                entry.update(baseSha256=sha(script), firstUse=True)
                script = first_use.render(script, sha(script), record["version"])
                entry.update(first_use.first_use_pins(script))
        else:
            payload = out["fleet-linux-amd64.gz"]
            script = staged_installer(name, record, payload)
            entry = dict(dest=build.DEST[name], envParts=0, envBytes=0, firstUse=False,
                         artifact=dict(file="fleet-linux-amd64.gz", sha256=sha(payload), size=len(payload)))
        if name == "anthropic" and t3:
            script = add_t3(script)
        data = executor(policy)
        script += installer(data, DEST[name])
        if len(script) > build.LIMIT:
            raise ValueError(f"{name} setup script has {len(script)} bytes, limit {build.LIMIT}")
        subprocess.run(["bash", "-n"], input=script, check=True)
        entry.update(file=f"{name}-channel.sh", size=len(script), sha256=sha(script), channel={
            "path": DEST[name], "sha256": sha(data), "policy": policy, "guestSha256": sha(GUEST.read_bytes())})
        out[entry["file"]], record["scripts"][name] = script, entry
    if chunks is not None:
        env = "".join(f"{k}={v}\n" for k, v in chunks.items()).encode()
        for entry in record["scripts"].values():
            entry.update(envSha256=sha(env), envParts=len(chunks), envBytes=len(env))
        out["sources.env"] = env
    record["baseManifestSha256"] = sha(base)
    out["deployed.json"] = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()
    return out


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description="Add the channel executor to split Fleet images, offline.")
    p.add_argument("images", type=Path, help="folder written by build.py --split --check-build")
    p.add_argument("output", type=Path, help="another private folder outside the checkout")
    p.add_argument("--authority", required=True, help="public key printed by channel_config.py authority")
    p.add_argument("--destination", action="append", required=True, help="stable HTTPS origin, two to four times")
    p.add_argument("--t3", action="store_true", help="also install the pinned T3 on Anthropic")
    p.add_argument("--staged-fleet", type=Path, help="ship the pinned Linux CLI as a private file instead of source variables")
    a = p.parse_args(argv)
    try:
        out = build.private_dir(a.output)
        files = make(a.images, a.authority, a.destination, a.t3, a.staged_fleet)
        if any(os.path.lexists(out / name) for name in files):
            raise ValueError("output files already exist")
        for name, data in files.items():
            with (out / name).open("xb") as f:
                f.write(data)
            print(name, len(data), sha(data))
        return 0
    except (ValueError, KeyError, OSError, lzma.LZMAError, channel.Refused, subprocess.CalledProcessError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
