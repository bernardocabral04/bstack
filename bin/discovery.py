"""Compara os objetos Git dos autores sem checkout nem execução das skills."""
from collections import defaultdict
from pathlib import Path
import re
import tempfile

from plugins import parse_profile, require
from skill_sources import blobs, computed_hash, git, resource_trees, short

NAME = re.compile(rb"""^name:[ \t]*["']?([a-z0-9][a-z0-9_-]*)["']?[ \t]*(?:#.*)?$""", re.M)


def inventory(folder, rev):
    files, trees = {}, {"": git(folder, "rev-parse", rev+"^{tree}").strip()}
    for line in git(folder, "ls-tree", "-rtz", rev).split(b"\0"):
        if not line:
            continue
        meta, raw = line.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = raw.decode()
        if kind == b"tree":
            trees[path] = oid
        else:
            files[path] = oid if mode in (b"100644", b"100755") else None
    paths = [p for p in files if p.split("/")[-1] == "SKILL.md"]
    docs = blobs(folder, (files[p] for p in paths if files[p]))
    skills = {}
    for path in paths:
        doc = docs.get(files[path], b"").replace(b"\r\n", b"\n")
        header, end, body = doc.partition(b"\n---")
        match = NAME.search(header) if header.startswith(b"---\n") and end else None
        name = match[1].decode() if match else None
        skills[path] = (name, trees[path.rpartition("/")[0]], body.strip())
    return skills, files


def digest(folder, files, path):
    # Formato computedHash de skills@1.11.0. O restauro frozen confirma a versão.
    prefix = path[:-len("SKILL.md")]
    children = {p[len(prefix):]: oid for p, oid in files.items() if p.startswith(prefix)}
    require(all(children.values()), "Pasta com ligação simbólica ou submódulo")
    contents = blobs(folder, children.values())
    return computed_hash({name: contents[oid] for name, oid in children.items()})


