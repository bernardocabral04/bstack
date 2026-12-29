"""Generate private Linux setup scripts from the Fleet CLI sources only.

Offline: the source set comes from `go list` with GOPROXY=off and the pins come
from the arguments. See README.md.
"""

import argparse
import base64
import hashlib
import json
import lzma
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
GO = "go1.26.6"
LIMIT = 64000
CUT = 46000  # packed source bytes kept in the script by --split
DEST = {
    "anthropic": "/usr/local/bin/fleet",
    "openai": "/workspace/.lab-tools/bin/fleet",
}
VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,63}$")
HEX = re.compile(r"^[0-9a-f]{64}$")
# Same target and flags as install.sh.in. Offline: no proxy and no toolchain download.
GOENV = {
    "GOOS": "linux",
    "GOARCH": "amd64",
    "GOAMD64": "v1",
    "CGO_ENABLED": "0",
    "GOFLAGS": "-mod=readonly",
    "GOPROXY": "off",
    "GOWORK": "off",
}
FLAGS = ["-mod=readonly", "-trimpath", "-buildvcs=false", "-ldflags=-s -w -buildid="]
FILTERS = [{"id": lzma.FILTER_LZMA2, "preset": 9 | lzma.PRESET_EXTREME, "lc": 4, "lp": 0, "pb": 0}]


