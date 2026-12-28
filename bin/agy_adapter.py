"""Catálogo comum do Agy e seleção privada para cada processo ACP do T3."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import installation
import plugin_runtime
from plugins import require, skill_id
from skill_sources import tree_id
from workspace_adapter import HOME, ROOT, catalog, target

STATE = HOME / ".local/share/agent-home/agy"
MANIFEST = HOME / ".gemini/config/skills.json"
BINARY = HOME / ".local/bin/agy"


def views(groups, scope, common):
    require("agy" in groups.active, "Antigravity is inactive.")
    for key, names, _, _ in groups.selected(scope, linked=True):
        if common:
            names = [name for name in names if skill_id(key, name) in groups.global_ids]
        if names:
            folder, _ = plugin_runtime.validate(groups, key, "opencode")
            yield folder, names
    loose = [s for s in groups.capabilities(scope)["enabled"]["skills"]
             if ":" not in s and (not common or s in groups.global_skills)]
    if loose:
        for name in loose:
            tree_id(groups.folder(name))
        yield ROOT / "capabilities", loose


def build(groups, scope, stage, common=False):
    paths = []
    for folder, names in views(groups, scope, common):
        selected, _ = plugin_runtime.filtered(folder, names, {}, "opencode", stage, HOME)
        path = Path(plugin_runtime.opencode_skills(selected, stage, ":"))
        paths.append(path.relative_to(stage))
    # Os recursos devem continuar disponíveis depois da publicação da vista.
    for link in stage.joinpath("plugins-view").rglob("*"):
        if link.is_symlink():
            src = link.resolve(strict=True)
            link.unlink()
            link.symlink_to(src, target_is_directory=src.is_dir())
    return paths


def contents(base):
    return {str(p.relative_to(base)): str(p.readlink()) if p.is_symlink() else
            None if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()
            for p in base.rglob("*")}


def manifest(paths, parent):
    return {"entries": [{"path": str(parent / path)} for path in paths]}


def publish(apply):
    installation.directory(MANIFEST.parent)
    installation.directory(STATE)
    previous = installation.target(MANIFEST)
    if installation.present(MANIFEST):
        require(previous and previous.parent.parent == STATE and previous.name == "skills.json",
                "Kept local skills.json.")
    with tempfile.TemporaryDirectory(dir=ROOT if apply else None) as tmp:
        stage = Path(tmp).resolve()
        paths = build(catalog(), None, stage, common=True)
        candidate = stage / "plugins-view"
        # A configuration can have only project skills or no plugins at all.
        candidate.mkdir(mode=0o700, exist_ok=True)
        fingerprint = json.dumps(contents(candidate), sort_keys=True).encode()
        dest = installation.directory(STATE / hashlib.sha256(fingerprint).hexdigest()[:24])
        output = dest / "skills.json"
        data = manifest(paths, dest)
        if dest.exists():
            require(contents(dest / "plugins-view") == contents(candidate) and not output.is_symlink()
                    and json.loads(output.read_bytes()) == data, "The Antigravity view was modified.")
            if previous == output:
                return False
        if apply:
            if not dest.exists():
                STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
                ready = stage / "ready"
                ready.mkdir(mode=0o700)
                candidate.rename(ready / "plugins-view")
                (ready / "skills.json").write_text(json.dumps(data))
                ready.rename(dest)
            with installation.changes(ROOT) as tx:
                require(installation.target(MANIFEST) == previous, "The catalog changed.")
                if previous:
                    tx.save(MANIFEST)
                tx.link(MANIFEST, output)
    return True


def profile(base, stage, cwd):
    # Mantém o armazenamento do próprio perfil T3, incluindo login e histórico.
    # A única configuração específica do processo é config/skills.json.
    groups = catalog()
    paths = build(groups, target(groups, cwd), stage)
    view = stage / "profile"
    (view / "config").mkdir(parents=True)
    for folder, skip in [(Path("."), "config"), (Path("config"), "skills.json")]:
        if (base / folder).is_dir():
            for child in (base / folder).iterdir():
                if child.name != skip:
                    (view / folder / child.name).symlink_to(child)
    data = manifest(paths, stage)
    source = base / "config/skills.json"
    if source.is_file() and source.resolve().parent.parent != STATE:
        data["inherits"] = [{"path": str(source)}]
    (view / "config/skills.json").write_text(json.dumps(data))
    return view


def launch(args):
    if args[:1] == ["acp"] and "--gemini-dir" in args and "--app-data-dir" in args:
        index = args.index("--gemini-dir") + 1
        base = Path(args[index])
        if (base.is_absolute() and str(base) == os.environ.get("GEMINI_HOME")
                and args[args.index("--app-data-dir") + 1] == "antigravity-acp"
                and (base / "antigravity-acp").is_dir()):
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    view = profile(base, Path(tmp).resolve(), Path.cwd())
                except Exception:
                    print("Agent Home · kept the native Antigravity configuration.", file=sys.stderr)
                else:
                    args[index] = str(view)
                    child = subprocess.Popen([BINARY, *args], env=dict(os.environ, GEMINI_HOME=str(view)))
                    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                        signal.signal(sig, lambda number, _: child.send_signal(number))
                    return child.wait()
    os.execv(BINARY, [str(BINARY), *args])


if __name__ == "__main__":
    if sys.argv[1:2] == ["catalog"]:
        print(json.dumps(publish("--apply" in sys.argv)))
    else:
        sys.exit(launch(sys.argv[1:]))
