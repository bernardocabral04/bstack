#!/usr/bin/env python3
"""Ligação persistente entre duas máquinas da malha Fleet, por TLS 1.3 mútuo.

Ver docs/mesh.md. Só usa a biblioteca padrão e o openssl do sistema. Uma máquina escuta e a
outra liga, por isso quem liga não precisa de portas de entrada. O trabalho corre nos dois
sentidos: quem liga mantém ligações autenticadas à espera e quem escuta usa-as para chamar.

Uma chamada nomeia um serviço de `serve`. Nunca transporta endereços. Cada máquina decide o que
o par pode fazer nela, com validade e revogação por sentido. Cada pasta guarda uma só ligação.
"""

import argparse
import asyncio
import collections
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import platform
import pwd
import re
import secrets
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

OPENSSL, SYSTEMCTL, LOGINCTL = "/usr/bin/openssl", "/usr/bin/systemctl", "/usr/bin/loginctl"
GRANTS = ("work-in", "work-out", "manage-in", "manage-out")
MANAGE = "manage"  # serviço reservado: administração dos vínculos T3 pelo gestor Fleet
NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/@+_-]+$")
MAX_JSON = 1 << 20
MAX_GRANT = 90 * 86400
LEAF_SECONDS = 86400
SKEW = 120

GREETING = b"fleet-mesh/1 "
PARKED = 8
MAX_OPEN = 256
CHUNK = 65536
BEAT, DEAD = 5, 16
DRAIN = 300
BACKOFF, BACKOFF_MAX = 0.5, 30
REMINT_WAIT = 60


class Refused(Exception):
    """Pedido recusado sem efeitos."""


class Failed(Exception):
    """A ativação falhou. A mensagem indica se a reversão terminou."""


class Denied(ConnectionError):
    """O par, ou esta máquina, recusou a ligação ou a chamada. O texto é um código fixo."""


# ---------------------------------------------------------------- ficheiros

def digest(data):
    return hashlib.sha256(data).hexdigest()


