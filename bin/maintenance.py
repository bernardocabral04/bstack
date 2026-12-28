"""Relatórios locais imutáveis e aprovação explícita por alteração."""
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

import plugins
from plugins import require
import discovery
import installation
import skill_sources


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2).encode() + b"\n"


def fingerprint(groups):
    manifests = {p.parent.name: v for p, v in groups.manifests.items()}
    return hashlib.sha256(encode([groups.config, groups.contexts, groups.entries, manifests])).hexdigest()


def reviews(groups):
    return installation.directory(groups.root / ".local/reviews")


def discover(groups, name=None):
    keys = [k for k, item in groups.items.items() if item["source"] == "github" and k not in groups.excluded]
    require(name is None or name in keys, "Specify a GitHub plugin.")
    report = dict(base=fingerprint(groups), sources={}, changes=[], errors={})
    for key in [name] if name else keys:
        try:
            result = discovery.scan(groups, key)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            reason = str(error) if isinstance(error, ValueError) else type(error).__name__
            report["errors"][key] = reason
            continue
        for change in result.pop("changes"):
            report["changes"].append(dict(id=len(report["changes"])+1, plugin=key, **change))
        report["sources"][key] = result
    require(groups.unchanged(), "The catalog changed. Run discovery again.")
    data = encode(report)
    code = hashlib.sha256(data).hexdigest()[:20]
    folder = reviews(groups)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / (code + ".json")
    if not installation.present(path):
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            candidate = Path(tmp) / "report"
            candidate.write_bytes(data)
            candidate.chmod(0o600)
            candidate.rename(path)
    require(not path.is_symlink() and path.read_bytes() == data, "Local report differs.")
    return code, report


def load(groups, code):
    require(code and re.fullmatch("[0-9a-f]{20}", code), "Provide a report ID.")
    path = reviews(groups) / (code + ".json")
    require(path.is_file() and not path.is_symlink(), "Report unavailable on this machine.")
    data = path.read_bytes()
    require(hashlib.sha256(data).hexdigest()[:20] == code, "The report was modified.")
    report = json.loads(data)
    require(report["base"] == fingerprint(groups), "The catalog changed. Run discovery again.")
    return report


def show(code, report, details=False):
    if details:
        print(encode(dict(report=code, **report)).decode(), end="")
        return
    print(f"Report {code}")
    for key, source in report["sources"].items():
        changes = [c for c in report["changes"] if c["plugin"] == key]
        print(f"{key} · {source['head'][:12]} · changes: {len(changes)}")
        for c in changes:
            old, new = c["old"], c["name"]
            label = f"{old} → {new}" if old and new and old != new else old or new
            if c["kind"] == "resources":
                label = ", ".join(n for n, tree in c["tree"].items() if c["previous"].get(n) != tree)
            path = c["spec"]["skillPath"] if c["spec"] else ""
            note = " (another plugin)" if c["otherPlugin"] else ""
            print(f"  {c['id']}  {c['kind']}  {label}  {path}{note}")
        for note in source["warnings"]:
            print("  ?", json.dumps(note, ensure_ascii=False))
    for key, error in report["errors"].items():
        print(f"{key} · inconclusive check · {error}")


def pin(groups, plugin, name):
    key = skill_sources.qualified(plugin, name)
    return key if key in groups.entries else name


