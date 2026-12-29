"""Captura e restauro do disco de trabalho na troca de VM. Contrato em docs/rc55-workspace.md.

    capture(root, dest) -> {"head", "files", "dirty", "requiresBase"}
    restore(src, root)  -> o mesmo

A captura só lê o checkout. O Git serve para ler e gravar objetos e o índice. Os ficheiros de trabalho são lidos
e escritos aqui, sem seguir ligações, para que filtros, hooks e configuração do checkout nunca corram.
"""

import contextlib
import errno
import functools
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess as sp
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

VERSION = 1
MANIFEST, PACK = "manifest.json", "objects.pack"
STAGING, MARKER = ".fleet-restore", "fleet-restore"
MAX_FILE = 256 << 20  # por ficheiro
MAX_CHANGES = 2 << 30  # alterações locais, sem compressão
MAX_HISTORY = 4 << 30  # histórico, sem compressão. Acima disto exige base
MAX_MANIFEST = 64 << 20

FILE, EXEC, LINK, GITLINK = "100644", "100755", "120000", "160000"
OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# Operações a meio e trincos. O seu estado vive só no .git e perder-se-ia.
BUSY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply",
        "sequencer", "index.lock", "HEAD.lock", MARKER)

SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"
    rb"[\s\\rn\"'+,]*(?:[A-Za-z-]+: [^\n\\]*[\s\\rn]+)*[A-Za-z0-9+/]{32}"  # só com conteúdo a seguir
    rb"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    rb"|\bgh[pousr]_[A-Za-z0-9]{36}"
    rb"|\bgithub_pat_[A-Za-z0-9_]{40}"
    rb"|\bglpat-[A-Za-z0-9_-]{20}"
    rb"|\bsk-(?:ant|proj|svcacct|admin)-[A-Za-z0-9_-]{40}"
    rb"|\bsk-[A-Za-z0-9]{32}"
    rb"|\b[sr]k_live_[A-Za-z0-9]{20}"
    rb"|\bxox[abeoprs]-[A-Za-z0-9-]{20}"
    rb"|\bAIza[A-Za-z0-9_-]{35}"
    rb"|\bnpm_[A-Za-z0-9]{36}"
    rb"|\bops_eyJ[A-Za-z0-9_-]{40}"
    rb"|\btskey-[a-z]+-[A-Za-z0-9]{8,}-[A-Za-z0-9]{16}"
    rb"|\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{20}"
    rb"|:_(?:authToken|password)\s*=\s*[A-Za-z0-9+/=_-]{16}"
    rb"|\bCPA_POOL_KEY\s*[=:]\s*[\"']?[A-Za-z0-9_-]{16}"
    rb"|\bhttps?://[^/\s:@\"']*:[^/\s@\"'${}<>]{16,}@"
)
SECRET_NAME = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?:rc)?|\.env\.(?!(?:.*\.)?(?:example|sample|template|dist|defaults)$)[^/]*"
    r"|\.netrc|\.git-credentials|\.pgpass|\.pypirc|\.credentials\.json|credentials\.json"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?"
    r"|[^/]*\.(?:key|p12|pfx|jks|keystore|kdbx)"
    r"|(?:\.ssh|\.gnupg)/.*"
    r"|\.aws/(?:credentials|config)|\.docker/config\.json|\.kube/config|gh/hosts\.yml"
    r"|\.codex/auth\.json|\.claude/settings\.local\.json"
    r")$", re.I)

# Carateres que o HFS+ ignora nos nomes: ".g‌it" seria ".git".
INVISIBLE = dict.fromkeys([*range(0x200C, 0x2010), *range(0x202A, 0x202F), *range(0x206A, 0x2070), 0xFEFF])


class WorkspaceError(RuntimeError):
    """`code` é estável. A mensagem pode indicar caminhos, nunca conteúdo."""

    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code = code


def _public(function):
    """Converte falhas do sistema, para que quem chama só trate WorkspaceError."""
    @functools.wraps(function)
    def call(*args):
        try:
            return function(*args)
        except ValueError as error:
            raise WorkspaceError("invalid_data", type(error).__name__) from error
        except OSError as error:
            raise WorkspaceError("io_error", f"{os.strerror(error.errno or 0)} em {error.filename!r}") from error
    return call


# --- Git -------------------------------------------------------------------------------------------------------

