"""Adaptador Fleet para máquinas próprias, localmente ou por SSH com chave fixada.

Lê um pedido JSON em stdin e escreve um único documento JSON em stdout. A confiança
vem apenas da configuração privada do operador. O pedido e o perfil nunca trazem
comandos, chaves ou destinos que alarguem essa confiança.
"""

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
import time
from pathlib import Path

VERSION = 1
HERE = Path(__file__).resolve().parent
PROBE = HERE / "probe.sh"
MAX_REQUEST = 64 * 1024
MAX_CONFIG = 256 * 1024

ACTIONS = (
    "adopt",
    "lookup",
    "observe",
    "bootstrap",
    "verify",
    "wake",
    "recover",
    "remove",
)
MUTATING = {"adopt", "bootstrap", "recover", "remove"}
NEEDS_ENVIRONMENT = {"observe", "verify", "bootstrap", "recover"}
NEEDS_PORT = {"observe", "verify", "recover"}
NEEDS_GENERATION = {"adopt", "bootstrap", "recover", "remove", "observe", "verify"}
REQUEST_KEYS = {
    "version",
    "action",
    "requestId",
    "name",
    "generation",
    "provider",
    "target",
    "externalId",
    "environmentId",
    "profile",
    "port",
}
PROFILE_KEYS = {
    "tools",
    "agents",
    "revision",
    "agentHomeSync",
    "server",
    "desktop",
    "scope",
    "peers",
    "cpa",
    "transport",
    "os",
}
ENTRY_KEYS = {
    "provider",
    "target",
    "hostname",
    "hostKey",
    "sshPort",
    "identityFile",
    "externalId",
    "environmentId",
    "service",
}