def stamp(t=None):
    return dt.datetime.fromtimestamp(time.time() if t is None else t, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(text):
    try:
        value = dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        raise Refused("data inválida") from None
    if not value.tzinfo:
        raise Refused("data sem fuso horário")
    return value.timestamp()


def write(path, data, mode=0o600, sync=True):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if sync:
                os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        if sync:
            d = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(d)
            finally:
                os.close(d)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_json(path, value, sync=True):
    write(path, (json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode(), sync=sync)


def read_private(path):
    """Bytes de um ficheiro privado do utilizador, ou None se não existir."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise Refused(f"{Path(path).name} ilegível") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > MAX_JSON:
            raise Refused(f"{Path(path).name} tem de ser um ficheiro privado do utilizador, sem ligações")
        return f.read()


def unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("chave repetida")
    return out


def read_json(path):
    raw = read_private(path)
    if raw is None:
        return None
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise Refused(f"{Path(path).name} ilegível")
    return value


def soft_json(path):
    """Para estado informativo: um ficheiro ilegível conta como ausente."""
    try:
        return read_json(path) or {}
    except (Refused, OSError):
        return {}


def mark(path):
    """Muda sempre que o ficheiro é substituído."""
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_ino, st.st_size
    except OSError:
        return None


@contextlib.contextmanager
def locked(path, wait=True):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Refused("já está em execução") from None
        yield
    finally:
        os.close(fd)


def birth(pid):
    """Identidade do processo, para nunca confundir um PID reutilizado."""
    if not isinstance(pid, int) or pid < 2:
        return None
    if platform.system() == "Linux":
        try:
            tail = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        except OSError:
            return None
        return None if tail[0] == "Z" else f"{boot}:{tail[19]}"
    r = subprocess.run(["/bin/ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True, check=False,
                       env={"LC_ALL": "C", "TZ": "UTC"})
    state, _, started = r.stdout.strip().partition(" ")
    return None if r.returncode or not state or state.startswith("Z") else started.strip()


class Layout:
    """A pasta privada de uma ligação. Tem o nome do par."""

    def __init__(self, path):
        self.dir = Path(path)
        d = str(self.dir)
        if not SAFE_PATH.match(d) or os.path.normpath(d) != d or not NAME.match(self.dir.name):
            raise Refused("a pasta tem de ser um caminho absoluto simples que termina no nome do par")
        if os.getuid() == 0:
            raise Refused("usa a conta do utilizador, não root")
        self.keys = self.dir / "keys"  # fora do alcance do processo de gestão
        self.identity = self.keys / "identity.pem"
        self.config = self.dir / "config.json"
        self.leaf = self.keys / "leaf.pem"
        self.peer = self.dir / "peer.json"
        self.revoked = self.dir / "revoked.json"
        self.run = self.dir / "run.json"
        self.journal = self.dir / "journal.json"
        self.runner = self.dir / "fleet_mesh_link.py"
        self.manage = self.dir / "manage.sock"
        self.peer_manage = self.dir / "peer-manage.sock"
        self.lock = self.dir / ".lock"
        self.run_lock = self.dir / ".run.lock"

    def check(self):
        try:
            st = os.lstat(self.dir)
        except FileNotFoundError:
            raise Refused(f"{self.dir} não existe: usa init") from None
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise Refused("a pasta tem de ser 0700 e do utilizador, sem ligações")
        return self


def default_dir(peer):
    if not NAME.match(peer):
        raise Refused("nome do par inválido")
    home = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    return Path(home) / ".config/fleet/mesh-link" / peer


# ---------------------------------------------------------------- identidade e certificados

def uri(who):
    return f"fleet-mesh://{who['name']}/{who['generation']}/{who['environmentId']}"


def check_who(who, extra=()):
    if (not isinstance(who, dict) or set(who) != {"name", "generation", "environmentId", *extra}
            or not isinstance(who["name"], str) or not NAME.match(who["name"])
            or type(who["generation"]) is not int or not 1 <= who["generation"] <= 2**31
            or not isinstance(who["environmentId"], str) or not TOKEN.match(who["environmentId"])):
        raise Refused("identidade inválida: exige name, generation e environmentId")
    return who


def openssl(*args, cwd):
    r = subprocess.run([OPENSSL, *map(str, args)], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
                       check=False, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": str(cwd), "OPENSSL_CONF": "/dev/null"})
    if r.returncode:
        raise OSError("openssl " + str(args[0]))


CNF = """[req]
distinguished_name=dn
prompt=no
[dn]
CN={name}{suffix}
[identity]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign
subjectKeyIdentifier=hash
subjectAltName=URI:{uri}
[ca]
default_ca=issue
[issue]
database=index.txt
serial=serial
new_certs_dir=.
default_md=sha256
policy=names
unique_subject=no
x509_extensions=leaf
[names]
commonName=supplied
[leaf]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth,serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
subjectAltName=URI:{uri}
"""
EC = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-pkeyopt", "ec_param_enc:named_curve", "-nodes")


@contextlib.contextmanager
def workshop(lay, who, suffix=""):
    tmp = Path(tempfile.mkdtemp(prefix=".issue-", dir=lay.keys))
    try:
        (tmp / "c.cnf").write_text(CNF.format(name=who["name"], uri=uri(who), suffix=suffix))
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sweep(lay):
    """Uma morte a meio de uma emissão deixaria chaves em ficheiros temporários."""
    if lay.keys.is_dir():
        with locked(lay.keys / ".lock"):
            for p in lay.keys.iterdir():
                if p.name.startswith(".issue-"):
                    shutil.rmtree(p, ignore_errors=True)
                elif re.fullmatch(r"\.(leaf|identity)\.pem\.\d+\.\d+", p.name):
                    p.unlink(missing_ok=True)


def certificate(pem):
    m = re.search(r"-----BEGIN CERTIFICATE-----\n.+?\n-----END CERTIFICATE-----\n", pem, re.S)
    if not m:
        raise Refused("falta o certificado")
    return m[0]


def header(raw):
    """Metadados na primeira linha. O ficheiro muda de uma só vez, com a chave e o certificado."""
    try:
        first = raw.decode().split("\n", 1)[0]
        return json.loads(first[2:]) if first.startswith("# {") else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def create_identity(lay, who):
    """Chave de longa duração desta máquina para este par. Só assina os certificados curtos."""
    check_who(who)
    with workshop(lay, who, " identity") as tmp:  # nome diferente do emitido, ou pareceria autoassinado
        openssl("req", "-x509", *EC, "-keyout", "k", "-out", "c", "-days", "3650", "-config", "c.cnf",
                "-extensions", "identity", cwd=tmp)
        write(lay.identity, b"# " + json.dumps(who).encode() + b"\n" + (tmp / "k").read_bytes() + (tmp / "c").read_bytes())


def public(lay):
    raw = read_private(lay.identity)
    if raw is None:
        raise Refused("sem identidade: usa init")
    return check_who(header(raw)) | {"identity": certificate(raw.decode())}


def leaf_info(lay):
    try:
        raw = read_private(lay.leaf)
        info = header(raw) if raw else {}
        return info if type(info.get("counter")) is int and "notAfter" in info else {}
    except Refused:
        return {}


def issue(lay, who, seconds, until):
    """Emite o certificado seguinte. O contador cresce sempre e o par nunca aceita um anterior."""
    with locked(lay.keys / ".lock"), workshop(lay, who) as tmp:
        now = time.time()
        end = min(now + seconds, until)
        if end - now < 30:
            raise Refused("sem autorização válida para emitir um certificado")
        counter = max(leaf_info(lay).get("counter", 0) + 1, int(now))
        (tmp / "index.txt").touch()
        (tmp / "serial").write_text(f"{counter:016X}\n")
        openssl("req", "-new", *EC, "-keyout", "k", "-out", "r", "-config", "c.cnf", cwd=tmp)
        openssl("ca", "-batch", "-notext", "-config", "c.cnf", "-cert", lay.identity, "-keyfile", lay.identity,
                "-in", "r", "-out", "c", "-startdate", time.strftime("%Y%m%d%H%M%SZ", time.gmtime(now - SKEW)),
                "-enddate", time.strftime("%Y%m%d%H%M%SZ", time.gmtime(end)), cwd=tmp)
        info = {"counter": counter, "issuedAt": stamp(now), "notAfter": stamp(int(end))}
        write(lay.leaf, b"# " + json.dumps(info).encode() + b"\n" + (tmp / "k").read_bytes()
              + certificate((tmp / "c").read_text()).encode())
        return info


def tls(server, identity_pem, leaf=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False  # O nome, a geração e o ambiente são comparados em Link.verified.
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cadata=identity_pem)
    if server:
        ctx.num_tickets = 0  # Sem retoma de sessão: cada ligação apresenta o certificado.
    if leaf:
        ctx.load_cert_chain(leaf)
    return ctx


# ---------------------------------------------------------------- configuração

def endpoint(text, *, loopback):
    """`127.0.0.1:PORTA` ou `unix:/caminho`. Um serviço nunca aponta para fora da máquina."""
    if not isinstance(text, str):
        raise Refused("endereço inválido")
    if loopback and text.startswith("unix:"):
        if not SAFE_PATH.match(text[5:]) or len(text) > 100:
            raise Refused("socket inválido")
        return text[5:]
    host, _, port = text.rpartition(":")
    try:
        ok = socket.inet_aton(host) and host.count(".") == 3 and str(int(port)) == port and 0 < int(port) < 65536
    except (OSError, ValueError):
        ok = False
    if not ok or host == "0.0.0.0" or loopback and not host.startswith("127."):
        raise Refused(f"endereço inválido: {text[:80]}")
    return host, int(port)


def check_config(c):
    allowed = {"version", "self", "peer", "listen", "dial", "serve", "call", "grants", "leafSeconds", MANAGE}
    if not isinstance(c, dict) or type(c.get("version")) is not int or c["version"] != 1 or not {"self", "peer", "serve", "call", "grants"} <= set(c) <= allowed:
        raise Refused("config.json inválido")
    check_who(c["self"])
    check_who(c["peer"], ("identity",))
    if c["self"]["name"] == c["peer"]["name"] or c["self"]["environmentId"] == c["peer"]["environmentId"]:
        raise Refused("o par tem de ser outra máquina")
    try:
        if certificate(c["peer"]["identity"]) != c["peer"]["identity"]:
            raise ValueError
        ssl.PEM_cert_to_DER_cert(c["peer"]["identity"])
    except (ValueError, TypeError):
        raise Refused("a identidade do par tem de ser um único certificado") from None
    if ("listen" in c) == ("dial" in c):
        raise Refused("define listen ou dial, nunca ambos")
    if "listen" in c:
        if not isinstance(c["listen"], dict) or set(c["listen"]) != {"address", "source"}:
            raise Refused("listen exige address e source")
        endpoint(c["listen"]["address"], loopback=False)
        endpoint(str(c["listen"]["source"]) + ":1", loopback=False)
    else:
        endpoint(c["dial"], loopback=False)
    for side in ("serve", "call"):
        if not isinstance(c[side], dict) or len(c[side]) > 16:
            raise Refused(f"{side} inválido")
        for name, at in c[side].items():
            if not NAME.match(name) or name == MANAGE:
                raise Refused(f"nome de serviço inválido: {name[:40]}")
            endpoint(at, loopback=True)
    if len(set(c["call"].values())) != len(c["call"]):
        raise Refused("call repete um endereço local")
    grants = c["grants"]
    if not isinstance(grants, dict) or not grants or not set(grants) <= set(GRANTS):
        raise Refused("grants inválido")
    for g in grants.values():
        if not isinstance(g, dict) or set(g) != {"id", "issuedAt", "expiresAt"} or not TOKEN.match(str(g["id"])):
            raise Refused("autorização inválida")
        if not 0 < parse_time(g["expiresAt"]) - parse_time(g["issuedAt"]) <= MAX_GRANT:
            raise Refused("uma autorização dura no máximo 90 dias")
    life = c.setdefault("leafSeconds", LEAF_SECONDS)
    if type(life) is not int or not 120 <= life <= 7 * 86400:
        raise Refused("leafSeconds tem de estar entre 120 e 604800")
    if ("manage-in" in grants) != (MANAGE in c):
        raise Refused("manage-in e a secção manage são configurados em conjunto")
    if MANAGE in c:
        check_manage(c[MANAGE])
    return c


def check_manage(m):
    if not isinstance(m, dict) or set(m) != {"t3", "baseDir", "runIndex", "links"}:
        raise Refused("manage exige t3, baseDir, runIndex e links")
    for key in ("t3", "baseDir", "runIndex"):
        if not isinstance(m[key], str) or not SAFE_PATH.match(m[key]):
            raise Refused(f"manage.{key} tem de ser um caminho absoluto simples")
    if not isinstance(m["links"], dict) or not m["links"]:
        raise Refused("manage.links indica cada ambiente que este T3 pode vincular e o seu endereço")
    for eid, url in m["links"].items():
        if not TOKEN.match(eid) or not isinstance(url, str) or not url.startswith("http://"):
            raise Refused("manage.links inválido")
        endpoint(url[7:], loopback=True)


def load_config(lay, keys=True):
    lay.check()
    c = read_json(lay.config)
    if c is None:
        raise Refused("sem config.json: usa configure")
    check_config(c)
    if c["peer"]["name"] != lay.dir.name:
        raise Refused("a pasta tem de ter o nome do par")
    mine = public(lay) if keys else c["self"]
    if {k: mine[k] for k in c["self"]} != c["self"]:
        raise Refused("self não coincide com a identidade criada nesta pasta")
    return c


class Grants:
    """Autorizações do operador menos as revogações registadas. Em caso de dúvida, fechado."""

    def __init__(self, lay, config):
        self.lay, self.grants, self.seen = lay, config["grants"], ()
        self.cut, self.readable = {}, True
        self.changed = lambda: None

    def refresh(self):
        now = mark(self.lay.revoked)
        if now == self.seen:
            return
        try:
            doc = read_json(self.lay.revoked)
            self.cut = {k: parse_time(v["at"]) for k, v in doc["revoked"].items()} if doc else {}
            # Um ficheiro que existia e desapareceu não repõe acesso sem o operador reiniciar a ligação.
            self.readable = doc is not None or self.seen == () or self.seen is None
        except (Refused, KeyError, TypeError, AttributeError):
            self.readable = False
        self.seen = now
        self.changed()

    def why(self, name):
        """None se estiver em vigor, ou a razão da recusa."""
        self.refresh()
        g = self.grants.get(name)
        if not self.readable:
            return "revocations_unreadable"
        if not g:
            return "not_authorized"
        if name in self.cut and parse_time(g["issuedAt"]) <= self.cut[name]:
            return "revoked"
        now = time.time()
        if now >= parse_time(g["expiresAt"]):
            return "expired"
        return None if parse_time(g["issuedAt"]) <= now + SKEW else "not_yet_valid"

    def state(self):
        return {name: self.why(name) or "active" for name in self.grants}

    def until(self):
        """Fim da última autorização em vigor, ou 0."""
        return max((parse_time(g["expiresAt"]) for n, g in self.grants.items() if not self.why(n)), default=0)


def grant_for(service, way):
    return ("manage" if service == MANAGE else "work") + "-" + way


# ---------------------------------------------------------------- ligação

def tune(sock):
    """Um par que desaparece sem fechar tem de libertar a ligação em segundos, não em horas."""
    with contextlib.suppress(OSError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for name, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3), ("TCP_USER_TIMEOUT", 25000)):
            if hasattr(socket, name):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)


async def hang_up(writer, limit=5):
    writer.close()
    with contextlib.suppress(OSError, ssl.SSLError, asyncio.TimeoutError):
        await asyncio.wait_for(writer.wait_closed(), limit)


async def pump(a, b, count, back):
    """Copia nos dois sentidos até um lado terminar e fecha os dois. Não há meio fecho."""

    async def copy(reader, writer, seen):
        with contextlib.suppress(OSError, ssl.SSLError):
            while data := await reader.read(CHUNK):
                writer.write(data)
                await writer.drain()
                seen(len(data))

    tasks = [asyncio.ensure_future(copy(a[0], b[1], count)), asyncio.ensure_future(copy(b[0], a[1], back))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(hang_up(a[1], 30), hang_up(b[1], 30))  # o fim dos dados pode ainda estar a sair


class Conn:
    """Uma ligação TLS autenticada. Transporta uma só chamada, por isso nunca é reutilizada."""

    def __init__(self, reader, writer, mine, theirs, ends):
        self.reader, self.writer = reader, writer
        self.mine, self.theirs, self.ends = mine, theirs, ends
        self.grant = None  # só durante uma chamada
        self.retired = None

    def abort(self):
        if self.writer.transport:
            self.writer.transport.abort()

    def closing(self):
        return self.writer.transport.is_closing()


BROKEN = (OSError, ssl.SSLError, asyncio.TimeoutError, ValueError, asyncio.IncompleteReadError)


class Link:
    def __init__(self, lay, config, config_mark=None, notify=lambda *_: None):
        self.lay, self.config, self.notify = lay, config, notify
        self.config_mark = config_mark or mark(lay.config)
        self.listening = "listen" in config
        self.grants = Grants(lay, config)
        self.identity = config["peer"]["identity"]
        self.identity_pin = digest(ssl.PEM_cert_to_DER_cert(self.identity))
        self.serve = {n: endpoint(at, loopback=True) for n, at in config["serve"].items()}
        self.call = {n: endpoint(at, loopback=True) for n, at in config["call"].items()}
        if MANAGE in config:
            self.serve[MANAGE] = str(lay.manage)
        if "manage-out" in config["grants"]:
            self.call[MANAGE] = str(lay.peer_manage)
        old = soft_json(lay.peer)
        same = old.get("identity") == self.identity_pin and type(old.get("counter")) is int
        self.ratchet = old if same else {"identity": self.identity_pin, "counter": 0, "sha256": ""}
        self.conns, self.tasks, self.servers = set(), set(), []
        self.parked = collections.deque()
        self.pending = 0
        self.up, self.poke = asyncio.Event(), asyncio.Event()
        self.heard_at, self.theirs, self.rtt = None, {}, None
        self.stats = collections.Counter()
        self.last_error, self.remint_at, self.issue_at, self.want_leaf = None, None, 0.0, False
        self.since, self.connects = None, 0
        self.shown = None
        self.stopping = asyncio.Event()
        # Quem detetar primeiro uma revogação corta logo as chamadas em curso, sem esperar pelo ciclo.
        self.grants.changed = self.enforce

    # ------------------------------------------------------------ ciclo de vida

    async def run(self):
        """Corre até `stopping` ou até a configuração mudar. Devolve a razão."""
        try:
            await self.renew_leaf()
            for name, at in self.call.items():
                await self._listen_local(name, at)
            if self.listening:
                self._spawn(self._accept())
            else:
                self._spawn(self._control())
                for _ in range(PARKED):
                    self._spawn(self._park())
            self.notify("READY=1")
            while not self.stopping.is_set():
                if self.changed():
                    return "reconfigure"
                await self.renew_leaf()
                self.enforce()
                self.report()
                self.notify("WATCHDOG=1")
                for _ in range(5):
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(self.stopping.wait(), 0.2)
                    if self.stopping.is_set() or mark(self.lay.revoked) != self.grants.seen:
                        break
            return "stopped"
        finally:
            for s in self.servers:
                s.close()
            tasks = [t for t in self.tasks if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            self.drop(everything=True)
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _listen_local(self, name, at):
        handler = self._outgoing(name)
        if isinstance(at, str):
            self.servers.append(await asyncio.start_unix_server(handler, at))
            os.chmod(at, 0o600)
        else:
            self.servers.append(await asyncio.start_server(handler, *at))

    def _spawn(self, coro):
        task = asyncio.ensure_future(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def changed(self):
        """Uma autorização nova entra em vigor a quente. O resto recomeça a ligação."""
        now = mark(self.lay.config)
        if now == self.config_mark:
            return False
        try:
            c = load_config(self.lay)
        except (Refused, OSError):
            return True
        if {k: v for k, v in c.items() if k != "grants"} != {k: v for k, v in self.config.items() if k != "grants"} \
                or set(c["grants"]) != set(self.config["grants"]):
            return True
        self.config, self.config_mark, self.grants.grants = c, now, c["grants"]
        self.poke.set()
        return False

    async def renew_leaf(self):
        info, now = leaf_info(self.lay), time.time()
        until, life = self.grants.until(), self.config["leafSeconds"]
        ends = parse_time(info["notAfter"]) if info else 0
        due = self.want_leaf or ends <= now or (ends - now < life / 3 and until > ends + 5)
        if due and until - now > 30 and time.monotonic() >= self.issue_at:
            try:
                info = await asyncio.get_running_loop().run_in_executor(
                    None, issue, self.lay, self.config["self"], life, until)
                self.want_leaf = False
                self.stats["leaf_issued"] += 1
            except (OSError, Refused, subprocess.SubprocessError) as e:
                self.issue_at = time.monotonic() + 60
                self.error(f"issue: {type(e).__name__}")
        if info and info != getattr(self, "leaf", None):
            try:
                server, client = (tls(s, self.identity, self.lay.leaf) for s in (True, False))
            except (ssl.SSLError, OSError):
                self.lay.leaf.unlink(missing_ok=True)  # Ilegível: o próximo ciclo emite outro.
                return
            self.leaf, self.ctx = info, server if self.listening else client
            self.retire()

    # ------------------------------------------------------------ regras em vigor

    def closed(self):
        """Sem nenhuma autorização em vigor, nem a própria ligação existe."""
        return not hasattr(self, "leaf") or time.time() >= parse_time(self.leaf["notAfter"]) or not self.grants.until()

    def retire(self):
        """Fecha o que foi autenticado com um certificado substituído. Uma chamada ativa pode acabar."""
        for c in list(self.conns):
            if c.mine != self.leaf["counter"] or c.theirs != self.ratchet["counter"]:
                c.retired = c.retired or time.monotonic()
                if c.grant is None:
                    c.abort()

    def enforce(self):
        now, closed = time.time(), self.closed()
        self.parked = collections.deque(c for c in self.parked if not c.closing())
        for c in list(self.conns):
            if c.closing():
                self.conns.discard(c)
                continue
            old = c.retired is not None and time.monotonic() - c.retired > DRAIN
            if closed or old or now >= c.ends or (c.grant and self.grants.why(c.grant)):
                self.stats["cut"] += c.grant is not None
                c.abort()

    def drop(self, everything=False):
        for c in list(self.conns):
            if everything or c.grant is None:
                c.abort()
        self.parked.clear()

    def forget(self, conn):
        self.conns.discard(conn)
        conn.abort()

    def error(self, text):
        self.last_error = {"at": stamp(), "reason": text}

    def denied(self, reason, leaf):
        """O par recusou-nos. Só `retired` se resolve sozinho: por exemplo, após repor uma cópia antiga."""
        self.stats["denied_" + reason] += 1
        self.error(reason)
        now = time.monotonic()
        if reason == "retired" and leaf == self.leaf["counter"] and (self.remint_at is None or now - self.remint_at > REMINT_WAIT):
            self.remint_at, self.want_leaf = now, True

    # ------------------------------------------------------------ autenticação

    def verified(self, reader, writer, leaf):
        """Aceita só o certificado mais recente do par, assinado pela identidade fixada."""
        obj = writer.get_extra_info("ssl_object")
        der, info = obj.getpeercert(binary_form=True), obj.getpeercert()
        pin = digest(der or b"")
        if not info or pin == self.identity_pin or ("URI", uri(self.config["peer"])) not in info.get("subjectAltName", ()):
            raise Denied("identity")
        ends = ssl.cert_time_to_seconds(info["notAfter"])
        if ends <= time.time():
            raise Denied("expired")
        counter, last = int(info["serialNumber"], 16), self.ratchet
        if counter < last["counter"] or (counter == last["counter"] and pin != last["sha256"]):
            raise Denied("retired")
        if counter > last["counter"]:
            # Fica em disco antes de a ligação valer. Um reinício não volta a aceitar o anterior.
            fresh = {"identity": self.identity_pin, "counter": counter, "sha256": pin, "seenAt": stamp()}
            write_json(self.lay.peer, fresh)
            self.ratchet = fresh
            self.stats["peer_leaf"] += 1
        conn = Conn(reader, writer, leaf["counter"], counter, min(ends, parse_time(leaf["notAfter"])))
        self.conns.add(conn)
        self.retire()  # o nosso certificado pode ter mudado durante o aperto de mão
        return conn

    async def _accept(self):
        host, port = endpoint(self.config["listen"]["address"], loopback=False)
        loop, sock = asyncio.get_running_loop(), None
        try:
            while sock is None:
                sock = socket.socket()
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if sys.platform == "linux":
                    sock.setsockopt(socket.IPPROTO_IP, 15, 1)  # IP_FREEBIND: a tailnet pode chegar depois
                try:
                    sock.bind((host, port))
                    sock.listen(64)
                    sock.setblocking(False)
                except OSError as e:
                    self.error(f"bind: {e.strerror}")
                    sock.close()
                    sock = None
                    await asyncio.sleep(2)
            while True:
                try:
                    conn, addr = await loop.sock_accept(sock)
                except OSError as e:  # por exemplo, sem descritores livres
                    self.error(f"accept: {e.strerror}")
                    await asyncio.sleep(1)
                    continue
                if addr[0] != self.config["listen"]["source"]:
                    self.stats["rejected_source"] += 1
                elif len(self.conns) + self.pending >= MAX_OPEN:
                    self.stats["rejected_full"] += 1
                else:
                    self._spawn(self._incoming(conn))
                    continue
                conn.close()
        finally:
            if sock:
                sock.close()

    async def _incoming(self, sock):
        loop, reader = asyncio.get_running_loop(), asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        self.pending += 1
        try:
            tune(sock)
            if not hasattr(self, "ctx"):
                raise OSError("sem certificado")
            leaf, ctx = self.leaf, self.ctx
            transport, _ = await loop.connect_accepted_socket(lambda: protocol, sock, ssl=ctx, ssl_handshake_timeout=8)
        except BROKEN:
            self.stats["rejected_identity"] += 1
            sock.close()
            return
        finally:
            self.pending -= 1
        writer, conn, kept = asyncio.StreamWriter(transport, protocol, reader, loop), None, False
        try:
            if self.closed():
                raise Denied("closed")
            conn = self.verified(reader, writer, leaf)
            writer.write(GREETING + b"ok\n")
            verb = await asyncio.wait_for(reader.readline(), 8)
            if verb == b"park\n":
                self.parked.append(conn)
                kept = True
            elif verb == b"beat\n":
                await self._answer_beats(conn)
            elif verb.startswith(b"refused "):
                self.denied(verb[8:].strip().decode("ascii", "replace")[:40], leaf["counter"])
            else:
                await self._answer(verb, conn)
        except Denied as e:
            self.stats["rejected_" + str(e)] += 1
            with contextlib.suppress(OSError, RuntimeError):
                writer.write(GREETING + b"no " + str(e).encode() + b"\n")
        except BROKEN:
            self.stats["broken"] += 1
        finally:
            if not kept:
                self.conns.discard(conn)
                await hang_up(writer)

    async def connect(self, ctx=None):
        """Só quem liga. Volta depois de os dois lados se terem aceitado."""
        host, port = endpoint(self.config["dial"], loopback=False)
        leaf = self.leaf
        reader, writer = await asyncio.wait_for(asyncio.open_connection(
            host, port, ssl=ctx or self.ctx, server_hostname="", ssl_handshake_timeout=8), 10)
        conn = None
        try:
            tune(writer.get_extra_info("socket"))
            try:
                conn = self.verified(reader, writer, leaf)
            except Denied as e:
                writer.write(b"refused " + str(e).encode() + b"\n")
                await hang_up(writer)
                self.stats["rejected_" + str(e)] += 1
                raise
            # No TLS 1.3 a recusa do certificado de cliente só chega na primeira leitura.
            line = await asyncio.wait_for(reader.readline(), 8)
            if conn.retired is not None:
                raise Denied("retired")
            if line == GREETING + b"ok\n":
                return conn
            if line.startswith(GREETING + b"no "):
                reason = line[len(GREETING) + 3:].strip().decode("ascii", "replace")[:40]
                self.denied(reason, leaf["counter"] if ctx is None else None)
                raise Denied(reason)
            raise Denied("identity")
        except BaseException:
            if conn:
                self.conns.discard(conn)
            writer.transport.abort()
            raise

    # ------------------------------------------------------------ pulso

    def bulletin(self):
        return {"leaf": self.leaf["counter"], "seen": self.ratchet["counter"], "grants": self.grants.state()}

    def hear(self, line):
        msg = json.loads(line)
        if not isinstance(msg, dict) or not isinstance(msg.get("grants"), dict):
            raise ValueError("pulso")
        if not self.connected():
            self.since, self.connects = stamp(), self.connects + 1
        self.heard_at = time.monotonic()
        self.theirs = {"leaf": msg.get("leaf"), "seen": msg.get("seen"),
                       "grants": {k: str(v)[:40] for k, v in msg["grants"].items() if k in GRANTS}}
        return msg.get("n")

    def connected(self):
        return self.heard_at is not None and time.monotonic() - self.heard_at < DEAD

    def fading(self):
        """O pulso acabou. Uma rotação repõe-no logo, por isso há três segundos de tolerância."""
        if self.heard_at is not None:
            self.heard_at = min(self.heard_at, time.monotonic() - DEAD + 3)

    async def _answer_beats(self, conn):
        try:
            while line := await asyncio.wait_for(conn.reader.readline(), DEAD):
                n = self.hear(line)
                conn.writer.write(json.dumps({"n": n, **self.bulletin()}).encode() + b"\n")
                await conn.writer.drain()
        except asyncio.TimeoutError:
            self.drop()  # A rede desapareceu sem fechar nada: as ligações livres também não servem.
            raise
        finally:
            self.fading()

    async def _control(self):
        """Mantém a ligação de pulso. As restantes só existem enquanto esta responder."""
        delay = BACKOFF
        while True:
            conn, worked, began = None, False, time.monotonic()
            if self.closed():
                await asyncio.sleep(0.5)
                continue
            try:
                conn = await self.connect()
                conn.writer.write(b"beat\n")
                n = 0
                while True:
                    n, start = n + 1, time.monotonic()
                    self.poke.clear()
                    conn.writer.write(json.dumps({"n": n, **self.bulletin()}).encode() + b"\n")
                    line = await asyncio.wait_for(conn.reader.readline(), DEAD - BEAT)
                    if not line or self.hear(line) != n:
                        raise OSError("pulso perdido")
                    self.rtt = round((time.monotonic() - start) * 1000, 2)
                    worked = True
                    self.up.set()
                    await self._rest(conn)
            except Denied as e:
                self.error(str(e))
            except BROKEN as e:
                if not (worked and conn.retired):
                    self.stats["lost" if worked else "dial_failed"] += 1
                    self.error(type(e).__name__)
            finally:
                self.up.clear()
                if conn:
                    self.forget(conn)
                self.drop()
            if worked:
                delay = BACKOFF
                self.fading()
                if time.monotonic() - began < 1:  # nunca repetir sem pausa contra um par que larga logo
                    await asyncio.sleep(BACKOFF)
            else:
                await asyncio.sleep(delay * (0.5 + secrets.randbelow(1000) / 1000))
                delay = min(delay * 2, BACKOFF_MAX)

    async def _rest(self, conn):
        """Espera pelo pulso seguinte, mas nota logo se o par fechar."""
        ended, poke = asyncio.ensure_future(conn.reader.read(1)), asyncio.ensure_future(self.poke.wait())
        try:
            done, _ = await asyncio.wait({ended, poke}, timeout=BEAT, return_when=asyncio.FIRST_COMPLETED)
            if ended in done:
                raise OSError("pulso perdido")
        finally:
            ended.cancel(), poke.cancel()
            await asyncio.gather(ended, poke, return_exceptions=True)

    async def _park(self):
        """Mantém uma ligação livre para o par nos chamar."""
        while True:
            await self.up.wait()
            conn = None
            try:
                conn = await self.connect()
                conn.writer.write(b"park\n")
                verb = await conn.reader.readline()
                if verb:
                    self._spawn(self._parked_call(verb, conn))
                    conn = None
                    continue
            except Denied as e:
                self.error(str(e))
                await asyncio.sleep(1)
            except BROKEN:
                pass
            finally:
                if conn:
                    self.forget(conn)
            await asyncio.sleep(0.1)

    async def _parked_call(self, verb, conn):
        try:
            await self._answer(verb, conn)
        except Denied as e:
            self.stats["rejected_" + str(e)] += 1
        except BROKEN:
            self.stats["broken"] += 1
        finally:
            self.conns.discard(conn)
            await hang_up(conn.writer)

    # ------------------------------------------------------------ chamadas

    async def _answer(self, verb, conn):
        """O par pediu um dos nossos serviços."""
        word, _, name = verb.decode("ascii", "replace").strip().partition(" ")
        reason = "unknown_service" if word != "call" or name not in self.serve else self.grants.why(grant_for(name, "in"))
        if not reason:
            conn.grant = grant_for(name, "in")
            at = self.serve[name]
            try:
                local = await asyncio.wait_for(asyncio.open_unix_connection(at) if isinstance(at, str)
                                               else asyncio.open_connection(*at), 5)
            except (OSError, asyncio.TimeoutError):
                reason = "unavailable"
            else:
                reason = self.grants.why(conn.grant)
                if reason:
                    local[1].transport.abort()
        if reason:
            self.stats["refused_" + reason] += 1
            conn.writer.write(b"no " + reason.encode() + b"\n")
            return
        try:
            conn.writer.write(b"ok\n")
            self.stats["served_" + name] += 1
            await pump((conn.reader, conn.writer), local, self._count("in_" + name), self._count("out_" + name))
        finally:
            # A paragem da ligação pode cancelar o próprio fecho assíncrono em pump.
            if not local[1].is_closing():
                local[1].transport.abort()

    def _count(self, key):
        def add(n):
            self.stats[key] += n
        return add

    async def _call(self, name):
        """Uma ligação ao serviço do par, antes de seguir qualquer byte de quem chama."""
        grant = grant_for(name, "out")

        def check_grant():
            reason = self.grants.why(grant)
            if reason:
                raise Denied(reason)

        end = time.monotonic() + 5  # cobre uma rotação ou uma rajada que use todas as ligações livres
        while time.monotonic() < end:
            check_grant()
            if self.listening:
                while self.parked and self.parked[0].closing():
                    self.forget(self.parked.popleft())
                if not self.parked:
                    await asyncio.sleep(0.02)
                    continue
                conn = self.parked.popleft()
            else:
                await asyncio.wait_for(self.up.wait(), max(0.01, end - time.monotonic()))
                try:
                    conn = await self.connect()
                except Denied as exc:
                    # Uma rotação durante o handshake descarta o canal antigo.
                    # Ainda não enviámos o nome do serviço nem dados do pedido.
                    if str(exc) != "retired":
                        raise
                    await asyncio.sleep(0.05)
                    continue
            conn.grant = grant
            try:
                check_grant()
                conn.writer.write(b"call " + name.encode() + b"\n")
                line = await asyncio.wait_for(conn.reader.readline(), 8)
                if line == b"ok\n":
                    check_grant()
                    return conn
                if line.startswith(b"no "):
                    raise Denied(line[3:].strip().decode("ascii", "replace")[:40])
            except (Denied, asyncio.CancelledError):
                self.forget(conn)
                raise
            except BROKEN:
                pass
            self.forget(conn)
            await asyncio.sleep(0.05)
        raise Denied("not_connected")

    def _outgoing(self, name):
        async def handle(reader, writer):
            task = asyncio.current_task()
            self.tasks.add(task)
            conn = None
            try:
                conn = await self._call(name)
                self.stats["called_" + name] += 1
                await pump((reader, writer), (conn.reader, conn.writer), self._count("out_" + name), self._count("in_" + name))
            except Denied as e:
                self.stats["failed_" + str(e)] += 1
                self.error(f"{name}: {e}")
            except BROKEN:
                self.stats["failed_not_connected"] += 1
            finally:
                self.tasks.discard(task)
                if conn:
                    self.forget(conn)
                writer.transport.abort()
        return handle

    # ------------------------------------------------------------ estado

    def view(self):
        """Sem endereços, segredos ou conteúdo. É o que `health` lê."""
        mine, theirs = self.grants.state(), self.theirs.get("grants", {})
        leaf = getattr(self, "leaf", None)
        confirmed = bool(leaf) and self.theirs.get("seen") == leaf["counter"]
        state = "connected" if self.connected() else "closed" if self.closed() else "waiting"
        return {"state": state, "since": self.since if state == "connected" else None, "connects": self.connects,
                "role": "listen" if self.listening else "dial", "grants": mine, "peerGrants": theirs, "rttMs": self.rtt,
                "leaf": leaf and {**leaf, "confirmedByPeer": confirmed}, "peerLeaf": self.ratchet["counter"],
                "live": len(self.conns), "parked": sum(not c.closing() for c in self.parked),
                "calls": sum(c.grant is not None for c in self.conns), "stats": dict(sorted(self.stats.items())),
                "lastError": self.last_error, "revokedMark": self.grants.seen and list(self.grants.seen)}

    def report(self):
        v = self.view()
        key = json.dumps([v["state"], v["grants"], v["peerGrants"], v["leaf"], v["peerLeaf"], v["revokedMark"]])
        if self.shown and self.shown[0] == key and time.monotonic() - self.shown[1] < BEAT:
            return
        if not self.shown or self.shown[0] != key:
            say(v["state"], grants=v["grants"], peerGrants=v["peerGrants"], leaf=v["leaf"] and v["leaf"]["counter"],
                peerLeaf=v["peerLeaf"], error=(v["lastError"] or {}).get("reason"))
        self.shown = key, time.monotonic()
        save_run(self.lay, v)


def say(event, **data):
    print("mesh-link " + json.dumps({"event": event, "at": stamp(), **data}), flush=True)


def save_run(lay, view):
    me = {"pid": os.getpid(), "birth": birth(os.getpid())}
    with contextlib.suppress(OSError):
        write_json(lay.run, {"version": 1, "process": me, "at": stamp(), **view}, sync=False)


# ---------------------------------------------------------------- processo supervisionado

def sd_notify(text):
    path = os.environ.get("NOTIFY_SOCKET", "")
    if path:
        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect("\0" + path[1:] if path[0] == "@" else path)
            s.sendall(text.encode())


async def serve_link(lay):
    """Uma configuração inválida fecha tudo e espera por correção. Não faz o supervisor desistir."""
    stop, current = asyncio.Event(), []
    sweep(lay)
    loop = asyncio.get_running_loop()

    def finish():
        stop.set()
        for link in current:
            link.stopping.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, finish)
    while not stop.is_set():
        before = mark(lay.config)
        try:
            config = load_config(lay)
        except (Refused, OSError) as e:
            reason = str(e) if isinstance(e, Refused) else type(e).__name__
            say("blocked", error=reason)
            sd_notify("READY=1")
            while not stop.is_set() and mark(lay.config) == before:
                save_run(lay, {"state": "blocked", "lastError": {"at": stamp(), "reason": reason}})
                sd_notify("WATCHDOG=1")
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), 2)
            continue
        link = Link(lay, config, before, sd_notify)
        current[:] = [link]
        say("start", role="listen" if link.listening else "dial", peer=config["peer"]["name"])
        say(await link.run())
    save_run(lay, {"state": "stopped"})


# ---------------------------------------------------------------- gestão dos vínculos T3 do par

SCOPE = ("--access", "full-access")
COMMANDS = {
    ("environment", "list", "--json"): None, ("auth", "session", "list", "--json"): "sessions",
    ("auth", "pairing", "create", "--ttl", "2m", "--label", "fleet-mesh", "--json"): None,
    ("auth", "pairing", "revoke", None): None, ("auth", "session", "revoke", None): "session",
    ("environment", "link", "--from", "-", *SCOPE): "link", ("environment", "unlink", None): "unlink",
    ("project", "remove", None, "--force"): "project",
}


class Manager:
    """Corre neste T3 só os comandos que o fleet-mesh usa, a pedido do gestor autorizado.

    Fica num processo separado, sem as chaves da ligação. Só mexe em vínculos: não vê nem revoga
    as sessões do operador, só vincula os ambientes configurados e só apaga projetos de prova.
    """

    def __init__(self, lay, config):
        self.lay, self.m, self.eid = lay, config[MANAGE], config["self"]["environmentId"]

    def t3(self, *args, text=""):
        env = {"HOME": os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir), "PATH": "/usr/local/bin:/usr/bin:/bin",
               "LANG": "C.UTF-8", "DISABLE_TELEMETRY": "1"}
        r = subprocess.run([self.m["t3"], *args, "--base-dir", self.m["baseDir"]], input=text, text=True, env=env,
                           cwd=self.lay.dir, capture_output=True, timeout=28, check=False)
        return r.returncode, r.stdout

    def link_sessions(self):
        code, out = self.t3("auth", "session", "list", "--json")
        if code:
            raise Refused("t3")
        return [s for s in json.loads(out) if s.get("subject") == "mcp-client"
                and str((s.get("client") or {}).get("label", "")).startswith("T3 Code · ")]

    def proof_project(self, pid):
        import sqlite3
        path = Path(self.m["baseDir"]) / "userdata/statev2.sqlite"
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT title FROM projection_projects WHERE project_id = ?", (pid,)).fetchone()
        return bool(row) and re.fullmatch(r"fleet-mesh-[a-f0-9]{16}", row[0])

    def answer(self, q):
        if not isinstance(q, dict) or not isinstance(q.get("stdin"), str):
            raise Refused("pedido")
        text = q["stdin"]
        try:
            found = (Path(self.m["baseDir"]) / "userdata/environment-id").read_text().strip()
        except OSError:
            found = None
        if found != self.eid:  # numa pasta errada, a CLI do T3 criaria uma base nova sem avisar
            raise Refused("manage.baseDir não é deste ambiente")
        if q.get("op") == "index" and set(q) == {"op", "stdin"}:
            r = subprocess.run([self.m["runIndex"], "--run-index", self.m["baseDir"]], input=text, text=True,
                               env={"HOME": str(self.lay.dir), "PATH": "/usr/bin:/bin"}, capture_output=True, timeout=28, check=False)
            return r.returncode, r.stdout
        args = q.get("args")
        if q.get("op") != "t3" or set(q) != {"op", "args", "stdin"} or not isinstance(args, list) \
                or not all(isinstance(a, str) and (TOKEN.match(a) or a.startswith("-")) for a in args):
            raise Refused("pedido")
        shape = next((c for c in COMMANDS if len(c) == len(args) and all(x == y or x is None and TOKEN.match(y) for x, y in zip(c, args))), None)
        if shape is None:
            raise Refused("comando fora da lista")
        kind, target = COMMANDS[shape], args[shape.index(None)] if None in shape else None
        if kind == "sessions":
            return 0, json.dumps(self.link_sessions())
        if kind == "session" and target not in {s["sessionId"] for s in self.link_sessions()}:
            raise Refused("a sessão não é de um vínculo")
        if kind == "unlink" and target not in self.m["links"]:
            raise Refused("ambiente fora de manage.links")
        if kind == "project" and not self.proof_project(target):
            raise Refused("não é um projeto de prova")
        if kind == "link":
            m = re.fullmatch(r"(\S{1,200}) (\S{1,200})\n", text)
            if not m or m[1] not in self.m["links"].values():
                raise Refused("endereço fora de manage.links")
        elif text:
            raise Refused("pedido")
        return self.t3(*args, text=text)


def serve_manage(lay):
    config = load_config(lay, keys=False)
    if MANAGE not in config:
        raise Refused("sem secção manage")
    manager, slots = Manager(lay, config), threading.BoundedSemaphore(8)
    began = mark(lay.config)
    with contextlib.suppress(FileNotFoundError):
        if stat.S_ISSOCK(os.lstat(lay.manage).st_mode):
            lay.manage.unlink()

    def handle(c):
        with c, slots:
            code, out = 126, ""
            try:
                c.settimeout(40)
                with c.makefile("rb") as f:
                    q = json.loads(f.readline(MAX_JSON))
                code, out = manager.answer(q)
                say("manage", command=" ".join(a for a in q.get("args", ["index"])[:3] if a.isalpha()), code=code)
            except Refused as e:
                say("manage_refused", reason=str(e))
            except Exception as e:  # noqa: BLE001 - o par só recebe o código
                code = 124 if isinstance(e, subprocess.TimeoutExpired) else 125
                say("manage_failed", reason=type(e).__name__)
            with contextlib.suppress(OSError):
                c.sendall(json.dumps({"code": code, "out": out}).encode() + b"\n")

    with socket.socket(socket.AF_UNIX) as s:
        s.bind(str(lay.manage))
        os.chmod(lay.manage, 0o600)
        s.listen(16)
        s.settimeout(2)
        sd_notify("READY=1")
        while True:
            sd_notify("WATCHDOG=1")
            if mark(lay.config) != began:
                began = mark(lay.config)
                fresh = load_config(lay, keys=False)
                if [fresh.get(MANAGE), fresh["self"]] != [config[MANAGE], config["self"]]:
                    return 0  # o supervisor recomeça com a configuração nova. Autorizar não interrompe a gestão
            try:
                c, _ = s.accept()
            except socket.timeout:
                continue
            threading.Thread(target=handle, args=(c,), daemon=True).start()


def ask_peer(lay, request):
    """Usado pelo fleet-mesh do gestor, como `t3.argv` ou `runIndexCommand` de um ambiente remoto."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(29)
            s.connect(str(lay.peer_manage))
            s.sendall(json.dumps(request).encode() + b"\n")
            with s.makefile("rb") as f:
                reply = json.loads(f.readline(4 * MAX_JSON))
        sys.stdout.write(reply["out"])
        sys.stdout.flush()
        return reply["code"]
    except (OSError, ValueError, KeyError, TypeError):
        return 69


# ---------------------------------------------------------------- decisões do operador

def revoke(lay, names):
    """Fica em disco primeiro, por isso vale mesmo com o serviço parado ou depois de reiniciar."""
    lay.check()
    if not set(names) <= set(GRANTS):
        raise Refused("autorização desconhecida")
    with locked(lay.lock):
        try:
            doc = read_json(lay.revoked) or {"version": 1, "revoked": {}}
            doc["revoked"].update({n: {"at": stamp()} for n in names})
        except (Refused, KeyError, AttributeError):  # ilegível já significa tudo fechado
            doc = {"version": 1, "revoked": {n: {"at": stamp()} for n in GRANTS}}
        write_json(lay.revoked, doc)
        want = list(mark(lay.revoked))
    end = time.monotonic() + 10
    while time.monotonic() < end:
        run = soft_json(lay.run)
        if not alive(run):
            return {"recorded": sorted(names), "running": False, "applied": True}
        if (run.get("revokedMark") or [0])[0] >= want[0]:  # outra revogação posterior também serve
            return {"recorded": sorted(names), "running": True, "applied": True}
        time.sleep(0.1)
    return {"recorded": sorted(names), "running": True, "applied": False}


def grant(seconds):
    now = time.time()
    if not 60 <= seconds <= MAX_GRANT:
        raise Refused("a validade vai de um minuto a 90 dias")
    return {"id": "g-" + secrets.token_hex(6), "issuedAt": stamp(now), "expiresAt": stamp(now + seconds)}


def authorize(lay, names, seconds):
    """Emite autorizações novas para sentidos já configurados. É a única forma de anular uma revogação."""
    with locked(lay.lock):
        config = load_config(lay)
        if not set(names) <= set(config["grants"]):
            raise Refused("esse sentido não está configurado: usa configure")
        config["grants"].update({n: grant(seconds) for n in names})
        write_json(lay.config, check_config(config))
    return {n: config["grants"][n] for n in names}


def alive(run):
    p = run.get("process") or {}
    return bool(p.get("birth")) and birth(p.get("pid")) == p["birth"]


def health(lay):
    """Observa sem alterar. 0 ligado, 3 degradado, 4 parado ou ausente."""
    out = {"state": "absent", "problems": [], "warnings": []}
    if not lay.dir.is_dir():
        return out
    run = soft_json(lay.run)
    if not alive(run):
        out["state"] = "down"
        out["problems"].append("o serviço não está em execução")
        return out
    out.update({k: v for k, v in run.items() if k not in ("version", "process", "revokedMark")})
    if time.time() - parse_time(run["at"]) > 3 * BEAT:
        out["problems"].append("o serviço está vivo mas deixou de atualizar o estado")
    if run["state"] != "connected":
        out["problems"].append(f"sem ligação ao par: {(run.get('lastError') or {}).get('reason')}")
    for side, grants in (("aqui", run.get("grants") or {}), ("no par", run.get("peerGrants") or {})):
        out["problems"] += [f"{n} {side}: {why}" for n, why in grants.items() if why != "active"]
    leaf = run.get("leaf") or {}
    if leaf and parse_time(leaf["notAfter"]) - time.time() < min(3600, (parse_time(leaf["notAfter"]) - parse_time(leaf["issuedAt"])) / 6):
        out["warnings"].append("o certificado está perto do fim e não foi renovado")
    if run["state"] == "connected" and leaf and not leaf.get("confirmedByPeer"):
        out["warnings"].append("o par ainda não confirmou o certificado atual")
    try:
        grants = load_config(lay)["grants"]
        for n, g in grants.items():
            left = parse_time(g["expiresAt"]) - time.time()
            if 0 < left < min(14 * 86400, (parse_time(g["expiresAt"]) - parse_time(g["issuedAt"])) / 4):
                out["warnings"].append(f"{n} termina em {g['expiresAt']}: usa authorize")
    except (Refused, OSError) as e:
        out["problems"].append(str(e))
    return out


# ---------------------------------------------------------------- instalação reversível

def unit_names(lay):
    return f"fleet-mesh-{lay.dir.name}.service", f"fleet-mesh-{lay.dir.name}-manage.service"


def services(lay, config, python="/usr/bin/python3"):
    """As propriedades de cada unidade. O ensaio usa-as tal como estão, com systemd-run."""
    for p in (python, str(lay.dir)):
        if not SAFE_PATH.match(p):
            raise Refused("caminho com caracteres não admitidos")

    def command(action):
        return f"{python} -IBu {lay.runner} {action} --dir {lay.dir}"

    base = [("Type", "notify"), ("NotifyAccess", "main"), ("Restart", "always"), ("RestartSec", "2"), ("TimeoutStartSec", "60"),
            ("TimeoutStopSec", "15"), ("KillMode", "control-group"), ("WatchdogSignal", "SIGKILL"),
            ("LimitCORE", "0"),  # um despejo de memória guardaria as chaves ("UMask", "0077"), ("NoNewPrivileges", "yes"),
            ("PrivateTmp", "yes"), ("ProtectSystem", "strict"), ("LockPersonality", "yes"),
            ("RestrictAddressFamilies", "AF_UNIX AF_INET AF_INET6 AF_NETLINK")]
    link, manage = unit_names(lay)
    # A unidade da ligação só vê a sua pasta e as pastas dos sockets configurados.
    sockets = {str(Path(at[5:]).parent) for side in ("serve", "call") for at in config[side].values() if at.startswith("unix:")}
    out = {link: {"exec": command("run"), "service": base + [
        ("WatchdogSec", "20"), ("PrivateUsers", "yes"), ("ProtectHome", "tmpfs"), ("BindPaths", " ".join([str(lay.dir), *sorted(sockets - {str(lay.dir)})])),
        ("BindReadOnlyPaths", "-%t/systemd/notify"), ("RestrictNamespaces", "yes"),
        ("MemoryMax", "512M"), ("TasksMax", "64"), ("LimitNOFILE", "4096")]}}
    if MANAGE in config:
        out[manage] = {"exec": command("manage"), "service": base + [
            ("WatchdogSec", "20"), ("ProtectHome", "read-only"), ("InaccessiblePaths", str(lay.keys)),
            ("BindReadOnlyPaths", "-%t/systemd/notify"),
            ("ReadWritePaths", f"{lay.dir} {config[MANAGE]['baseDir']}"), ("MemoryMax", "2G"), ("TasksMax", "256")]}
    return out


def render(name, unit, peer):
    lines = "".join(f"{k}={v}\n" for k, v in unit["service"])
    what = "gestão dos vínculos T3" if name.endswith("-manage.service") else "ligação persistente"
    return ("# Gerado por scripts/mesh/fleet_mesh_link.py. Ver docs/mesh.md.\n"
            f"[Unit]\nDescription=Fleet mesh, {what} com {peer}\nStartLimitIntervalSec=0\n"
            f"\n[Service]\nExecStart={unit['exec']}\n{lines}\n[Install]\nWantedBy=default.target\n").encode()


def call(*argv):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(argv, 127, "", type(e).__name__)


def systemctl(*args, check=True):
    r = call(SYSTEMCTL, "--user", *args)
    if check and r.returncode:
        raise Failed(f"systemctl {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r


def unit_dir():
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    home = Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    return (Path(xdg) if os.path.isabs(xdg) else home / ".config") / "systemd/user"


def plan_install(lay, python, start):
    if platform.system() != "Linux":
        raise Refused("o serviço usa systemd: instala-o nas máquinas Linux")
    config, folder = load_config(lay), unit_dir()
    if call(python, "-I", "-B", "-c", "import ssl, sys; sys.exit(sys.version_info < (3, 9) or not ssl.HAS_TLSv1_3)").returncode:
        raise Refused(f"{python} tem de ser Python 3.9 ou posterior com TLS 1.3")
    files = {str(lay.runner): (Path(__file__).read_bytes(), 0o500)}
    for name, unit in services(lay, config, python).items():
        files[str(folder / name)] = (render(name, unit, lay.dir.name), 0o600)
    journal = read_json(lay.journal) or {"version": 1, "files": {}}
    plan = {"action": "install" if not journal["files"] else "update", "blockers": [], "warnings": [], "files": [],
            "role": "listen" if "listen" in config else "dial", "grants": config["grants"], "start": start,
            "leafSeconds": config["leafSeconds"], "peerIdentity": digest(ssl.PEM_cert_to_DER_cert(config["peer"]["identity"]))}
    before = {}
    for path in {*files, *journal["files"]}:
        have = before[path] = Path(path).read_bytes() if os.path.lexists(path) and not os.path.islink(path) else None
        known = journal["files"].get(path)
        if os.path.islink(path) or have is not None and digest(have) not in (known, digest(files.get(path, (b"",))[0])):
            plan["blockers"].append(f"{path} já existe ou foi alterado fora deste programa")
        if path not in files:
            plan["files"].append("apagar " + path)
        elif have != files[path][0]:
            plan["files"].append("escrever " + path)
    if not plan["files"]:
        plan["action"] = "none"
    if start and systemctl("show", "-p", "Version", check=False).returncode:
        plan["blockers"].append("o systemd do utilizador não responde nesta sessão")
    r = call(LOGINCTL, "show-user", str(os.getuid()), "-p", "Linger", "--value")
    if r.returncode == 0 and r.stdout.strip() != "yes":
        plan["warnings"].append("sem linger o serviço não arranca com a máquina: loginctl enable-linger")
    return plan, files, before


def switch(lay, files, before, start):
    """Escreve `files` e ativa. Qualquer falha repõe `before`."""
    folder, reload = unit_dir(), start
    folder.mkdir(parents=True, exist_ok=True)

    def put(contents):
        for path, value in contents.items():
            if value is None:
                Path(path).unlink(missing_ok=True)
            else:
                write(path, value[0], value[1])

    def names(contents):
        return sorted(Path(p).name for p, v in contents.items() if p.endswith(".service") and v)

    old = {p: d and (d, 0o500 if p == str(lay.runner) else 0o600) for p, d in before.items()}
    new = {p: files.get(p) for p in before}
    gone = [n for n in names(old) if n not in names(new)]
    try:
        if start and gone:
            systemctl("disable", "--now", *gone)
        put(new)
        if start:
            systemctl("daemon-reload")
            systemctl("enable", *names(new))
            started = time.time()
            systemctl("restart", *names(new))
            await_run(lay, started)
        write_json(lay.journal, {"version": 1, "files": {p: digest(v[0]) for p, v in new.items() if v}})
    except BaseException as e:
        try:
            if reload:
                systemctl("disable", "--now", *names(new), check=False)
            put(old)
            if reload:
                systemctl("daemon-reload")
                if names(old):
                    systemctl("enable", "--now", *names(old))
        except (Failed, OSError) as again:
            raise Failed(f"{e}. A reposição também falhou: {again}") from e
        raise Failed(f"{e}. Repus o estado anterior") from e


def await_run(lay, since, limit=30):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        run = soft_json(lay.run)
        if alive(run) and parse_time(run["at"]) >= since:
            if run["state"] in ("connected", "waiting", "closed"):
                return run
            if run["state"] == "blocked":
                raise Failed("configuração recusada: " + str(run["lastError"]["reason"]))
        time.sleep(0.2)
    raise Failed("o serviço não arrancou")


def install(lay, python, start, apply):
    with locked(lay.lock):
        plan, files, before = plan_install(lay, python, start)
        if apply and plan["blockers"]:
            raise Refused("; ".join(plan["blockers"]))
        if apply and plan["action"] != "none":
            switch(lay, files, before, start)
            plan["state"] = soft_json(lay.run).get("state") if start else "por ativar"
    return plan


def uninstall(lay, apply, purge):
    """Retira o serviço. A identidade, a configuração e as revogações ficam, exceto com purge."""
    lay.check()
    with locked(lay.lock):
        journal = read_json(lay.journal) or {"files": {}}
        for path, want in journal["files"].items():
            if os.path.lexists(path) and (os.path.islink(path) or digest(Path(path).read_bytes()) != want):
                raise Refused(f"{path} foi alterado depois da instalação: revê-o antes")
        units = sorted(Path(p).name for p in journal["files"] if p.endswith(".service") and os.path.lexists(p))
        state = [lay.run, lay.manage, lay.peer_manage, lay.journal, lay.run_lock]
        plan = {"action": "uninstall", "files": ["apagar " + p for p in journal["files"]] + (["apagar " + str(lay.dir)] if purge else []),
                "warnings": [] if purge else ["a identidade, a configuração e as revogações ficam na pasta"], "blockers": []}
        if not apply:
            return plan
        if units:
            systemctl("disable", "--now", *units)
        if alive(soft_json(lay.run)):
            raise Failed("o processo continua vivo: vê systemctl --user status")
        for path in [*journal["files"], *state]:
            Path(path).unlink(missing_ok=True)
        if units:
            systemctl("daemon-reload")
            systemctl("reset-failed", *units, check=False)
        if purge:
            shutil.rmtree(lay.dir)
    return plan


# ---------------------------------------------------------------- CLI

def pairs(items, what):
    out = {}
    for item in items or ():
        k, eq, v = item.partition("=")
        if not eq or k in out:
            raise Refused(f"{what}: usa nome=endereço, sem repetir")
        out[k] = v
    return out


def configure(lay, a):
    mine = public(lay.check())
    me = {k: mine[k] for k in ("name", "generation", "environmentId")}
    try:
        peer = json.loads(Path(a.peer_file).read_text())
    except (OSError, ValueError):
        raise Refused("ficheiro do par ilegível") from None
    names = [n for n in a.grant.split(",") if n]
    c = {"version": 1, "self": me, "peer": peer, "serve": pairs(a.serve, "--serve"), "call": pairs(a.call, "--call"),
         "grants": {n: grant(a.days * 86400) for n in names}, "leafSeconds": int(a.leaf_hours * 3600)}
    if a.listen:
        c["listen"] = {"address": a.listen, "source": a.source}
    if a.dial:
        c["dial"] = a.dial
    if "manage-in" in names:
        links = pairs(a.manage_link, "--manage-link")
        if not links and "t3" in c["call"] and isinstance(peer, dict):
            links = {str(peer.get("environmentId")): "http://" + c["call"]["t3"]}
        c[MANAGE] = {"t3": a.manage_t3, "baseDir": a.manage_base, "runIndex": a.run_index, "links": links}
    check_config(c)
    if c["peer"]["name"] != lay.dir.name:
        raise Refused("a pasta tem de ter o nome do par")
    if lay.config.exists() and not a.replace:
        raise Refused("a ligação já está configurada. --replace emite autorizações novas e anula revogações anteriores")
    with locked(lay.lock):
        write_json(lay.config, c)
    return {"peerIdentity": digest(ssl.PEM_cert_to_DER_cert(peer["identity"])), "grants": c["grants"]}


def show(value, as_json):
    if as_json:
        print(json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True))
        return
    label = {"blockers": "BLOQUEIO", "problems": "PROBLEMA", "warnings": "AVISO", "files": "ficheiro"}
    for key, v in value.items():
        if isinstance(v, list):
            for x in v:
                print(f"{label.get(key, key)}: {x}")
        elif v not in (None, {}, ""):
            print(f"{key}: {json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v}")


def parser():
    p = argparse.ArgumentParser(prog="fleet_mesh_link.py", description="Ligação persistente entre duas máquinas da malha Fleet.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, text, *flags):
        s = sub.add_parser(name, help=text)
        where = s.add_mutually_exclusive_group(required=True)
        where.add_argument("--peer", help="nome do par, na pasta por omissão")
        where.add_argument("--dir", help="pasta privada da ligação, com o nome do par")
        for f in flags:
            s.add_argument(f, action="store_true")
        return s

    s = add("init", "criar a identidade desta máquina para o par")
    s.add_argument("--name", required=True)
    s.add_argument("--generation", type=int, default=1)
    s.add_argument("--environment-id", required=True)
    add("public", "mostrar o documento público a entregar ao par")
    s = add("configure", "escrever config.json com destinos e autorizações explícitos", "--replace")
    s.add_argument("--peer-file", required=True, help="resultado de public na outra máquina")
    s.add_argument("--listen", metavar="IP:PORTA")
    s.add_argument("--source", metavar="IP", default="", help="único endereço de origem aceite")
    s.add_argument("--dial", metavar="IP:PORTA")
    s.add_argument("--serve", action="append", metavar="SERVIÇO=LOCAL", help="o que o par pode chamar aqui")
    s.add_argument("--call", action="append", metavar="SERVIÇO=LOCAL", help="onde esta máquina encontra o serviço do par")
    s.add_argument("--grant", required=True, metavar="SENTIDOS", help=",".join(GRANTS))
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--leaf-hours", type=float, default=24)
    s.add_argument("--manage-t3", help="CLI do T3 local, com manage-in")
    s.add_argument("--manage-base", help="pasta do T3 local, com manage-in")
    s.add_argument("--run-index", help="fleet-mesh local, com manage-in")
    s.add_argument("--manage-link", action="append", metavar="AMBIENTE=URL")
    s = add("install", "planear ou instalar o serviço", "--apply", "--no-start", "--json")
    s.add_argument("--python", default="/usr/bin/python3")
    add("uninstall", "retirar o serviço", "--apply", "--purge", "--json")
    add("health", "observar a ligação", "--json")
    s = add("revoke", "cortar sentidos já e de forma permanente")
    s.add_argument("grants", nargs="+", choices=GRANTS)
    s = add("authorize", "autorizar de novo sentidos configurados")
    s.add_argument("grants", nargs="+", choices=GRANTS)
    s.add_argument("--days", type=float, default=30)
    add("renew", "trocar já o certificado desta máquina")
    add("run", "processo da ligação, usado pela unidade")
    add("manage", "processo de gestão, usado pela unidade")
    s = add("t3", "comando T3 no par, usado pelo fleet-mesh como t3.argv")
    s.add_argument("args", nargs=argparse.REMAINDER)
    add("index", "índice de execuções no par, usado como runIndexCommand")
    return p


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    a = parser().parse_args(argv)
    try:
        lay = Layout(a.dir or default_dir(a.peer))
        if a.cmd == "init":
            who = check_who({"name": a.name, "generation": a.generation, "environmentId": a.environment_id})
            lay.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            lay.check()
            lay.keys.mkdir(mode=0o700, exist_ok=True)
            if lay.identity.exists():
                raise Refused("já existe uma identidade: para a substituir, retira a ligação com uninstall --purge")
            create_identity(lay, who)
            show(public(lay), True)
        elif a.cmd == "public":
            show(public(lay.check()), True)
        elif a.cmd == "configure":
            show(configure(lay, a), True)
        elif a.cmd == "install":
            plan = install(lay, a.python, not a.no_start, a.apply)
            show(plan, a.json)
            return 3 if plan["blockers"] else 0
        elif a.cmd == "uninstall":
            show(uninstall(lay, a.apply, a.purge), a.json)
        elif a.cmd == "health":
            h = health(lay)
            show(h, a.json)
            return 4 if h["state"] in ("absent", "down") else 3 if h["problems"] else 0
        elif a.cmd == "revoke":
            r = revoke(lay, a.grants)
            show(r, True)
            return 0 if r["applied"] else 5
        elif a.cmd == "authorize":
            show(authorize(lay, a.grants, a.days * 86400), True)
        elif a.cmd == "renew":
            config = load_config(lay)
            show(issue(lay, config["self"], config["leafSeconds"], Grants(lay, config).until()), True)
        elif a.cmd == "run":
            with locked(lay.check().run_lock, wait=False):
                asyncio.run(serve_link(lay))
        elif a.cmd == "manage":
            return serve_manage(lay)
        elif a.cmd == "t3":
            link = a.args[:2] == ["environment", "link"]
            return ask_peer(lay, {"op": "t3", "args": a.args, "stdin": sys.stdin.read(4096) if link else ""})
        elif a.cmd == "index":
            return ask_peer(lay, {"op": "index", "stdin": sys.stdin.read(MAX_JSON)})
        return 0
    except (Refused, OSError, subprocess.SubprocessError) as e:
        why = e if isinstance(e, Refused) else f"{type(e).__name__} {getattr(e, 'strerror', None) or ''}".strip()
        print(f"recusado: {why}", file=sys.stderr)
        return 2
    except Failed as e:
        print(f"falhou: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