class Git:
    def __init__(self, root, gitdir, objects=None):
        self.root, self.dir = root, gitdir
        # Nada do ambiente passa: sem credenciais, sem GIT_*, sem configuração do sistema ou do utilizador.
        self.env = {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": "/nonexistent", "LC_ALL": "C",
            "GIT_DIR": str(gitdir), "GIT_WORK_TREE": str(root),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
            "GIT_COMMITTER_NAME": "fleet", "GIT_COMMITTER_EMAIL": "fleet@localhost",
        }
        if objects:
            quoted = str(objects).replace("\\", "\\\\").replace('"', '\\"')
            self.env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = f'"{quoted}"'
        self.options = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                        "-c", "core.untrackedCache=false", "-c", "protocol.allow=never",
                        "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true",
                        "-c", "gc.auto=0", "-c", "maintenance.auto=false"]

    def popen(self, *args, **kwargs):
        return sp.Popen(["git", *self.options, *args], cwd=self.root, env=self.env, umask=0o077,
                        stderr=sp.DEVNULL, **kwargs)

    def run(self, *args, data=b"", ok=(0,), stdin=None, stdout=sp.PIPE):
        source = {"stdin": stdin} if stdin else {"stdin": sp.PIPE}
        with self.popen(*args, stdout=stdout, **source) as process:
            out, _ = process.communicate(None if stdin else data)
        if process.returncode not in ok:
            raise WorkspaceError("git_failed", f"git {args[0]} terminou com {process.returncode}")
        return out or b""

    def text(self, *args, **kwargs):
        return os.fsdecode(self.run(*args, **kwargs)).rstrip("\n")

    def names(self, *args, **kwargs):
        return [os.fsdecode(item) for item in self.run(*args, **kwargs).split(b"\0") if item]

    @contextlib.contextmanager
    def reader(self):
        """Dá uma função oid -> (tipo, bytes), servida por um único processo."""
        with self.popen("cat-file", "--batch", stdin=sp.PIPE, stdout=sp.PIPE) as process:
            def read(oid):
                process.stdin.write(oid.encode() + b"\n")
                process.stdin.flush()
                header = process.stdout.readline().split()
                if len(header) != 3 or header[0].decode() != oid:
                    raise WorkspaceError("missing_object", f"objeto {oid} em falta")
                size = int(header[2])
                if size > MAX_FILE:
                    raise WorkspaceError("too_large", f"objeto {oid} acima de {MAX_FILE} bytes")
                data = process.stdout.read(size)
                if len(data) != size or process.stdout.read(1) != b"\n":
                    raise WorkspaceError("git_failed", "leitura de objetos interrompida")
                return header[1].decode(), data
            try:
                yield read
            finally:
                process.kill()