# Nome do perfil -> executáveis aceites. Uma ferramenta fora da lista é recusada.
TOOLS = {
    "git": ("git",),
    "gh": ("gh",),
    "node": ("node",),
    "bun": ("bun",),
    "docker": ("docker",),
    "python": ("python3",),
    "chromium": ("chromium", "chromium-browser", "google-chrome"),
    "xcode": (),
}
AGENTS = {"claude": ("claude",), "codex": ("codex",)}
LEVELS = ("required", "optional")

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
EXTERNAL = re.compile(r"h1-[0-9a-f]{32}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REVISION = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
TOKEN = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
TARGET = re.compile(r"(?:[a-z_][a-z0-9_.-]{0,31}@)?[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
HOST_KEY = re.compile(
    r"(ssh-ed25519|ecdsa-sha2-nistp(?:256|384|521)|ssh-rsa|"
    r"sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,2}"
)
UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}")
BINARY = re.compile(r"[a-z0-9][a-z0-9.+-]{0,63}")

SSH_HOST_KEY = (
    "Host key verification failed",
    "REMOTE HOST IDENTIFICATION HAS CHANGED",
    "No matching host key",
    "no matching host key type",
)
SSH_AUTH = ("Permission denied", "Too many authentication failures")
SSH_CONNECT = (
    "Connection refused",
    "Connection timed out",
    "Could not resolve hostname",
    "No route to host",
    "Network is unreachable",
    "Operation timed out",
    "Name or service not known",
    "nodename nor servname",
)
EXIT = {"ok": 0, "blocked": 3, "failed": 4, "uncertain": 5}


class Stop(Exception):
    """Resultado final antecipado. A razão é curta e nunca contém dados do destino."""

    def __init__(self, status, reason, **fields):
        super().__init__(reason)
        self.status, self.reason, self.fields = status, reason, fields


class Invalid(Exception):
    pass


def check(condition, reason="invalid_request"):
    if not condition:
        raise Invalid(reason)


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


# ---------------------------------------------------------------- pedido e perfil


def parse_profile(profile):
    check(isinstance(profile, dict), "invalid_profile")
    check(set(profile) <= PROFILE_KEYS, "invalid_profile")
    out = {"tools": {}, "agents": {}}
    for key, catalog in (("tools", TOOLS), ("agents", AGENTS)):
        items = profile.get(key, {})
        check(isinstance(items, dict), "invalid_profile")
        for name, level in items.items():
            check(level in LEVELS, "invalid_profile")
            check(
                name in catalog,
                "unsupported_tool" if key == "tools" else "unsupported_agent",
            )
            out[key][name] = level
    sync = profile.get("agentHomeSync", False)
    check(isinstance(sync, bool), "invalid_profile")
    revision = profile.get("revision", "")
    check(revision == "" or match(REVISION, revision), "invalid_profile")
    check(not sync or revision, "invalid_profile")
    out.update(agentHomeSync=sync, revision=revision)
    for key in ("server", "desktop"):
        value = profile.get(key, "")
        check(value in ("", "none", *LEVELS), "invalid_profile")
        out[key] = value
    for key in ("scope", "cpa", "transport"):
        value = profile.get(key, "")
        check(value == "" or match(TOKEN, value), "invalid_profile")
        out[key] = value
    peers = profile.get("peers", "")
    peers = [peers] if isinstance(peers, str) else peers
    check(
        isinstance(peers, list) and all(p == "" or match(TOKEN, p) for p in peers),
        "invalid_profile",
    )
    system = profile.get("os", "")
    check(system in ("", "darwin", "linux"), "invalid_profile")
    out["os"] = system
    return out


def parse_request(raw):
    check(len(raw) <= MAX_REQUEST)
    try:
        req = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Invalid("invalid_request") from None
    check(isinstance(req, dict) and set(req) <= REQUEST_KEYS)
    check(req.get("version") == VERSION and req.get("action") in ACTIONS)
    check(match(REQUEST_ID, req.get("requestId")) and match(NAME, req.get("name")))
    check(
        req.get("provider") in ("local", "ssh")
        and isinstance(req.get("target", ""), str)
    )
    action = req["action"]
    generation = req.get("generation", 0)
    check(integer(generation) and generation >= 0)
    check(action not in NEEDS_GENERATION or generation >= 1)
    external = req.get("externalId", "")
    check(isinstance(external, str) and len(external) <= 128)
    check(action != "adopt" or external)
    environment = req.get("environmentId", "")
    check(environment == "" or match(UUID, environment))
    check(action not in NEEDS_ENVIRONMENT or environment)
    port = req.get("port", 0)
    check(integer(port) and 0 <= port <= 65535)
    check(action not in NEEDS_PORT or port > 0)
    profile = req.get("profile")
    check(
        action not in ("verify", "bootstrap") or profile is not None, "invalid_profile"
    )
    req = dict(
        req,
        generation=generation,
        externalId=external,
        environmentId=environment,
        port=port,
        target=req.get("target", ""),
    )
    req["profile"] = parse_profile(profile) if profile is not None else None
    if (
        req["profile"]
        and req["profile"]["server"] == "required"
        and action == "bootstrap"
    ):
        check(port > 0)
    return req


# ------------------------------------------------------------ configuração privada


def config_path():
    custom = os.environ.get("FLEET_HOST_CONFIG")
    return Path(custom) if custom else Path.home() / ".config/fleet/hosts.json"


def private_file(path):
    """Só o dono pode ler ou alterar a configuração. Recusa ligações simbólicas."""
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


def parse_entry(entry):
    if not isinstance(entry, dict) or not set(entry) <= ENTRY_KEYS:
        return None
    provider = entry.get("provider")
    ok = match(NAME, entry.get("hostname"))
    ok &= entry.get("externalId", "") == "" or match(EXTERNAL, entry.get("externalId"))
    ok &= entry.get("environmentId", "") == "" or match(
        UUID, entry.get("environmentId")
    )
    if provider == "local":
        ok &= entry.get("target") == "local"
        ok &= not {"hostKey", "sshPort", "identityFile"} & set(entry)
    elif provider == "ssh":
        ok &= match(TARGET, entry.get("target")) and match(
            HOST_KEY, entry.get("hostKey")
        )
        port = entry.get("sshPort", 22)
        ok &= integer(port) and 0 < port <= 65535
        identity = entry.get("identityFile", "")
        ok &= isinstance(identity, str) and not re.search(r"[\s\x00-\x1f]", identity)
        ok &= identity == "" or os.path.isabs(os.path.expanduser(identity))
    else:
        return None
    service = entry.get("service")
    if service is not None:
        ok &= isinstance(service, dict) and (
            set(service) == {"manager", "unit"}
            and service["manager"] == "systemd"
            or set(service) == {"manager", "label"}
            and service["manager"] == "launchd"
        )
        ok &= ok and match(UNIT, service.get("unit") or service.get("label"))
    return entry if ok else None


def load_entry(name, path=None):
    raw = private_file(path or config_path())
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Stop("blocked", "config_invalid") from None
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or not isinstance(data.get("hosts"), dict)
    ):
        raise Stop("blocked", "config_invalid")
    if name not in data["hosts"]:
        raise Stop("blocked", "not_configured")
    entry = parse_entry(data["hosts"][name])
    if entry is None:
        raise Stop("blocked", "config_invalid")
    return entry


