"""Adaptador Fleet para trabalho de computação numa máquina local ou por SSH com chave fixada.

Lê uma linha JSON em stdin e escreve um único documento JSON em stdout. A confiança vem
apenas da política privada do operador: destino, chave do anfitrião, pasta aprovada,
vagas, limites e comandos autorizados. O pedido nunca acrescenta destinos, chaves,
variáveis de ambiente ou uma shell. O adaptador não repete um efeito incerto.

Um pedido `project-v1` leva ao destino uma revisão Git aprovada e recolhe para este
computador o resultado confirmado contra essa revisão.
"""

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import agent

VERSION = 1
HERE = Path(__file__).resolve().parent
AGENT = HERE / "agent.py"
MARK = "fleet-compute-agent=1 "
MAX_REQUEST = 128 * 1024
MAX_CONFIG = 256 * 1024
MAX_ARGV = 256
MAX_ARG = 4096
MAX_ARGV_BYTES = 64 * 1024

ACTIONS = ("submit", "status", "logs", "collect", "discard", "revoke-project")
REQUEST_KEYS = {"version", "action", "requestId", "name", "generation", "environmentId",
                "externalId", "bootId", "argv", "receiptId", "lossSha256", "projectSource", "projectRevocation"}
STATUSES = ("running", "succeeded", "failed", "uncertain", "blocked")
ENTRY_KEYS = {"provider", "target", "hostKey", "sshPort", "identityFile", "hostname",
              "identity", "hostId", "t3Base", "environmentId", "externalId", "workdir", "slots",
              "maxSeconds", "logBytes", "logReplyBytes", "keepLogs", "maxJobs", "argv", "commands",
              "projects", "resultsDir", "sourceBytes", "resultBytes", "keepResults", "revokeProjects"}
