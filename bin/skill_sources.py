"""Restaura skills públicas e privadas fora das pastas ativas."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

CLI = "skills@1.11.0"


def git(folder, *args, data=None, private=False):
    env = dict(PATH=os.environ["PATH"], HOME=str(folder), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    if private:
        # Só o fetch GitHub recebe o helper. O npx nunca vê a sessão do gh.
        env["GH_CONFIG_DIR"] = os.environ.get("GH_CONFIG_DIR") or str(
            Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gh")
        args = ("-c", "credential.https://github.com.helper=!gh auth git-credential", *args)
    return subprocess.run(["git", *args], cwd=folder, input=data, capture_output=True,
                          env=env, timeout=120, check=True).stdout


def blobs(folder, ids):
    ids = sorted(set(ids))
    if not ids:
        return {}
    raw = io.BytesIO(git(folder, "cat-file", "--batch", data=b"".join(k+b"\n" for k in ids)))
    result = {}
    for key in ids:
        oid, kind, size = raw.readline().split()
        if oid != key or kind != b"blob":
            raise ValueError("Objeto Git inesperado")
        result[key] = raw.read(int(size))
        if raw.read(1) != b"\n":
            raise ValueError("Objeto Git incompleto")
    return result


def object_id(kind, data):
    return hashlib.sha1(kind + b" " + str(len(data)).encode() + b"\0" + data).digest()


def tree_id(folder):
    """Calcula o ID Git sem escrever no índice ou no repositório."""
    entries = []
    for path in folder.iterdir():
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError(f"Entrada não suportada em {path}")
        name = os.fsencode(path.name)
        if path.is_dir():
            mode, digest, key = b"40000", tree_id(path), name + b"/"
        else:
            mode = b"100755" if path.stat().st_mode & 0o111 else b"100644"
            digest, key = object_id(b"blob", path.read_bytes()), name
        entries.append((key, mode + b" " + name + b"\0" + digest))
    return object_id(b"tree", b"".join(entry for _, entry in sorted(entries)))


# O formato plano mantém o lock e o recibo legíveis pelos adaptadores antigos.
# Só a segunda origem precisa de uma chave qualificada. O prefixo é reservado.
KEY = re.compile(r"[a-z0-9][a-z0-9_-]*")
SCOPED = re.compile(r"ns__([a-z0-9][a-z0-9-]*)__([a-z0-9][a-z0-9_-]*)")


def short(key):
    match = SCOPED.fullmatch(key)
    return match[2] if match else key


def namespace(key):
    match = SCOPED.fullmatch(key)
    return match[1] if match else ""


def qualified(plugin, name):
    return f"ns__{plugin}__{name}"


def new_key(entries, plugin, name):
    scoped = qualified(plugin, name)
    if scoped in entries or name.startswith("ns__") or not KEY.fullmatch(name):
        raise ValueError(f"Nome ocupado ou reservado em {plugin}: {name}")
    return scoped if name in entries else name


def locked(data, own=()):
    if not isinstance(data, dict):
        raise ValueError("Esperado skills-lock.json v2.")
    entries = data.get("skills")
    if data.get("version") != 2 or not isinstance(entries, dict):
        raise ValueError("Esperado skills-lock.json v2.")
    for name, spec in entries.items():
        if (short(name) in own or not KEY.fullmatch(name)
                or short(name).startswith("ns__")
                or not isinstance(spec, dict) or spec.get("sourceType") != "github"
                or not all(isinstance(spec.get(key), str)
                           for key in ("source", "commit", "computedHash", "skillPath"))
                or not re.fullmatch(r"[\w-]+/[\w-][\w.-]*", spec["source"])
                or not re.fullmatch(r"[0-9a-f]{40}", spec["commit"])
                or not re.fullmatch(r"[0-9a-f]{64}", spec["computedHash"])
                or not re.fullmatch(r"(?:[\w-]+/)*SKILL\.md", spec["skillPath"])):
            raise ValueError(f"Entrada inválida no skills-lock.json: {name}")
    return entries


def recorded(root):
    receipt = root / ".local/installed-skills.json"
    if receipt.resolve() != receipt:
        raise ValueError(f"Diretório ou ficheiro redirecionado: {receipt}")
    state = json.loads(receipt.read_text()) if receipt.exists() else {}
    if not isinstance(state, dict) or not all(
            KEY.fullmatch(k) and not short(k).startswith("ns__") and isinstance(v, dict)
            and (not namespace(k) or namespace(k) == v.get("plugin"))
            and re.fullmatch(r"[a-z0-9][a-z0-9-]*", v.get("plugin", ""))
            for k, v in state.items()):
        raise ValueError(f"Registo de instalação inválido: {receipt}")
    return state


def existing(root, name, record, dest):
    """Só migra diretórios reconhecidos pelo recibo anterior."""
    paths = [dest]
    if "plugin" in record:
        paths.append(root / "capabilities/plugins" / record["plugin"] / "skills" / short(name))
    found = []
    for path in dict.fromkeys(paths):
        if path.resolve() != path:
            raise ValueError(f"Diretório redirecionado: {path}")
        if path.exists():
            found.append(path)
    if len(found) > 1:
        raise ValueError(f"Duas instalações locais de {name}. Preservadas ambas.")
    if not found:
        return None
    folder = found[0]
    if not (folder / "SKILL.md").is_file() or tree_id(folder).hex() != record.get("tree"):
        raise ValueError(f"Preservada a skill local {name}. Verifica a origem e as alterações.")
    return folder


def inspect(catalog, entries):
    state = recorded(catalog.root)
    pending, moves = {}, {}
    for name, spec in entries.items():
        dest = catalog.folder(name)
        record = state.get(name, {})
        src = existing(catalog.root, name, record, dest)
        if src and src != dest:
            moves[src] = dest
        if not src or record.get("version") != spec:
            pending[name] = spec
    return pending, state, moves


def run_cli(stage, *args):
    home = stage / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_STATE_HOME=str(home / ".state"), CODEX_HOME=str(home / ".codex"),
               SKILLS_NO_CONFIG="1", DISABLE_TELEMETRY="1", GIT_TERMINAL_PROMPT="0",
               npm_config_ignore_scripts="true")
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "SKILLS_CONFIG"):
        env.pop(key, None)
    subprocess.run(["npx", "--yes", CLI, *args], cwd=stage, env=env, check=True, timeout=180)


def computed_hash(contents):
    """Formato computedHash de skills@1.11.0, comum à descoberta e ao restauro."""
    result = hashlib.sha256()
    for name, data in sorted(contents.items()):
        if b"\0" not in data:
            data = data.replace(b"\r\n", b"\n")
        result.update(name.encode()+b"\0"+str(len(data)).encode()+b"\0"+data)
    return result.hexdigest()


def download(stage, pending, private_sources=()):
    """Valida todo o lote antes de modificar a instalação."""
    public, private = {}, {}
    for name, spec in pending.items():
        if spec["source"] in private_sources:
            private.setdefault((spec["source"], spec["commit"]), {})[name] = spec
        else:
            public.setdefault(namespace(name), {})[name] = spec
    for plugin, batch in public.items():
        work = stage / ("public-" + plugin) if plugin else stage
        if plugin:
            work.mkdir()
        lock = {"version": 2, "skills": {short(k): v for k, v in batch.items()}}
        (work / "skills-lock.json").write_text(json.dumps(lock))
        run_cli(work, "install", "--frozen-lockfile", "-a", "codex")
        if plugin:
            incoming = stage / ".agents/skills"
            incoming.mkdir(parents=True, exist_ok=True)
            for key in batch:
                src = work / ".agents/skills" / short(key)
                if src.resolve() != src or incoming.resolve() != incoming:
                    raise ValueError(f"Diretório redirecionado: {key}")
                if not (src / "SKILL.md").is_file():
                    raise ValueError(f"Restauro incompleto: {key}")
                src.rename(incoming / key)
    for index, ((source, rev), skills) in enumerate(private.items()):
        repo = stage / f"private-{index}"
        repo.mkdir()
        fetch_resources(repo, source, rev, private=True)
        for name, spec in skills.items():
            parent = spec["skillPath"].rpartition("/")[0]
            tree = git(repo, "rev-parse", f"{rev}:{parent}").decode().strip()
            dest = stage / ".agents/skills" / name
            contents = extract_tree(repo, tree, dest)
            if computed_hash(contents) != spec["computedHash"]:
                raise ValueError(f"Conteúdo diferente da versão aprovada de {name}")
    incoming = stage / ".agents/skills"
    records = {}
    for name, spec in pending.items():
        src = incoming / name
        if src.resolve() != src or not (src / "SKILL.md").is_file():
            raise ValueError(f"Restauro incompleto: {name}")
        records[name] = dict(tree=tree_id(src).hex(), version=spec)
    return records


def upstream(catalog, action, selected=None):
    """Prepara apenas o ficheiro de versões para revisão."""
    root, own = catalog.root, catalog.local_skills
    lock = root / "skills-lock.json"
    original = lock.read_bytes()
    entries = locked(json.loads(original), own)
    if selected is None:
        selected = {s for s in entries.keys() & catalog.owners.keys()
                    if catalog.owners[s] not in catalog.excluded}
        if not selected:
            print("Sem skills externas para verificar nesta máquina.")
            return
    if not selected:
        raise ValueError("Não há skills externas nesta seleção.")
    shared, sources = set(), {}
    for name in sorted(selected):
        key = catalog.owners[name]
        if key in catalog.resources or entries[name]["source"] in catalog.private_sources:
            shared.add(key)
        else:
            spec = entries[name]
            sources.setdefault(spec["source"], {})[name] = spec

    # Uma origem com problemas não impede a consulta das outras.
    failures, changes = [], {}
    for source, subset in sorted(sources.items()):
        try:
            changes.update(conventional(catalog, action, subset))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failures.append(f"{source} · {error}")

    # Publica as propostas no lock uma única vez antes de gerar relatórios.
    if changes:
        data = json.loads(original)
        data["skills"].update(changes)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            candidate = Path(tmp) / lock.name
            candidate.write_text(json.dumps(data, indent=2) + "\n")
            if lock.read_bytes() != original or not catalog.unchanged():
                raise ValueError("O catálogo mudou. Preservado o ficheiro atual.")
            candidate.replace(lock)
        catalog.entries.update(changes)
        print("Revê git diff -- skills-lock.json e aplica install --apply antes de aprovar outros plugins.")

    import maintenance
    for key in sorted(shared):
        try:
            code, report = maintenance.discover(catalog, key)
            maintenance.show(code, report)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failures.append(f"{key} · {error}")
            continue
        if (report["errors"] or report["sources"][key]["warnings"]
                or (action == "check" and report["changes"])):
            failures.append(f"Revê plugins discover {key}.")
        elif report["changes"]:
            print(f"Usa plugins approve {code} para atualizar {key} em conjunto.")
    if failures:
        raise ValueError("\n".join(failures))


def conventional(catalog, action, subset):
    root, own = catalog.root, catalog.local_skills
    pending, _, moves = inspect(catalog, subset)
    if pending or moves:
        raise ValueError("Aplica primeiro as versões fixadas com install --apply.")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        candidate = stage / "skills-lock.json"
        keys = {short(k): k for k in subset}
        if len(keys) != len(subset):
            raise ValueError("Skill repetida na mesma origem.")
        candidate.write_text(json.dumps({"version": 2, "skills": {s: subset[k] for s, k in keys.items()}}))
        for name in subset:
            shutil.copytree(catalog.folder(name), stage / ".agents/skills" / short(name), symlinks=True)
        if action == "check":
            run_cli(stage, "check", "-p")
            return {}
        run_cli(stage, "update", "-p", "-y")
        proposed = locked(json.loads(candidate.read_bytes()), own)
        if (proposed.keys() != keys.keys()
                or any(proposed[s]["source"] != subset[k]["source"] for s, k in keys.items())):
            raise ValueError("A seleção de skills mudou. Preservadas as versões desta origem.")
        return {keys[s]: spec for s, spec in proposed.items() if spec != subset[keys[s]]}


def resource_trees(repo, rev, root, names):
    trees = {}
    for name in names:
        ref = f"{rev}:{root}/{name}"
        if git(repo, "cat-file", "-t", ref).strip() != b"tree":
            raise ValueError(f"Recurso inválido: {name}")
        trees[name] = git(repo, "rev-parse", ref).decode().strip()
    return trees


def fetch_resources(repo, source, rev, private=False):
    git(repo, "init", "--bare", "-q")
    git(repo, "fetch", "-q", "--depth=1", "--no-tags", f"https://github.com/{source}.git", rev, private=private)


def stage_resources(stage, key, spec):
    """Reconstrói só as árvores pedidas, sem checkout, filtros, links ou execução."""
    repo = stage / ("git-" + key)
    repo.mkdir()
    fetch_resources(repo, spec["repo"], spec["commit"], private=spec.get("private", False))
    trees = resource_trees(repo, spec["commit"], spec["root"], spec["resources"])
    for name, tree in trees.items():
        dest = stage / "resources" / key / name
        extract_tree(repo, tree, dest)
    return dict(spec=spec, trees=trees)


def extract_tree(repo, tree, dest):
    if dest.resolve() != dest:
        raise ValueError(f"Diretório redirecionado: {dest}")
    dest.mkdir(parents=True)
    files = {}
    for line in git(repo, "ls-tree", "-rz", tree).split(b"\0"):
        if not line:
            continue
        meta, raw = line.split(b"\t", 1)
        mode, kind, oid = meta.split()
        parts = raw.decode().split("/")
        if (mode not in (b"100644", b"100755") or kind != b"blob"
                or any(p.lower() in ("", ".", "..", ".git") for p in parts)):
            raise ValueError(f"Entrada não suportada em {dest.name}")
        files[dest.joinpath(*parts)] = (mode, oid)
    contents = blobs(repo, (oid for _, oid in files.values()))
    for path, (mode, oid) in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(contents[oid])
        path.chmod(int(mode, 8) & 0o777)
    if tree_id(dest).hex() != tree:
        raise ValueError(f"Conteúdo diferente da revisão fixada em {dest.name}")
    return {path.relative_to(dest).as_posix(): contents[oid] for path, (_, oid) in files.items()}


def resource_name(name):
    return isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_][\w-]*", name) and name.lower() != "skills"


def resource_state(root):
    path = root / ".local/installed-resources.json"
    if path.resolve() != path:
        raise ValueError(f"Registo redirecionado: {path}")
    state = json.loads(path.read_bytes()) if path.exists() else {}
    if not isinstance(state, dict) or not all(
            re.fullmatch(r"[a-z0-9][a-z0-9-]*", key) and isinstance(row, dict)
            and isinstance(row.get("trees"), dict) and all(resource_name(n) for n in row["trees"])
            for key, row in state.items()):
        raise ValueError(f"Registo de recursos inválido: {path}")
    return state


def resource_plan(groups, plugin=None):
    state = resource_state(groups.root)
    pending = {}
    for key in sorted({plugin} if plugin else groups.resources.keys() | state.keys()):
        if key in groups.excluded:
            continue
        old, spec = state.get(key, {}), groups.resources.get(key)
        trees = old.get("trees", {})
        wanted = set(spec["resources"]) if spec else set()
        missing = False
        for name in sorted(wanted | trees.keys()):
            path = groups.root / "capabilities/plugins" / key / name
            if path.resolve() != path or path.is_symlink():
                raise ValueError(f"Recurso redirecionado: {path}")
            if not path.exists():
                missing = missing or name in wanted
            elif not path.is_dir() or name not in trees or tree_id(path).hex() != trees[name]:
                raise ValueError(f"Preservado recurso local: {path}")
        if missing or old.get("spec") != spec or wanted != trees.keys():
            pending[key] = (old, spec)
    return pending