def compare(folder, groups, key, head):
    item = groups.items[key]
    pins = {short(k): groups.entries[k] for k in item["skills"]}
    latest, files = inventory(folder, head)
    history = {s: inventory(folder, s)[0] for s in sorted({v["commit"] for v in pins.values()})}
    shared = groups.resources.get(key)
    if shared:
        pattern = re.compile(re.escape(shared["root"]) + r"/skills/[\w-]+/SKILL\.md")
        latest = {p: v for p, v in latest.items() if pattern.fullmatch(p)}
        history = {s: {p: v for p, v in catalog.items() if pattern.fullmatch(p)}
                   for s, catalog in history.items()}
    require(latest, f"Catálogo vazio. Possível remoção de {', '.join(pins)}. Confirmar manualmente.")
    by_name = defaultdict(list)
    for path, (name, _, _) in latest.items():
        by_name[name].append(path)
    # Uma aprovação parcial deixa as restantes novidades visíveis.
    known = set.intersection(*({n for n, _, _ in catalog.values()} for catalog in history.values()))
    selection = groups.manifests[groups.root / "capabilities/plugins" / key / "agent-home.json"]["skills"]
    known.difference_update(selection.get("pending", []))
    registered = {short(n) for n, spec in groups.entries.items() if spec["source"] == item["repo"]}
    candidates = sorted(n for n in by_name if n and n not in known and n not in registered)
    known.update(registered)
    roots = {v["skillPath"].split("/skills/")[0] for v in pins.values() if "/skills/" in v["skillPath"]}
    changes, warnings, used = [], [], set()

    def propose(kind, old, path):
        name = latest[path][0] if path else None
        if path:
            if (not name or name.startswith("ns__") or not re.fullmatch(r"(?:[\w-]+/)*SKILL\.md", path)
                    or (name != old and (name in groups.local_skills or name in registered))
                    or path in used):
                warnings.append(f"Rever nome, caminho ou conflito em {path}")
                return
            used.add(path)
        spec = dict(source=item["repo"], sourceType="github", skillPath=path, commit=head,
                    computedHash=digest(folder, files, path)) if path else None
        plugin = path.split("/skills/")[0] if path and "/skills/" in path else None
        changes.append(dict(kind=kind, old=old, name=name, spec=spec,
                            previous=pins.get(old), otherPlugin=plugin if plugin and roots and plugin not in roots else None,
                            tree=latest[path][1].decode() if path else None))

    for old, entry in sorted(pins.items()):
        path = entry["skillPath"]
        before = history[entry["commit"]].get(path)
        require(before and before[0] == old, f"Não foi possível confirmar a origem de {old}")
        if path in by_name[old]:
            if latest[path][1] != before[1]:
                propose("update", old, path)
        elif len(by_name[old]) == 1:
            propose("move", old, by_name[old][0])
        elif by_name[old]:
            warnings.append(f"{old} tem vários destinos possíveis")
        elif path in latest and latest[path][0] and len(by_name[latest[path][0]]) == 1:
            propose("rename", old, path)
        elif path in latest:
            warnings.append(f"Nome novo em falta ou ambíguo para {old}")
        else:
            # Um nome e caminho novos só formam um par se o corpo for único.
            matches = [p for p, (n, _, body) in latest.items()
                       if n not in known and body and body == before[2]]
            if (len(matches) == 1 and len(by_name[latest[matches[0]][0]]) == 1
                    and sum(v[2] == before[2] for v in history[entry["commit"]].values()) == 1):
                propose("rename", old, matches[0])
            elif matches:
                warnings.append(f"Renomeação ambígua de {old}")
                used.update(matches)
            else:
                propose("remove", old, None)
    for path, (name, _, _) in latest.items():
        if path in used or name in known or name in pins:
            continue
        if not name or len(by_name[name]) != 1:
            warnings.append(f"Nome ausente, incompatível ou repetido em {path}")
        else:
            propose("add", None, path)
    extra = {}
    if shared:
        args = shared["root"], shared["resources"]
        before = resource_trees(folder, shared["commit"], *args)
        after = resource_trees(folder, head, *args)
        profiles = {p: files.get(f"{shared['root']}/agents/{p}.md") for p in item["delegations"]}
        docs = blobs(folder, (oid for oid in profiles.values() if oid))
        for profile, oid in profiles.items():
            try:
                require(oid, f"Falta o perfil {profile} em {key}.")
                parse_profile(docs[oid], key, profile)
            except ValueError:
                warnings.append(f"Perfil inválido ou ausente em {key}: {profile}")
        if before != after:
            changes.append(dict(kind="resources", old=None, name=None, spec=None, otherPlugin=None,
                                previous=before, tree=after))
        extra["resources"] = after
        extra["unchanged"] = {name: latest[pin["skillPath"]][1].decode()
                              for name, pin in pins.items()
                              if pin["skillPath"] in latest and latest[pin["skillPath"]][0] == name
                              and latest[pin["skillPath"]][1] == history[pin["commit"]][pin["skillPath"]][1]}
    return dict(repo=item["repo"], head=head, bases=list(history), changes=changes, warnings=warnings, **extra,
                candidates=candidates,
                scopes=[scope for scope, keys in groups.scopes.items() if key in keys.get("plugins", [])],
                exclusions=[scope for scope, keys in groups.scopes.items() if key in keys.get("exclude", {}).get("plugins", [])])


def scan(groups, key):
    item = groups.items[key]
    refs = sorted({groups.entries[k]["commit"] for k in item["skills"]})
    require(refs, "Sem versão de referência")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        git(folder, "init", "--bare", "-q")
        git(folder, "fetch", "-q", "--no-tags", "--depth=1", f"https://github.com/{item['repo']}.git",
            "HEAD:refs/heads/latest", *refs, private=item["repo"] in groups.private_sources)
        head = git(folder, "rev-parse", "refs/heads/latest").decode().strip()
        return compare(folder, groups, key, head)