def go_files(root=ROOT, goos="linux", goarch="amd64"):
    """Files of the main module compiled into cmd/fleet for one target, plus go.mod and go.sum."""
    fmt = (
        "{{if .Module}}{{if .Module.Main}}{{$d := .Dir}}"
        "{{range .GoFiles}}{{$d}}/{{.}}\n{{end}}"
        "{{range .EmbedFiles}}{{$d}}/{{.}}\n{{end}}"
        "{{end}}{{end}}"
    )
    env = {**os.environ, **GOENV, "GOOS": goos, "GOARCH": goarch}
    r = subprocess.run(
        ["go", "list", "-deps", "-f", fmt, "./cmd/fleet"],
        cwd=root, env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    if r.returncode != 0:
        raise ValueError("go list failed offline (run `go mod download` once): " + r.stderr.strip())
    paths = {Path(p) for p in r.stdout.split()} | {root / "go.mod", root / "go.sum"}
    out = []
    for f in sorted(paths):
        if f.resolve() != f or not f.is_file() or root not in f.parents or f.name.endswith("_test.go"):
            raise ValueError(f"unexpected file {f}")
        out.append(f)
    return out


def compact(text):
    """Drop Go comments and indentation outside literals; keep every newline and directive.

    Line numbers stay the same, so the compiled binary does not change.
    """
    out, i, n, bol = [], 0, len(text), True
    while i < n:
        c = text[i]
        if bol and c in " \t":
            i += 1
            continue
        bol = False
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            if text.startswith(("//go:", "// +build", "//line "), i):
                out.append(text[i:j])
            i = j
        elif text.startswith("/*", i):
            j = text.index("*/", i + 2) + 2
            lines = text.count("\n", i, j)
            out.append("\n" * lines if lines else " ")
            bol, i = lines > 0, j
        elif c in "\"'":
            j = i + 1
            while text[j] != c:
                if text[j] == "\n":
                    raise ValueError("newline in literal")
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif c == "`":
            j = text.index("`", i + 1)
            out.append(text[i : j + 1])
            i = j + 1
        elif c == "\n":
            while out and out[-1] in (" ", "\t"):
                out.pop()
            out.append(c)
            i, bol = i + 1, True
        else:
            out.append(c)
            i += 1
    result = "".join(out)
    if result.count("\n") != text.count("\n"):
        raise ValueError("compaction changed line numbers")
    return result


def source(root=ROOT):
    data = {}
    for f in go_files(root):
        text = f.read_text()
        data[str(f.relative_to(root))] = compact(text) if f.suffix == ".go" else text
    return json.dumps(data, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()


def elf_amd64(path):
    head = Path(path).read_bytes()[:20]
    return head[:4] == b"\x7fELF" and int.from_bytes(head[18:20], "little") == 0x3E


def check_pins(version, fleet, profile):
    if not VERSION.match(version or ""):
        raise ValueError("invalid version")
    if not HEX.match(fleet or ""):
        raise ValueError("fleet digest must be 64 lowercase hex digits")
    if not re.match(r"^sha256:[0-9a-f]{64}$", profile or ""):
        raise ValueError("profile must be sha256:<64 hex>")


def build(raw, version, fleet, profile, limit=LIMIT):
    """Yield (name, script). Refuses oversized scripts and bad syntax."""
    check_pins(version, fleet, profile)
    digest = hashlib.sha256(raw).hexdigest()
    archive = base64.b85encode(lzma.compress(raw, filters=FILTERS)).decode()
    archive = "\n".join(archive[i : i + 160] for i in range(0, len(archive), 160))
    script = (
        (HERE / "install.sh.in")
        .read_text()
        .replace("@@VERSION@@", version)
        .replace("@@FLEET@@", fleet)
        .replace("@@PROFILE@@", profile)
        .replace("@@SOURCE_SHA@@", digest)
    )
    if re.search(r"@@(?!DEST@@|TOOLCHAIN@@|SRC@@)[A-Z_]+@@", script):
        raise ValueError("unreplaced placeholder")
    for name, dest in DEST.items():
        toolchain = (HERE / "openai-go.sh").read_text() if name == "openai" else ""
        data = (
            script.replace("@@DEST@@", dest)
            .replace("@@TOOLCHAIN@@", toolchain)
            .replace("@@SRC@@", archive)
            .encode()
        )
        if name == "openai":
            data += (HERE / "openai-path.sh").read_bytes()
        if len(data) > limit:
            raise ValueError(f"{name} setup script has {len(data)} bytes, limit {limit}")
        subprocess.run(["bash", "-n"], input=data, check=True)
        yield name, data


def decoder(script):
    return script.split(b"<<'PY'\n", 1)[1].split(b"\nPY\n", 1)[0]


def split_script(script, limit=LIMIT, cut=CUT):
    """Keep the installer within the upload limit. Only source bytes enter the private env."""
    marker = b'base64.b85decode(b"""'
    head, body = script.split(marker, 1)
    data, tail = body.split(b'"""', 1)
    packed = base64.b85decode(data.replace(b"\n", b""))
    # Split on a complete base85 block. Base64url avoids shell and dotenv interpolation.
    rest = base64.urlsafe_b64encode(packed[cut:]).decode().rstrip("=")
    if not rest:
        if len(script) > limit:
            raise ValueError("unsplit script exceeds limit")
        return script, {}
    parts = {f"FLEET_SRC_{i//3500:02}": rest[i:i+3500] for i in range(0, len(rest), 3500)}
    first = base64.b85encode(packed[:cut])
    first = b"\n".join(first[i:i+160] for i in range(0, len(first), 160))
    code = head + marker + first + b'"""' + tail
    extra = f"""import os
parts=''.join(os.environ[f'FLEET_SRC_{{i:02}}'] for i in range({len(parts)}))
suffix=base64.urlsafe_b64decode(parts+'='*(-len(parts)%4))
""".encode()
    code = code.replace(b"src=lzma.decompress(", extra+b"src=lzma.decompress(")
    code = code.replace(b')))\nassert hashlib.sha256(src)', b'))+suffix)\nassert hashlib.sha256(src)')
    if b"+suffix)" not in code or len(code) > limit:
        raise ValueError("split script template mismatch or too large")
    subprocess.run(["bash", "-n"], input=code, check=True)
    return code, parts


def check_build(script, fleet, python, parts=None):
    """Extract the payload as the image does and compile it offline. Returns the binary digest."""
    with tempfile.TemporaryDirectory(prefix="fleet-image-check-") as d:
        subprocess.run([python, "-IB", "-"], input=decoder(script), cwd=d, check=True, env=dict(os.environ, **(parts or {})))
        env = dict(os.environ, **GOENV, GOCACHE=os.path.join(d, ".cache"))
        ver = subprocess.run(["go", "env", "GOVERSION"], cwd=d, env=env, capture_output=True, text=True, check=True)
        if ver.stdout.strip() != GO:
            raise ValueError(f"check needs {GO} without download; got {ver.stdout.strip()} (set GOTOOLCHAIN={GO})")
        subprocess.run(["go", "build", *FLAGS, "-o", "fleet.bin", "./cmd/fleet"], cwd=d, env=env, check=True)
        got = hashlib.sha256(Path(d, "fleet.bin").read_bytes()).hexdigest()
    if got != fleet:
        raise ValueError(f"offline build from the script gives {got}, expected {fleet}")
    return got


def private_dir(path):
    out = Path(path).resolve(strict=True)
    st = out.stat()
    if st.st_mode & 0o077 or st.st_uid != os.getuid() or out == ROOT or ROOT in out.parents:
        raise ValueError("use a private directory outside the checkout")
    return out


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description="Private Fleet image scripts, prepared offline.")
    p.add_argument("output", type=Path, nargs="?", help="private directory outside the checkout")
    p.add_argument("--sources", action="store_true", help="print the source digest and size, write nothing")
    p.add_argument("--version")
    p.add_argument("--fleet", type=Path, help="reference linux/amd64 binary built with the README flags")
    p.add_argument("--profile", help="digest from `fleet profile show default --json`")
    p.add_argument("--source-sha", help="reviewed source digest from --sources")
    p.add_argument("--check-build", action="store_true", help=f"compile the payload offline with {GO} and compare")
    p.add_argument("--split", action="store_true", help="split private sources between script and image variables")
    p.add_argument("--max-size", type=int, default=LIMIT)
    a = p.parse_args(argv)
    try:
        raw = source()
        digest = hashlib.sha256(raw).hexdigest()
        if a.sources:
            size = len(base64.b85encode(lzma.compress(raw, filters=FILTERS)))
            print(json.dumps({"sourceSha256": digest, "files": len(json.loads(raw)), "payloadBytes": size}, indent=2))
            return 0
        if not (a.output and a.version and a.fleet and a.profile and a.source_sha):
            p.error("output, --version, --fleet, --profile and --source-sha are required")
        if digest != a.source_sha:
            raise ValueError(f"sources changed: {digest} differs from the reviewed {a.source_sha}")
        if not elf_amd64(a.fleet):
            raise ValueError("--fleet must be a linux/amd64 ELF binary")
        fleet = hashlib.sha256(a.fleet.read_bytes()).hexdigest()
        out = private_dir(a.output)
        scripts = dict(build(raw, a.version, fleet, a.profile, (1 << 20) if a.split else a.max_size))
        parts = {}
        if a.split:
            for n, data in scripts.items():
                scripts[n], chunks = split_script(data, a.max_size)
                if parts and parts != chunks:
                    raise ValueError("source chunks differ")
                parts = chunks
        variables = "".join(f"{key}={value}\n" for key, value in parts.items()).encode()
        if a.check_build:
            check_build(scripts["anthropic"], fleet, "python3", parts)
        names = [f"{n}.sh" for n in scripts] + ["images.json"] + (["sources.env"] if parts else [])
        if any(os.path.lexists(out / n) for n in names):
            raise ValueError("output files already exist")
        record = {
            "format": 1,
            "kind": "fleet-images",
            "version": a.version,
            "go": GO,
            "sourceSha256": digest,
            "fleetSha256": fleet,
            "profile": a.profile,
            "buildChecked": a.check_build,
            "scripts": {
                n: {"file": f"{n}.sh", "dest": DEST[n], "size": len(s), "sha256": hashlib.sha256(s).hexdigest()}
                for n, s in scripts.items()
            },
        }
        if parts:
            with (out / "sources.env").open("xb") as f:
                f.write(variables)
            for entry in record["scripts"].values():
                entry.update(envSha256=hashlib.sha256(variables).hexdigest(), envParts=len(parts), envBytes=len(variables))
        for name, data in scripts.items():
            with (out / f"{name}.sh").open("xb") as f:
                f.write(data)
            print(name, len(data), hashlib.sha256(data).hexdigest())
        with (out / "images.json").open("x") as f:
            f.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
        print("images.json", hashlib.sha256((out / "images.json").read_bytes()).hexdigest())
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