PROJECT_KEYS = {"source", "revision", "sha256", "commands", "toolPath"}
COMMAND_KEYS = {"argv", "artifacts", "changes"}
# chave -> (mínimo, máximo, omissão)
LIMITS = {
    "slots": (1, 64, None),
    "maxSeconds": (1, 7 * 86400, 3600),
    "logBytes": (8192, 64 * 1024 * 1024, 1024 * 1024),
    "logReplyBytes": (1024, 1024 * 1024, 64 * 1024),
    "keepLogs": (1, 10000, 100),
    "maxJobs": (1, 100000, 10000),
    "sourceBytes": (1024, 32 * 1024 * 1024, 8 * 1024 * 1024),
    "resultBytes": (1024, 32 * 1024 * 1024, 8 * 1024 * 1024),
    "keepResults": (1, 1000, 20),
}
MAX_SOURCE_FILES = 20000
# Abaixo dos 90 s que o gestor Go dá a cada chamada ao adaptador.
BULK_SECONDS = 75
# Em modo `operator`, o argv não pode ser um interpretador de comandos nem mudar de utilizador.
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish", "csh", "tcsh", "busybox",
          "env", "sudo", "su", "doas", "ssh", "nohup", "setsid", "xargs", "eval", "exec"}

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
HOST_ID = re.compile(r"h1-[0-9a-f]{32}")
# Tipo de identidade -> (externalId, bootId), iguais aos dos adaptadores host, Anthropic e OpenAI.
KINDS = {
    "host": (HOST_ID, re.compile(r"b1-[0-9a-f]{32}")),
    "anthropic": (re.compile(r"ant-[0-9a-f]{32}"), re.compile(UUID)),
    "openai": (re.compile(UUID), re.compile(r"[0-9a-f]{64}")),
}
EXTERNAL = re.compile("|".join(k[0].pattern for k in KINDS.values()))
BOOT = re.compile("|".join(k[1].pattern for k in KINDS.values()))
REASON = re.compile(r"[a-z][a-z0-9_]{0,63}")
SHA256 = re.compile(r"[0-9a-f]{64}")
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
TARGET = re.compile(r"(?:[a-z_][a-z0-9_.-]{0,31}@)?[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
HOST_KEY = re.compile(
    r"(ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa|"
    r"sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,2}"
)

SSH_HOST_KEY = ("Host key verification failed", "REMOTE HOST IDENTIFICATION HAS CHANGED",
                "No matching host key", "no matching host key type")
SSH_AUTH = ("Permission denied", "Too many authentication failures")
SSH_CONNECT = ("Connection refused", "Connection timed out", "Could not resolve hostname",
               "No route to host", "Network is unreachable", "Operation timed out",
               "Name or service not known", "nodename nor servname")
# Lê o agente pelo comprimento indicado e entrega o resto de stdin à operação.
BOOTSTRAP = ("import sys;b=sys.stdin.buffer;n=int(b.readline());"
             "exec(compile(b.read(n),'fleet-compute-agent','exec'))")
EXIT = {"running": 0, "succeeded": 0, "failed": 4, "blocked": 3, "uncertain": 5}
# Fins comprovados do trabalho. Saem com código 0, porque o adaptador respondeu com certeza.
LOSS_REASON = {"operator_resolved": "supervisor_lost", "revoked": "revoked", "expired": "expired"}
JOB_FAILURES = {"exit_nonzero", "signaled", "time_limit", "spawn_failed", *LOSS_REASON,
                "artifact_missing", "result_too_large", "result_unsupported", "result_sensitive",
                "result_unreadable", "result_error"}


class Stop(Exception):
    """Resposta final antecipada. A razão é curta e nunca contém dados do destino."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


class Invalid(Exception):
    pass


def check(condition):
    if not condition:
        raise Invalid("invalid_request")


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


# ------------------------------------------------------------------------ pedido


def parse_argv(argv):
    check(isinstance(argv, list) and 1 <= len(argv) <= MAX_ARGV)
    check(all(isinstance(a, str) and len(a) <= MAX_ARG and "\0" not in a for a in argv))
    check(argv[0] != "" and sum(len(a.encode()) for a in argv) <= MAX_ARGV_BYTES)
    return argv


def parse_request(raw):
    check(len(raw) <= MAX_REQUEST)
    try:
        req = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Invalid("invalid_request") from None
    check(isinstance(req, dict) and set(req) <= REQUEST_KEYS)
    check(req.get("version") == VERSION and req.get("action") in ACTIONS)
    check(match(ID, req.get("requestId")) and match(NAME, req.get("name")))
    check(integer(req.get("generation")) and req["generation"] >= 1)
    check(match(ID, req.get("environmentId")))
    check(match(EXTERNAL, req.get("externalId")) and match(BOOT, req.get("bootId")))
    if "receiptId" in req:
        check(match(re.compile(r"[a-f0-9]{64}"), req["receiptId"]))
    if "lossSha256" in req:
        check(req["action"] == "discard" and "receiptId" in req and match(SHA256, req["lossSha256"]))
    if req["action"] == "revoke-project":
        check("receiptId" in req and match(SHA256, req.get("projectSource"))
              and match(SHA256, req.get("projectRevocation")))
    else:
        check("projectSource" not in req and "projectRevocation" not in req)
    if req["action"] == "submit":
        parse_argv(req.get("argv"))
    else:
        check("argv" not in req)
    return req


def echo(raw):
    """Campos do pedido que podem ser repetidos sem risco numa resposta de erro."""
    try:
        req = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        req = {}
    req = req if isinstance(req, dict) else {}
    out = {}
    for key, pattern in (("requestId", ID), ("name", NAME), ("environmentId", ID),
                         ("externalId", EXTERNAL), ("bootId", BOOT)):
        out[key] = req[key] if match(pattern, req.get(key)) else ""
    generation = req.get("generation")
    out["generation"] = generation if integer(generation) and generation >= 0 else 0
    return out


# --------------------------------------------------------------- política privada


def config_path():
    custom = os.environ.get("FLEET_COMPUTE_CONFIG")
    return Path(custom) if custom else Path.home() / ".config/fleet/compute.json"


def private_file(path):
    """Só o dono pode ler ou alterar a política. Recusa ligações simbólicas."""
    try:
        info = path.lstat()
        parent = path.parent.lstat()
    except FileNotFoundError:
        raise Stop("blocked", "not_configured") from None
    except OSError:
        raise Stop("blocked", "config_insecure") from None
    uid = os.geteuid()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != uid
        or info.st_mode & 0o077
        or parent.st_uid not in (uid, 0)
        or parent.st_mode & 0o022
    ):
        raise Stop("blocked", "config_insecure")
    if info.st_size > MAX_CONFIG:
        raise Stop("blocked", "config_invalid")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as handle:
        return handle.read(MAX_CONFIG + 1)


def absolute(value):
    return (isinstance(value, str) and value.startswith("/") and len(value) <= 1024
            and os.path.normpath(value) == value and not re.search(r"[\x00-\x1f]", value))


def patterns(value):
    """Ficheiros exatos ou pastas terminadas em `/`, relativos à raiz do projeto."""
    return (isinstance(value, list) and len(value) <= 64
            and all(isinstance(p, str) and agent.safe_rel(p[:-1] if p.endswith("/") else p)
                    for p in value))


def valid_projects(projects):
    if not isinstance(projects, dict) or not projects or len(projects) > 256:
        return False
    for name, project in projects.items():
        if (not match(NAME, name) or not isinstance(project, dict)
                or not set(project) <= PROJECT_KEYS or not absolute(project.get("source"))
                or not match(REVISION, project.get("revision"))
                or not match(SHA256, project.get("sha256"))):
            return False
        tools = project.get("toolPath", [])
        if (not isinstance(tools, list) or len(tools) > 16
                or not all(absolute(t) and ":" not in t for t in tools)):
            return False
        commands = project.get("commands")
        if not isinstance(commands, list) or not 1 <= len(commands) <= 128:
            return False
        seen = []
        for command in commands:
            if (not isinstance(command, dict) or not set(command) <= COMMAND_KEYS
                    or not patterns(command.get("artifacts", []))
                    or not patterns(command.get("changes", []))):
                return False
            try:
                parse_argv([agent.PROJECT, name, "sha256:" + project["sha256"],
                            *parse_argv(command.get("argv"))])
            except Invalid:
                return False
            if command["argv"] in seen:
                return False
            seen.append(command["argv"])
    return True


def parse_entry(entry):
    """Devolve a entrada com limites resolvidos, ou None se tiver alguma chave inválida."""
    if not isinstance(entry, dict) or not set(entry) <= ENTRY_KEYS:
        return None
    kind = entry.get("identity", "host")
    if kind not in KINDS:
        return None
    external = KINDS[kind][0]
    # Num alvo cloud o nome da VM pode mudar. A chave do anfitrião e o fornecedor identificam-na.
    ok = match(NAME, entry.get("hostname")) or kind != "host" and "hostname" not in entry
    ok &= match(ID, entry.get("environmentId"))
    ok &= entry.get("externalId", "") == "" or match(external, entry.get("externalId"))
    ok &= kind != "openai" or match(external, entry.get("externalId"))
    ok &= entry.get("hostId", "") == "" or match(HOST_ID, entry.get("hostId"))
    t3 = entry.get("t3Base", "")
    ok &= t3 == "" or (isinstance(t3, str) and t3.startswith("/") and len(t3) <= 1024
                       and os.path.normpath(t3) == t3 and not re.search(r"[\x00-\x1f]", t3))
    ok &= kind != "openai" or bool(t3)
    workdir = entry.get("workdir")
    ok &= (isinstance(workdir, str) and workdir.startswith("/") and len(workdir) <= 1024
           and os.path.normpath(workdir) == workdir and not re.search(r"[\x00-\x1f]", workdir))
    provider = entry.get("provider")
    if provider == "local":
        ok &= entry.get("target") == "local"
        ok &= not {"hostKey", "sshPort", "identityFile"} & set(entry)
    elif provider == "ssh":
        ok &= match(TARGET, entry.get("target")) and match(HOST_KEY, entry.get("hostKey"))
        port = entry.get("sshPort", 22)
        ok &= integer(port) and 0 < port <= 65535
        identity = entry.get("identityFile", "")
        ok &= isinstance(identity, str) and not re.search(r"[\s\x00-\x1f]", identity)
        ok &= identity == "" or os.path.isabs(os.path.expanduser(identity))
    else:
        return None
    out = dict(entry, identity=kind)
    for key, (low, high, default) in LIMITS.items():
        value = entry.get(key, default)
        ok &= integer(value) and low <= value <= high
        out[key] = value
    mode = entry.get("argv")
    if "projects" in entry:
        ok &= mode != "receipt-only" and valid_projects(entry["projects"])
    if "revokeProjects" in entry:
        ok &= type(entry["revokeProjects"]) is bool and (not entry["revokeProjects"] or (
            provider == "local" and kind == "host" and mode == "allowlist" and bool(entry.get("projects"))))
    ok &= "resultsDir" not in entry or absolute(entry["resultsDir"])
    if mode == "allowlist":
        commands = entry.get("commands", [] if "projects" in entry else None)
        out["commands"] = commands
        ok &= isinstance(commands, list) and (len(commands) > 0 or "projects" in entry)
        if ok:
            try:
                for command in commands:
                    parse_argv(command)
            except Invalid:
                ok = False
    elif mode == "receipt-only":
        ok &= "commands" not in entry and bool(t3) and bool(entry.get("externalId"))
    elif mode == "operator":
        ok &= "commands" not in entry
    else:
        return None
    return out if ok else None


def load_entry(name, path=None):
    raw = private_file(path or config_path())
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Stop("blocked", "config_invalid") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(
            data.get("targets"), dict):
        raise Stop("blocked", "config_invalid")
    if name not in data["targets"]:
        raise Stop("blocked", "not_configured")
    entry = parse_entry(data["targets"][name])
    if entry is None:
        raise Stop("blocked", "config_invalid")
    return entry


def authorize(entry, argv):
    """Só corre o argv exato da lista do operador, ou qualquer argv sem shell em modo `operator`.

    Um pedido de projeto só depende de `projects`, em qualquer dos modos.
    """
    if argv[0] == agent.PROJECT:
        project_command(entry, argv)
    elif entry["argv"] == "allowlist":
        if argv not in entry["commands"]:
            raise Stop("blocked", "argv_not_allowed")
    elif os.path.basename(argv[0]) in SHELLS:
        raise Stop("blocked", "argv_not_allowed")


# --------------------------------------------------------------------- projetos


def project_command(entry, argv):
    """`project-v1 NOME sha256:RESUMO PROGRAMA…` tem de coincidir com uma entrada aprovada."""
    project = entry.get("projects", {}).get(argv[1]) if len(argv) > 3 else None
    if project is None:
        raise Stop("blocked", "project_not_allowed")
    if argv[2] != "sha256:" + project["sha256"]:
        raise Stop("blocked", "project_digest_mismatch")
    for command in project["commands"]:
        if command["argv"] == argv[3:]:
            return project, command
    raise Stop("blocked", "project_command_not_allowed")


def git(repo, *args, data=None, **extra):
    """Git sem configuração do utilizador ou do sistema, sem rede e sem objetos substituídos."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/nonexistent", "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
           "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
    env.update(extra)
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args],
                              check=False, input=data if data is not None else b"",
                              capture_output=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise Stop("blocked", "project_unavailable") from None
    if done.returncode:
        raise Stop("blocked", "project_unavailable")
    return done.stdout


