"""Package a clean, version-matched Git revision. No credentials or network required."""
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile


def package(tag, destination):
    root = Path(__file__).resolve().parents[1]

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise SystemExit("Expected vMAJOR.MINOR.PATCH")
    if git("status", "--porcelain", "--", "."):
        raise SystemExit("Use a clean checkout")
    version = tag[1:]
    for harness in ("claude", "codex"):
        manifest = root / f"plugins/cpa-management/.{harness}-plugin/plugin.json"
        if json.loads(manifest.read_bytes())["version"] != version:
            raise SystemExit(f"Version mismatch in {manifest.name}")
    if f'VERSION="{version}"' not in (root / "scripts/install.sh").read_text().splitlines():
        raise SystemExit("App version mismatch")

    prefix = f"cpa-management-{version}"
    revision = git("rev-parse", "HEAD").decode().strip()
    # Keep commit timestamps and export paths relative to this component.
    payload = git("archive", "--format=tar", f"--prefix={prefix}/", revision, "--", ".")
    destination.mkdir(parents=True, exist_ok=True)
    asset = destination / (prefix + ".tar.gz")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / asset.name
        with archive.open("wb") as file, gzip.GzipFile(filename="", fileobj=file, mode="wb", mtime=0) as stream:
            stream.write(payload)
        with tarfile.open(archive) as source:
            for entry in source:
                if not (entry.isfile() or entry.isdir()) or ".." in Path(entry.name).parts \
                        or Path(entry.name).parts[0] != prefix:
                    raise SystemExit(f"Unexpected archive member {entry.name}")
            source.extractall(tmp)
        subprocess.run([sys.executable, "-B", "scripts/smoke.py"], cwd=Path(tmp) / prefix, check=True)
        data = archive.read_bytes()
    asset.write_bytes(data)
    checksum = hashlib.sha256(data).hexdigest()
    (destination / (asset.name + ".sha256")).write_text(f"{checksum}  {asset.name}\n")
    print(f"{revision}  {asset.name}  {checksum}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python3 scripts/release.py vMAJOR.MINOR.PATCH OUTPUT_DIRECTORY")
    package(sys.argv[1], Path(sys.argv[2]))
