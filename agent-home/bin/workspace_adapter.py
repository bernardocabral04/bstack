"""Skills contextuais para as sessões Claude e para o plugin nativo do OpenCode."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_paths
import installation
import native_plugins
import plugin_runtime
import plugins
from skill_sources import tree_id

HOME = Path.home().resolve()
ROOT = Path(os.environ.get("AGENT_HOME_DIR") or HOME / ".agents")
if not ROOT.is_absolute() or ROOT.resolve() != ROOT:
    sys.exit("AGENT_HOME_DIR must be an absolute path without symlinks")
STATE = HOME / ".local/share/agent-home/claude-catalog"


def catalog():
    def read(path):
        return json.loads((ROOT / path).read_bytes())
    return plugins.Catalog(ROOT, read("config.json"), read("contexts/index.json"), read("skills-lock.json"))


def target(groups, cwd):
    if not cwd.is_absolute() or not cwd.is_dir():
        raise ValueError("Directory unavailable.")
    return context_paths.resolve_path(groups.index, HOME, None, True, cwd.resolve())


def additions(groups, scope, harness):
    if harness not in groups.active:
        return
    public = native_plugins.selection(groups)
    for key, skills, agents, _ in groups.selected(scope, linked=harness == "opencode"):
        if public.get(key) or not skills and not agents:
            continue
        if harness == "opencode" and key not in groups.linked:
            skills = [s for s in skills if plugins.skill_id(key, s) not in groups.global_ids]
            if not skills:
                continue
        folder, docs = plugin_runtime.validate(groups, key, harness)
        yield key, folder, skills, agents, len(skills) == len(groups.items[key]["skills"]) and len(agents) == len(docs)
    loose = [s for s in groups.capabilities(scope)["enabled"]["skills"]
             if ":" not in s and s not in groups.global_skills]
    if loose:
        for name in loose:
            tree_id(groups.folder(name))
        yield "standalone", ROOT / "capabilities", loose, [], False


def opencode(cwd):
    groups = catalog()
    skills = []
    for key, folder, names, _, _ in additions(groups, target(groups, cwd), "opencode"):
        for name in names:
            path = folder / "skills" / name / "SKILL.md"
            header, sep, body = path.read_text().partition("\n---\n")
            if not header.startswith("---\n") or not sep or not body.strip():
                raise ValueError("Invalid skill.")
            identifier = plugins.skill_id(key, name)
            skills.append(dict(id=identifier, name=identifier, description=plugins.description(path) or name,
                               path=str(path), content=body.strip()))
    return skills


def claude_dirs(groups, scope, apply):
    for key, folder, skills, agents, full in additions(groups, scope, "claude"):
        if full:
            yield key, folder
            continue
        # A pasta parcial tem de sobreviver ao processo que atualiza o menu.
        fingerprint = hashlib.sha256(json.dumps([key, skills, agents,
            tree_id(folder).hex() if key != "standalone" else None]).encode()).hexdigest()[:24]
        parent = installation.directory(STATE / "views" / fingerprint)
        dest = installation.directory(parent / key)
        if apply:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=parent) as tmp:
                candidate, _ = plugin_runtime.filtered(folder, skills, agents, "claude", Path(tmp), HOME)
                if not dest.exists():
                    try:
                        candidate.rename(dest)
                    except OSError:
                        if not dest.is_dir():
                            raise
                if dest.exists() and candidate.exists():
                    def contents(base):
                        return {p.relative_to(base): p.readlink() if p.is_symlink() else
                                None if p.is_dir() else p.read_bytes() for p in base.rglob("*")}
                    if contents(candidate) != contents(dest):
                        raise ValueError("Local view was modified.")
        yield key, dest


def claude_catalog(roots, apply):
    """O T3 lê instalações project/local. O Claude recebe apenas --plugin-dir."""
    groups = catalog()
    plan = native_plugins.Plan()
    config = HOME / ".claude"
    settings = config / "settings.json"
    registry = config / "plugins/installed_plugins.json"
    user = plan.read_json(settings)
    flags = user.setdefault("enabledPlugins", {})
    original = plan.read_json(registry, {"version": 2, "plugins": {}})
    entries = {k: [{field: row[field] for field in ("scope", "projectPath", "installPath") if field in row}
                   for row in rows] for k, rows in original["plugins"].items()}
    managed = STATE / "managed.json"
    previous = set(plan.read_json(managed).get("inline", []))
    selected = set()
    projects = {HOME / context_paths.relative(path) for paths in groups.index.values() for path in paths}
    projects.update(Path(p) for p in roots)
    cache = {}
    for path in sorted(projects):
        if not path.is_absolute() or not path.is_dir():
            continue
        scope = target(groups, path)
        if scope not in cache:
            cache[scope] = list(claude_dirs(groups, scope, apply))
        for key, folder in cache[scope]:
            identifier = key + "@inline"
            if identifier in original["plugins"] or flags.get(identifier) is False:
                raise ValueError("Existing custom inline configuration.")
            if identifier not in flags or identifier in previous:
                selected.add(identifier)
                flags[identifier] = True
            entries.setdefault(identifier, []).append(dict(scope="project", projectPath=str(path.resolve()),
                                                            installPath=str(folder)))
    for identifier in previous - selected:
        if identifier.endswith("@inline") and flags.get(identifier) is True:
            del flags[identifier]
    plan.write_json(STATE / "installed_plugins.json", dict(version=2, plugins=entries))
    plan.write_json(managed, dict(inline=sorted(selected)))
    plan.write_json(settings, user)
    if apply and plan:
        with installation.changes(ROOT) as tx:
            plan.apply(tx)
    return bool(plan)


def claude(args):
    binary = shutil.which("claude") or str(HOME / ".local/bin/claude")
    if os.environ.get("CLAUDE_CODE_PLUGIN_CACHE_DIR") == str(STATE):
        del os.environ["CLAUDE_CODE_PLUGIN_CACHE_DIR"]
    if "--input-format" in args or "--input-format=stream-json" in args:
        try:
            groups = catalog()
            folders = list(claude_dirs(groups, target(groups, Path.cwd()), True))
            args = [arg for _, folder in folders for arg in ("--plugin-dir", str(folder))] + args
        except Exception:
            print("Agent Home · kept the native skills.", file=sys.stderr)
    os.execv(binary, [binary, *args])


if __name__ == "__main__":
    try:
        if sys.argv[1] == "claude":
            claude(sys.argv[2:])
        elif sys.argv[1] == "catalog":
            print(json.dumps(claude_catalog(json.load(sys.stdin), "--apply" in sys.argv)))
        elif sys.argv[1] == "opencode":
            print(json.dumps(opencode(Path(sys.argv[2]))))
    except Exception:
        sys.exit("Agent Home · selection unavailable.")