def load_source(path, revision, limit):
    """Lê os objetos da revisão exata, nunca a pasta de trabalho. Devolve (manifesto, conteúdo)."""
    if git(path, "rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise Stop("blocked", "project_unavailable")
    tree = git(path, "rev-parse", "--verify", revision + "^{tree}").decode().strip()
    rows, total = [], 0
    for line in git(path, "ls-tree", "-r", "-z", "-l", "--full-tree", tree).split(b"\0")[:-1]:
        fields, _, raw = line.partition(b"\t")
        mode, kind, oid, size = fields.decode().split()
        try:
            name = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise Stop("blocked", "project_unsupported") from None
        # Submódulos e ligações simbólicas podem apontar para fora da revisão aprovada.
        if kind != "blob" or mode not in ("100644", "100755") or not agent.safe_rel(name):
            raise Stop("blocked", "project_unsupported")
        if agent.SENSITIVE.search(name):
            raise Stop("blocked", "project_sensitive")
        total += int(size)
        rows.append((name, mode, oid, int(size)))
    if not rows:
        raise Stop("blocked", "project_unsupported")
    if total > limit or len(rows) > MAX_SOURCE_FILES:
        raise Stop("blocked", "project_too_large")
    rows.sort()
    out = git(path, "cat-file", "--batch", data="".join(r[2] + "\n" for r in rows).encode())
    offset, files, parts = 0, [], []
    for name, mode, oid, size in rows:
        head = f"{oid} blob {size}\n".encode()
        body = out[offset + len(head):offset + len(head) + size]
        if out[offset:offset + len(head)] != head or len(body) != size:
            raise Stop("blocked", "project_unavailable")
        if agent.PRIVATE_KEY.search(body):
            raise Stop("blocked", "project_sensitive")
        offset += len(head) + size + 1
        files.append([name, mode, size, hashlib.sha256(body).hexdigest()])
        parts.append(body)
    manifest = agent.canonical({"format": agent.SOURCE_FORMAT, "revision": revision,
                                "tree": tree, "files": files})
    if len(manifest) > agent.MAX_MANIFEST:
        raise Stop("blocked", "project_too_large")
    return manifest, b"".join(parts)


def approved_source(project, limit):
    manifest, data = load_source(project["source"], project["revision"], limit)
    if hashlib.sha256(manifest).hexdigest() != project["sha256"]:
        raise Stop("blocked", "project_digest_mismatch")
    return manifest, data


def results_dir(entry):
    """Pasta privada deste computador. Só o último nível é criado."""
    path = entry.get("resultsDir")
    try:
        if path is None:
            path = str(Path.home() / ".local/state/fleet/compute-results")
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(path)
    except OSError:
        raise Stop("blocked", "results_dir_unsafe") from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
            or os.path.realpath(path) != path):
        raise Stop("blocked", "results_dir_unsafe")
    return path


