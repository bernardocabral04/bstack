"""Agente do fleet-compute no destino. Chega por stdin a `python3 -I -c BOOTSTRAP`.

Recebe uma operação JSON já validada pelo controlador e devolve uma linha
`fleet-compute-agent=1 {...}` em stdout. Nunca invoca uma shell. O trabalho corre
num supervisor separado da sessão (setsid e duplo fork), por isso um corte do SSH
ou do controlador não o interrompe. Todo o estado fica em
`~/.local/state/fleet/compute`, privado e limitado.

`project-v1` corre um comando aprovado sobre uma revisão Git fixada, numa pasta
exclusiva do pedido. As alterações e os artefactos são selados antes da limpeza.
"""

import base64
import errno
import fcntl
import hashlib
import json
import os
import pwd
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time

VERSION = 1
MARK = "fleet-compute-agent=1 "
MAX_INPUT = 1024 * 1024
ACK_SECONDS = 20
TERM_GRACE = 5
DRAIN_SECONDS = 2
JOB_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
ACTIVE = ("starting", "running")
STOPPED_PROJECT = ("revoked", "expired")

PROJECT = "project-v1"
SOURCE_FORMAT = "fleet-project-source-v1"
RESULT_FORMAT = "fleet-project-result-v1"
MAX_MANIFEST = 8 * 1024 * 1024
MAX_ENTRIES = 200000
MAX_RESULT_FILES = 5000
MAX_OMITTED = 200
SEALED = re.compile(r"[0-9a-f]{32}")
# A mesma lista de nomes das transferências do executor Go, em executor/git.go.
SENSITIVE = re.compile(
    r"(^|/)(\.env($|\.)|\.ssh/|\.aws/|\.npmrc$|\.netrc$|id_(rsa|ed25519)|credentials?[./]|"
    r"secrets?[./])|\.(pem|p12|pfx|key)$", re.IGNORECASE)
PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----")


