"""Lança um harness com os plugins da pasta atual. Não edita o projeto."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import tempfile

import installation
from plugins import PROFILE_NAME, require, skill_id
from skill_sources import short, tree_id


def validate(groups, key, harness, *, skip_missing=False):
    item = groups.items[key]
    folder = groups.root / "capabilities/plugins" / key
    if key in groups.linked:
        # Claude e Codex usam o instalador externo. As vistas adaptam só os nomes declarados.
        source = groups.linked[key]
        require(harness == "opencode" and installation.target(folder / "skills") == source,
                f"Revê a instalação externa de {key}.")
        for name in groups.linked_views[key]:
            path = source / name
            require(path.is_dir() and not path.is_symlink() and (path / "SKILL.md").is_file(),
                    f"Skill externa inválida em {key}.")
            tree_id(path)
        return folder, {}
    docs, issues = groups.verified_plugin(key) if item["source"] == "github" else ({}, {})
    if issues and skip_missing:
        return folder, None
    require(not issues, " ".join(issues.values()))
    # Um plugin nativo descobre a pasta inteira. Não publiques entradas fora da seleção.
    require({p.name for p in (folder / "skills").iterdir()} == {short(s) for s in item["skills"]},
            f"Seleção de skills divergente em {key}.")
    allowed = {"agent-home.json", "skills", ".codex-plugin", ".claude-plugin"}
    if item["instructions"]:
        allowed.add("instructions.md")
    for resource in groups.resources.get(key, {}).get("resources", []):
        require(resource in ("agents", "references", "scripts", "assets"),
                f"Recurso nativo por rever em {key}: {resource}")
        allowed.add(resource)
    require(all(p.name in allowed for p in folder.iterdir()), f"Conteúdo nativo por rever em {key}.")
    if "agents" in allowed:
        require({p.name for p in (folder / "agents").iterdir()} == {name + ".md" for name in docs},
                f"Seleção de agentes divergente em {key}.")
    tree_id(folder)  # Inclui skills locais e recusa links, sockets e outros tipos especiais.
    if harness != "opencode":
        manifest = folder / f".{harness}-plugin/plugin.json"
        data = json.loads(manifest.read_bytes())
        require(isinstance(data, dict) and data.get("name") == key
                and isinstance(data.get("version"), str) and data["version"]
                and set(manifest.parent.iterdir()) == {manifest} and set(data) <= {
            "name", "version", "description", "author", "license", "keywords", "interface", "skills"
        } and data.get("skills", "./skills/") == "./skills/",
                f"Manifesto nativo inválido em {key}.")
    return folder, docs


def sources(groups, target, harness):
    require(harness in groups.active, f"Harness inativo nesta máquina: {harness}")
    for key, skills, agents, _ in groups.selected(target, linked=harness == "opencode"):
        item = groups.items[key]
        if not skills and not agents:  # MCPs, instruções e instalações externas usam o gestor de origem.
            continue
        folder, docs = validate(groups, key, harness)
        complete = len(skills) == len(item["skills"]) and len(agents) == len(docs)
        yield folder, skills, {k: docs[k] for k in agents}, complete
    active = groups.capabilities(target)["enabled"]
    skills = [name for name in active["skills"] if ":" not in name]
    docs = {name: doc for name, doc in groups.agents.items() if name in active["agents"]}
    if skills or docs:
        for name in skills:
            tree_id(groups.folder(name))
        yield groups.root / "capabilities", skills, docs, False


def filtered(folder, skills, docs, harness, stage, home):
    """Uma vista por seleção. Na cache persistente nunca ligamos a diretórios temporários."""
    independent = folder.parent.name != "plugins"
    key = "standalone" if independent else folder.name
    manifest = f".{harness}-plugin/plugin.json"
    files = {}
    if harness != "opencode":
        files[manifest] = (json.dumps(dict(name=key, version="1.0.0", description="Agent Home")).encode()
                           if independent else (folder / manifest).read_bytes())
    links = {"skills/" + name: folder / "skills" / name for name in skills}
    if harness == "claude":
        links.update({f"agents/{name}.md": folder / "agents" / (name + ".md") for name in docs})
    if not independent:
        for resource in ("references", "scripts", "assets"):
            if (folder / resource).is_dir():
                links[resource] = folder / resource

    def populate(dest):
        (dest / "skills").mkdir(parents=True)
        for name, data in files.items():
            (dest / name).parent.mkdir(exist_ok=True)
            (dest / name).write_bytes(data)
        for name, src in links.items():
            (dest / name).parent.mkdir(exist_ok=True)
            (dest / name).symlink_to(src, target_is_directory=src.is_dir())

    if harness != "codex":
        dest = stage / "selected" / key
        populate(dest)
        return dest, []
    digest = hashlib.sha256(files[manifest] + json.dumps(sorted(links)).encode()).hexdigest()[:20]
    market = "agent-home-" + digest
    cache = installation.directory(home / "plugins/cache" / market / key)
    version = json.loads(files[manifest])["version"]
    require(Path(version).name == version and version != "..", f"Versão nativa inválida em {key}.")
    dest = installation.directory(cache / version)
    if not installation.present(dest):
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not any(cache.iterdir()), f"Revê a cache nativa de {key}.")
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            candidate = Path(tmp) / version
            populate(candidate)
            candidate.rename(dest)
    require(set(cache.iterdir()) == {dest} and installation.directory(dest / manifest).read_bytes() == files[manifest]
            and set((dest / ".codex-plugin").iterdir()) == {dest / manifest}
            and {p.name for p in dest.iterdir()} == {".codex-plugin", "skills", *(n for n in links if "/" not in n)}
            and {p.name for p in installation.directory(dest / "skills").iterdir()} == set(skills)
            and all(installation.target(dest / k) == v for k, v in links.items()),
            f"Cache nativa divergente em {cache}. Preservada.")
    return dest, ["-c", f"plugins.{key}@{market}.enabled=true"]


def codex_plugin(folder, home):
    """O Codex exige um manifesto físico na cache. Os conteúdos ficam na origem."""
    cache = installation.directory(home / "plugins/cache/agent-home-local" / folder.name)
    manifest = Path(".codex-plugin/plugin.json")
    data = (folder / manifest).read_bytes()
    version = json.loads(data)["version"]
    require(isinstance(version, str) and version and Path(version).name == version and version != "..",
            f"Versão nativa inválida em {folder.name}.")
    dest = installation.directory(cache / version)
    links = {p.name: p for p in folder.iterdir() if p.is_dir() and not p.name.startswith(".")}
    if dest.is_dir() and not (dest / "skills").is_symlink():
        require(set(cache.iterdir()) == {dest} and tree_id(dest) == tree_id(folder),
                f"Cache nativa divergente em {cache}. Preservada.")
        return ["-c", f"plugins.{folder.name}@agent-home-local.enabled=true"]
    if not installation.present(dest):
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not any(cache.iterdir()), f"Revê a cache nativa de {folder.name}.")
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            stage = Path(tmp).resolve() / version
            (stage / manifest.parent).mkdir(parents=True)
            (stage / manifest).write_bytes(data)
            for name, src in links.items():
                (stage / name).symlink_to(src, target_is_directory=True)
            stage.rename(dest)
    require(set(cache.iterdir()) == {dest} and installation.directory(dest / manifest).read_bytes() == data
            and set((dest / manifest.parent).iterdir()) == {dest / manifest}
            and {p.name for p in dest.iterdir()} == set(links) | {".codex-plugin"}
            and all(installation.target(dest / k) == v for k, v in links.items()),
            f"Cache nativa divergente em {cache}. Preservada.")
    return ["-c", f"plugins.{folder.name}@agent-home-local.enabled=true"]


def opencode_skills(folder, stage, separator):
    """O OpenCode lê o ID da pasta e o nome do cabeçalho. Só adapta a vista desta sessão."""
    view = stage / "plugins-view" / folder.name
    skills = view / "skills"
    skills.mkdir(parents=True)
    for shared in ("references", "scripts", "assets"):
        if (folder / shared).is_dir():
            (view / shared).symlink_to(folder / shared, target_is_directory=True)
    names = {p.name: skill_id(folder.name, p.name, separator) for p in (folder / "skills").iterdir()}
    for short, name in names.items():
        src = folder / "skills" / short
        dest = skills / name
        dest.mkdir()
        file = src / "SKILL.md"
        header, end, body = file.read_text(encoding="utf-8").partition("\n---\n")
        lines = header.splitlines()
        found = [i for i, line in enumerate(lines) if line.startswith("name:")]
        match = PROFILE_NAME.fullmatch(lines[found[0]]) if len(found) == 1 else None
        require(header.startswith("---\n") and end and match and match[2] == src.name,
                f"Nome de skill inválido em {file}")
        lines[found[0]] = f"name: {name}"
        # Mantém as referências entre skills irmãs, incluindo fragmentos Markdown.
        body = re.sub(r"(?<=\]\(\.\./)([\w-]+)(?=/)", lambda m: names.get(m[0], m[0]), body)
        (dest / file.name).write_text("\n".join(lines) + end + body, encoding="utf-8")
        for item in src.iterdir():
            if item != file:
                (dest / item.name).symlink_to(item, target_is_directory=item.is_dir())
    return str(skills)


def prepare(groups, target, harness, stage):
    candidates = list(sources(groups, target, harness))
    selected = []
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").absolute()
    binary = shutil.which(harness) or str(Path.home() / ".local/bin" / harness)
    command, env = [binary], {}
    configured = (groups.config["harnesses"].get(harness, {}).get("nativePlugins")
                  and (groups.root / f".local/native-{harness}.json").exists()
                  and (harness == "claude" and not os.environ.get("CLAUDE_CONFIG_DIR")
                       or harness == "codex" and home == Path.home() / ".codex"))
    overrides = {}
    if configured:
        require(not installation.native_plan(groups, Path.home().resolve(), [harness]),
                "Plugins nativos desatualizados. Revê agent-home install.")
        from native_plugins import selection, SUFFIX
        public = selection(groups)
    for folder, skills, docs, full in candidates:
        if configured and full and folder.name in public:
            if not public[folder.name]:
                if harness == "claude":
                    overrides[folder.name + SUFFIX] = True
                else:
                    command.extend(["-c", f"plugins.{folder.name}{SUFFIX}.enabled=true"])
            if harness == "codex" and docs:
                selected.append((folder, docs))
            continue
        if not full:
            folder, flags = filtered(folder, skills, docs, harness, stage, home)
            command.extend(flags)
        elif harness == "codex":
            command.extend(codex_plugin(folder, home))
        selected.append((folder, docs))
    if harness == "claude":
        if overrides:
            command.extend(["--settings", json.dumps(dict(enabledPlugins=overrides))])
        for folder, _ in selected:
            command.extend(["--plugin-dir", str(folder)])
        return command, env
    if harness == "codex":
        for folder, docs in selected:
            for name, (summary, body) in docs.items():
                config = stage / (name + ".toml")
                config.write_text('sandbox_mode = "read-only"\ndeveloper_instructions = '
                                  + json.dumps(body, ensure_ascii=False) + "\n")
                command.extend(["-c", f"agents.{name}.description=" + json.dumps(summary or name, ensure_ascii=False),
                                "-c", f"agents.{name}.config_file=" + json.dumps(str(config), ensure_ascii=False)])
        return command, env
    require(harness == "opencode", "Harness sem adaptador nativo.")
    spec = json.loads((groups.root / "harnesses/opencode/harness.json").read_bytes())
    arch = platform.machine().replace("x86_64", "x64").replace("aarch64", "arm64")
    pkg = spec["packages"][platform.system().lower() + "-" + arch]
    managed = spec["config"]["binaryPath"].format(home=Path.home(), version=spec["version"], package=pkg)
    command = [managed if os.access(managed, os.X_OK) else binary]
    require(not os.environ.get("OPENCODE_CONFIG_DIR"), "Já existe um OPENCODE_CONFIG_DIR nesta sessão.")
    separator = groups.config["harnesses"][harness].get("skillSeparator", ":")
    paths = [opencode_skills(folder, stage, separator) for folder, _ in selected]
    (stage / "opencode.json").write_text(json.dumps(dict(skills=paths)))
    for _, docs in selected:
        for name, (summary, body) in docs.items():
            dest = stage / "agents" / (name + ".md")
            dest.parent.mkdir(exist_ok=True)
            dest.write_text(f"---\nname: {name}\ndescription: {json.dumps(summary or name, ensure_ascii=False)}\n"
                            "mode: subagent\npermission:\n  edit: deny\n  bash: deny\n  task: deny\n"
                            f"---\n\n{body}\n")
    return command, dict(OPENCODE_CONFIG_DIR=str(stage), OPENCODE_DISABLE_PROJECT_CONFIG="1")