def local_folder(entry, req):
    keys = ("name", "generation", "environmentId", "externalId", "requestId")
    identity = [*(req[k] for k in keys), req.get("receiptId", "")]
    return os.path.join(results_dir(entry), hashlib.sha256(
        json.dumps(identity).encode()).hexdigest()[:32])


def read_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError
        return handle.read()


def local_result(folder):
    """Resumo de um resultado já recolhido, depois de voltar a confirmar cada ficheiro."""
    if not os.path.lexists(folder):
        return None
    try:
        summary = json.loads(read_regular(os.path.join(folder, "result.json")))
        raw = read_regular(os.path.join(folder, "manifest.json"))
        doc = json.loads(raw)
        expected = [("changes.patch", summary["patchSha256"]), ("log.txt", doc["log"]["sha256"]),
                    *(("artifacts/" + a["path"], a["sha256"]) for a in doc["artifacts"])]
        if hashlib.sha256(raw).hexdigest() != summary["sha256"] or any(
                hashlib.sha256(read_regular(os.path.join(folder, name))).hexdigest() != sha
                for name, sha in expected):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("blocked", "local_result_conflict") from None
    return dict(summary, path=folder)


def quoted(path):
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_patch(project, base_tree, changes, bodies):
    """Aplica as alterações à árvore aprovada num repositório temporário. A origem só é lida."""
    objects = git(project["source"], "rev-parse", "--path-format=absolute", "--git-path",
                  "objects").decode().rstrip("\n")
    folder = tempfile.mkdtemp(prefix="fleet-compute-")
    try:
        algorithm = "sha1" if len(base_tree) == 40 else "sha256"
        git(folder, "init", "-q", "--bare", "--template=", "--object-format=" + algorithm, ".")
        info = Path(folder) / "objects/info"
        info.mkdir(exist_ok=True)
        (info / "alternates").write_text(objects + "\n")
        stream = [b"commit refs/fleet/result\ncommitter Fleet <fleet@localhost> 0 +0000\ndata 0\n",
                  b'M 040000 %s ""\n' % base_tree.encode()]
        # As remoções vêm primeiro, para um ficheiro poder dar lugar a uma pasta.
        stream += [b"D %s\n" % quoted(c["path"]).encode() for c in changes if c["status"] == "D"]
        for change in changes:
            if change["status"] != "D":
                body = bodies[change["path"]]
                stream += [b"M %s inline %s\ndata %d\n" % (
                    change["mode"].encode(), quoted(change["path"]).encode(), len(body)), body, b"\n"]
        git(folder, "fast-import", "--quiet", data=b"".join(stream))
        tree = git(folder, "rev-parse", "refs/fleet/result^{tree}").decode().strip()
        patch = git(folder, "diff", "--binary", "--full-index", "--no-color", "--no-renames",
                    "--no-ext-diff", "--no-textconv", base_tree, tree)
        return tree, patch
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def verify_result(entry, req, doc, sealed):
    """Confirma o pedido, a política, a revisão e cada byte. Não escreve nada."""
    raw = base64.b64decode(sealed["manifest"], validate=True)
    content = base64.b64decode(sealed["content"], validate=True)
    if hashlib.sha256(raw).hexdigest() != sealed["sha256"]:
        raise ValueError("manifest")
    result = json.loads(raw)
    observed = dict(req, receiptId=req.get("receiptId", ""), bootId=doc.get("bootId"))
    # Sem recibo, uma consulta depois de um reinício ainda é aceite, como em `status`.
    if "receiptId" not in req:
        observed["bootId"] = result["bootId"]
    if (result["format"] != agent.RESULT_FORMAT or result["reason"] == "succeeded" and result["exitCode"]
            or (result["reason"] == "succeeded") != (doc["status"] == "succeeded")
            or doc["status"] == "failed" and result["reason"] != doc["reason"]
            or result["exitCode"] != doc.get("exitCode")
            or any(result[k] != observed[k] for k in (
                "requestId", "name", "generation", "environmentId", "externalId", "bootId",
                "receiptId"))):
        raise ValueError("binding")
    project, command = project_command(entry, parse_argv(result["argv"]))
    manifest, _ = approved_source(project, entry["sourceBytes"])
    source = json.loads(manifest)
    if (not integer(result["omittedCount"]) or not isinstance(result["missing"], list)
            or any(p not in command.get("artifacts", []) for p in result["missing"])):
        raise ValueError("report")
    if (result["sourceSha256"], result["revision"], result["baseTree"]) != (
            project["sha256"], project["revision"], source["tree"]):
        raise ValueError("source")
    base = {path: (mode, sha) for path, mode, _, sha in source["files"]}
    offset, seen, bodies, artifacts = 0, set(), {}, {}

    def take(item):
        nonlocal offset
        body = content[offset:offset + item["size"]]
        offset += item["size"]
        if len(body) != item["size"] or hashlib.sha256(body).hexdigest() != item["sha256"]:
            raise ValueError("content")
        return body

    for change in result["changes"]:
        path, status = change["path"], change["status"]
        if not agent.safe_rel(path) or path in seen:
            raise ValueError("path")
        seen.add(path)
        if status == "D" and path in base:
            continue
        bodies[path] = take(change)
        if (change["mode"] not in ("100644", "100755")
                or status == "M" and base.get(path, (change["mode"], change["sha256"])) == (
                    change["mode"], change["sha256"])
                or status == "A" and (path in base or not agent.matches(
                    path, command.get("changes", [])))
                or status not in ("M", "A")):
            raise ValueError("change")
    for item in result["artifacts"]:
        if (not agent.safe_rel(item["path"]) or item["path"] in artifacts
                or not agent.matches(item["path"], command.get("artifacts", []))):
            raise ValueError("artifact")
        artifacts[item["path"]] = (item["mode"], take(item))
    log = take(result["log"])
    if offset != len(content) or offset - len(log) > entry["resultBytes"]:
        raise ValueError("size")
    tree, patch = build_patch(project, source["tree"], result["changes"], bodies)
    if tree != result["tree"]:
        raise ValueError("tree")
    return raw, result, patch, artifacts, log


