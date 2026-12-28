"""Resolução comum à CLI e ao adaptador do T3."""
from pathlib import Path


def relative(name):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"Caminho inválido: {name}")
    return path


def worktree_main(cwd):
    """Reconhece worktrees Git com registo recíproco no clone principal."""
    for folder in (cwd, *cwd.parents):
        marker = folder / ".git"
        if marker.is_dir():
            break
        if not marker.is_file() or marker.is_symlink():
            continue
        pointer = marker.read_text().strip()
        if not pointer.startswith("gitdir: "):
            break
        admin = (folder / pointer[8:]).resolve()
        back = admin / "gitdir"
        if (admin.parent.name == "worktrees" and admin.parents[1].name == ".git"
                and back.is_file() and not back.is_symlink()
                and (admin / back.read_text().strip()).resolve() == marker):
            return folder, admin.parents[2] / cwd.relative_to(folder)
        break
    return None


def resolve_path(index, home, name, optional=False, cwd=None):
    if name:
        keys = set()
        for key in index:
            path = relative(key)
            keys.update([path, *path.parents])
        keys.discard(Path("."))
        target = relative(name)
        matches = [target] if target in keys else [p for p in keys if "/" not in name and p.name == name]
    else:
        cwd = cwd or Path.cwd()
        roots = {}
        for key, folders in index.items():
            for folder in folders:
                roots.setdefault(home / relative(folder), set()).add(relative(key))
        paths = (cwd, *cwd.parents)
        try:
            worktree = worktree_main(cwd)
        except (OSError, RuntimeError, ValueError):
            worktree = None  # Um marcador ilegível não invalida uma pasta registada.
        if worktree:
            folder, main = worktree
            cut = paths.index(folder) + 1
            paths = (*paths[:cut], main, *main.parents, *paths[cut:])
        matches = next((roots[p] for p in paths if p in roots), set())
    if not matches and optional:
        return None
    if not matches:
        raise ValueError("Sem contexto associado. Usa as regras globais.")
    if len(matches) > 1:
        raise ValueError("Contexto ambíguo. Indica o caminho completo.")
    (target,) = matches
    return target