# -------------------------------------------------------------------- transporte


class LocalRunner:
    ssh = False

    def run(self, argv, stdin, timeout):
        env = dict(os.environ, LC_ALL="C")
        done = subprocess.run(
            argv,
            check=False,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            cwd=Path.home(),
        )
        return done.returncode, done.stdout, done.stderr


class SshRunner:
    """Usa só a chave fixada na configuração. Não lê nem escreve known_hosts do utilizador."""

    ssh = True

    def __init__(self, name, entry):
        self.name, self.entry = name, entry

    def argv(self, known_hosts, remote):
        kind = self.entry["hostKey"].split()[0]
        algorithms = "rsa-sha2-512,rsa-sha2-256" if kind == "ssh-rsa" else kind
        argv = [
            "ssh",
            "-F",
            "/dev/null",
            "-T",
            "-x",
            "-a",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=3",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={known_hosts}",
            "-o",
            "GlobalKnownHostsFile=/dev/null",
            "-o",
            f"HostKeyAlias=fleet-host-{self.name}",
            "-o",
            f"HostKeyAlgorithms={algorithms}",
            "-o",
            "CheckHostIP=no",
            "-o",
            "UpdateHostKeys=no",
            "-o",
            "VerifyHostKeyDNS=no",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ForwardX11=no",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ControlMaster=no",
            "-o",
            "ControlPath=none",
            "-o",
            "RequestTTY=no",
            "-o",
            "LogLevel=ERROR",
            "-p",
            str(self.entry.get("sshPort", 22)),
        ]
        if self.entry.get("identityFile"):
            argv += [
                "-i",
                os.path.expanduser(self.entry["identityFile"]),
                "-o",
                "IdentitiesOnly=yes",
            ]
        return [*argv, "--", self.entry["target"], shlex.join(remote)]

    def run(self, argv, stdin, timeout):
        folder = tempfile.mkdtemp(prefix="fleet-host-")
        try:
            known = Path(folder) / "known_hosts"
            known.write_text(f"fleet-host-{self.name} {self.entry['hostKey']}\n")
            done = subprocess.run(
                self.argv(known, argv),
                check=False,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return done.returncode, done.stdout, done.stderr
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def runner_for(name, entry):
    return SshRunner(name, entry) if entry["provider"] == "ssh" else LocalRunner()


def call(runner, argv, stdin, timeout, mutating):
    """Executa um passo. Um efeito sem resposta fica `uncertain`, nunca repetido."""
    try:
        code, out, err = runner.run(argv, stdin, timeout)
    except subprocess.TimeoutExpired:
        raise Stop("uncertain" if mutating else "failed", "timeout") from None
    except OSError:
        raise Stop("failed", "transport_unavailable") from None
    if runner.ssh and code == 255:
        if any(s in err for s in SSH_HOST_KEY):
            raise Stop("blocked", "host_key_mismatch")
        if any(s in err for s in SSH_AUTH):
            raise Stop("blocked", "ssh_auth_failed")
        if any(s in err for s in SSH_CONNECT) or not mutating:
            raise Stop("failed", "unreachable")
        raise Stop("uncertain", "transport_lost")
    return code, out


def script():
    return PROBE.read_text()


def parse_facts(text, mutating=False):
    lines = text.splitlines()
    if not lines or lines[0] != "fleet-host=1" or lines[-1] != "end=1":
        raise Stop("uncertain" if mutating else "failed", "probe_incomplete")
    facts = {}
    for line in lines[1:-1]:
        key, sep, value = line.partition("=")
        if not sep or key in facts or not re.fullmatch(r"[a-z0-9.-]{1,80}", key):
            raise Stop("uncertain" if mutating else "failed", "probe_invalid")
        facts[key] = value
    return facts


def probe(runner, port=0, binaries=()):
    code, out = call(
        runner, ["sh", "-s", "--", "probe", str(port), *binaries], script(), 30, False
    )
    if code != 0:
        raise Stop("failed", "probe_failed")
    return parse_facts(out)


# ---------------------------------------------------------------------- identidade


def digest(prefix, *parts):
    return prefix + hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def parse_marker(value):
    if value in ("", "-"):
        return None
    parts = value.split(":")
    if (
        len(parts) != 4
        or parts[0] != "v1"
        or not match(NAME, parts[1])
        or not parts[2].isdigit()
        or not match(EXTERNAL, parts[3])
    ):
        raise Stop("blocked", "marker_invalid")
    return {"name": parts[1], "generation": int(parts[2]), "externalId": parts[3]}


def marker_text(name, generation, externalId):
    return f"v1:{name}:{generation}:{externalId}"


def identify(entry, facts, req):
    machine = facts.get("machine", "").strip().lower()
    if len(machine) < 16 or not re.fullmatch(r"[0-9a-f-]+", machine):
        raise Stop("blocked", "identity_unavailable")
    names = {
        facts.get("hostname", "").split(".")[0].lower(),
        facts.get("alias", "").lower(),
    }
    if entry["hostname"] not in names:
        raise Stop("blocked", "hostname_mismatch")
    external = digest("h1-", "fleet-host-v1", machine)
    boot = facts.get("boot", "").strip().lower()
    result = {
        "externalId": external,
        "bootId": digest("b1-", "fleet-boot-v1", machine, boot) if boot else "",
    }
    for expected in (entry.get("externalId", ""), req["externalId"]):
        if expected and expected != external:
            raise Stop("blocked", "identity_mismatch", **result)
    environment = facts.get("environment", "").strip().lower()
    result["environmentId"] = environment if match(UUID, environment) else ""
    pinned = entry.get("environmentId", "")
    if pinned and result["environmentId"] and pinned != result["environmentId"]:
        raise Stop("blocked", "environment_mismatch", **result)
    marker = parse_marker(facts.get("marker", ""))
    if marker and marker["externalId"] != external:
        raise Stop("blocked", "marker_mismatch", **result)
    result["marker"] = marker
    return result


def same_environment(ident, req, entry):
    """O ambiente T3 esperado tem de existir. Nunca se cria uma identidade nova."""
    observed = ident["environmentId"]
    if not observed:
        raise Stop("blocked", "t3_identity_missing", **public(ident))
    for expected in (req["environmentId"], entry.get("environmentId", "")):
        if expected and expected != observed:
            raise Stop("blocked", "environment_mismatch", **public(ident))


def fence(ident, req):
    """A geração no destino impede efeitos de um pedido antigo ou de outra associação."""
    marker = ident["marker"]
    if marker is None:
        raise Stop("blocked", "not_adopted", **public(ident))
    if marker["name"] != req["name"]:
        raise Stop("blocked", "adopted_elsewhere", **public(ident))
    if marker["generation"] > req["generation"]:
        raise Stop("blocked", "stale_generation", **public(ident))
    if marker["generation"] < req["generation"]:
        raise Stop("blocked", "generation_mismatch", **public(ident))


def public(ident):
    return {
        k: ident[k] for k in ("externalId", "environmentId", "bootId") if ident.get(k)
    }


def t3_health(facts, port):
    try:
        runtime = json.loads(facts.get("runtime") or "{}")
    except ValueError:
        runtime = None
    if not isinstance(runtime, dict) or not integer(runtime.get("port")):
        return "t3_unavailable"
    if runtime["port"] != port:
        return "t3_port_mismatch"
    if facts.get("alive") != "yes" or facts.get("http") != "200":
        return "t3_unavailable"
    return ""


def binaries(profile):
    found = []
    for key, catalog in (("tools", TOOLS), ("agents", AGENTS)):
        for name in (profile or {}).get(key, {}):
            found += [b for b in catalog[name] if match(BINARY, b)]
    return sorted(set(found))


def present(facts, catalog, name):
    if name == "xcode":
        return facts.get("xcode", "").endswith(".app/Contents/Developer")
    return any(facts.get(f"bin.{b}") == "yes" for b in catalog[name])


def evaluate(facts, ident, req):
    """Devolve a primeira razão que impede `ready`, ou vazio com prova completa."""
    profile = req["profile"]
    system = facts.get("os", "").lower()
    if profile["os"] and profile["os"] != system:
        return "os_mismatch"
    if profile["server"] == "required":
        reason = t3_health(facts, req["port"])
        if reason:
            return reason
    if profile["agentHomeSync"]:
        head = facts.get("agents")
        if head is None:
            return "agent_home_missing"
        if head != profile["revision"]:
            return "revision_mismatch"
    for key, catalog, reason in (
        ("tools", TOOLS, "missing_tool"),
        ("agents", AGENTS, "missing_agent"),
    ):
        for name, level in profile[key].items():
            if level == "required" and not present(facts, catalog, name):
                return reason
    return ""


# ------------------------------------------------------------------------- ações


def act_lookup(req, entry, runner, sleep):
    ident = identify(entry, probe(runner), req)
    marker = ident["marker"]
    if marker and marker["name"] != req["name"]:
        return "blocked", "adopted_elsewhere", ident, False
    if marker and req["generation"] and marker["generation"] != req["generation"]:
        return "blocked", "generation_mismatch", ident, False
    return "ok", "adopted" if marker else "found", ident, False


def write_marker(runner, before, after):
    code, out = call(
        runner, ["sh", "-s", "--", "mark", before, after], script(), 30, True
    )
    result = parse_facts(out, mutating=True).get("result")
    if code != 0 or result not in ("done", "conflict", "refused", "failed"):
        raise Stop("uncertain", "marker_unconfirmed")
    if result == "conflict":
        raise Stop("blocked", "concurrent_change")
    if result == "refused":
        raise Stop("blocked", "marker_path_unsafe")
    if result == "failed":
        raise Stop("failed", "marker_write_failed")


def act_adopt(req, entry, runner, sleep):
    ident = identify(entry, probe(runner), req)
    if req["environmentId"] and req["environmentId"] != ident["environmentId"]:
        return "blocked", "environment_mismatch", ident, False
    marker = ident["marker"]
    if marker and marker["name"] != req["name"]:
        return "blocked", "adopted_elsewhere", ident, False
    if marker and marker["generation"] > req["generation"]:
        return "blocked", "stale_generation", ident, False
    if marker and marker["generation"] == req["generation"]:
        return "ok", "adopted", ident, False
    before = marker_text(**marker) if marker else "-"
    write_marker(
        runner, before, marker_text(req["name"], req["generation"], ident["externalId"])
    )
    return "ok", "adopted", ident, False


def act_observe(req, entry, runner, sleep):
    facts = probe(runner, req["port"])
    ident = identify(entry, facts, req)
    same_environment(ident, req, entry)
    fence(ident, req)
    reason = t3_health(facts, req["port"])
    service = entry.get("service")
    if (reason == "t3_unavailable" and service and facts.get("alive") == "no"
            and facts.get("http") in ("000", "0")):
        name = service.get("unit") or service.get("label")
        code, out = call(runner, ["sh", "-s", "--", "service", service["manager"], name],
                         script(), 15, False)
        if code == 0 and parse_facts(out).get("service") == "stopped":
            reason = "t3_stopped"
    if reason:
        return "blocked", reason, ident, False
    return "ok", "ready", ident, True


def act_verify(req, entry, runner, sleep, facts=None):
    facts = facts or probe(runner, req["port"], binaries(req["profile"]))
    ident = identify(entry, facts, req)
    same_environment(ident, req, entry)
    fence(ident, req)
    reason = evaluate(facts, ident, req)
    if reason:
        return "blocked", reason, ident, False
    return "ok", "ready", ident, True


def agent_home_apply(runner, req):
    """Delega no worker do Agent Home, que exige main limpo, revisão publicada e hooks aprovados."""
    payload = json.dumps(
        {
            "machine": req["name"],
            "op": "apply",
            "data": {
                "environment": req["environmentId"],
                "revision": req["profile"]["revision"],
                "mode": "apply",
            },
        }
    )
    argv = ["sh", "-c", 'exec python3 -B "$HOME/.agents/fleet/tool.py" worker']
    code, out = call(runner, argv, payload, 1900, True)
    try:
        result = json.loads(out)
    except ValueError:
        result = None
    if code != 0 or not isinstance(result, dict):
        raise Stop("uncertain", "agent_home_unconfirmed")
    if result.get("environment") != req["environmentId"]:
        raise Stop("uncertain", "agent_home_unconfirmed")
    if result.get("status") == "blocked":
        raise Stop("blocked", "agent_home_blocked")
    if result.get("status") != "ok" or result.get("head") != req["profile"]["revision"]:
        raise Stop("blocked", "agent_home_attention")


def act_bootstrap(req, entry, runner, sleep):
    profile = req["profile"]
    facts = probe(runner, req["port"], binaries(profile))
    ident = identify(entry, facts, req)
    same_environment(ident, req, entry)
    fence(ident, req)
    if profile["os"] and profile["os"] != facts.get("os", "").lower():
        return "blocked", "os_mismatch", ident, False
    if profile["agentHomeSync"] and facts.get("agents") != profile["revision"]:
        if facts.get("agents") is None:
            return "blocked", "agent_home_missing", ident, False
        try:
            agent_home_apply(runner, req)
        except Stop as stop:
            stop.fields = public(ident)
            raise
        facts = probe(runner, req["port"], binaries(profile))
    return act_verify(req, entry, runner, sleep, facts=facts)


def act_recover(req, entry, runner, sleep):
    facts = probe(runner, req["port"])
    ident = identify(entry, facts, req)
    same_environment(ident, req, entry)
    fence(ident, req)
    if not t3_health(facts, req["port"]):
        return "ok", "healthy", ident, True
    service = entry.get("service")
    if not service:
        return "blocked", "recovery_unconfigured", ident, False
    name = service.get("unit") or service.get("label")
    code, out = call(
        runner,
        ["sh", "-s", "--", "restart", service["manager"], name],
        script(),
        90,
        True,
    )
    result = parse_facts(out, mutating=True).get("result")
    if code != 0 or result not in ("done", "failed"):
        return "uncertain", "restart_unconfirmed", ident, False
    if result == "failed":
        return "failed", "restart_failed", ident, False
    for _ in range(15):
        sleep(2)
        try:
            facts = probe(runner, req["port"])
            after = identify(entry, facts, req)
        except Stop:
            continue
        if after["externalId"] != ident["externalId"]:
            return "blocked", "identity_mismatch", after, False
        if after["environmentId"] != req["environmentId"]:
            return "blocked", "environment_mismatch", after, False
        if not t3_health(facts, req["port"]):
            return "ok", "restarted", after, True
    return "failed", "t3_not_ready", ident, False


def act_wake(req, entry, runner, sleep):
    try:
        ident = identify(entry, probe(runner), req)
    except Stop as stop:
        if stop.reason in ("unreachable", "timeout"):
            raise Stop("blocked", "wake_unsupported") from None
        raise
    return "ok", "reachable", ident, False


def act_remove(req, entry, runner, sleep):
    ident = identify(entry, probe(runner), req)
    marker = ident["marker"]
    if marker is None:
        return "ok", "not_adopted", ident, False
    if marker["name"] != req["name"]:
        return "blocked", "adopted_elsewhere", ident, False
    if marker["generation"] != req["generation"]:
        reason = (
            "stale_generation"
            if marker["generation"] > req["generation"]
            else "generation_mismatch"
        )
        return "blocked", reason, ident, False
    write_marker(runner, marker_text(**marker), "-")
    return "ok", "removed", ident, False


HANDLERS = {
    "adopt": act_adopt,
    "lookup": act_lookup,
    "observe": act_observe,
    "bootstrap": act_bootstrap,
    "verify": act_verify,
    "wake": act_wake,
    "recover": act_recover,
    "remove": act_remove,
}


# ----------------------------------------------------------------------- entrada


def reply(status, reason, verified=False, **fields):
    out = {"version": VERSION, "status": status, "reason": reason}
    out.update(
        {
            k: v
            for k, v in fields.items()
            if k in ("externalId", "environmentId", "bootId") and v
        }
    )
    out["verified"] = bool(verified and status == "ok")
    return out


def handle(raw, config=None, make_runner=runner_for, sleep=time.sleep):
    """Processa um pedido. Devolve (documento, código de saída)."""
    try:
        req = parse_request(raw)
    except Invalid as error:
        return reply("failed", str(error)), 2
    try:
        entry = load_entry(req["name"], config)
        if entry["provider"] != req["provider"]:
            raise Stop("blocked", "provider_mismatch")
        if entry["target"] != (
            req["target"] or ("local" if req["provider"] == "local" else "")
        ):
            raise Stop("blocked", "target_mismatch")
        runner = make_runner(req["name"], entry)
        status, reason, ident, verified = HANDLERS[req["action"]](
            req, entry, runner, sleep
        )
        doc = reply(status, reason, verified, **public(ident))
    except Stop as stop:
        doc = reply(stop.status, stop.reason, **stop.fields)
    except Exception:  # noqa: BLE001 - nunca expor detalhes internos em stdout
        doc = reply(
            "uncertain" if req["action"] in MUTATING else "failed", "internal_error"
        )
    return doc, EXIT[doc["status"]]


def main():
    raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
    doc, code = handle(raw)
    sys.stdout.write(json.dumps(doc, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