def store_result(entry, req, doc):
    """Recolhe uma vez para uma pasta deste computador. Repetir devolve o mesmo resultado."""
    sealed = doc.get("result")
    if not isinstance(sealed, dict):
        raise Stop("uncertain", "result_unconfirmed")
    state = sealed.get("status")
    if doc.get("reason") in LOSS_REASON or sealed.get("reason") in LOSS_REASON.values():
        if (doc.get("status") != "failed" or doc.get("reason") not in LOSS_REASON
                or "exitCode" in doc or "receiptId" not in req or doc.get("receiptId") != req["receiptId"]
                or state != "unavailable" or sealed.get("reason") != LOSS_REASON[doc["reason"]]
                or set(sealed) != {"status", "reason", "sha256", "sourceSha256"}
                or not match(SHA256, sealed["sha256"]) or not match(SHA256, sealed["sourceSha256"])):
            raise Stop("uncertain", "loss_unconfirmed")
        return sealed
    folder = local_folder(entry, req)
    local = local_result(folder)
    if state in ("sealed", "discarded") and local:
        if local["sha256"] != sealed.get("sha256"):
            raise Stop("blocked", "local_result_conflict")
        return local
    if state == "discarded":
        return {"status": "unavailable", "reason": "result_discarded"}
    if state == "pending":
        return {"status": "pending"}
    if state == "unavailable" and match(REASON, sealed.get("reason")):
        return {"status": "unavailable", "reason": sealed["reason"]}
    try:
        raw, result, patch, artifacts, log = verify_result(entry, req, doc, sealed)
    except (ValueError, KeyError, TypeError, AttributeError, Invalid):
        raise Stop("uncertain", "result_unconfirmed") from None
    summary = {"status": "collected", "sha256": sealed["sha256"],
               "patchSha256": hashlib.sha256(patch).hexdigest(),
               "sourceSha256": result["sourceSha256"], "revision": result["revision"],
               "baseTree": result["baseTree"], "tree": result["tree"],
               "changes": len(result["changes"]), "artifacts": len(artifacts),
               "missing": len(result["missing"]), "omitted": result["omittedCount"]}
    stage = tempfile.mkdtemp(prefix="stage-", dir=os.path.dirname(folder))
    try:
        items = [("manifest.json", "100644", raw), ("changes.patch", "100644", patch),
                 ("log.txt", "100644", log), ("result.json", "100644", agent.canonical(summary)),
                 *(("artifacts/" + p, mode, body) for p, (mode, body) in artifacts.items())]
        for name, mode, body in items:
            target = os.path.join(stage, name)
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o700 if mode == "100755" else 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
        try:
            os.rename(stage, folder)
        except OSError:
            # Outra recolha do mesmo pedido pode ter terminado primeiro.
            other = local_result(folder)
            if not other or other["sha256"] != summary["sha256"]:
                raise
    except OSError:
        raise Stop("blocked", "local_result_unwritable") from None
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return dict(summary, path=folder)


