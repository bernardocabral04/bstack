"""Instala os conteúdos nos plugins e expõe apenas as skills globais."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile

import skill_sources
from plugins import require, skill_id


def present(path):
    return path.is_symlink() or path.exists()


def directory(path):
    require(path.resolve() == path, f"Diretório redirecionado: {path}")
    return path


def json_text(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


class Changes:
    """Desfaz as mudanças pela ordem inversa em caso de falha."""
    def __init__(self, stage):
        self.stage = stage
        self.undo = []

    def move(self, src, dest):
        directory(dest.parent).mkdir(parents=True, exist_ok=True)
        require(not present(dest), f"Destino ocupado: {dest}")
        src.rename(dest)
        self.undo.append((dest, src))

    def save(self, path):
        if present(path):
            self.move(path, self.stage / f"old-{len(self.undo)}")

    def write(self, path, data):
        new = self.stage / f"new-{len(self.undo)}"
        new.write_text(json_text(data))
        self.save(path)
        self.move(new, path)

    def link(self, path, target):
        directory(path.parent).mkdir(parents=True, exist_ok=True)
        path.symlink_to(target, target_is_directory=target.name != "AGENTS.md")
        self.undo.append((path, None))


@contextmanager
def changes(root):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        tx = Changes(Path(tmp))
        try:
            yield tx
        except BaseException:
            for path, old in reversed(tx.undo):
                if old is None:
                    path.unlink()
                else:
                    path.rename(old)
            raise


def target(path):
    if path.is_symlink():
        return Path(os.path.abspath(path.parent / path.readlink()))
    return None


def skill_link(folder, key, skill, separator):
    skill = skill_sources.short(skill)
    if key == "standalone":
        return folder / key / skill
    return folder / key / (skill_id(key, skill, separator) if separator is not None else skill)


def managed_links(groups, home):
    """Guarda só ligações locais e externas que coincidem com o manifesto."""
    root = groups.root
    receipt = directory(root / ".local/managed-links.json")
    previous = json.loads(receipt.read_bytes()) if receipt.is_file() else {}
    require(isinstance(previous, dict) and all(isinstance(v, str) for v in previous.values()),
            "Revê o registo das ligações locais.")
    folders, _ = destinations(groups.config, home, groups.config["harnesses"])
    current = {}
    for folder, separator in folders.items():
        for skill in groups.local_skills:
            path = skill_link(folder, groups.owners[skill], skill, separator)
            if target(path) == groups.folder(skill):
                current[str(path)] = str(groups.folder(skill))
    for key, source in groups.linked.items():
        path = root / "capabilities/plugins" / key / "skills"
        if target(path) == source:
            current[str(path)] = str(source)
    for raw, old in previous.items():
        if target(Path(raw)) == Path(old):
            current[raw] = old
    return receipt, previous, current


def destinations(config, home, harnesses):
    folders, rules = {}, set()
    for name in harnesses or config["active"]:
        spec = config["harnesses"].get(name)
        require(spec is not None, f"Harness desconhecido: {name}")
        for key in ("skills", "rules"):
            if key in spec:
                path = Path(spec[key])
                require(path.parts and not path.is_absolute() and ".." not in path.parts,
                        f"Caminho inválido: {path}")
                if key == "rules":
                    rules.add(home / path)
                else:
                    separator = spec.get("skillSeparator")
                    configured = folders.setdefault(home / path, separator)
                    require(separator in (None, ":", "_") and configured == separator,
                            f"Separador de skill inválido ou incompatível em {path}")
    return folders, rules


def plan(groups, config, home, harnesses=(), plugin=None, removing=False, *, deferred_rule=None):
    root = groups.root
    chosen = set(groups.items[plugin]["skills"] if plugin else groups.owners)
    entries = {s: groups.entries[s] for s in sorted(chosen - groups.local_skills)
               if plugin or groups.owners[s] not in groups.excluded}
    pending, state, moves = skill_sources.inspect(groups, entries)
    if removing:
        pending.clear()
    active, rules = destinations(config, home, harnesses or groups.active)
    known, _ = destinations(config, home, config["harnesses"])
    native = {home / spec["skills"] for spec in config["harnesses"].values()
              if spec.get("nativePlugins") and "skills" in spec}
    links, unlink, retired = {}, set(), {}
    _, previous_links, _ = managed_links(groups, home)
    if not plugin:
        for raw, old in previous_links.items():
            path = Path(raw)
            if path.parent.parent in known and groups.owners.get(Path(old).name) != path.parent.name:
                directory(path.parent)
                if target(path) == Path(old) and (Path(old).parent.parent.parent == root / "capabilities/plugins"
                        or Path(old).parent == root / "capabilities/skills"):
                    unlink.add(path)
            elif (path.name == "skills" and path.parent.parent == root / "capabilities/plugins"
                  and path.parent.name not in groups.linked and target(path) == Path(old)):
                directory(path.parent)
                unlink.add(path)
    for key, source in groups.linked.items():
        if removing or (plugin and plugin != key):
            continue
        path = root / "capabilities/plugins" / key / "skills"
        if present(path):
            current = target(path)
            require(current and (current == source or str(current) == previous_links.get(str(path))),
                    f"Preservado destino ocupado: {path}")
            if current != source or key in groups.excluded or not source.is_dir():
                unlink.add(path)
                if key not in groups.excluded and source.is_dir():
                    links[path] = source
        elif key not in groups.excluded and source.is_dir():
            links[path] = source
    if not plugin:
        for path in rules - {deferred_rule}:
            src = root / "AGENTS.md"
            require(src.is_file(), f"Falta {src}")
            if path.resolve() == src or (path.is_file() and src.read_bytes() in path.read_bytes()):
                continue
            directory(path.parent)
            require(not present(path), f"Kept existing file {path}. Merge the rules manually first.")
            links[path] = src
        # Após um pull, remove da descoberta as skills retiradas noutra máquina.
        for skill in state.keys() - groups.owners.keys():
            owner = state[skill].get("plugin")
            require(owner, f"Revê o registo antigo de {skill} antes de a retirar.")
            dest = root / "capabilities/plugins" / owner / "skills" / skill_sources.short(skill)
            retired[skill] = skill_sources.existing(root, skill, state[skill], dest)
            chosen.add(skill)
    for skill in sorted(chosen):
        old = state.get(skill, {}).get("plugin")
        previous = root / "capabilities/plugins" / old / "skills" / skill_sources.short(skill) if old else None
        src = previous if skill in retired else groups.folder(skill)
        public = not removing and skill in groups.global_skills
        for folder, separator in known.items():
            wanted = public and folder in active and (folder not in native or groups.owners[skill] == "standalone")
            if public and folder not in active and harnesses:
                continue
            key = old if skill in retired else groups.owners[skill]
            path = skill_link(folder, key, skill, separator)
            # Uma mudança de plugin ou separador só retira ligações à origem gerida.
            origins = {key: src}
            if old and old != key:
                origins[old] = previous
            for owner, source in origins.items():
                for other in (None, ":", "_"):
                    alias = skill_link(folder, owner, skill, other)
                    if alias != path and target(alias) == source:
                        directory(alias.parent)
                        unlink.add(alias)
            if not wanted and not present(path):
                continue
            directory(path.parent)
            current = target(path)
            if folder in native and not wanted and current != src and (not current or current != previous):
                continue  # Uma skill alheia nunca é uma ligação a migrar.
            if wanted and current == src:
                continue
            if current is not None:
                require((current in (src, previous) or str(current) == previous_links.get(str(path)))
                        and current != path,
                        f"Preservada ligação alheia: {path}")
                unlink.add(path)
            elif present(path):
                raise ValueError(f"Preservado destino ocupado: {path}")
            if wanted:
                links[path] = src
    resources = {} if removing else skill_sources.resource_plan(groups, plugin)
    return pending, state, moves, links, unlink, retired, resources


def archive(root):
    parent = directory(root / ".local/removed")
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=parent))


def prepare_resources(stage, changes):
    return {key: skill_sources.stage_resources(stage, key, spec)
            for key, (_, spec) in changes.items() if spec}


def apply_resources(tx, root, changes, downloads):
    state = skill_sources.resource_state(root)
    for key, (old, spec) in changes.items():
        folder = root / "capabilities/plugins" / key
        incoming = downloads.get(key, {}).get("trees", {})
        removed = old.get("trees", {}).keys() - incoming.keys()
        if removed:
            backup = archive(root)
            for name in removed:
                if present(folder / name):
                    tx.move(folder / name, backup / key / name)
        for name in incoming:
            tx.save(folder / name)
            tx.move(tx.stage / "resources" / key / name, folder / name)
        if spec:
            state[key] = downloads[key]
        else:
            del state[key]
    tx.write(root / ".local/installed-resources.json", state)


def apply_plan(tx, groups, plan, downloads, shared):
    pending, state, moves, links, unlink, retired, resources = plan
    root = groups.root
    if resources:
        apply_resources(tx, root, resources, shared)
    for path in unlink:
        tx.save(path)
    for src, dest in moves.items():
        tx.move(src, dest)
    updated = state.copy()
    if retired:
        backup = archive(root)
        for skill, src in retired.items():
            if src:
                tx.move(src, backup / skill)
            del updated[skill]
        print(f"Retired skills saved in {backup}")
    for skill in pending:
        dest = groups.folder(skill)
        tx.save(dest)
        tx.move(tx.stage / ".agents/skills" / skill, dest)
        updated[skill] = downloads[skill]
    moved = {s for s in groups.owners if moves and groups.folder(s) in moves.values()}
    for skill in pending.keys() | moved:
        updated[skill] = dict(updated[skill], plugin=groups.owners[skill])
    for path, src in links.items():
        tx.link(path, src)
    if updated != state:
        tx.write(root / ".local/installed-skills.json", updated)


def native_plan(groups, home, harnesses=()):
    import native_plugins
    return native_plugins.build(groups, home, harnesses)


def install(groups, config, home, harnesses, apply, check, plugin=None):
    root = groups.root
    args = (groups, config, home, harnesses, plugin)
    first = plan(*args)
    pending, state, moves, links, unlink, retired, resources = first
    for issue in groups.profile_issues(plugin, resources):
        print(issue, file=sys.stderr)
    receipt, old, current = managed_links(groups, home)
    refresh = any((pending, moves, retired, resources))
    native = None if refresh else native_plan(groups, home, harnesses)
    if not any((refresh, links, unlink, native)):
        print("Integrations up to date.")
        if apply and old != current and not plugin:
            with changes(root) as tx:
                tx.write(receipt, current)
        return
    require(not check, "Integrations need an update.")
    if native:
        print(f"Native plugins · {len(native.copies)} caches and {len(native.files)} files to update")
    for key, (_, spec) in resources.items():
        print(f"Resources for {key} · " + (", ".join(spec["resources"]) if spec else "archive"))
    for name, spec in pending.items():
        print(f"{spec['source']} → {groups.folder(name)}")
    for src, dest in moves.items():
        print(f"{src} → {dest}")
    for path in sorted(unlink):
        print(f"Unlink {path}")
    for name in retired:
        print(f"Archive {name}")
    for path, src in links.items():
        print(f"{path} -> {src}")
    if not apply:
        return
    with changes(root) as tx:
        downloads = skill_sources.download(tx.stage, pending, groups.private_sources) if pending else {}
        shared = prepare_resources(tx.stage, resources)
        for key in shared:
            _, issues = groups.profile_docs(key, tx.stage / "resources" / key)
            for issue in issues.values():
                print(issue, file=sys.stderr)
        require(groups.unchanged() and plan(*args) == first,
                "A instalação mudou durante a preparação. Repete a operação.")
        apply_plan(tx, groups, first, downloads, shared)
        if refresh:
            native = native_plan(groups, home, harnesses)
        native.apply(tx)
        current = managed_links(groups, home)[2]
        if plugin:
            current = {**{k: v for k, v in old.items() if Path(k) not in unlink}, **current}
        if old != current:
            tx.write(receipt, current)
    for folder in {p.parent for p in unlink if p.name != "skills"}:
        try:
            folder.rmdir()
        except OSError:
            pass  # Pode ainda conter outras skills.
    removed = {state[skill]["plugin"] for skill in retired}
    removed.update(resources)
    removed.update(p.parent.name for p in unlink if p.name == "skills" and p.parent.parent == root / "capabilities/plugins")
    for owner in removed:
        if owner not in groups.items:
            folder = root / "capabilities/plugins" / owner
            for path in (folder / "skills", folder):
                try:
                    path.rmdir()
                except FileNotFoundError:
                    continue
                except OSError:
                    break  # Mantém qualquer conteúdo local.