class Stop(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status, self.reason = status, reason


# Última identidade observada, para acompanhar também as respostas de bloqueio.
SEEN = {}


# ---------------------------------------------------------------- identidade


def quiet(argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def first_file(*paths):
    """Conteúdo exato, com a mudança de linha, porque o resumo da OpenAI inclui-a."""
    for path in paths:
        try:
            with open(path, newline="") as handle:
                return handle.read(128)
        except OSError:
            continue
    return ""


def machine_facts():
    """Identificadores brutos da máquina e do arranque. Só os resumos saem do destino."""
    names = {socket.gethostname().split(".")[0].lower()}
    if sys.platform == "darwin":
        found = re.search(r'"IOPlatformUUID" = "([^"]+)"',
                          quiet(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]))
        machine = found.group(1) if found else ""
        boot = quiet(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"])
        names.add(quiet(["/usr/sbin/scutil", "--get", "LocalHostName"]).strip().lower())
    else:
        machine = first_file("/etc/machine-id", "/var/lib/dbus/machine-id")
        boot = first_file("/proc/sys/kernel/random/boot_id")
    return {"machine": machine, "boot": boot, "names": sorted(n for n in names if n)}


def digest(prefix, *parts):
    return prefix + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def provider_sessions():
    """Resumos de CLAUDE_CODE_REMOTE_SESSION_ID nos processos do mesmo utilizador.

    Por SSH a sessão não herda as variáveis do Claude. Só os resumos saem desta função.
    """
    found, uid = set(), os.geteuid()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return found
    for pid in pids:
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            with open(f"/proc/{pid}/environ", "rb") as handle:
                data = handle.read(1 << 20)
        except OSError:
            continue
        session = session_digest(data)
        if session:
            found.add(session)
    return found


def session_digest(environ):
    """Resumo da sessão num bloco /proc/PID/environ, ou vazio se não for do Claude Code remoto."""
    env = dict(item.split(b"=", 1) for item in environ.split(b"\0") if b"=" in item)
    session = env.get(b"CLAUDE_CODE_REMOTE_SESSION_ID", b"")
    if env.get(b"CLAUDE_CODE_REMOTE") != b"true" or not session:
        return ""
    return hashlib.sha256(session).hexdigest()


def t3_environment(base):
    """ID T3 lido no destino. Recusa ligações simbólicas e ficheiros de outro dono."""
    path = os.path.join(base, "userdata", "environment-id")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise Stop("blocked", "t3_identity_missing") from None
    except OSError:
        raise Stop("blocked", "t3_identity_unsafe") from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or os.path.realpath(path) != path):
        raise Stop("blocked", "t3_identity_unsafe")
    with open(path) as handle:
        return handle.read(256).strip()


def identify(op):
    """Identidade no destino. `host` usa os resumos do fleet-host. `anthropic` e `openai`
    usam os mesmos IDs e arranques dos adaptadores desses fornecedores."""
    kind = op.get("identity", "host")
    facts = machine_facts()
    machine = facts["machine"].strip().lower()
    raw_boot = facts["boot"]
    boot = raw_boot.strip().lower()
    if len(machine) < 16 or not re.fullmatch(r"[0-9a-f-]+", machine) or not boot:
        raise Stop("blocked", "identity_unavailable")
    if op.get("hostname") and op["hostname"] not in facts["names"]:
        raise Stop("blocked", "hostname_mismatch")
    host = digest("h1-", "fleet-host-v1", machine)
    if kind == "host":
        ident = {"externalId": host, "bootId": digest("b1-", "fleet-boot-v1", machine, boot)}
    elif kind == "anthropic":
        sessions = provider_sessions()
        if len(sessions) != 1:
            raise Stop("blocked", "provider_identity_ambiguous" if sessions
                       else "provider_identity_unavailable")
        ident = {"externalId": "ant-" + sessions.pop()[:32], "bootId": boot}
    elif kind == "openai":
        # O UUID da tarefa Codex não é visível na VM. A política fixa-o no controlador.
        ident = {"externalId": op["externalId"],
                 "bootId": hashlib.sha256(raw_boot.encode()).hexdigest()}
    else:
        raise Stop("failed", "agent_invalid")
    SEEN.update(ident)
    if op.get("hostId") and op["hostId"] != host:
        raise Stop("blocked", "host_mismatch")
    if op.get("externalId") and op["externalId"] != ident["externalId"]:
        raise Stop("blocked", "identity_mismatch")
    base = op.get("t3Base") or (
        os.path.expanduser(f"~/.local/share/fleet/{op['name']}-g{op['generation']}/t3")
        if kind == "anthropic" else "")
    if base and t3_environment(base) != op["environmentId"]:
        raise Stop("blocked", "environment_mismatch")
    return ident


# --------------------------------------------------------------------- processos


def proc_start(pid):
    """Marca de arranque do processo, para não confundir um PID reutilizado."""
    if not pid or pid <= 0:
        return None
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat") as handle:
                fields = handle.read().rpartition(")")[2].split()
        except OSError:
            return None
        return None if fields[0] == "Z" else fields[19]
    out = quiet(["/bin/ps", "-o", "stat=,lstart=", "-p", str(pid)]).strip()
    if not out or out.startswith("Z"):
        return None
    return out.split(None, 1)[1] if " " in out else None


def alive(pid, start):
    return bool(start) and proc_start(pid) == start


# ------------------------------------------------------------------------ estado


def safe_dir(path, private):
    info = os.lstat(path)
    uid = os.geteuid()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
        raise Stop("blocked", "state_unsafe")
    if info.st_mode & (0o077 if private else 0o022):
        raise Stop("blocked", "state_unsafe")


def state_root():
    path = os.path.expanduser("~")
    for index, part in enumerate((".local", "state", "fleet", "compute")):
        path = os.path.join(path, part)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        except OSError:
            raise Stop("blocked", "state_unsafe") from None
        safe_dir(path, private=index >= 2)
    jobs = os.path.join(path, "jobs")
    try:
        os.mkdir(jobs, 0o700)
    except FileExistsError:
        pass
    safe_dir(jobs, private=True)
    return path


class Lock:
    def __init__(self, root):
        self.path = os.path.join(root, "lock")

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def read_json(path, default):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return default
    with os.fdopen(fd, "rb") as handle:
        return json.loads(handle.read(4 * 1024 * 1024))


def write_json(path, value):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(value, handle, separators=(",", ":"))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def job_dir(root, request_id):
    return os.path.join(root, "jobs", hashlib.sha256(request_id.encode()).hexdigest()[:32])


def load_record(root, request_id):
    return read_json(os.path.join(job_dir(root, request_id), "job.json"), None)


def save_record(root, record):
    write_json(os.path.join(job_dir(root, record["requestId"]), "job.json"), record)


def index(root, name, default):
    return read_json(os.path.join(root, name), default)


def set_index(root, name, value):
    write_json(os.path.join(root, name), value)


def fingerprint(op):
    keys = ("requestId", "name", "generation", "environmentId", "externalId", "argv", "workdir")
    return hashlib.sha256(json.dumps([op[k] for k in keys]).encode()).hexdigest()


# ---------------------------------------------------------------------- descrição


def describe(record, ident):
    """Converte o registo no estado do protocolo. Sem prova de fim, nunca liberta a vaga."""
    state = record["state"]
    if state in STOPPED_PROJECT:
        if alive(record.get("observerPid"), record.get("observerStart")):
            return "running", "revocation_pending", None
        return "failed", state, None
    if state == "exited":
        code = record.get("exitCode")
        if record.get("reason") == "succeeded":
            return "succeeded", "exited", code
        return "failed", record.get("reason", "exit_nonzero"), code
    if state == "spawn_failed":
        return "failed", "spawn_failed", None
    if state == "resolved":
        return "failed", "operator_resolved", None
    if record.get("bootId") != ident["bootId"]:
        return "uncertain", "interrupted", None
    if record.get("projectRevocation"):
        if alive(record.get("observerPid"), record.get("observerStart")):
            return "running", "revocation_pending", None
        return "uncertain", "revocation_unconfirmed", None
    if record.get("supervisorPid"):
        if alive(record["supervisorPid"], record.get("supervisorStart")):
            return "running", state, None
        if record.get("closing") and alive(record.get("observerPid"), record.get("observerStart")):
            return "running", "running", None
        return "uncertain", "supervisor_lost", None
    if alive(record.get("agentPid"), record.get("agentStart")):
        return "running", "starting", None
    return "uncertain", "start_unconfirmed", None


def result(status, reason, ident, exit_code=None, logs=None):
    out = {"status": status, "reason": reason}
    out.update({k: ident[k] for k in ("externalId", "bootId") if ident.get(k)})
    if exit_code is not None:
        out["exitCode"] = exit_code
    if logs is not None:
        out["logs"] = logs
    return out


def from_record(record, ident, reason=None):
    status, why, code = describe(record, ident)
    return with_receipt(record, result(status, reason or why, ident, code))


def with_receipt(record, doc):
    if "receiptId" in record:
        doc["receiptId"] = record["receiptId"]
    return doc


# --------------------------------------------------------------------- admissão


def check_workdir(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise Stop("blocked", "workdir_missing") from None
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
        or os.path.realpath(path) != path
    ):
        raise Stop("blocked", "workdir_unsafe")


def admission(op, ident, root, fp):
    """Com o bloqueio. Devolve a resposta final, ou None se o pedido novo pode avançar."""
    record = load_record(root, op["requestId"])
    if record is not None:
        if record.get("fingerprint") != fp or record.get("receiptId") != op.get("receiptId"):
            return result("blocked", "request_conflict", ident)
        if record["state"] in STOPPED_PROJECT:
            confirmed_loss(root, record, ident)
        return from_record(record, ident)
    if op.get("revokeProjects") and op["receiptId"] in index(root, "project-receipts.json", {}):
        return result("blocked", "receipt_conflict", ident)
    if op["bootId"] != ident["bootId"]:
        return result("blocked", "boot_mismatch", ident)
    if op["generation"] < index(root, "fence.json", {}).get(op["name"], 0):
        return result("blocked", "stale_generation", ident)
    check_workdir(op["workdir"])
    if len(index(root, "active.json", [])) >= op["slots"]:
        return result("blocked", "no_capacity", ident)
    if len(os.listdir(os.path.join(root, "jobs"))) >= op["maxJobs"]:
        return result("blocked", "state_full", ident)
    if op.get("project"):
        sweep(root)
        held = {n for area in ("work", "results") for n in os.listdir(private_child(root, area))
                if SEALED.fullmatch(n)}
        if len(held) >= op["keepResults"]:
            return result("blocked", "results_full", ident)
    return None


def stage_owner():
    """Uma identificação incompleta impede preparar um projeto novo."""
    try:
        start = proc_start(os.getpid())
    except (IndexError, UnicodeError):
        # Leitura truncada de /proc ou texto ilegível de ps.
        start = None
    if not start:
        raise Stop("blocked", "process_identity_unavailable")
    return start


def op_submit(op):
    ident = identify(op)
    root = state_root()
    fp = fingerprint(op)
    project, base, stage, owner = op.get("project"), None, None, None
    if project:
        if op.get("revokeProjects") and (not op.get("receiptId") or op.get("identity") != "host"
                                        or not revocation_supported()):
            raise Stop("blocked", "revocation_unavailable")
        stream = sys.stdin.buffer
        manifest, data = stream.read(project["manifestBytes"]), stream.read(project["bytes"])
        # Um pedido repetido ou sem vaga é respondido antes de escrever a revisão.
        with Lock(root):
            answer = admission(op, ident, root, fp)
        if answer:
            return answer
        owner = stage_owner()
        source, files = open_source(manifest, data, project["sha256"])
        stage = stage_source(root, files, owner)
        base = {p: (mode, blob, sha, len(body)) for p, (mode, blob, sha, body) in files.items()}
        project = {k: project[k] for k in ("name", "sha256", "artifacts", "changes", "toolPath",
                                           "resultBytes")}
        project.update(revision=source["revision"], tree=source["tree"])
        del manifest, data, files
    try:
        with Lock(root):
            answer = admission(op, ident, root, fp)
            if answer:
                return answer
            record = admit(op, ident, root, fp, project, owner)
            if stage:
                os.rename(stage, work_dir(root, op["requestId"]))
                stage = None
            save_record(root, record)
            set_index(root, "active.json", [*index(root, "active.json", []), op["requestId"]])
    finally:
        if stage:
            remove_tree(stage)
    launch(root, record, base)
    with Lock(root):
        record = load_record(root, op["requestId"])
    return from_record(record, ident, None)


def admit(op, ident, root, fp, project, owner):
    """Com o bloqueio: fixa a geração e prepara o registo e a pasta privada do pedido."""
    start = stage_owner() if project else proc_start(os.getpid())
    if project and start != owner:
        raise Stop("blocked", "process_identity_unavailable")
    fence = index(root, "fence.json", {})
    fence[op["name"]] = max(fence.get(op["name"], 0), op["generation"])
    set_index(root, "fence.json", fence)
    record = {k: op[k] for k in ("requestId", "name", "generation", "environmentId",
                                 "externalId", "argv", "workdir", "maxSeconds", "logBytes",
                                 "keepLogs")}
    record.update(version=VERSION, fingerprint=fp, state="starting",
                  bootId=ident["bootId"], createdAt=int(time.time()),
                  agentPid=os.getpid(), agentStart=start)
    if "receiptId" in op:
        record["receiptId"] = op["receiptId"]
    if project:
        record.update(project=project, logReplyBytes=op["logReplyBytes"])
        if op.get("revokeProjects"):
            record["revokeProjects"] = True
            receipts = index(root, "project-receipts.json", {})
            receipts[record["receiptId"]] = record["requestId"]
            set_index(root, "project-receipts.json", receipts)
    try:
        # Uma pasta sem registo resulta de um agente interrompido antes de gravar.
        os.mkdir(job_dir(root, op["requestId"]), 0o700)
    except FileExistsError:
        safe_dir(job_dir(root, op["requestId"]), private=True)
    return record


def launch(root, record, base=None):
    """Inicia o supervisor fora da sessão e espera pela confirmação do arranque."""
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(read_end)
            os.setsid()
            if os.fork() == 0:
                # O observador e o supervisor têm de fechar o canal do agente.
                # Só o supervisor conserva o descritor de confirmação de arranque.
                detach(write_end)
                if record.get("project") and record.get("receiptId") and subreaper():
                    observe_project(root, record, write_end, base)
                    os._exit(0)
                if record.get("revokeProjects"):
                    finish(root, record["requestId"], state="spawn_failed")
                    os._exit(0)
                supervise(root, record, write_end, base)
        finally:
            os._exit(0)
    os.close(write_end)
    os.waitpid(pid, 0)
    deadline = time.monotonic() + ACK_SECONDS
    while time.monotonic() < deadline:
        ready, _, _ = select.select([read_end], [], [], 0.2)
        if ready and not os.read(read_end, 64):
            break
    os.close(read_end)


# ------------------------------------------------------------ projetos aprovados
#
# O controlador também usa as funções desta secção que não tocam no estado.


class Refused(Exception):
    """O resultado não pode ser selado. A razão nunca contém nomes nem conteúdo."""


def safe_rel(path):
    """Caminho relativo e normalizado, sem `.git` nem caracteres de controlo."""
    if not isinstance(path, str) or not path or len(path) > 1024:
        return False
    if re.search(r"[\x00-\x1f\x7f\\]", path):
        return False
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    parts = path.split("/")
    return len(parts) <= 64 and all(
        p not in ("", ".", "..") and p.lower() != ".git" and len(p.encode()) <= 255 for p in parts)


def matches(path, patterns):
    """Uma entrada é um ficheiro exato ou, com `/` final, tudo o que está nessa pasta."""
    return any(path.startswith(p) if p.endswith("/") else path == p for p in patterns)


def git_hash(kind, body, bits):
    algo = hashlib.sha1 if bits == 40 else hashlib.sha256
    return algo(b"%s %d\0" % (kind.encode(), len(body)) + body).hexdigest()


def git_tree(files, bits):
    """ID da árvore Git de {caminho: (modo, blob)}, calculado sem invocar o Git."""
    top = {}
    for path, leaf in files.items():
        node = top
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise ValueError("tree")
        if parts[-1] in node:
            raise ValueError("tree")
        node[parts[-1]] = leaf

    def write(node):
        rows = []
        for name, leaf in node.items():
            raw = name.encode()
            if isinstance(leaf, dict):
                rows.append((raw + b"/", b"40000 " + raw + b"\0" + bytes.fromhex(write(leaf))))
            else:
                rows.append((raw, leaf[0].encode() + b" " + raw + b"\0" + bytes.fromhex(leaf[1])))
        return git_hash("tree", b"".join(row for _, row in sorted(rows)), bits)

    return write(top)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def open_source(manifest, data, digest_hex):
    """Confirma o resumo aprovado, cada ficheiro e a árvore Git da revisão."""
    if hashlib.sha256(manifest).hexdigest() != digest_hex:
        raise Stop("blocked", "source_mismatch")
    try:
        doc = json.loads(manifest)
        files, offset = {}, 0
        for path, mode, size, sha in doc["files"]:
            body = data[offset:offset + size]
            offset += size
            if (not safe_rel(path) or path in files or mode not in ("100644", "100755")
                    or len(body) != size or hashlib.sha256(body).hexdigest() != sha):
                raise ValueError("file")
            files[path] = (mode, git_hash("blob", body, len(doc["tree"])), sha, body)
        if (doc["format"] != SOURCE_FORMAT or offset != len(data) or not files
                or git_tree({p: f[:2] for p, f in files.items()}, len(doc["tree"])) != doc["tree"]):
            raise ValueError("tree")
    except (ValueError, KeyError, TypeError):
        raise Stop("blocked", "source_mismatch") from None
    return doc, files


def private_child(root, name):
    path = os.path.join(root, name)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    safe_dir(path, private=True)
    return path


def remove_tree(path):
    """Apaga uma pasta deste adaptador. As caches podem deixar pastas só de leitura."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        return False
    try:
        os.chmod(path, 0o700)
        for base, dirs, _ in os.walk(path):
            for name in dirs:
                child = os.path.join(base, name)
                if not os.path.islink(child):
                    os.chmod(child, 0o700)
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)
    return not os.path.lexists(path)


def sweep(root):
    """Com o bloqueio: retira pastas de pedidos terminados ou de agentes interrompidos."""
    work = private_child(root, "work")
    for name in os.listdir(work):
        path = os.path.join(work, name)
        if SEALED.fullmatch(name):
            record = read_json(os.path.join(root, "jobs", name, "job.json"), None)
            # Ausência de recibo ou perda do supervisor nunca equivalem a descarte.
            if record and record.get("state") in ("exited", "spawn_failed") and not record.get("terminalLoss"):
                remove_tree(path)
        elif re.fullmatch(r"stage-[1-9][0-9]{0,9}-[0-9a-f]{16}", name):
            # Uma falha de ps ou de /proc não demonstra que o dono saiu.
            # Em caso de reutilização do PID, adiar a limpeza é seguro.
            pid = int(name.split("-")[1])
            if pid == os.getpid():
                continue
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                remove_tree(path)
            except (OSError, OverflowError):
                pass


def stage_source(root, files, owner):
    """Escreve a revisão numa pasta nova, sem seguir ligações nem substituir ficheiros."""
    mark = hashlib.sha256(owner.encode()).hexdigest()[:16]
    stage = os.path.join(private_child(root, "work"), f"stage-{os.getpid()}-{mark}")
    try:
        os.mkdir(stage, 0o700)
    except OSError:
        # Nenhuma pasta preexistente pertence a esta tentativa.
        raise Stop("blocked", "workspace_unavailable") from None
    try:
        for part in ("src", "home", "tmp"):
            os.mkdir(os.path.join(stage, part), 0o700)
        for path, (mode, _, _, body) in files.items():
            target = os.path.join(stage, "src", path)
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o700 if mode == "100755" else 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
    except OSError:
        # Inclui disco cheio e nomes que colidem num sistema sem distinção de maiúsculas.
        remove_tree(stage)
        raise Stop("blocked", "workspace_unavailable") from None
    return stage


def scan(top):
    """Ficheiros regulares e restantes entradas. Nunca segue uma ligação simbólica."""
    files, other, pending, seen = {}, set(), [""], 0
    while pending:
        rel = pending.pop()
        with os.scandir(os.path.join(top, rel)) as entries:
            for entry in entries:
                seen += 1
                if seen > MAX_ENTRIES:
                    raise Refused("result_too_large")
                path = rel + entry.name
                info = entry.stat(follow_symlinks=False)
                if entry.name.lower() == ".git":
                    other.add(path)
                elif stat.S_ISDIR(info.st_mode):
                    pending.append(path + "/")
                elif stat.S_ISREG(info.st_mode):
                    files[path] = info
                else:
                    other.add(path)
    return files, other


class Bundle:
    """Conteúdos a selar, por ordem, com limites de ficheiros e de bytes."""

    def __init__(self, top, limit):
        self.top, self.room, self.count, self.parts = top, limit, 0, []

    def read(self, path, size):
        if size > self.room:
            raise Refused("result_too_large")
        fd = os.open(os.path.join(self.top, path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            body = handle.read(self.room + 1)
        if len(body) > self.room:
            raise Refused("result_too_large")
        return body

    def add(self, path, mode, body):
        if not safe_rel(path):
            raise Refused("result_unsupported")
        if SENSITIVE.search(path) or PRIVATE_KEY.search(body):
            raise Refused("result_sensitive")
        self.count += 1
        if self.count > MAX_RESULT_FILES or len(body) > self.room:
            raise Refused("result_too_large")
        self.room -= len(body)
        self.parts.append(body)
        return {"path": path, "mode": mode, "size": len(body),
                "sha256": hashlib.sha256(body).hexdigest()}


def gather(top, base, project):
    """Compara a pasta com a revisão e lê só o que a política declarou."""
    files, other = scan(top)
    declared = project["changes"] + project["artifacts"]
    parents = {path.rsplit("/", n)[0] for path in base for n in range(path.count("/") + 1)}
    if any(path in parents or matches(path, declared) for path in other):
        raise Refused("result_unsupported")
    bundle = Bundle(top, project["resultBytes"])
    bits = len(project["tree"])
    final = {path: leaf[:2] for path, leaf in base.items()}
    changes, omitted = [], sorted(other)

    def mode_of(info):
        return "100755" if info.st_mode & 0o100 else "100644"

    for path in sorted(base):
        mode, blob, sha, size = base[path]
        if path not in files:
            del final[path]
            changes.append({"path": path, "status": "D"})
            continue
        info = files[path]
        # Um ficheiro intacto não gasta o limite do resultado.
        if info.st_size == size:
            keep, bundle.room = bundle.room, max(bundle.room, size)
            body = bundle.read(path, size)
            bundle.room = keep
        else:
            body = bundle.read(path, info.st_size)
        if hashlib.sha256(body).hexdigest() == sha and mode_of(info) == mode:
            continue
        changes.append(dict(bundle.add(path, mode_of(info), body), status="M"))
        final[path] = (mode_of(info), git_hash("blob", body, bits))
    for path in sorted(set(files) - set(base)):
        if matches(path, project["changes"]):
            body = bundle.read(path, files[path].st_size)
            changes.append(dict(bundle.add(path, mode_of(files[path]), body), status="A"))
            final[path] = (mode_of(files[path]), git_hash("blob", body, bits))
        elif not matches(path, project["artifacts"]):
            omitted.append(path)
    artifacts = [bundle.add(path, mode_of(files[path]), bundle.read(path, files[path].st_size))
                 for path in sorted(files) if matches(path, project["artifacts"])]
    missing = [p for p in project["artifacts"] if not any(matches(a["path"], [p]) for a in artifacts)]
    names = [os.fsencode(p).decode("utf-8", "replace") for p in sorted(omitted)]
    return bundle, {
        "tree": git_tree(final, bits), "changes": changes, "artifacts": artifacts,
        "missing": missing, "omitted": names[:MAX_OMITTED], "omittedCount": len(names)}


def seal(root, record, base, log_bytes, reason, exit_code):
    """Guarda o resultado fora da pasta do pedido. Devolve (razão final, registo do resultado)."""
    project, rid = record["project"], record["requestId"]
    target = os.path.join(private_child(root, "results"), os.path.basename(job_dir(root, rid)))
    try:
        bundle, doc = gather(os.path.join(work_dir(root, rid), "src"), base, project)
        if doc["missing"] and reason == "succeeded":
            reason = "artifact_missing"
        text = tail_bytes(job_dir(root, rid), record["logReplyBytes"])
        doc.update(
            format=RESULT_FORMAT, reason=reason, exitCode=exit_code, argv=record["argv"],
            revision=project["revision"], baseTree=project["tree"], sourceSha256=project["sha256"],
            log={"size": len(text), "sha256": hashlib.sha256(text).hexdigest(),
                 "truncated": log_bytes > len(text)},
            **{k: record[k] for k in ("requestId", "name", "generation", "environmentId",
                                      "externalId", "bootId")})
        doc["receiptId"] = record.get("receiptId", "")
        manifest = canonical(doc)
        if len(manifest) > MAX_MANIFEST:
            raise Refused("result_too_large")
        os.mkdir(target, 0o700)
        for name, parts in (("content", [*bundle.parts, text]), ("manifest.json", [manifest])):
            fd = os.open(os.path.join(target, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                for part in parts:
                    handle.write(part)
                handle.flush()
                os.fsync(handle.fileno())
        return reason, {"sha256": hashlib.sha256(manifest).hexdigest()}
    except Refused as refused:
        why = str(refused)
    except PermissionError:
        why = "result_unreadable"
    except Exception:  # noqa: BLE001 - o fim do comando é conhecido mesmo sem resultado
        why = "result_error"
    remove_tree(target)
    # Um comando que falhou conserva a sua razão. Um sucesso sem resultado não é sucesso.
    return (why if reason in ("succeeded", "artifact_missing") else reason), {"refused": why}


def work_dir(root, request_id):
    return os.path.join(root, "work", os.path.basename(job_dir(root, request_id)))


def marked_processes(token):
    """PIDs do próprio utilizador com a marca aleatória deste trabalho no ambiente."""
    mark, own, found = b"FLEET_PROJECT_RUN=" + token.encode(), os.getpid(), []
    if sys.platform.startswith("linux"):
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                if os.stat("/proc/" + pid).st_uid != os.geteuid():
                    continue
                with open("/proc/" + pid + "/environ", "rb") as handle:
                    if mark in handle.read(1 << 20).split(b"\0"):
                        found.append(int(pid))
            except OSError:
                continue
    else:
        for line in quiet(["/bin/ps", "-Eww", "-U", str(os.geteuid()), "-o", "pid=,command="]).splitlines():
            fields = line.split()
            if fields and mark.decode() in fields[1:]:
                found.append(int(fields[0]))
    return [pid for pid in found if pid != own]


def stop_leftovers(token):
    """Termina o que saiu do grupo do trabalho, por exemplo o daemon de uma ferramenta."""
    for _ in range(3):
        pids = marked_processes(token)
        if not pids:
            return True
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.2)
    return not marked_processes(token)


def project_env(record, folder, token):
    project, env = record["project"], job_env(record)
    env.update(HOME=os.path.join(folder, "home"), TMPDIR=os.path.join(folder, "tmp"),
               PATH=":".join([*project["toolPath"], env["PATH"]]),
               FLEET_PROJECT_NAME=project["name"], FLEET_PROJECT_REVISION=project["revision"],
               FLEET_PROJECT_SHA256=project["sha256"], FLEET_PROJECT_RUN=token)
    return env


# ------------------------------------------------------------------- supervisor


def job_env(record):
    home = os.path.expanduser("~")
    try:
        user = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        user = ""
    env = {
        "PATH": f"{home}/.local/bin:{JOB_PATH}",
        "HOME": home,
        "LANG": "C.UTF-8",
        "FLEET_COMPUTE_REQUEST_ID": record["requestId"],
        "FLEET_COMPUTE_NAME": record["name"],
        "FLEET_COMPUTE_GENERATION": str(record["generation"]),
    }
    if user:
        env.update(USER=user, LOGNAME=user)
    return env


class Log:
    """Duas metades em rotação: o total nunca passa de `logBytes` e o fim fica sempre."""

    def __init__(self, folder, cap):
        self.path = os.path.join(folder, "log")
        self.old = os.path.join(folder, "log.1")
        self.half = max(cap // 2, 4096)
        self.size = self.total = 0
        self.fd = self._open()

    def _open(self):
        return os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)

    def write(self, data):
        self.total += len(data)
        while data:
            if self.size >= self.half:
                os.close(self.fd)
                os.replace(self.path, self.old)
                self.fd, self.size = self._open(), 0
            chunk = data[: self.half - self.size]
            os.write(self.fd, chunk)
            self.size += len(chunk)
            data = data[len(chunk):]

    def close(self):
        os.close(self.fd)


def finish(root, request_id, **fields):
    with Lock(root):
        finish_locked(root, load_record(root, request_id), **fields)


def finish_locked(root, record, **fields):
    request_id = record["requestId"]
    record.pop("closing", None)
    record.update(fields, finishedAt=int(time.time()))
    save_record(root, record)
    set_index(root, "active.json",
              [r for r in index(root, "active.json", []) if r != request_id])
    finished = [*index(root, "finished.json", []), request_id]
    keep = record.get("keepLogs", 100)
    for old in finished[:-keep]:
        folder = job_dir(root, old)
        for name in ("log", "log.1"):
            try:
                os.unlink(os.path.join(folder, name))
            except FileNotFoundError:
                pass
        expired = load_record(root, old)
        if expired is not None:
            expired["logsExpired"] = True
            save_record(root, expired)
    set_index(root, "finished.json", finished[-keep:])


def detach(ack):
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    keep = sorted({0, 1, 2, ack})
    for low, high in zip(keep, [*keep[1:], 65536]):
        os.closerange(low + 1, high)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    os.umask(0o077)


def subreaper():
    """Só oferece prova terminal se o próprio kernel confirmar a adoção de órfãos."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        prctl = ctypes.CDLL(None).prctl
        prctl.argtypes = [ctypes.c_int]
        enabled, zero = ctypes.c_int(), ctypes.c_ulong(0)
        # PR_SET_CHILD_SUBREAPER, PR_GET_CHILD_SUBREAPER (linux/prctl.h).
        return (prctl(36, ctypes.c_ulong(1), zero, zero, zero) == 0
                and prctl(37, ctypes.byref(enabled), zero, zero, zero) == 0 and enabled.value == 1)
    except (ImportError, AttributeError, OSError):
        return False


def revocation_supported():
    if not sys.platform.startswith("linux"):
        return False
    try:
        pid = os.getpid()
        with open(f"/proc/self/task/{pid}/children") as stream:
            stream.read(1)
        fd = os.pidfd_open(pid)
        try:
            signal.pidfd_send_signal(fd, 0)
        finally:
            os.close(fd)
        return True
    except (AttributeError, OSError):
        return False


def child_start(pid):
    """O chamador só pode controlar um filho direto, ainda por recolher."""
    try:
        with open(f"/proc/{pid}/stat") as stream:
            fields = stream.read().rpartition(")")[2].split()
        if fields[0] not in ("Z", "X") and int(fields[1]) == os.getpid():
            return fields[19]
    except (FileNotFoundError, ProcessLookupError):
        pass
    return None


def signal_project_child(pid, start, sig):
    if not start or child_start(pid) != start:
        return False
    try:
        fd = os.pidfd_open(pid)
        try:
            if child_start(pid) != start:
                return False
            signal.pidfd_send_signal(fd, sig)
            return True
        finally:
            os.close(fd)
    except ProcessLookupError:
        return False


def project_stop_order(root, record, decision=None):
    """Com o bloqueio. Uma ordem já aceite, a expiração ou o selo vencem uma só vez."""
    if not record.get("revokeProjects") or record["state"] != "running" or record.get("projectSealing"):
        return None
    order = record.get("projectRevocation")
    if order:
        loss_require(order["identity"] == loss_identity(record)
                     and order["sourceSha256"] == record["project"]["sha256"]
                     and order["reason"] in STOPPED_PROJECT)
        if decision and order["id"] != decision and order["reason"] != "expired":
            raise Stop("blocked", "revocation_conflict")
        return order
    now = time.monotonic_ns()
    expired = now >= record["deadlineNs"]
    if not decision and not expired:
        return None
    identity = loss_identity(record)
    loss_require(all(identity.values()) and not record.get("terminalLoss")
                 and record["fingerprint"] == fingerprint(record)
                 and record["argv"][:3] == [PROJECT, record["project"]["name"], "sha256:"+record["project"]["sha256"]]
                 and index(root, "project-receipts.json", {}).get(record["receiptId"]) == record["requestId"]
                 and index(root, "active.json", []).count(record["requestId"]) == 1
                 and index(root, "fence.json", {}).get(record["name"]) == record["generation"])
    if expired:
        decision = hashlib.sha256(canonical(["expired", identity, record["deadlineNs"]])).hexdigest()
    order = dict(id=decision, requestedAtNs=now, reason="expired" if expired else "revoked",
                 identity=identity, sourceSha256=record["project"]["sha256"])
    record["projectRevocation"] = order
    save_record(root, record)
    fd = os.open(job_dir(root, record["requestId"]), os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return order


def requested_stop(root, rid):
    with Lock(root):
        return project_stop_order(root, load_record(root, rid))


def reap_project_children(root, record, supervisor):
    """O subreaper adota também netos que mudaram de sessão. Nunca sinaliza o supervisor."""
    status, sent = None, {}
    controlled = record.get("revokeProjects")
    while True:
        try:
            # Linux __WALL inclui filhos clone com outro sinal de saída.
            pid, code = os.waitpid(-1, 0x40000000 | (os.WNOHANG if controlled else 0))
        except ChildProcessError:
            return status
        if pid:
            sent.pop(pid, None)
            if pid == supervisor and status is None and (os.WIFEXITED(code) or os.WIFSIGNALED(code)):
                status = code
            continue
        if requested_stop(root, record["requestId"]):
            with open(f"/proc/self/task/{os.getpid()}/children") as stream:
                children = [int(value) for value in stream.read().split()]
            for child in children:
                if child == supervisor and status is None:
                    continue
                start = child_start(child)
                if start and child not in sent:
                    if signal_project_child(child, start, signal.SIGTERM):
                        sent[child] = (start, time.monotonic())
                elif child in sent and time.monotonic() >= sent[child][1] + TERM_GRACE:
                    signal_project_child(child, sent[child][0], signal.SIGKILL)
        time.sleep(.05)


def observe_project(root, record, ack, base):
    """Fica acima do supervisor. Um filho destacado também tem de terminar."""
    rid = record["requestId"]
    with Lock(root):
        if load_record(root, rid) != record:
            return
        record.update(observerPid=os.getpid(), observerStart=proc_start(os.getpid()))
        save_record(root, record)
    reader, writer = os.pipe()
    start, ready = os.pipe()
    supervisor = os.fork()
    if supervisor == 0:
        os.close(reader)
        os.close(ready)
        if os.read(start, 1) != b"1":
            os._exit(1)
        os.close(start)
        supervise(root, record, ack, base, writer)
    os.close(start)
    os.close(writer)
    os.close(ack)
    record.update(supervisorPid=supervisor, supervisorStart=proc_start(supervisor))
    os.write(ready, b"1")
    os.close(ready)
    status = reap_project_children(root, record, supervisor)
    completion = os.read(reader, 4096)
    os.close(reader)
    if record.get("revokeProjects"):
        with Lock(root):
            current = load_record(root, rid)
            if (not current or current["state"] != "running" or status is None
                    or any(current.get(k) != v for k, v in record.items() if k != "state")):
                return
            if project_stop_order(root, current):
                finish_revoked_project(root, current, status)
                return
            # Fechar a janela de revogação antes de ler o primeiro artefacto.
            current["projectSealing"] = True
            save_record(root, current)
    if status == 0 and completion:
        # Este canal privado fecha no exec do programa. Só o supervisor envia
        # o fim. Nenhum dado do projeto é lido até desaparecer o último filho.
        with Lock(root):
            current = load_record(root, rid)
            if (not current or not current.get("closing") or current["state"] != "running"
                    or any(current.get(k) != v for k, v in record.items() if k != "state")):
                return
        close_project(root, record, base, **json.loads(completion))
    elif status is not None:
        record_loss(root, record, supervisor, status)


def close_project(root, record, base, log_bytes, reason, exit_code, stopped):
    rid = record["requestId"]
    reason, result_info = seal(root, record, base, log_bytes, reason, exit_code)
    clean = remove_tree(work_dir(root, rid)) and stopped
    finish(root, rid, state="exited", exitCode=exit_code, reason=reason, result=result_info, clean=clean)


def supervise(root, record, ack, base=None, writer=None):
    """Nunca regressa. Corre o argv sem shell, limita os logs e regista o fim."""
    try:
        rid = record["requestId"]
        with Lock(root):
            current = load_record(root, rid)
            current.update(supervisorPid=os.getpid(), supervisorStart=proc_start(os.getpid()))
            save_record(root, current)
        folder = job_dir(root, rid)
        log = Log(folder, record["logBytes"])
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        cwd, argv, env, token = record["workdir"], record["argv"], job_env(record), ""
        if "project" in record:
            token = os.urandom(32).hex()
            folder = work_dir(root, rid)
            cwd, argv = os.path.join(folder, "src"), argv[3:]
            env = project_env(record, folder, token)
        child = os.fork()
        if child == 0:
            try:
                os.setpgid(0, 0)
                os.chdir(cwd)
                os.dup2(out_w, 1)
                os.dup2(out_w, 2)
                os.execvpe(argv[0], argv, env)
            except OSError as error:
                os.write(err_w, str(error.errno or 1).encode())
            finally:
                os._exit(127)
        try:
            os.setpgid(child, child)
        except OSError:
            pass
        os.close(out_w)
        os.close(err_w)
        failed = os.read(err_r, 32)
        os.close(err_r)
        if failed:
            os.waitpid(child, 0)
            log.close()
            os.close(out_r)
            if token:
                remove_tree(work_dir(root, rid))
            finish(root, rid, state="spawn_failed")
            os.close(ack)
            os._exit(0)
        with Lock(root):
            current = load_record(root, rid)
            current.update(state="running", jobPid=child, jobStart=proc_start(child),
                           startedAt=int(time.time()))
            if current.get("revokeProjects"):
                current["deadlineNs"] = time.monotonic_ns() + current["maxSeconds"] * 1_000_000_000
            save_record(root, current)
        os.close(ack)
        control = (root, rid, current["jobStart"]) if current.get("revokeProjects") else None
        code, timed_out = pump(child, out_r, log, record["maxSeconds"], control)
        log.close()
        if os.WIFEXITED(code):
            exit_code = os.WEXITSTATUS(code)
            reason = "succeeded" if exit_code == 0 else "exit_nonzero"
        else:
            exit_code = 128 + os.WTERMSIG(code)
            reason = "signaled"
        if timed_out:
            reason = "time_limit"
        if token:
            end = dict(log_bytes=log.total, reason=reason, exit_code=exit_code,
                       stopped=True if control else stop_leftovers(token))
            if writer is not None:
                with Lock(root):
                    current = load_record(root, rid)
                    current["closing"] = True
                    save_record(root, current)
                os.write(writer, canonical(end))
            else:
                close_project(root, record, base, **end)
        else:
            finish(root, rid, state="exited", exitCode=exit_code, reason=reason)
    finally:
        os._exit(0)


def pump(child, out_r, log, max_seconds, control=None):
    deadline = time.monotonic() + max_seconds
    term_at = None
    open_out = True
    while True:
        if open_out:
            ready, _, _ = select.select([out_r], [], [], 0.25)
            if ready:
                data = os.read(out_r, 65536)
                if data:
                    log.write(data)
                else:
                    open_out = False
        else:
            time.sleep(0.25)
        # WNOWAIT mantém o processo por recolher, para o grupo não ser reutilizado.
        if os.waitid(os.P_PID, child, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            break
        now = time.monotonic()
        if control:
            root, rid, start = control
            if term_at is None and requested_stop(root, rid):
                if signal_project_child(child, start, signal.SIGTERM):
                    term_at = now
            elif term_at is not None and now >= term_at + TERM_GRACE:
                signal_project_child(child, start, signal.SIGKILL)
        elif term_at is None and now >= deadline:
            kill_group(child, signal.SIGTERM)
            term_at = now
        elif term_at is not None and now >= term_at + TERM_GRACE:
            kill_group(child, signal.SIGKILL)
    # Processos deixados pelo trabalho no mesmo grupo não continuam a ocupar a vaga.
    if not control:
        kill_group(child, signal.SIGTERM)
    end = time.monotonic() + DRAIN_SECONDS
    while open_out and time.monotonic() < end:
        ready, _, _ = select.select([out_r], [], [], 0.1)
        if ready:
            data = os.read(out_r, 65536)
            if not data:
                break
            log.write(data)
    if not control:
        kill_group(child, signal.SIGKILL)
    os.close(out_r)
    _, code = os.waitpid(child, 0)
    return code, term_at is not None


def kill_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except OSError as error:
        if error.errno not in (errno.ESRCH, errno.EPERM):
            raise


# ------------------------------------------ projeto sem supervisor, Linux


def loss_require(condition):
    if not condition:
        raise Stop("uncertain", "loss_unconfirmed")


def loss_dirs(root, rid):
    name = os.path.basename(job_dir(root, rid))
    for area in ("work", "results"):
        safe_dir(os.path.join(root, area), private=True)
    return {area: os.path.join(root, area, name) for area in ("work", "results")}


def loss_tree(path):
    """Vincula o descarte à árvore observada sem abrir ou exportar ficheiros parciais."""
    def fail(_):
        raise Stop("uncertain", "loss_unconfirmed")

    try:
        root = os.lstat(path)
    except FileNotFoundError:
        return None
    safe_dir(path, private=True)
    digest = hashlib.sha256()
    count = 0

    def include(name, info):
        nonlocal count
        count += 1
        loss_require(count <= MAX_ENTRIES and info.st_dev == root.st_dev and info.st_uid == os.geteuid()
                     and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1))
        digest.update(canonical([name, info.st_dev, info.st_ino, info.st_mode, info.st_size,
                                 info.st_mtime_ns, info.st_ctime_ns]))

    include(".", root)
    for folder, dirs, files, fd in os.fwalk(path, onerror=fail, follow_symlinks=False):
        dirs.sort()
        for name in sorted(dirs + files):
            include(os.path.relpath(os.path.join(folder, name), path),
                    os.stat(name, dir_fd=fd, follow_symlinks=False))
    loss_require(count > 0 and os.path.samestat(os.lstat(path), root))
    return digest.hexdigest()


def loss_identity(record):
    fields = ("requestId", "name", "generation", "environmentId", "externalId", "bootId",
              "receiptId", "fingerprint", "observerPid", "observerStart", "supervisorPid",
              "supervisorStart", "jobPid", "jobStart", "startedAt")
    bound = {key: record[key] for key in fields}
    bound["workdirSha256"] = hashlib.sha256(os.fsencode(record["workdir"])).hexdigest()
    return bound


def record_loss(root, original, supervisor, code):
    """Único escritor da declaração. A vaga fica ocupada até à resolução explícita."""
    rid = original["requestId"]
    with Lock(root):
        record = load_record(root, rid)
        if (not record or record["state"] != "running" or record.get("supervisorPid") != supervisor
                or "terminalLoss" in record or "result" in record or "exitCode" in record
                or any(record.get(k) != v for k, v in original.items() if k != "state")
                or not all(loss_identity(record).values())):
            return
        write_loss(root, record, code, "supervisor_lost")
        save_record(root, record)


def write_loss(root, record, code, reason):
    rid = record["requestId"]
    folder = job_dir(root, rid)
    safe_dir(folder, private=True)
    proof = dict(version=1, reason=reason, identity=loss_identity(record),
                 supervisorWaitStatus=code, sourceSha256=record["project"]["sha256"],
                 descendantsExited=True, trees={k: loss_tree(path) for k, path in loss_dirs(root, rid).items()})
    if reason in STOPPED_PROJECT:
        proof["projectRevocation"] = record["projectRevocation"]
    raw = canonical(proof)
    fd = os.open(os.path.join(folder, "loss.json"),
                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    record["terminalLoss"] = hashlib.sha256(raw).hexdigest()


def finish_revoked_project(root, record, code):
    """Chamado só pelo observador, sob o bloqueio e após ECHILD."""
    order = record["projectRevocation"]
    loss_require(record["observerPid"] == os.getpid() and record["state"] == "running"
                 and not record.get("terminalLoss") and "result" not in record and "exitCode" not in record
                 and order["identity"] == loss_identity(record) and order["reason"] in STOPPED_PROJECT)
    write_loss(root, record, code, order["reason"])
    finish_locked(root, record, state=order["reason"])


def confirmed_loss(root, record, ident):
    """Com o bloqueio. Uma nova geração, outro arranque ou dados trocados invalidam a prova."""
    rid, digest = record["requestId"], record.get("terminalLoss")
    loss_require(record["state"] in ("running", "resolved", *STOPPED_PROJECT) and digest and record.get("receiptId")
                 and "exitCode" not in record and "result" not in record
                 and record["bootId"] == ident["bootId"] and record["externalId"] == ident["externalId"]
                 and index(root, "fence.json", {}).get(record["name"]) == record["generation"]
                 and not any(alive(record.get(k + "Pid"), record.get(k + "Start"))
                             for k in ("observer", "supervisor", "job")))
    folder = job_dir(root, rid)
    safe_dir(folder, private=True)
    try:
        fd = os.open(os.path.join(folder, "loss.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            loss_require(stat.S_ISREG(info.st_mode) and info.st_size < 16384 and info.st_uid == os.geteuid()
                         and info.st_nlink == 1 and not info.st_mode & 0o077)
            raw = handle.read(16384)
        loss_require(hashlib.sha256(raw).hexdigest() == digest)
        proof = json.loads(raw)
    except (OSError, ValueError):
        raise Stop("uncertain", "loss_unconfirmed") from None
    expected = record["state"] if record["state"] in STOPPED_PROJECT else "supervisor_lost"
    loss_require(isinstance(proof, dict) and canonical(proof) == raw
                 and proof.get("version") == 1 and proof.get("reason") == expected
                 and proof.get("descendantsExited") is True and proof.get("identity") == loss_identity(record)
                 and proof.get("sourceSha256") == record["project"]["sha256"])
    if expected in STOPPED_PROJECT:
        order = record.get("projectRevocation")
        loss_require(record.get("revokeProjects") is True and order and order == proof.get("projectRevocation")
                     and order["reason"] == expected and order["identity"] == proof["identity"]
                     and order["sourceSha256"] == proof["sourceSha256"])
    paths = loss_dirs(root, rid)
    for key, path in paths.items():
        actual = loss_tree(path)
        if record.get("lossDiscarded") == digest:
            loss_require(actual is None)
        elif record.get("lossDiscarding") != digest or actual is not None:
            loss_require(actual == proof["trees"][key])
    return paths


def loss_result(root, record, ident, op, forget):
    paths = confirmed_loss(root, record, ident)
    digest = record["terminalLoss"]
    loss_require(record["requestId"] not in index(root, "active.json", []))
    if not forget:
        reason = record["state"] if record["state"] in STOPPED_PROJECT else "supervisor_lost"
        return {"status": "unavailable", "reason": reason, "sha256": digest,
                "sourceSha256": record["project"]["sha256"]}
    if op.get("lossSha256") != digest or "resultSha256" in op:
        raise Stop("blocked", "loss_approval_required")
    if record.get("lossDiscarded") != digest:
        loss_require(shutil.rmtree.avoids_symlink_attacks)
        # A autorização persistida cobre a perda da resposta ou uma interrupção
        # entre as duas pastas. Uma árvore alterada volta a exigir intervenção.
        record["lossDiscarding"] = digest
        save_record(root, record)
        for path in paths.values():
            if os.path.lexists(path):
                try:
                    shutil.rmtree(path)
                except OSError:
                    raise Stop("uncertain", "discard_incomplete") from None
        loss_require(not any(os.path.lexists(path) for path in paths.values()))
        record.pop("lossDiscarding")
        record["lossDiscarded"] = digest
        save_record(root, record)
    return {"status": "discarded", "sha256": digest}


# ------------------------------------------------------------------ consultas


def existing(op, ident, root):
    record = load_record(root, op["requestId"])
    if record is None:
        raise Stop("uncertain", "not_found")
    for key in ("requestId", "name", "environmentId", "externalId"):
        if record.get(key) != op[key]:
            raise Stop("blocked", "request_conflict")
    if record.get("generation") != op["generation"]:
        raise Stop("blocked", "generation_mismatch")
    if "project" not in record and (record.get("observerPid") or record.get("terminalLoss")
                                    or (record.get("argv") or [None])[0] == PROJECT):
        raise Stop("uncertain", "loss_unconfirmed")
    if op["op"] != "resolve" or "project" in record or "receiptId" in op:
        if (record.get("receiptId") != op.get("receiptId")
                or "receiptId" in op and (op["bootId"] != record.get("bootId")
                                          or op["workdir"] != record.get("workdir"))):
            raise Stop("uncertain", "receipt_mismatch")
    if record.get("terminalLoss") and record["state"] not in ("running", "resolved", *STOPPED_PROJECT):
        raise Stop("uncertain", "loss_unconfirmed")
    if record["state"] in STOPPED_PROJECT and (not record.get("terminalLoss") or not record.get("project")):
        raise Stop("uncertain", "revocation_unconfirmed")
    return record


def op_revoke_project(op):
    ident = identify(op)
    root = state_root()
    with Lock(root):
        record = existing(op, ident, root)
        if (op.get("argv") is not None or not op.get("receiptId") or op.get("identity") != "host"
                or not record.get("revokeProjects") or not record.get("project")
                or op.get("projectSource") != record["project"]["sha256"]
                or not re.fullmatch(r"[a-f0-9]{64}", op.get("projectRevocation", ""))
                or index(root, "fence.json", {}).get(record["name"]) != record["generation"]
                or ident["bootId"] != record["bootId"] or ident["externalId"] != record["externalId"]):
            raise Stop("blocked", "revocation_not_allowed")
        if record["state"] in STOPPED_PROJECT:
            confirmed_loss(root, record, ident)
            if record["state"]=="revoked" and record["projectRevocation"]["id"] != op["projectRevocation"]:
                raise Stop("blocked", "revocation_conflict")
        elif record["state"] == "running" and not record.get("projectSealing"):
            if not alive(record.get("observerPid"), record.get("observerStart")) or record.get("terminalLoss"):
                raise Stop("uncertain", "revocation_unconfirmed")
            project_stop_order(root, record, op["projectRevocation"])
        elif record["state"] not in ("exited", "spawn_failed") and not record.get("projectSealing"):
            raise Stop("uncertain", "revocation_unconfirmed")
        return from_record(record, ident)


def op_status(op):
    ident = identify(op)
    root = state_root()
    with Lock(root):
        record = existing(op, ident, root)
        if ("project" in record and record["state"] in ("resolved", *STOPPED_PROJECT)
                and describe(record, ident)[0] == "failed"):
            confirmed_loss(root, record, ident)
        return from_record(record, ident)


def tail_bytes(folder, limit):
    data = b""
    for name in ("log.1", "log"):
        try:
            fd = os.open(os.path.join(folder, name), os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(0, size - limit))
            data = (data + handle.read(limit))[-limit:]
    return data


def tail(folder, limit):
    return tail_bytes(folder, limit).decode("utf-8", "replace")


def op_logs(op):
    ident = identify(op)
    root = state_root()
    with Lock(root):
        record = existing(op, ident, root)
        status, reason, code = describe(record, ident)
        if "project" in record and (status == "uncertain" or record["state"] == "resolved"
                                    or record.get("projectRevocation")):
            return with_receipt(record, result(status, reason, ident, code, ""))
    if record.get("logsExpired"):
        return with_receipt(record, result(status, "logs_expired", ident, code, ""))
    logs = tail(job_dir(root, op["requestId"]), op["logReplyBytes"])
    return with_receipt(record, result(status, reason, ident, code, logs))


def sealed(op, forget):
    """Estado do trabalho e do seu resultado selado, com o bloqueio."""
    ident = identify(op)
    root = state_root()
    with Lock(root):
        record = existing(op, ident, root)
        status, reason, code = describe(record, ident)
        doc = with_receipt(record, result(status, reason, ident, code))
        info = record.get("result") or {}
        folder = os.path.join(root, "results", os.path.basename(job_dir(root, op["requestId"])))
        if "lossSha256" in op and (not forget or record["state"] not in ("resolved", *STOPPED_PROJECT)
                                   or "project" not in record):
            raise Stop("blocked", "result_mismatch")
        if status not in ("succeeded", "failed"):
            doc["result"] = {"status": "pending"}
        elif "project" not in record:
            doc["result"] = {"status": "unavailable", "reason": "not_project"}
        elif record["state"] in ("resolved", *STOPPED_PROJECT) and record.get("terminalLoss"):
            doc["result"] = loss_result(root, record, ident, op, forget)
        elif not info.get("sha256"):
            doc["result"] = {"status": "unavailable", "reason": info.get("refused", "no_result")}
        elif info.get("discarded"):
            doc["result"] = {"status": "discarded", "sha256": info["sha256"]}
        elif forget:
            if op["resultSha256"] != info["sha256"]:
                raise Stop("blocked", "result_mismatch")
            if not remove_tree(folder):
                raise Stop("uncertain", "discard_incomplete")
            info["discarded"] = True
            save_record(root, record)
            doc["result"] = {"status": "discarded", "sha256": info["sha256"]}
        else:
            try:
                parts = []
                for name in ("manifest.json", "content"):
                    fd = os.open(os.path.join(folder, name), os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(fd, "rb") as handle:
                        parts.append(base64.b64encode(handle.read()).decode())
                doc["result"] = {"status": "sealed", "sha256": info["sha256"],
                                 "manifest": parts[0], "content": parts[1]}
            except OSError:
                doc["result"] = {"status": "unavailable", "reason": "result_lost"}
    return doc


def op_collect(op):
    return sealed(op, forget=False)


def op_discard(op):
    return sealed(op, forget=True)


def op_check(op):
    """Para o operador: identidade, pasta e ocupação, sem efeitos além do estado privado."""
    ident = identify(op)
    root = state_root()
    check_workdir(op["workdir"])
    with Lock(root):
        active = index(root, "active.json", [])
    out = result("ok", "ready" if len(active) < op["slots"] else "no_capacity", ident)
    out["active"] = len(active)
    return out


def repair_stopped_slot(root, record, ident):
    """Com o bloqueio. Uma paragem comprovada pode ter precedido a escrita da vaga."""
    confirmed_loss(root, record, ident)
    rid = record["requestId"]
    receipts = index(root, "project-receipts.json", {})
    active = index(root, "active.json", None)
    order, deadline = record["projectRevocation"], record.get("deadlineNs")
    when = order.get("requestedAtNs")
    loss_require(type(deadline) is int and deadline > 0 and type(when) is int and when > 0
                 and type(record.get("finishedAt")) is int and "closing" not in record
                 and "projectSealing" not in record and all(loss_identity(record).values())
                 and (when >= deadline) == (record["state"] == "expired")
                 and re.fullmatch(r"[a-f0-9]{64}", order.get("id", "")))
    if record["state"] == "expired":
        expected = hashlib.sha256(canonical(["expired", order["identity"], deadline])).hexdigest()
        loss_require(order["id"] == expected)
    loss_require(isinstance(receipts, dict) and receipts.get(record["receiptId"]) == rid
                 and list(receipts.values()).count(rid) == 1
                 and record["fingerprint"] == fingerprint(record)
                 and record["argv"][:3] == [PROJECT, record["project"]["name"], "sha256:"+record["project"]["sha256"]]
                 and isinstance(active, list) and all(isinstance(item, str) and item for item in active)
                 and len(set(active)) == len(active))
    if rid in active:
        loss_require("lossDiscarding" not in record and "lossDiscarded" not in record)
        # Não repetir finish_locked: não há novo fim, rotação de logs, sinal ou descarte.
        set_index(root, "active.json", [item for item in active if item != rid])
    return from_record(record, ident)


def op_resolve(op):
    """Só pelo operador: fecha um trabalho incerto cujo processo já não existe."""
    ident = identify(op)
    root = state_root()
    with Lock(root):
        record = existing(op, ident, root)
        status, reason, code = describe(record, ident)
        if "project" in record:
            if record["state"] in STOPPED_PROJECT:
                loss_require(op.get("identity") == "host")
                return repair_stopped_slot(root, record, ident)
            if record["state"] == "resolved":
                confirmed_loss(root, record, ident)
                if op["requestId"] in index(root, "active.json", []):
                    finish_locked(root, record, state="resolved")
                return from_record(record, ident)
            if status != "uncertain" or reason != "supervisor_lost":
                return from_record(record, ident)
            confirmed_loss(root, record, ident)
            loss_require(index(root, "active.json", []).count(op["requestId"]) == 1)
            finish_locked(root, record, state="resolved")
            return from_record(record, ident)
        if "receiptId" in op:
            raise Stop("blocked", "not_project")
        if status != "uncertain" or reason == "not_found":
            return result(status, reason, ident, code)
        same_boot = record.get("bootId") == ident["bootId"]
        if same_boot and alive(record.get("jobPid"), record.get("jobStart")):
            return result("uncertain", "job_alive", ident)
        finish_locked(root, record, state="resolved")
    return result("failed", "operator_resolved", ident)


OPS = {"submit": op_submit, "status": op_status, "logs": op_logs,
       "revoke-project": op_revoke_project,
       "check": op_check, "resolve": op_resolve, "collect": op_collect, "discard": op_discard}


def emit(doc):
    sys.stdout.write(MARK + json.dumps(doc, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main():
    os.umask(0o077)
    try:
        op = json.loads(sys.stdin.buffer.readline(MAX_INPUT))
        if not isinstance(op, dict) or op.get("version") != VERSION or op.get("op") not in OPS:
            raise Stop("failed", "agent_invalid")
        doc = OPS[op["op"]](op)
    except Stop as stop:
        doc = result(stop.status, stop.reason, SEEN)
    except Exception:  # noqa: BLE001 - nunca expor detalhes do destino
        doc = result("uncertain", "agent_error", SEEN)
    emit(doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