# -------------------------------------------------------------------- transporte


class LocalRunner:
    """Corre o agente neste computador com um ambiente mínimo. Nenhuma credencial passa."""

    ssh = False

    def __init__(self, home=None):
        self.home = str(home or Path.home())

    def command(self):
        return [sys.executable, "-I", "-c", BOOTSTRAP]

    def run(self, payload, timeout):
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": self.home, "LC_ALL": "C"}
        done = subprocess.run(self.command(), check=False, input=payload,
                              capture_output=True, timeout=timeout, env=env, cwd=self.home)
        return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode(
            "utf-8", "replace")


class SshRunner:
    """Usa só a chave fixada. Ignora `~/.ssh/config`, `known_hosts`, agentes e reencaminhamentos."""

    ssh = True

    def __init__(self, name, entry):
        self.name, self.entry = name, entry

    def argv(self, known_hosts):
        kind = self.entry["hostKey"].split()[0]
        algorithms = "rsa-sha2-512,rsa-sha2-256" if kind == "ssh-rsa" else kind
        options = {
            "BatchMode": "yes", "ConnectTimeout": "5", "ServerAliveInterval": "5",
            "ServerAliveCountMax": "3", "StrictHostKeyChecking": "yes",
            "UserKnownHostsFile": str(known_hosts), "GlobalKnownHostsFile": "/dev/null",
            "HostKeyAlias": f"fleet-compute-{self.name}", "HostKeyAlgorithms": algorithms,
            "CheckHostIP": "no", "UpdateHostKeys": "no", "VerifyHostKeyDNS": "no",
            "ForwardAgent": "no", "ForwardX11": "no", "ClearAllForwardings": "yes",
            "PermitLocalCommand": "no", "ControlMaster": "no", "ControlPath": "none",
            "RequestTTY": "no", "LogLevel": "ERROR",
        }
        argv = ["ssh", "-F", "/dev/null", "-T", "-x", "-a"]
        for key, value in options.items():
            argv += ["-o", f"{key}={value}"]
        argv += ["-p", str(self.entry.get("sshPort", 22))]
        if self.entry.get("identityFile"):
            argv += ["-i", os.path.expanduser(self.entry["identityFile"]),
                     "-o", "IdentitiesOnly=yes"]
        remote = shlex.join(["python3", "-I", "-c", BOOTSTRAP])
        return [*argv, "--", self.entry["target"], remote]

    def run(self, payload, timeout):
        folder = tempfile.mkdtemp(prefix="fleet-compute-")
        try:
            known = Path(folder) / "known_hosts"
            known.write_text(f"fleet-compute-{self.name} {self.entry['hostKey']}\n")
            # O agente SSH local só autentica. ForwardAgent=no impede que chegue ao destino.
            keep = ("PATH", "HOME", "USER", "LOGNAME", "SSH_AUTH_SOCK")
            env = {k: v for k, v in os.environ.items() if k in keep}
            done = subprocess.run(self.argv(known), check=False, input=payload,
                                  capture_output=True, timeout=timeout, env=env)
            return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode(
                "utf-8", "replace")
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def runner_for(name, entry):
    return SshRunner(name, entry) if entry["provider"] == "ssh" else LocalRunner()


def agent_call(runner, op, mutating, extra=b""):
    """Uma única chamada ao agente. Um efeito sem resposta fica `uncertain`, nunca repetido."""
    source = AGENT.read_bytes()
    payload = b"%d\n" % len(source) + source + json.dumps(op).encode() + b"\n" + extra
    bulk = BULK_SECONDS if extra or op["op"] == "collect" else 0
    timeout = getattr(runner, "timeout", None) or bulk or (60 if mutating else 30)
    try:
        code, out, err = runner.run(payload, timeout)
    except subprocess.TimeoutExpired:
        raise Stop("uncertain", "timeout") from None
    except OSError:
        raise Stop("failed" if mutating else "uncertain", "transport_unavailable") from None
    if runner.ssh and code == 255:
        if any(s in err for s in SSH_HOST_KEY):
            raise Stop("blocked", "host_key_mismatch")
        if any(s in err for s in SSH_AUTH):
            raise Stop("blocked", "ssh_auth_failed")
        if any(s in err for s in SSH_CONNECT):
            # Sem ligação TCP nada correu. Numa consulta, o estado do trabalho fica por saber.
            raise Stop("failed" if mutating else "uncertain", "unreachable")
        raise Stop("uncertain", "transport_lost")
    lines = [line for line in out.splitlines() if line.startswith(MARK)]
    if code == 127 and not lines:
        raise Stop("blocked", "python_missing")
    if code and op["op"] == "resolve" and "receiptId" in op:
        raise Stop("uncertain", "loss_unconfirmed")
    if len(lines) != 1:
        raise Stop("uncertain", "agent_unconfirmed")
    try:
        doc = json.loads(lines[0][len(MARK):])
    except ValueError:
        raise Stop("uncertain", "agent_unconfirmed") from None
    if (
        not isinstance(doc, dict)
        or doc.get("status") not in (*STATUSES, "ok")
        or not match(REASON, doc.get("reason"))
        or ("exitCode" in doc and not integer(doc["exitCode"]))
        or ("logs" in doc and not isinstance(doc["logs"], str))
        or ("externalId" in doc and not match(EXTERNAL, doc["externalId"]))
        or ("bootId" in doc and not match(BOOT, doc["bootId"]))
    ):
        raise Stop("uncertain", "agent_unconfirmed")
    return doc


