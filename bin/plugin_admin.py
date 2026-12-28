"""Adiciona origens em isolamento e arquiva coleções retiradas."""
import copy
import json
import re

import plugins
import installation
import skill_sources
from plugins import require


def private_pins(stage, source, skills, plugin_root):
    import discovery
    repo = stage / "origin"
    repo.mkdir()
    skill_sources.fetch_resources(repo, source, "HEAD", private=True)
    head = skill_sources.git(repo, "rev-parse", "FETCH_HEAD").decode().strip()
    catalog, files = discovery.inventory(repo, head)
    incoming = {}
    for path, (name, _, _) in catalog.items():
        if plugin_root and not path.startswith(plugin_root + "/skills/"):
            continue
        if not name or (skills and name not in skills):
            continue
        require(name not in incoming, f"Duplicate skill in source: {name}")
        incoming[name] = dict(source=source, sourceType="github", skillPath=path,
                              commit=head, computedHash=discovery.digest(repo, files, path))
    return {"version": 2, "skills": incoming}


def add(groups, source, name, skills, plugin_root=None, resources=None, private=False):
    require(source and re.fullmatch(r"[a-zA-Z0-9_][\w-]*/[\w-][\w.-]*", source),
            "Specify a GitHub source as owner/repository.")
    owner, repo = source.split("/")
    name = name or re.sub("[_.]+", "-", (owner if repo == "skills" else repo).lower())
    require(name != "standalone" and re.fullmatch(r"[a-z0-9][a-z0-9-]*", name), f"Invalid plugin name: {name}")
    root = groups.root
    folder = root / "capabilities/plugins" / name
    require(not installation.present(folder), f"Already exists: {folder}")
    require(not any((item["repo"] or "").lower() == source.lower() for item in groups.items.values()),
            "Source already registered. Use plugins update to check for new versions.")
    require(all(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", s) for s in skills),
            "Invalid skill name.")
    with installation.changes(root) as tx:
        stage = tx.stage
        if private:
            lock = private_pins(stage, source, skills, plugin_root)
        else:
            skill_sources.run_cli(stage, "add", source, "--full-depth", "-a", "codex",
                                  "-s", *(skills or ["*"]), "-y", "--no-gitignore")
            lock = json.loads((stage / "skills-lock.json").read_bytes())
        incoming = skill_sources.locked(lock, groups.local_skills)
        require(incoming and (not skills or set(incoming) == set(skills))
                and all(v["source"].lower() == source.lower() for v in incoming.values()),
                "The returned source or selection does not match the request.")
        pins = {skill_sources.new_key(groups.entries, name, s): spec for s, spec in incoming.items()}
        if private:
            skill_sources.download(stage, incoming, {source})
        for skill in incoming:
            path = stage / ".agents/skills" / skill
            require(path.resolve() == path and (path / "SKILL.md").is_file(), f"Missing {skill}")
            skill_sources.tree_id(path)
        require(groups.unchanged() and not installation.present(folder), "The catalog changed.")
        manifest = {"skills": {"source": "github", "repo": next(iter(incoming.values()))["source"],
                               "include": sorted(incoming)}}
        if private:
            manifest["skills"]["private"] = True
        if plugin_root is not None or resources:
            manifest["skills"].update(root=plugin_root, resources=resources)
            spec = plugins.resource_spec(manifest["skills"], incoming)
            skill_sources.stage_resources(stage, name, spec)
        native = dict(name=name, version="1.0.0", description=f"Agent Home · {name}")
        tx.write(folder / ".codex-plugin/plugin.json", dict(native, skills="./skills/"))
        tx.write(folder / ".claude-plugin/plugin.json", native)
        tx.write(folder / "agent-home.json", manifest)
        tx.write(root / "skills-lock.json", {"skills": dict(sorted({**groups.entries, **pins}.items())),
                                             "version": 2})
    print(f"Prepared {name} with {len(incoming)} skills. Review the manifest and versions before activation.")


def remove(groups, name, home):
    root, item = groups.root, groups.items[name]
    require(item["source"] != "local", "Manage local skills in your Agent Home configuration repository.")
    config = copy.deepcopy(groups.config)
    docs = {root / "contexts" / scope / "config.json": copy.deepcopy(doc)
            for scope, doc in groups.contexts.items()}
    for doc in [config, *docs.values()]:
        selection = doc.get("capabilities", {})
        for section in (selection, selection.get("exclude", {})):
            for kind, members in {"plugins": [name], **groups.members[name]}.items():
                if kind in section:
                    section[kind] = [k for k in section[kind]
                                     if (k.partition(":")[0] if kind == "mcps" else k) not in members]
    for spec in config.get("machineExclusions", {}).values():
        if name in spec.get("plugins", []):
            spec["plugins"].remove(name)
    for key in item["mcps"]:
        config.get("mcpMachines", {}).pop(key, None)
    for field in ("nativeMcp", "machineMcp", "autoAddMcp"):
        for rules in config.get(field, {}).values():
            for key, service in groups.mcp_services.items():
                if service in item["mcps"]:
                    rules.pop(key, None)
    # Uma origem pode ter seleções distintas em manifestos criados à mão.
    others = [spec["skills"] for path, spec in groups.manifests.items()
              if path.parent.name != name and spec.get("skills", {}).get("repo") == item["repo"]
              and item["repo"]]
    entries = {s: v for s, v in groups.entries.items() if v["source"] != item["repo"]
               or any(other.get("include", "*") == "*" or skill_sources.short(s) in other["include"] for other in others)}
    # Preserva o plugin inteiro, incluindo instruções e qualquer conteúdo local.
    _, state, moves, _, unlink, _, _ = installation.plan(groups, groups.config, home,
                                                       plugin=name, removing=True)
    require(groups.unchanged(), "The catalog changed.")
    backup = installation.archive(root)
    with installation.changes(root) as tx:
        for path in unlink:
            tx.save(path)
        for src, dest in moves.items():
            tx.move(src, dest)
        tx.move(root / "capabilities/plugins" / name, backup / name)
        resources = skill_sources.resource_state(root)
        if name in resources:
            del resources[name]
            tx.write(root / ".local/installed-resources.json", resources)
        remaining = {s: v for s, v in state.items() if s not in item["skills"]}
        if remaining != state:
            tx.write(root / ".local/installed-skills.json", remaining)
        for path, doc in docs.items():
            if doc != groups.contexts[str(path.parent.relative_to(root / "contexts"))]:
                tx.write(path, doc)
        if config != groups.config:
            tx.write(root / "config.json", config)
        if entries != groups.entries:
            tx.write(root / "skills-lock.json", {"skills": entries, "version": 2})
        updated = plugins.Catalog(root, config, groups.index, dict(version=2, skills=entries))
        installation.native_plan(updated, home).apply(tx)
    print(f"Saved to {backup / name}. Review changes before publishing.")
    if item["mcps"]:
        print("Check MCP servers in T3. Remote settings are unchanged.")