def prepare(groups, report, ids):
    require(ids and len(ids) == len(set(ids)), "Select distinct changes with --change N.")
    changes = [c for c in report["changes"] if c["id"] in ids]
    require(len(changes) == len(ids), "Unknown selection in this report.")
    require(not any(c["plugin"] in groups.excluded for c in changes),
            "The selection includes a plugin excluded on this machine.")
    entries = groups.entries.copy()
    manifests = copy.deepcopy(groups.manifests)
    selected = {}
    for c in changes:
        key, old, name, spec = c["plugin"], c["old"], c["name"], c["spec"]
        source = report["sources"][key]
        selection = manifests[groups.root / "capabilities/plugins" / key / "agent-home.json"]["skills"]
        include = selection.get("include", "*")
        if c["kind"] == "resources":
            print(f"{c['id']} · {key} · resources · {source['head']}")
            continue
        if old:
            previous = pin(groups, key, old)
            require(groups.owners.get(previous) == key and previous in entries, "Unknown source skill.")
            del entries[previous]
            if include != "*" and old != name:
                include.remove(old)
        if name:
            require(name not in groups.local_skills, f"Name already in use: {name}")
            require(spec["source"] == selection["repo"] and spec["commit"] == source["head"],
                    "Source or version differs from the report.")
            slot = previous if old == name else skill_sources.new_key(entries, key, name)
            require(slot not in entries, f"Name already in use: {slot}")
            entries[slot] = spec
            selected[slot] = c["tree"]
            if include != "*" and name != old:
                include.append(name)
        print(f"{c['id']} · {key} · {c['kind']} · {old or '∅'} → {name or '∅'} · {source['head']}")
        if c["otherPlugin"]:
            print(f"Another plugin · {c['otherPlugin']} · scopes {source['scopes']}")
    for key in {c["plugin"] for c in changes}:
        repo = groups.items[key]["repo"]
        selection = manifests[groups.root / "capabilities/plugins" / key / "agent-home.json"]["skills"]
        if key in groups.resources:
            source = report["sources"][key]
            require(not source["warnings"], " · ".join(source["warnings"]))
            require("resources" in source and all(
                c["id"] in ids for c in report["changes"] if c["plugin"] == key and c["kind"] != "add"),
                f"Review warnings and approve changes to existing skills and resources for {key} together.")
            for name, tree in source["unchanged"].items():
                name = pin(groups, key, name)
                if entries[name]["commit"] == source["head"]:
                    continue
                entries[name] = dict(entries[name], commit=source["head"])
                selected[name] = tree
        registered = {skill_sources.short(n) for n, v in entries.items() if v["source"] == repo}
        active = registered.copy()
        if selection.get("include", "*") != "*":
            active.intersection_update(selection["include"])
        require(active.difference(selection.get("exclude", [])),
                f"Last skill in {key}. Review plugin removal separately.")
        pending = {c["name"] for c in report["changes"] if c["plugin"] == key
                   and c["kind"] in ("add", "rename") and c["id"] not in ids}
        pending.update(set(report["sources"][key].get("candidates", [])) - registered)
        if pending:
            selection["pending"] = sorted(pending)
        else:
            selection.pop("pending", None)
    lock = dict(skills=dict(sorted(entries.items())), version=2)
    skill_sources.locked(lock, groups.local_skills)
    files = {path: doc for path, doc in manifests.items() if doc != groups.manifests[path]}
    files[groups.root / "skills-lock.json"] = lock
    return files, selected


def approve(groups, home, code, ids, apply):
    report = load(groups, code)
    files, selected = prepare(groups, report, ids)
    if not apply:
        print("Preview only. Use --apply after approval.")
        return
    root = groups.root
    installation.install(groups, groups.config, home, (), False, True)
    lock = files[root / "skills-lock.json"]
    with installation.changes(root) as tx:
        pending = {name: lock["skills"][name] for name in selected}
        downloads = skill_sources.download(tx.stage, pending, groups.private_sources) if pending else {}
        require({k: d["tree"] for k, d in downloads.items()} == selected,
                "Downloaded content differs from the approved revision.")
        require(groups.unchanged(), "The catalog changed during approval.")
        for path, doc in files.items():
            require(path.resolve() == path, f"Redirected file: {path}")
            tx.write(path, doc)
        updated = plugins.Catalog(root, groups.config, json.loads((root / "contexts/index.json").read_bytes()), lock)
        plan = installation.plan(updated, groups.config, home)
        require(plan[0] == pending and updated.unchanged(), "Installation differs from the approved selection.")
        shared = installation.prepare_resources(tx.stage, plan[-1])
        for key in shared:
            _, issues = updated.profile_docs(key, tx.stage / "resources" / key)
            require(not issues, " · ".join(issues.values()))
        require(all(row["trees"] == report["sources"][key]["resources"] for key, row in shared.items()),
                "Resources differ from the approved revision.")
        require(updated.unchanged() and plan == installation.plan(updated, groups.config, home),
                "Installation changed during approval.")
        installation.apply_plan(tx, updated, plan, downloads, shared)
        installation.native_plan(updated, home).apply(tx)
        installation.install(updated, groups.config, home, (), False, True)
    print("Changes approved locally. Review the diff before publishing.")