def _excludes(git):
    """O ficheiro global de exclusões do utilizador também decide o que é ignorado."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    found = sp.run(["git", "config", "--type=path", "--get", "core.excludesFile"], cwd=git.root, env=env,
                   stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
    if found.returncode == 0:
        return os.fsdecode(found.stdout).rstrip("\n")
    if found.returncode != 1:
        raise WorkspaceError("git_failed", "não foi possível ler core.excludesFile")
    base = env.get("XDG_CONFIG_HOME") or os.path.join(env.get("HOME", "/nonexistent"), ".config")
    return os.path.join(base, "git", "ignore")


# --- Ficheiros sem seguir ligações -----------------------------------------------------------------------------

def _folder(path, private=False):
    """Confirma uma pasta real do próprio utilizador e devolve o caminho canónico."""
    path = Path(path).absolute()
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise WorkspaceError("unsafe_folder", f"{str(path)!r} não é uma pasta real")
    if info.st_uid != os.geteuid():
        raise WorkspaceError("unsafe_folder", f"{str(path)!r} pertence a outro utilizador")
    if private and info.st_mode & 0o077:
        raise WorkspaceError("unsafe_folder", f"{str(path)!r} tem de ter permissões 0700")
    return path.resolve()


def _apart(one, other):
    if one == other or one in other.parents or other in one.parents:
        raise WorkspaceError("unsafe_folder", "a cópia e o checkout não podem conter-se um ao outro")


def _gitdir(root):
    path = root / ".git"
    try:
        real = stat.S_ISDIR(path.lstat().st_mode)
    except FileNotFoundError:
        raise WorkspaceError("not_a_checkout", "falta a pasta .git") from None
    if not real or (path / "commondir").exists():
        raise WorkspaceError("not_a_checkout", "é preciso um clone próprio, não um worktree ligado")
    return path


def _path(path):
    """Recusa tudo o que possa sair da raiz ou tocar no .git, também em HFS+ e NTFS."""
    for part in path.split("/"):
        plain = part.translate(INVISIBLE).casefold().split(":")[0].rstrip(" .")
        if part in ("", ".", "..") or plain in (".git", "git~1") or "\0" in part:
            raise WorkspaceError("unsafe_path", f"caminho recusado: {path!r}")
    if path.split("/")[0].casefold() == STAGING:
        raise WorkspaceError("unsafe_path", f"nome reservado: {path!r}")
    return path


def _target(path, target):
    """Só ligações relativas para dentro da raiz. `..` só no início, para o cálculo textual ser exato."""
    parts = target.split("/")
    up = 0
    while up < len(parts) and parts[up] == "..":
        up += 1
    rest = [part for part in parts[up:] if part not in ("", ".")]
    if target.startswith("/") or not target or up > path.count("/") or ".." in rest:
        raise WorkspaceError("unsafe_link", f"a ligação {path!r} sai da raiz")
    if rest:
        _path("/".join(rest))


@contextlib.contextmanager
def _parent(root, path, create=None):
    """Abre a pasta que contém `path`, componente a componente. `create` recebe as pastas criadas."""
    *folders, name = path.split("/")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(root, flags)
    try:
        for depth, folder in enumerate(folders, 1):
            if create is not None:
                try:
                    os.mkdir(folder, 0o700, dir_fd=fd)
                    create.append("/".join(folders[:depth]))
                except FileExistsError:
                    pass
            inner = os.open(folder, flags, dir_fd=fd)
            os.close(fd)
            fd = inner
        yield fd, name
    finally:
        os.close(fd)


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _read(root, path):
    """Devolve (modo Git, bytes, marca) ou None se não houver ficheiro nesse caminho."""
    try:
        with _parent(root, path) as (fd, name):
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(before.st_mode):
                return None
            if stat.S_ISLNK(before.st_mode):
                mode, data = LINK, os.fsencode(os.readlink(name, dir_fd=fd))
                after = os.stat(name, dir_fd=fd, follow_symlinks=False)
            elif stat.S_ISREG(before.st_mode):
                if before.st_size > MAX_FILE:
                    raise WorkspaceError("too_large", f"{path!r} acima de {MAX_FILE} bytes")
                mode = EXEC if before.st_mode & 0o100 else FILE
                handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
                with open(handle, "rb") as file:
                    data = file.read(MAX_FILE + 1)
                    after = os.fstat(file.fileno())
            else:
                raise WorkspaceError("special_file", f"{path!r} é um ficheiro especial")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        if error.errno == errno.ELOOP:  # uma pasta do caminho passou a ligação: o ficheiro já não existe aí
            return None
        raise
    if _stamp(before) != _stamp(after) or len(data) != before.st_size:
        raise WorkspaceError("changed", f"{path!r} mudou durante a leitura")
    return mode, data, _stamp(before)


def _write(root, path, mode, data, files, folders):
    with _parent(root, path, folders) as (fd, name):
        if mode == LINK:
            _target(path, os.fsdecode(data))
            os.symlink(data, os.fsencode(name), dir_fd=fd)
            files.append(path)
            return
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        handle = os.open(name, flags, 0o700 if mode == EXEC else 0o600, dir_fd=fd)
        files.append(path)
        with open(handle, "wb") as file:
            file.write(data)


def _remove(root, path):
    """Apaga o ficheiro e as pastas que ficarem vazias, como o Git."""
    with _parent(root, path) as (fd, name):
        os.unlink(name, dir_fd=fd)
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        try:
            with _parent(root, path) as (fd, name):
                os.rmdir(name, dir_fd=fd)
        except OSError:
            return


# --- Estado do checkout ----------------------------------------------------------------------------------------

@dataclass
class State:
    format: str
    head: str
    branch: str | None
    tree: dict  # HEAD: caminho -> (modo, oid)
    index: dict  # índice, sem as entradas `add -N`
    work: dict  # disco, sem ficheiros ignorados
    intent: list  # `git add -N`
    stamps: dict  # deteta alterações desfeitas entre as duas leituras


def _hash(name, data):
    digest = hashlib.new(name, b"blob %d\0" % len(data), usedforsecurity=False)
    digest.update(data)
    return digest.hexdigest()


def _tree(git, head):
    tree = {}
    for item in git.names("ls-tree", "-r", "-z", "--full-tree", head):
        meta, path = item.split("\t", 1)
        mode, _, oid = meta.split()
        tree[_path(path)] = (_mode(path, mode), oid)
    return tree


def _mode(path, mode):
    if mode == GITLINK:
        raise WorkspaceError("submodule", f"o submódulo {path!r} não é suportado")
    if mode == "100664":  # forma antiga, equivalente
        return FILE
    if mode not in (FILE, EXEC, LINK):
        raise WorkspaceError("unsafe_path", f"modo {mode} desconhecido em {path!r}")
    return mode


def _staged(git, tree):
    """Índice completo a partir das diferenças face ao HEAD. Não lê o disco nem corre filtros."""
    index = dict(tree)
    parts = git.names("diff-index", "--cached", "--raw", "--ita-invisible-in-index", "--no-renames",
                      "--no-abbrev", "-z", "HEAD")
    for meta, path in zip(parts[::2], parts[1::2], strict=True):
        _, mode, _, oid, status = meta[1:].split()
        if status == "D":
            del index[path]
        else:
            index[_path(path)] = (_mode(path, mode), oid)
    return index


def _state(git):
    for name in BUSY:
        if os.path.lexists(git.dir / name):
            raise WorkspaceError("operation_in_progress", f"existe .git/{name}. Conclui ou aborta a operação")
    try:
        head = git.text("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    except WorkspaceError:
        raise WorkspaceError("no_commit", "o checkout ainda não tem um commit em HEAD") from None
    branch = git.text("symbolic-ref", "--quiet", "HEAD", ok=(0, 1)) or None
    if branch and not branch.startswith("refs/heads/"):
        raise WorkspaceError("not_a_checkout", "HEAD aponta para fora de refs/heads")
    form = git.text("rev-parse", "--show-object-format")
    tree = _tree(git, head)

    tracked = set()
    for item in git.names("ls-files", "--stage", "-v", "-z"):
        meta, path = item.split("\t", 1)
        tag, mode, _, stage = meta.split()
        if stage != "0":
            raise WorkspaceError("conflict", f"{path!r} tem um conflito por resolver")
        if tag != "H":
            raise WorkspaceError("hidden_entry", f"{path!r} usa skip-worktree ou assume-unchanged")
        _mode(path, mode)
        tracked.add(_path(path))
    index = _staged(git, tree)

    ignore = ("-c", "core.excludesFile=" + _excludes(git))
    options, git.options = git.options, [*git.options, *ignore]
    try:
        new = git.names("ls-files", "--others", "--exclude-standard", "-z")
        ignored = set(git.names("ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"))
        for path in new:
            if path.endswith("/"):
                raise WorkspaceError("nested_repository", f"{path!r} é outro repositório Git")
        # O Git omite em silêncio ficheiros especiais e pastas ilegíveis. Esta volta não deixa nada por explicar.
        known = tracked.union(new, ignored)
        rest = [path for path in _walk(git.root, ignored) if path not in known]
        if rest:
            excused = set(git.names("check-ignore", "-z", "--stdin", ok=(0, 1),
                                    data=b"".join(b"./" + os.fsencode(path) + b"\0" for path in rest)))
            for path in rest:
                if "./" + path not in excused:
                    raise WorkspaceError("special_file", f"{path!r} é especial ou apareceu durante a leitura")
    finally:
        git.options = options

    work, stamps = {}, {".git/index": _stamp((git.dir / "index").lstat()) if (git.dir / "index").exists() else None}
    for path in sorted(tracked.union(new)):
        found = _read(git.root, _path(path))
        if not found:
            if path not in tracked:
                raise WorkspaceError("changed", f"{path!r} desapareceu durante a leitura")
            continue
        mode, data, stamps[path] = found
        if mode == LINK:
            _target(path, os.fsdecode(data))
        work[path] = mode, _hash(form, data)
    return State(form, head, branch, tree, index, work, sorted(tracked - index.keys() & work.keys()), stamps)


def _walk(root, ignored):
    """Todos os caminhos que não são pastas, fora das pastas ignoradas."""
    stack = [""]
    while stack:
        prefix = stack.pop()
        with os.scandir(os.path.join(root, prefix)) as entries:
            for entry in entries:
                path = prefix + entry.name
                if path == ".git":
                    continue
                if entry.name == ".git":
                    raise WorkspaceError("nested_repository", f"{prefix!r} é outro repositório Git")
                if not entry.is_dir(follow_symlinks=False):
                    yield path
                elif path + "/" not in ignored:
                    stack.append(path + "/")


def _delta(old, new):
    return [[path, *new.get(path, (None, None))]
            for path in sorted(old.keys() | new.keys()) if old.get(path) != new.get(path)]


def _apply(old, delta):
    new = dict(old)
    for path, mode, oid in delta:
        if mode:
            new[path] = mode, oid
        elif new.pop(path, None) is None:
            raise WorkspaceError("invalid_copy", f"{path!r} apagado sem existir na base")
    return new


def _summary(manifest):
    paths = {path for path, *_ in manifest["index"] + manifest["worktree"]}
    return {"head": manifest["head"], "files": len(paths), "dirty": bool(paths),
            "requiresBase": manifest["requiresBase"]}


# --- Captura ---------------------------------------------------------------------------------------------------

def _history(git, head, partial):
    """Devolve (objetos, motivo). Com motivo, o histórico não pode ser copiado e o destino precisa de uma base."""
    if partial:
        return [], "partial_clone"
    oids, total = [], 0
    with git.reader() as read:
        for line in git.run("rev-list", "--objects", head).split(b"\n")[:-1]:
            oid, _, path = line.partition(b" ")
            oid = oid.decode()
            if SECRET_NAME.search(os.fsdecode(path)):
                return [], "history_secret"
            try:
                kind, data = read(oid)
            except WorkspaceError as error:
                if error.code == "too_large":
                    return [], "history_size"
                raise
            total += len(data)
            if total > MAX_HISTORY:
                return [], "history_size"
            if kind != "tree" and SECRET.search(data):
                return [], "history_secret"
            oids.append(oid)
    return oids, None


def _shallow(git):
    try:
        return sorted((git.dir / "shallow").read_text("ascii").split())
    except FileNotFoundError:
        return []


def _changes(git, state, objects):
    """Guarda em `objects` os conteúdos alterados que o HEAD não tem. Recusa segredos em vez de os omitir."""
    base = {oid for _, oid in state.tree.values()}
    saved, total = set(), 0

    def save(path, data, oid):
        nonlocal total
        if SECRET.search(data):
            raise WorkspaceError("secret", f"{path!r} contém uma credencial")
        total += len(data)
        if total > MAX_CHANGES:
            raise WorkspaceError("too_large", f"alterações locais acima de {MAX_CHANGES} bytes")
        folder = objects / oid[:2]
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / oid[2:]).write_bytes(zlib.compress(b"blob %d\0" % len(data) + data, 1))
        saved.add(oid)

    staged, work = _delta(state.tree, state.index), _delta(state.index, state.work)
    for path, mode, _ in staged + work:
        if mode and SECRET_NAME.search(path):
            raise WorkspaceError("secret", f"{path!r} tem nome de credencial. Ignora-o no Git ou retira-o")
    with git.reader() as read:
        for path, mode, oid in staged:
            if mode and oid not in base | saved:
                save(path, read(oid)[1], oid)
    for path, mode, oid in work:
        if mode and oid not in base | saved:
            found = _read(git.root, path)
            if not found or (found[0], _hash(state.format, found[1])) != (mode, oid):
                raise WorkspaceError("changed", f"{path!r} mudou durante a captura")
            save(path, found[1], oid)
    return saved


def _others(git):
    """Trabalho confirmado que a cópia do HEAD não levaria."""
    if git.run("for-each-ref", "refs/stash"):
        raise WorkspaceError("unsaved_refs", "existe um stash. Aplica-o ou elimina-o")
    if git.run("rev-list", "--max-count=1", "--branches", "--not", "HEAD", "--remotes"):
        raise WorkspaceError("unsaved_refs", "outra branch local tem commits que não estão em HEAD nem num remote")


def _seal(manifest):
    body = {key: value for key, value in manifest.items() if key != "seal"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _digest(path):
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _sync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@_public
def capture(root, dest):
    """Copia para `dest` (vazia, 0700) a revisão e as alterações locais de `root`. Em caso de erro esvazia-a."""
    root, dest = _folder(root), _folder(dest, private=True)
    _apart(root, dest)
    if os.listdir(dest):
        raise WorkspaceError("occupied", "a pasta da cópia não está vazia")
    try:
        return _capture(root, dest)
    except BaseException:
        shutil.rmtree(dest / "tmp", ignore_errors=True)
        for name in (MANIFEST, PACK):
            (dest / name).unlink(missing_ok=True)
        raise


def _capture(root, dest):
    objects = dest / "tmp"
    objects.mkdir(mode=0o700)
    git = Git(root, _gitdir(root), objects)
    state = _state(git)
    _others(git)
    changes = _changes(git, state, objects)
    partial = git.text("config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$", ok=(0, 1))
    shallow = _shallow(git)
    history, reason = _history(git, state.head, partial)
    history = set(history)
    packed = sorted(changes | history)
    pack = dest / PACK
    with open(pack, "xb") as file:
        os.fchmod(file.fileno(), 0o600)
        # Uma só thread: duas capturas do mesmo estado têm de dar os mesmos bytes, para quem as compara.
        git.run("pack-objects", "--stdout", "-q", "--threads=1", stdout=file,
                data="".join(oid + "\n" for oid in packed).encode())
        os.fsync(file.fileno())
    # Prova já, com a origem viva, que o pacote se lê sozinho.
    if packed:
        git.run("index-pack", "-o", str(objects / "check.idx"), str(pack), stdout=sp.DEVNULL)

    manifest = {
        "version": VERSION, "objectFormat": state.format, "head": state.head, "branch": state.branch,
        "shallow": [] if reason else [oid for oid in shallow if oid in history],
        "requiresBase": bool(reason), "baseReason": reason,
        "index": _delta(state.tree, state.index), "worktree": _delta(state.index, state.work),
        "intentToAdd": state.intent,
        "pack": {"sha256": _digest(pack), "size": pack.stat().st_size, "objects": len(packed)},
    }
    manifest["seal"] = _seal(manifest)
    data = json.dumps(manifest, sort_keys=True).encode()
    if len(data) > MAX_MANIFEST:
        raise WorkspaceError("too_large", "demasiados ficheiros alterados")
    _others(git)
    if _state(git) != state or _shallow(git) != shallow:
        raise WorkspaceError("changed", "o checkout mudou durante a captura. Para o agente e repete")

    shutil.rmtree(objects)
    with open(dest / MANIFEST, "xb") as file:
        os.fchmod(file.fileno(), 0o600)
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    _sync(dest)
    return _summary(manifest)


# --- Restauro --------------------------------------------------------------------------------------------------

def _load(src):
    """Lê e valida o manifesto como dados hostis. Só devolve formas conhecidas."""
    def need(condition, detail):
        if not condition:
            raise WorkspaceError("invalid_copy", detail)

    need(sorted(os.listdir(src)) == [MANIFEST, PACK], "a cópia tem ficheiros a mais ou a menos")
    for name in (MANIFEST, PACK):
        need(stat.S_ISREG((src / name).lstat().st_mode), f"{name} não é um ficheiro regular")
    need((src / MANIFEST).lstat().st_size <= MAX_MANIFEST, "manifesto demasiado grande")
    try:
        manifest = json.loads((src / MANIFEST).read_bytes())
    except (ValueError, RecursionError):
        need(False, "manifesto ilegível")
    keys = {"version", "objectFormat", "head", "branch", "shallow", "requiresBase", "baseReason", "index",
            "worktree", "intentToAdd", "pack", "seal"}
    need(isinstance(manifest, dict) and manifest.get("version") == VERSION, "versão desconhecida")
    need(manifest.keys() == keys and manifest["seal"] == _seal(manifest), "manifesto alterado")

    size = {"sha1": 40, "sha256": 64}.get(str(manifest["objectFormat"]))
    oid = lambda value: isinstance(value, str) and len(value) == size and bool(OID.fullmatch(value))
    need(oid(manifest["head"]), "HEAD inválido")
    branch = manifest["branch"]
    need(branch is None or isinstance(branch, str) and branch.startswith("refs/heads/"), "branch inválida")
    need(isinstance(manifest["requiresBase"], bool), "requiresBase inválido")
    for name in ("shallow", "index", "worktree", "intentToAdd"):
        need(isinstance(manifest[name], list), f"{name} inválido")
    need(all(oid(item) for item in manifest["shallow"]), "shallow inválido")
    for name in ("index", "worktree"):
        for item in manifest[name]:
            need(isinstance(item, list) and len(item) == 3 and isinstance(item[0], str), f"{name} inválido")
            need(item[1:] == [None, None] or item[1] in (FILE, EXEC, LINK) and oid(item[2]), f"{name} inválido")
            _path(item[0])
        need(len({item[0] for item in manifest[name]}) == len(manifest[name]), f"{name} repetido")
    need(all(isinstance(path, str) for path in manifest["intentToAdd"]), "intentToAdd inválido")
    need(isinstance(manifest["pack"], dict) and _digest(src / PACK) == manifest["pack"].get("sha256"),
         "objects.pack alterado")
    return manifest


def _objects(git, src, manifest):
    if manifest["pack"].get("objects"):
        with open(src / PACK, "rb") as file:
            git.run("index-pack", "--stdin", stdin=file)


def _plan(git, manifest):
    """Calcula índice e disco finais e confirma que todos os conteúdos existem, antes de escrever ficheiros."""
    tree = _tree(git, manifest["head"])
    index = _apply(tree, manifest["index"])
    work = _apply(index, manifest["worktree"])
    if not set(manifest["intentToAdd"]) <= work.keys() - index.keys():
        raise WorkspaceError("invalid_copy", "intentToAdd não corresponde aos ficheiros")
    wanted = sorted({oid for _, oid in [*index.values(), *work.values()]})
    found = git.text("cat-file", "--batch-check=%(objecttype)", data="".join(o + "\n" for o in wanted).encode())
    if found.split("\n") != ["blob"] * len(wanted) and wanted:
        raise WorkspaceError("missing_object", "faltam conteúdos na cópia ou na base")
    return tree, index, work


def _finish(git, manifest, tree, index):
    """Grava índice e HEAD e confirma o resultado."""
    lines = [f"0 {'0' * len(manifest['head'])}\t{path}\0" for path, mode, _ in manifest["index"] if not mode]
    entries = index if git.dir.name == STAGING else {p: index[p] for p, mode, _ in manifest["index"] if mode}
    lines += [f"{mode} {oid}\t{path}\0" for path, (mode, oid) in entries.items()]
    git.run("update-index", "-z", "--index-info", data=os.fsencode("".join(lines)))
    if manifest["intentToAdd"]:
        git.run("--literal-pathspecs", "add", "--intent-to-add", "--force", "--pathspec-from-file=-",
                "--pathspec-file-nul", data=os.fsencode("\0".join(manifest["intentToAdd"])))
    if manifest["branch"]:
        git.run("update-ref", manifest["branch"], manifest["head"])
        git.run("symbolic-ref", "HEAD", manifest["branch"])
    else:
        git.run("update-ref", "--no-deref", "HEAD", manifest["head"])
    if _staged(git, tree) != index:
        raise WorkspaceError("verify_failed", "o índice restaurado não corresponde à cópia")


def _place(git, form, work, paths, files, folders):
    """Escreve e relê `paths`. As ligações vão no fim, para nenhuma escrita as poder encontrar."""
    with git.reader() as read:
        for path in sorted(paths, key=lambda path: (work[path][0] == LINK, path)):
            mode, oid = work[path]
            _write(git.root, path, mode, read(oid)[1], files, folders)
    for path in paths:
        found = _read(git.root, path)
        if not found or (found[0], _hash(form, found[1])) != work[path]:
            raise WorkspaceError("verify_failed", f"{path!r} não corresponde à cópia")


@_public
def restore(src, root):
    """Restaura `src` em `root`: vazia ou, com requiresBase, um clone limpo no mesmo HEAD."""
    src, root = _folder(src, private=True), _folder(root)
    _apart(src, root)
    manifest = _load(src)
    if manifest["requiresBase"]:
        _onto_base(src, root, manifest)
    else:
        _onto_empty(src, root, manifest)
    return _summary(manifest)


def _check_branch(git, manifest):
    if manifest["branch"]:
        try:
            git.run("check-ref-format", manifest["branch"])
        except WorkspaceError:
            raise WorkspaceError("invalid_copy", "branch inválida") from None


def _onto_empty(src, root, manifest):
    if os.listdir(root):
        raise WorkspaceError("occupied", "a pasta de destino não está vazia")
    # Só passa a .git no fim: um restauro interrompido nunca parece um checkout válido.
    staging = root / STAGING
    staging.mkdir(mode=0o700)
    files, folders = [], []
    try:
        git = Git(root, staging)
        _check_branch(git, manifest)
        setup = Git(root, staging)
        del setup.env["GIT_DIR"], setup.env["GIT_WORK_TREE"]
        setup.run("init", "--quiet", "--bare", "--template=", "--initial-branch=main",
                  "--object-format=" + manifest["objectFormat"], str(staging))
        for key, value in (("core.bare", "false"), ("core.logAllRefUpdates", "true")):
            git.run("config", key, value)
        _objects(git, src, manifest)
        if manifest["shallow"]:
            (staging / "shallow").write_text("".join(oid + "\n" for oid in manifest["shallow"]), "ascii")
        git.run("rev-list", "--objects", "--quiet", manifest["head"])
        tree, index, work = _plan(git, manifest)
        _place(git, manifest["objectFormat"], work, work.keys(), files, folders)
        _finish(git, manifest, tree, index)
        git.run("update-index", "-q", "--refresh", ok=(0, 1))
        os.rename(staging, root / ".git")
    except BaseException:
        # Retira só o que este restauro criou.
        for path in reversed(files):
            with contextlib.suppress(OSError):
                with _parent(root, path) as (fd, name):
                    os.unlink(name, dir_fd=fd)
        for path in reversed(folders):
            with contextlib.suppress(OSError):
                with _parent(root, path) as (fd, name):
                    os.rmdir(name, dir_fd=fd)
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _onto_base(src, root, manifest):
    if not os.listdir(root):
        raise WorkspaceError("base_required", f"instala primeiro um clone limpo em {manifest['head']}")
    git = Git(root, _gitdir(root))
    _check_branch(git, manifest)
    state = _state(git)
    if (state.format, state.head) != (manifest["objectFormat"], manifest["head"]):
        raise WorkspaceError("base_mismatch", f"a base está em {state.head} e a cópia pede {manifest['head']}")
    final = {path: (mode, oid) for path, mode, oid in manifest["worktree"]}
    # Uma conversão de fins de linha deixa o mesmo ficheiro diferente do HEAD nos dois lados. É a única exceção.
    ready = {path for path, mode, oid in _delta(state.index, state.work) if mode and final.get(path) == (mode, oid)}
    if state.index != state.tree or state.intent or len(ready) != len(_delta(state.index, state.work)):
        raise WorkspaceError("occupied", "a base tem alterações locais")
    if manifest["branch"]:
        now = git.text("rev-parse", "--verify", "--quiet", manifest["branch"], ok=(0, 1))
        if now not in ("", manifest["head"]):
            raise WorkspaceError("base_mismatch", "a base já tem essa branch noutro commit")

    marker = git.dir / MARKER
    marker.mkdir(mode=0o700)
    started = False
    try:
        _objects(git, src, manifest)
        tree, index, work = _plan(git, manifest)
        changed = {path for path in tree.keys() | work.keys() if tree.get(path) != work.get(path)} - ready
        parents = {str(parent) for path in tree for parent in PurePosixPath(path).parents}
        for path in changed - tree.keys():
            if path not in parents and os.path.lexists(root / path):
                raise WorkspaceError("occupied", f"{path!r} já existe na base como ficheiro ignorado")
        started = True
        for path in sorted(changed & tree.keys()):
            _remove(root, path)
        _place(git, state.format, work, changed & work.keys(), [], [])
        _finish(git, manifest, tree, index)
        marker.rmdir()
    except BaseException as error:
        if not started:
            marker.rmdir()
            raise
        # A marca fica: a base está a meio e tanto a captura como um novo restauro a recusam.
        raise WorkspaceError("base_spoiled", f"base a meio do restauro. Descarta-a e usa outra ({error})") from error