def agent_op(op, req, entry):
    out = {"version": VERSION, "op": op, "identity": entry["identity"]}
    for key in ("hostname", "hostId", "t3Base"):
        out[key] = entry.get(key, "")
    for key in ("requestId", "name", "generation", "environmentId", "externalId", "bootId"):
        out[key] = req[key]
    for key in ("workdir", *LIMITS):
        out[key] = entry[key]
    out["argv"] = req.get("argv")
    if "receiptId" in req:
        out["receiptId"] = req["receiptId"]
    return out


# ----------------------------------------------------------------------- entrada


def reply(fields, status, reason, exit_code=None, logs=None, collected=None):
    out = {"version": VERSION}
    for key in ("requestId", "name", "generation", "environmentId", "externalId", "bootId"):
        out[key] = fields[key]
    out["status"], out["reason"] = status, reason
    if "receiptId" in fields and fields.get("action") == "submit" and (
        status == "blocked" or reason in ("unreachable", "transport_unavailable")
    ):
        # A local rejection is a response to this admission, not a stored execution.
        out["receiptId"] = fields["receiptId"]
    if exit_code is not None:
        out["exitCode"] = exit_code
    if logs is not None:
        out["logs"] = logs
    if collected is not None:
        out["result"] = collected
    return out


def prepare(req, config):
    entry = load_entry(req["name"], config)
    if entry["argv"] == "receipt-only" and (req["action"] != "status" or "receiptId" not in req):
        raise Stop("blocked", "receipt_only")
    external, boot = KINDS[entry["identity"]]
    if not match(external, req["externalId"]) or not match(boot, req["bootId"]):
        raise Stop("blocked", "identity_kind_mismatch")
    if entry["environmentId"] != req["environmentId"]:
        raise Stop("blocked", "environment_mismatch")
    if entry.get("externalId") and entry["externalId"] != req["externalId"]:
        raise Stop("blocked", "identity_mismatch")
    return entry


def project_op(entry, argv):
    project, command = project_command(entry, argv)
    manifest, data = approved_source(project, entry["sourceBytes"])
    return {"name": argv[1], "sha256": project["sha256"], "manifestBytes": len(manifest),
            "bytes": len(data), "artifacts": command.get("artifacts", []),
            "changes": command.get("changes", []), "toolPath": project.get("toolPath", []),
            "resultBytes": entry["resultBytes"]}, manifest + data


def discarded(doc, sha):
    if doc.get("result") != {"status": "discarded", "sha256": sha}:
        raise Stop("uncertain", "result_unconfirmed")
    return doc["result"]


def handle(raw, config=None, make_runner=runner_for):
    """Processa um pedido. Devolve (documento, código de saída)."""
    try:
        req = parse_request(raw)
    except Invalid as error:
        return reply(echo(raw), "failed", str(error)), 2
    # Uma falha de transporte num `discard` não diz nada sobre o fim do trabalho.
    mutating = req["action"] == "submit"
    fields = dict(req)
    try:
        entry = prepare(req, config)
        op, extra = agent_op(req["action"], req, entry), b""
        if req["action"] == "submit":
            authorize(entry, req["argv"])
            if req["argv"][0] == agent.PROJECT:
                op["project"], extra = project_op(entry, req["argv"])
                if entry.get("revokeProjects") and "receiptId" in req:
                    op["revokeProjects"] = True
        elif req["action"] == "revoke-project":
            if not entry.get("revokeProjects"):
                raise Stop("blocked", "revocation_not_allowed")
            op.update(projectSource=req["projectSource"], projectRevocation=req["projectRevocation"])
        elif "lossSha256" in req:
            op["lossSha256"] = req["lossSha256"]
        elif req["action"] == "discard":
            # Só apaga no destino o que este computador tem completo e confirmado.
            local = local_result(local_folder(entry, req))
            if not local:
                raise Stop("blocked", "result_not_collected")
            op["resultSha256"] = local["sha256"]
        runner = make_runner(req["name"], entry)
        doc = agent_call(runner, op, mutating, extra)
        if req["action"] == "revoke-project" and ("logs" in doc or "result" in doc):
            raise Stop("uncertain", "revocation_unconfirmed")
        if doc.get("reason") in ("revoked", "expired") and (
                "receiptId" not in req or doc["status"] != "failed" or "exitCode" in doc or doc.get("logs")):
            raise Stop("uncertain", "revocation_unconfirmed")
        external, boot = KINDS[entry["identity"]]
        if doc["status"] == "ok" or not match(external, doc.get("externalId", req["externalId"])) \
                or not match(boot, doc.get("bootId", req["bootId"])):
            raise Stop("uncertain", "agent_unconfirmed")
        if "receiptId" in req and doc["status"] in ("succeeded", "failed", "running") and (
                doc.get("externalId") != req["externalId"] or doc.get("bootId") != req["bootId"]):
            raise Stop("uncertain", "identity_unconfirmed")
        fields["bootId"] = doc.get("bootId", req["bootId"])
        logs = doc.get("logs", "") if req["action"] == "logs" else None
        collected = None
        if req["action"] in ("collect", "discard") and doc["status"] not in ("uncertain", "blocked"):
            if "receiptId" in req and doc.get("receiptId") != req["receiptId"]:
                raise Stop("uncertain", "receipt_unconfirmed")
            if "lossSha256" in req:
                if doc["status"] != "failed" or doc["reason"] not in LOSS_REASON or "exitCode" in doc:
                    raise Stop("uncertain", "loss_unconfirmed")
                collected = discarded(doc, op["lossSha256"])
            else:
                collected = (store_result(entry, req, doc) if req["action"] == "collect"
                             else discarded(doc, op["resultSha256"]))
        out = reply(fields, doc["status"], doc["reason"], doc.get("exitCode"), logs, collected)
        if "receiptId" in req and "receiptId" not in out:
            if doc.get("receiptId") != req["receiptId"]:
                raise Stop("uncertain", "receipt_unconfirmed")
            out["receiptId"] = doc["receiptId"]
        final = doc["status"] == "failed" and doc["reason"] in JOB_FAILURES
        code = 0 if final else EXIT[doc["status"]]
        return out, code
    except Stop as stop:
        return reply(fields, stop.status, stop.reason), EXIT[stop.status]
    except Exception:  # noqa: BLE001 - nunca expor detalhes internos em stdout
        return reply(fields, "uncertain", "internal_error"), EXIT["uncertain"]


