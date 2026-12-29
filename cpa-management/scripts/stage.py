#!/usr/bin/env python3
"""Stage a versioned plugin, CLI and user units. No network or service changes."""
import argparse
import filecmp
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NAME = "cpa-management"
COMMANDS = ("cpa-inventory", "cpa-status", "cpa-reauth")
RECORD = "release.json"


def build(dest):
    source = ROOT / "plugins" / NAME
    plugin = dest / "plugin"
    plugin.mkdir()
    for folder in (".codex-plugin", ".claude-plugin", "skills", "scripts"):
        shutil.copytree(source / folder, plugin / folder,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
    shutil.copyfile(source / "README.md", plugin / "README.md")
    for filename in (*COMMANDS, "cpa_monitor.py", "cpa_notify.py"):
        path = plugin / "scripts" / filename
        if not path.is_file():
            raise ValueError(f"Missing {filename}")
        if filename in COMMANDS:
            path.chmod(0o700)
    claude, codex = [json.loads((plugin / f".{kind}-plugin/plugin.json").read_bytes())
                     for kind in ("claude", "codex")]
    version = claude["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or codex["version"] != version or any(
            item["name"] != NAME for item in (claude, codex)):
        raise ValueError("Check plugin manifests")
    for folder, marketplace in (
        (".claude-plugin", dict(name=NAME, owner={"name": "CPA Management"},
                               plugins=[dict(claude, source="./plugin")])),
        (".agents/plugins", dict(name=NAME, interface={"displayName": "CPA Management"},
                                plugins=[dict(name=NAME, category="Developer Tools",
                                              source=dict(source="local", path="./plugin"),
                                              policy=dict(installation="AVAILABLE", authentication="ON_INSTALL"))]))):
        target = dest / folder
        target.mkdir(parents=True)
        (target / "marketplace.json").write_text(json.dumps(marketplace, indent=2) + "\n")
    shutil.copytree(ROOT / "systemd", dest / "systemd", ignore=shutil.ignore_patterns(".DS_Store"))
    # What this release is made of. Removal deletes only a release that still matches it.
    record = dict(name=NAME, version=version, files=contents(dest))
    (dest / RECORD).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return version


def contents(folder):
    """The digest of every file under a folder but its record, or where a link leads."""
    found = {}
    for parent, folders, files in os.walk(folder):
        for name in (*files, *(name for name in folders if os.path.islink(os.path.join(parent, name)))):
            path = Path(parent, name)
            if path != folder / RECORD:
                found[str(path.relative_to(folder))] = "link:" + os.readlink(path) if path.is_symlink() \
                    else hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def intact(release):
    """Whether a release holds exactly what stage() put there. One staged before 3.0 has no record."""
    try:
        record = json.loads((release / RECORD).read_bytes())
        return not release.is_symlink() and record["name"] == NAME and record["version"] == release.name \
            and record["files"] == contents(release)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def identical(a, b):
    if b.is_symlink() or not b.is_dir():
        return False
    comparison = filecmp.dircmp(a, b, ignore=[])
    if comparison.left_only or comparison.right_only or comparison.common_funny or comparison.funny_files:
        return False
    return (all(not (b / f).is_symlink() and filecmp.cmp(a / f, b / f, shallow=False)
                and os.access(a / f, os.X_OK) == os.access(b / f, os.X_OK) for f in comparison.common_files)
            and all(identical(a / d, b / d) for d in comparison.common_dirs))


def places(home):
    """The folder of the releases, the link to the current one and the folder of the commands."""
    base = home / ".local/opt" / NAME
    versions, current, commands = base / "versions", base / "current", home / ".local/bin"
    if any(p.resolve() != p for p in (versions, commands)):
        raise ValueError("Unexpected symlink in the installation path")
    if current.is_symlink():
        if current.resolve().parent != versions or not current.is_dir():
            raise ValueError(f"Preserving unmanaged {current}")
    elif current.exists():
        raise ValueError(f"Preserving {current}")
    return versions, current, commands


def shortcuts(home):
    """Each command's shortcut and the target it has when it belongs to this installation."""
    _, current, commands = places(home)
    return {commands / name: current / "plugin/scripts" / name for name in COMMANDS}


def ours(path, target):
    return path.is_symlink() and os.readlink(path) == str(target)


def installed(home):
    """The version in use, or None when nothing is staged."""
    _, current, _ = places(home)
    return current.resolve().name if current.is_symlink() else None


def number(version):
    return tuple(int(part) for part in version.split("."))


def stage(home, apply):
    """Check the installation, and with apply make this checkout its current release. Returns the version."""
    versions, current, commands = places(home)
    base = versions.parent
    missing = {}
    for path, target in shortcuts(home).items():
        if ours(path, target):
            continue
        if path.is_symlink() or path.exists():
            raise ValueError(f"Preserving {path}: another installation or a file of yours. "
                             "Move it away, then run again.")
        missing[path] = target
    if apply:
        versions.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base if apply else None) as temp:
        tmp = Path(temp)
        candidate = tmp / "package"
        candidate.mkdir(mode=0o700)
        version = build(candidate)
        release = versions / version
        if release.is_symlink() or release.exists() and not identical(candidate, release):
            raise ValueError(f"Version {version} differs from the installed copy. Use a new version.")
        if not apply:
            return version
        if not release.exists():
            candidate.rename(release)
        commands.mkdir(mode=0o700, parents=True, exist_ok=True)
        created = []
        try:
            for path, target in missing.items():
                path.symlink_to(target)
                created.append(path)
            if current.resolve() != release:
                (tmp / "next").symlink_to(release)
                os.replace(tmp / "next", current)
        except Exception:
            for path in created:
                if ours(path, missing[path]):
                    path.unlink()
            raise
    return version


def remove(home, apply):
    """Remove the shortcuts and the releases stage() made. Returns the paths removed and those kept:
    a shortcut that leads elsewhere, and a release that changed or has no record, stay."""
    versions, current, _ = places(home)
    links = shortcuts(home)
    gone = [path for path, target in links.items() if ours(path, target)]
    kept = [path for path in links if path not in gone and (path.is_symlink() or path.exists())]
    if current.is_symlink():
        gone.append(current)
    releases = sorted(versions.iterdir()) if versions.is_dir() else []
    gone += [release for release in releases if intact(release)]
    kept += [release for release in releases if release not in gone]
    if apply:
        for path in gone:
            path.unlink() if path.is_symlink() else shutil.rmtree(path)
        for folder in (versions, versions.parent):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
    return gone, kept


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="install the reviewed local files")
    args = parser.parse_args()
    try:
        HOME = Path.home().resolve()
        VERSION = stage(HOME, args.apply)
        print(f"{NAME} {VERSION} · {places(HOME)[0] / VERSION}")
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
