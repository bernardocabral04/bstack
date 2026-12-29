"""Build the private Anthropic installer when setup runs before image variables exist."""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")


def render(script, digest, version):
    if hashlib.sha256(script).hexdigest() != digest or b"FLEET_SRC_" not in script:
        raise ValueError("unexpected installer")
    if not VERSION.match(version) or f'"FLEET_INSTALLED {version} '.encode() not in script:
        raise ValueError("version differs from the installer")
    base = f"/opt/fleet-{version}"
    # Only the compiler and pinned dependencies are downloaded at image build time.
    # The first client loads the private source tail. It cannot change the pins.
    body = script.decode().replace("dest=/usr/local/bin/fleet", f"dest={base}/fleet")
    body = body.replace('GOMODCACHE="$stage/mod"', f"GOMODCACHE={base}/mod")
    body = body.replace("GOPROXY=https://proxy.golang.org", "GOPROXY=off")
    body = body.replace('    ln -T "$tmp" "$dest"', '    ln -T "$tmp" "$dest" || test -f "$dest"')
    if "GOPROXY=off" not in body or "GOMODCACHE=/opt/" not in body:
        raise ValueError("installer format")
    wrapper = """#!/bin/bash
set -euo pipefail
base=@@BASE@@
launcher=/usr/local/bin/fleet
if [ ! -f "$base/fleet" ]; then
    bash "$base/install" >&2
fi
echo "@@DIGEST@@  $base/fleet" | sha256sum --check --quiet -
if cmp -s "$launcher" "$base/launch"; then
    t=$(mktemp /usr/local/bin/fleet.XXXXXXXX)
    trap 'rm -f -- "$t"' EXIT
    install -m755 "$base/fleet" "$t"
    mv -T "$t" "$launcher"
    trap - EXIT
fi
exec "$base/fleet" "$@"
""".replace("@@DIGEST@@", body.split("\ndigest=")[1].splitlines()[0]).replace("@@BASE@@", base)
    setup = """#!/bin/bash
set -euo pipefail
umask 077
test "$(uname -sm)" = "Linux x86_64"
test ! -e /usr/local/bin/fleet && test ! -L /usr/local/bin/fleet || exit 1
mkdir @@BASE@@
cd @@BASE@@
export GOTOOLCHAIN=go1.26.6 GOMODCACHE="$PWD/mod" GOCACHE="$PWD/cache"
export GOENV=off GOWORK=off GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org
""".replace("@@BASE@@", base)
    for name, text in (("go.mod", (ROOT / "go.mod").read_text()),
                       ("go.sum", (ROOT / "go.sum").read_text()), ("install", body), ("launch", wrapper)):
        if "\nFLEET_EOF\n" in text:
            raise ValueError("delimiter")
        setup += f"cat >{name} <<'FLEET_EOF'\n{text.rstrip()}\nFLEET_EOF\n"
    setup += """go version | grep -F 'go1.26.6 linux/amd64'
go mod download
GOPROXY=off go mod verify
bash -n install
bash -n launch
chmod 755 launch
ln -T launch /usr/local/bin/fleet
"""
    data = setup.encode()
    if len(data) > 64000:
        raise ValueError("setup size")
    subprocess.run(["bash", "-n"], input=data, check=True)
    return data


def first_use_pins(recipe):
    """Hash the files written by the quoted heredocs, including their final newline."""
    pins = {}
    for name, key in (("launch", "launcherSha256"), ("install", "installerSha256")):
        start = f"cat >{name} <<'FLEET_EOF'\n".encode()
        if recipe.count(start) != 1:
            raise ValueError("unexpected first-use recipe")
        body, end, _ = recipe.split(start, 1)[1].partition(b"\nFLEET_EOF\n")
        if not end:
            raise ValueError("incomplete first-use recipe")
        pins[key] = hashlib.sha256(body + b"\n").hexdigest()
    return pins


def materialize(directory):
    """Match the actual provider payloads to their inputs without modifying the base manifest."""
    source = (directory / "images.json").read_bytes()
    record = json.loads(source)
    if record.get("kind") != "fleet-images" or not record.get("buildChecked"):
        raise ValueError("use --split --check-build")
    chunks = (directory / "sources.env").read_bytes()
    for name in ("openai", "anthropic"):
        script = record["scripts"][name]
        if (hashlib.sha256((directory / (name + ".sh")).read_bytes()).hexdigest() != script["sha256"]
                or hashlib.sha256(chunks).hexdigest() != script["envSha256"]):
            raise ValueError("payload differs from image manifest")
    base = record["scripts"]["anthropic"]
    result = render((directory / "anthropic.sh").read_bytes(), base["sha256"], record["version"])
    digest = hashlib.sha256(result).hexdigest()
    target = directory / "first-use.sh"
    if target.is_symlink() or (target.exists() and target.read_bytes() != result):
        raise ValueError("different first-use.sh already present")
    if not target.exists():
        with target.open("xb") as f:
            f.write(result)
    record["baseManifestSha256"] = hashlib.sha256(source).hexdigest()
    record["scripts"]["anthropic"] = dict(base, file=target.name, sha256=digest, size=len(result),
                                           baseSha256=base["sha256"], firstUse=True, **first_use_pins(result))
    metadata = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()
    with (directory / "deployed.json").open("xb") as f:
        f.write(metadata)
    print(target.name, len(result), digest)
    print("deployed.json", hashlib.sha256(metadata).hexdigest())


if __name__ == "__main__":
    os.umask(0o077)
    materialize(Path(sys.argv[1]))