def digest(path, revision):
    """Resumo que o operador aprova. Só lê o repositório local."""
    if not match(REVISION, revision):
        return {"status": "failed", "reason": "revision_not_exact"}, 2
    try:
        manifest, data = load_source(os.path.realpath(path), revision, LIMITS["sourceBytes"][1])
    except Stop as stop:
        return {"status": stop.status, "reason": stop.reason}, 3
    doc = json.loads(manifest)
    return {"status": "ok", "source": os.path.realpath(path), "revision": revision,
            "tree": doc["tree"], "sha256": hashlib.sha256(manifest).hexdigest(),
            "files": len(doc["files"]), "bytes": len(data)}, 0


def operator(args, config=None, make_runner=runner_for):
    """`check NOME`, `resolve NOME ID GERAÇÃO` ou `project-digest PASTA REVISÃO`.

    Só o operador, fora do protocolo da CLI.
    """
    if len(args) == 3 and args[0] == "project-digest":
        return digest(args[1], args[2])
    project = (len(args) == 8 and args[0] == "resolve" and args[4] == "--receipt" and args[6] == "--boot")
    if not project and (not args or args[0] not in ("check", "resolve")
                        or len(args) != (2 if args[0] == "check" else 4)):
        return {"status": "failed", "reason": "usage"}, 2
    name = args[1]
    if not match(NAME, name):
        return {"status": "failed", "reason": "invalid_request"}, 2
    try:
        entry = load_entry(name, config)
        req = {"requestId": "operator-check", "name": name, "generation": 1,
               "environmentId": entry["environmentId"],
               "externalId": entry.get("externalId", ""), "bootId": ""}
        if entry["argv"] == "receipt-only":
            raise Stop("blocked", "receipt_only")
        if args[0] == "resolve":
            if not entry.get("externalId"):
                raise Stop("blocked", "external_id_unpinned")
            if not match(ID, args[2]) or not args[3].isdigit() or int(args[3]) < 1:
                return {"status": "failed", "reason": "invalid_request"}, 2
            req.update(requestId=args[2], generation=int(args[3]))
            if project:
                if not match(SHA256, args[5]) or not match(KINDS[entry["identity"]][1], args[7]):
                    return {"status": "failed", "reason": "invalid_request"}, 2
                req.update(receiptId=args[5], bootId=args[7])
        doc = agent_call(make_runner(name, entry), agent_op(args[0], req, entry),
                         args[0] == "resolve")
        if project and (doc["status"] in ("ok", "succeeded") or "logs" in doc or "result" in doc):
            raise Stop("uncertain", "loss_unconfirmed")
        if project and doc["status"] == "failed" and (doc.get("reason") not in LOSS_REASON
                or set(doc) != {"status","reason","receiptId","bootId","externalId"}
                or any(doc.get(k) != req[k] for k in ("receiptId", "bootId", "externalId"))):
            raise Stop("uncertain", "loss_unconfirmed")
    except Stop as stop:
        if project:
            return {"name": name, "status": stop.status, "reason": stop.reason}, 3
        doc = {"status": stop.status, "reason": stop.reason}
    code = 0 if doc["status"] in ("ok", "failed" if args[0] == "resolve" else "ok") else 3
    return {"name": name, **doc}, code


def main(argv=None):
    os.umask(0o077)
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        doc, code = operator(argv)
    else:
        raw = sys.stdin.buffer.readline(MAX_REQUEST + 1)
        doc, code = handle(raw)
    sys.stdout.write(json.dumps(doc, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
