"""Read-only, versioned projection for local clients. Never return connector settings."""
from contextlib import redirect_stdout
import json
from pathlib import Path

from context_paths import relative
import installation
import maintenance
from plugins import description_lines


def add_command(commands):
    parser = commands.add_parser("overview", help="Inspect contexts and local capabilities as JSON")
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument("--context", help="Choose the initial context")
    mode.add_argument("--agent", help="Read one selected agent profile")
    mode.add_argument("--instructions", metavar="CONTEXT", help="Read private instructions for one context")
    mode.add_argument("--check", action="store_true", help="Check local installations without applying changes")


def document(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 256 * 1024:
        return None
    return path.read_text(encoding="utf-8").strip()


def instructions(groups, target, selection):
    sources = {"global": groups.root / "AGENTS.md"}
    if target:
        for folder in reversed((target, *target.parents)):
            if folder != Path("."):
                sources[str(folder)] = groups.root / "contexts" / folder / "context.md"
    blocks = [dict(source=name, text=document(file)) for name, file in sources.items()]
    for key in selection["enabled"]["plugins"]:
        file = groups.items[key]["instructions"]
        if file:
            blocks.append(dict(source="Plugin · " + key, text=document(file)))
    return dict(version=1, context=selection["context"], blocks=blocks)


def integrations(groups):
    checks = {}
    for harness in groups.active:
        try:
            with redirect_stdout(None):
                installation.install(groups, groups.config, Path.home().resolve(), [harness], False, True)
            checks[harness] = "current"
        except (ValueError, KeyError, OSError):
            checks[harness] = "review"
    return dict(version=1, integrations=checks)


def skill_summary(folder, identifier):
    """Only expose the description field from a skill header."""
    file = folder / identifier.split(":", 1)[-1] / "SKILL.md"
    try:
        if not file.is_file() or file.resolve().parent.parent != folder.resolve():
            return ""
        with file.open(encoding="utf-8") as handle:
            lines = handle.read(8192).splitlines()
        if not lines or lines[0] != "---":
            return ""
        end = lines.index("---", 1)
        return " ".join(description_lines(lines[1:end]).split())[:256]
    except (OSError, ValueError, RuntimeError):
        return ""


def review_counts(groups):
    """Use only previously saved, integrity-checked reports for this exact configuration."""
    counts = {}
    try:
        reports = sorted(maintenance.reviews(groups).glob("*.json"),
                         key=lambda p: p.lstat().st_mtime_ns, reverse=True)
    except (OSError, ValueError):
        return counts
    for path in reports:
        try:
            if path.lstat().st_size > 4 * 1024 * 1024:
                continue
            report = maintenance.load(groups, path.stem)
            for key in report["sources"]:
                counts.setdefault(key, sum(c["plugin"] == key for c in report["changes"]))
        except (ValueError, KeyError, TypeError, OSError):
            continue
    return counts


def agent_profile(groups, selection, name):
    if name not in selection["enabled"]["agents"]:
        raise ValueError("Profile not selected.")
    if name in groups.agents:
        _, body = groups.agents[name]
    else:
        key, profile = name.split(":")
        docs, _ = groups.verified_plugin(key)
        _, body = docs[profile]
    return dict(version=1, context=selection["context"], blocks=[dict(source=name, text=body)])


def overview(args, groups, resolve, select, version, machines):
    if args.context is not None and (args.check or args.instructions is not None):
        raise ValueError("Unexpected --context option.")
    if args.check:
        return integrations(groups)
    name = args.instructions if args.instructions is not None else args.context
    if name is not None and not name.strip():
        raise ValueError("Specify a context name or global.")
    selected = None if name == "global" else resolve(name, optional=name is None)
    if args.agent is not None:
        return agent_profile(groups, select(selected), args.agent)
    if args.instructions is not None:
        return instructions(groups, selected, select(selected))

    scopes = {p for key in groups.index for p in (relative(key), *relative(key).parents) if p != Path(".")}
    contexts = []
    for path in [None, *sorted(scopes)]:
        row = select(path)
        row["projects"] = [str(relative(p)) for p in groups.index.get(row["context"], [])]
        contexts.append(row)

    plugins, agents = {}, {}
    reviews = review_counts(groups)
    for key, spec in groups.items.items():
        folder = groups.linked.get(key, groups.root / "capabilities/plugins" / key / "skills")
        revisions = sorted({groups.entries[s]["commit"] for s in spec["skills"] if s in groups.entries})
        row = dict(source=spec["source"] or "local", revisions=revisions,
                   available=key not in groups.linked or folder.is_dir())
        if key in groups.linked or folder.parent.resolve() == folder.parent:
            row["version"] = version(key, folder)
        if spec["repo"]:
            row["repo"] = spec["repo"]
        row["skills"] = groups.members[key]["skills"]
        row["summaries"] = {identifier: summary for identifier in row["skills"]
                            if (summary := skill_summary(folder, identifier))}
        if key in reviews:
            row["reviewChanges"] = reviews[key]
        plugins[key] = row
        if spec["delegations"]:
            docs, issues = groups.profile_docs(key)
            for profile, role in spec["delegations"].items():
                agents[f"{key}:{profile}"] = dict(role=role, summary=docs.get(profile, ("",))[0],
                                                   available=profile not in issues)
    for name, (summary, _) in groups.agents.items():
        agents[name] = dict(role=groups.roles[name], summary=summary, available=True)
    return dict(version=1, context=str(selected or "global"), contexts=contexts,
                plugins=plugins, agents=agents, harnesses=groups.active, machineChecks=machines)


def show(args, groups, resolve, select, version, *, machines=False):
    print(json.dumps(overview(args, groups, resolve, select, version, machines), ensure_ascii=False))
