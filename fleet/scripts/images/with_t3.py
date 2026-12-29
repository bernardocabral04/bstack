"""Append the pinned, unprivileged T3 payload to the reviewed private Anthropic installer."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys

BASE = "edc1c35331f1e27fa65f60e7841f281dd66ed0d1f39639d2702842d70df82776"
T3 = b"""
# T3 v0.1.16. Verify before extraction. No daemon or credentials in the image.
target=/opt/fleet-t3-0.1.16
test ! -e "$target" && test ! -L "$target" || exit 1
test ! -e /usr/local/bin/t3 && test ! -L /usr/local/bin/t3 || exit 1
cd "$stage"
curl -q --proto '=https' --proto-redir '=https' -fsSL --connect-timeout 12 --max-time 90 -o t3.tgz https://github.com/pingdotgg/t3code/releases/download/v0.1.16/t3-0.1.16-linux-x64.tar.gz
echo 'f1ba7ef3a640126cfdffd328e2ddbc3d634aa251189889f10b2242a481d413ca  t3.tgz' | sha256sum --check --status -
mkdir -m 755 "$target"
tar --strip-components=1 --no-same-owner -xzf t3.tgz -C "$target"
chmod -R a+rX,go-w "$target"
test "$(env -i HOME="$stage" PATH=/usr/bin:/bin DISABLE_TELEMETRY=1 "$target/t3" --version)" = "t3 v0.1.16"
ln -sT "$target/t3" /usr/local/bin/t3
echo T3_INSTALLED_0.1.16
"""


def build(source, dest, base=BASE):
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != base:
        raise ValueError("unapproved sources or size")
    # first-use.sh keeps its build directory inside a quoted heredoc.
    # T3 is installed during setup, before the first Fleet invocation.
    if data.endswith(b"ln -T launch /usr/local/bin/fleet\n"):
        data += b"""stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
"""
    data += T3
    if len(data) > 64000:
        raise ValueError("unapproved sources or size")
    subprocess.run(["bash", "-n"], input=data, check=True)
    with dest.open("xb") as file:
        file.write(data)
    print(len(data), hashlib.sha256(data).hexdigest())


if __name__ == "__main__":
    os.umask(0o077)
    # Optional third argument: reviewed SHA-256 of a newer anthropic.sh, from images.json.
    if len(sys.argv) not in (3, 4):
        sys.exit("usage: with_t3.py anthropic.sh anthropic-t3.sh [base-sha256]")
    build(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
