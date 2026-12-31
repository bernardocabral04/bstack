#!/usr/bin/env python3
"""Gestor Fleet persistente como serviço por utilizador, em macOS e Linux.

Ver docs/service.md. Só usa a biblioteca padrão. Requer uma versão instalada por
scripts/install/fleet_install.py e uma política privada com `manager`. Nunca altera
a política, o inventário, credenciais ou adaptadores. Sem --apply, install, rollback
e uninstall mostram o plano e não alteram nada.
"""

import argparse
import base64
import calendar
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import plistlib
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LABEL, UNIT = "local.fleet.manager", "fleet-manager.service"
# Uma passagem de vigilância por minuto, num processo à parte do serviço que vigia.
WATCH_SERVICE, WATCH_TIMER, WATCH_EVERY = "fleet-manager-monitor.service", "fleet-manager-monitor.timer", 60
# Unidade escrita por fleet_install.py --service. Só pode existir uma das duas.
OLD_LABEL, OLD_UNIT = "local.fleet.daemon", "fleet.service"
LAUNCHCTL, SYSTEMCTL, LOGINCTL, PS = "/bin/launchctl", "/usr/bin/systemctl", "/usr/bin/loginctl", "/bin/ps"
SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/@+_-]+$")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
CHILD_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
RESUME, RENEW, TRANSPORT = "FLEET_DAEMON_RESUME", "FLEET_DAEMON_CPA_RENEW", "FLEET_DAEMON_TRANSPORT_HOME"
# Paragem deliberada do Fleet: repetir não a resolve, só o operador.
DELIBERATE = ("transport_recovery_blocked",)
# A reserva promovida recusa esta origem para sempre. Também não se resolve repetindo.
SUPERSEDED = "replica_superseded"
READY = b"\nfleet-watch-ready\n"
BACKOFF, BACKOFF_MAX, STABLE = 5, 300, 600
# Durante a reposição só há uma cópia e cada tentativa é uma consulta.
REPLACING_MAX = 60
STOP_WAIT = 45  # libertação da titularidade (10 s) e fim de um adaptador
QUIET_WAIT = 20
MAX_JSON, MAX_LOG = 1 << 20, 1 << 20
EXPIRY = 30 * 60
# Limites do modo sem trabalho. O gestor só corre a CLI e o auxiliar da base. Um adaptador precisa de mais.
IDLE_MEMORY_MB, IDLE_TASKS, IDLE_CPU, IDLE_FILES = 256, 128, 50, 1024
MAX_PENDING = 200
# Com outro HOME, os comandos agiriam sobre o serviço da conta real.
FOREIGN = "HOME difere do da conta: recuso usar o supervisor real, só aceito --no-start"


class Refused(Exception):
    """Pedido recusado sem efeitos."""


class Conflict(Exception):
    """O estado atual difere do que este programa escreveu."""


class Failed(Exception):
    """A ativação falhou. A mensagem indica se a reversão terminou."""


# ---------------------------------------------------------------- utilitários

def digest(data):
    return hashlib.sha256(data).hexdigest()


def now_iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if t is None else t))


def parse_time(text):
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z$", str(text))
    if not m or text.startswith("0001"):
        return None
    return calendar.timegm(time.strptime(m[1], "%Y-%m-%dT%H:%M:%S")) + float(m[2] or 0)


def write(path, data, mode=0o600):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_json(path, value):
    write(path, (json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode())


def read_private(path, what):
    """Bytes de um ficheiro 0600 do utilizador, ou None se não existir."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > MAX_JSON:
        raise Refused(f"{what} tem de ser um ficheiro privado do utilizador, sem ligações")
    return Path(path).read_bytes()


def read_json(path, what):
    raw = read_private(path, what)
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise Refused(f"{what} ilegível")
    return value


def soft_json(path):
    """Para estado informativo: um ficheiro ilegível conta como ausente."""
    try:
        return read_json(path, "estado") or {}
    except (Refused, OSError):
        return {}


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
    r = subprocess.run([PS, "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True, check=False,
                       env={"LC_ALL": "C", "TZ": "UTC"})
    state, _, started = r.stdout.strip().partition(" ")
    return None if r.returncode or not state or state.startswith("Z") else started.strip()


def alive(proc):
    return bool(proc) and bool(proc.get("birth")) and birth(proc.get("pid")) == proc["birth"]


def usage(pid):
    """Memória residente (MiB) e processos do serviço e descendentes, ou None."""
    r = call(PS, "-A", "-o", "pid=,ppid=,rss=", timeout=15)
    try:
        rows = {int(p): (int(parent), int(rss)) for p, parent, rss in map(str.split, r.stdout.splitlines())}
    except ValueError:
        return None
    if r.returncode or pid not in rows:
        return None
    mine, new = {pid}, {pid}
    while new:
        new = {p for p, (parent, _) in rows.items() if parent in new} - mine
        mine |= new
    return {"memoryMiB": round(sum(rows[p][1] for p in mine) / 1024), "processes": len(mine)}


# ---------------------------------------------------------------- caminhos, versão e política

class Layout:
    def __init__(self, prefix=None):
        home = os.environ.get("HOME", "")
        if not home or not os.path.isabs(home) or not os.path.isdir(home):
            raise Refused("HOME tem de ser uma pasta absoluta existente")
        if os.getuid() == 0:
            raise Refused("instala o serviço com a conta do utilizador, não com root")
        self.home = Path(os.path.realpath(home))
        self.prefix = Path(os.path.realpath(prefix or self.home / ".local/opt/fleet"))
        for p in (self.home, self.prefix):
            if not SAFE_PATH.match(str(p)):
                raise Refused(f"caminho com caracteres não admitidos: {p}")
        if self.home not in self.prefix.parents:
            raise Refused("o prefixo tem de ficar dentro do HOME")
        self.dir = self.prefix / "service"
        self.runner = self.dir / "fleet_service.py"
        self.config = self.dir / "config.json"
        self.journal = self.dir / "journal.json"
        self.run = self.dir / "run.json"
        self.report = self.dir / "manager.json"
        self.suspended = self.dir / "suspended.json"
        self.log = self.dir / "service.log"
        self.watch = self.dir / "monitor.json"
        self.alerts = self.dir / "alerts.jsonl"
        self.source = self.dir / "monitor-cli.json"  # comparação do próprio `fleet monitor`
        self.policy = self.home / ".config/fleet/policy.json"
        self.renewals = self.home / ".local/state/fleet/live/cpa-renewal.json"
        self.revocations = self.renewals.with_name("cpa-revocation.json")
        xdg = os.environ.get("XDG_CONFIG_HOME", "")
        self.systemd = (Path(xdg) if os.path.isabs(xdg) else self.home / ".config") / "systemd/user"
        self.agents = self.home / "Library/LaunchAgents"


def active_version(lay):
    """A versão ativa, só se coincidir com o manifest instalado."""
    try:
        root = Path(os.readlink(lay.prefix / "current"))
    except OSError:
        raise Refused("sem versão instalada: usa primeiro fleet_install.py install --apply")
    if root.parent != lay.prefix / "versions" or root.is_symlink() or not root.is_dir():
        raise Refused("current aponta para fora das versões geridas")
    fleet = root / "bin/fleet"
    try:
        manifest = json.loads((root / "manifest.json").read_bytes())
        expected = manifest["files"]["bin/fleet"]["sha256"]
        st = os.lstat(fleet)
        found = digest(fleet.read_bytes())
        name = str(manifest["version"])
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("versão ativa ilegível: corre fleet_install.py verify")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or found != expected:
        raise Refused("bin/fleet não coincide com o manifest instalado")
    return {"version": name, "path": str(fleet), "sha256": found}


def child_env(lay, config):
    env = {"HOME": str(lay.home), "PATH": CHILD_PATH, "LANG": "C.UTF-8", RESUME: str(lay.report)}
    if config.get("cpaRenew"):
        env[RENEW] = ",".join(config["cpaRenew"])
    if config.get("transportHome"):
        env[TRANSPORT] = config["transportHome"]
    return env


def fleet_json(lay, version, *args, env=None, timeout=60):
    """Corre a CLI com ambiente limpo. Devolve (dados, razão)."""
    env = env or {"HOME": str(lay.home), "PATH": CHILD_PATH, "LANG": "C.UTF-8"}
    try:
        r = subprocess.run([version["path"], *args, "--json"], env=env, cwd=env["HOME"], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout, check=False)
        doc = json.loads(r.stdout)
        reasons = doc.get("reasons") or []
        return doc.get("data"), (reasons[0]["code"] if reasons else "" if r.returncode == 0 else f"exit_{r.returncode}")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, "invalid_reply"
    except subprocess.TimeoutExpired:
        return None, "timeout"


_resumes = {}


def supports_resume(version):
    """Um Fleet antigo ignora a retoma e ficaria sempre em `busy` depois de uma falha.

    Num HOME vazio, pede uma retoma inválida: a versão certa recusa-a antes da
    eleição e a antiga termina um ciclo vazio. Não lê a configuração real.
    """
    if version["sha256"] not in _resumes:
        with tempfile.TemporaryDirectory(prefix="fleet-service-") as tmp:
            home = Path(os.path.realpath(tmp))
            cfg = home / ".config/fleet"
            cfg.mkdir(parents=True, mode=0o700)
            write_json(cfg / "policy.json", {"version": 1, "manager": {"id": "probe", "failoverSeconds": 3}})
            env = {"HOME": str(home), "PATH": CHILD_PATH, "LANG": "C.UTF-8", RESUME: "invalid"}
            _, why = fleet_json(None, version, "daemon", "start", "--once", env=env)
            _resumes[version["sha256"]] = why == "invalid_policy"
    return _resumes[version["sha256"]]


def authorises(lay):
    """O que a política aprova além de um gestor local. Vazio quando nenhum trabalho pode ser admitido.

    Só conhece as chaves inofensivas: uma chave nova da política conta como autorização.
    """
    p = read_json(lay.policy, "policy.json") or {}
    manager = p.get("manager")
    extra = ["manager.path"] if isinstance(manager, dict) and manager.get("path") else []
    return sorted([k for k, v in p.items() if k not in ("version", "manager") and v] + extra)


def drift(lay, config):
    """Razão para um serviço sem trabalho não continuar com esta política, ou ""."""
    try:
        names = authorises(lay) if config.get("idle") else []
    except (Refused, OSError):
        return ""  # o próprio gestor para com invalid_policy
    return f"a política autoriza {', '.join(names)} e o serviço está instalado com --idle: revê-a antes de usar --no-idle" if names else ""


def policy_view(lay):
    """Só os campos que decidem o modo. O resto da política nunca sai daqui."""
    p = read_json(lay.policy, "policy.json")
    if p is None or not isinstance(p.get("manager"), dict):
        raise Refused("a política privada não define `manager`: vê a reserva do gestor em docs/operations.md")
    replica = p.get("replica") or {}
    seconds = p["manager"].get("failoverSeconds")
    return {"remote": bool(p["manager"].get("path")), "site": replica.get("site"), "protection": bool(p.get("protection")),
            "integrations": bool((p.get("integrations") or {}).get("sha256")),
            "failover": seconds if isinstance(seconds, int) else 60}


def replica_state(lay, version, view):
    """A proteção vista deste lado, sem escrever. {} sem réplica ou sem resposta."""
    if not view["site"]:
        return {}
    data, _ = fleet_json(lay, version, "replica", "health")
    return data if isinstance(data, dict) and isinstance(data.get("protection"), str) else {}


def check(lay, config):
    """Valida a configuração contra a política atual. Devolve (modo, versão, vista)."""
    version = active_version(lay)
    view = policy_view(lay)
    mode = config["mode"]
    if mode == "auto":
        mode = "watch" if view["site"] == "reserve" else "start"
    if mode == "start" and view["site"] == "reserve":
        raise Refused("uma réplica passiva só pode usar o modo watch")
    if mode == "watch" and view["remote"]:
        raise Refused("um agendador remoto só pode usar o modo start")
    if config.get("idle"):
        if config.get("cpaRenew") or config.get("transportHome"):
            raise Refused("--idle não admite renovação CPA nem recuperação do transporte")
        why = drift(lay, config)
        if why:
            raise Refused(why)
    if config.get("cpaRenew"):
        if view["remote"]:
            raise Refused("a renovação CPA exige um gestor local, sem `path`")
        if view["protection"]:
            raise Refused("a renovação CPA não é compatível com `protection`")
        if not view["integrations"]:
            raise Refused("a renovação CPA exige o verificador `integrations` fixado na política")
    if config.get("transportHome"):
        d = config["transportHome"]
        st = os.lstat(d) if os.path.lexists(d) else None
        if not st or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or os.path.realpath(d) != d:
            raise Refused("a pasta de transporte tem de existir, ser privada e não ter ligações")
    if not supports_resume(version):
        raise Refused(f"a versão {version['version']} não suporta a retoma do gestor")
    return mode, version, view


def pin(path):
    """Fixa o programa que entrega os alertas. Só um executável do utilizador, sem ligações."""
    if not SAFE_PATH.match(path) or os.path.realpath(path) != path:
        raise Refused("--notify tem de ser um caminho absoluto simples, sem ligações")
    try:
        st = os.lstat(path)
        data = Path(path).read_bytes()
    except OSError:
        raise Refused(f"{path} ilegível")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or not st.st_mode & 0o100:
        raise Refused(f"{path} tem de ser um executável do utilizador que mais ninguém possa alterar")
    return {"path": path, "sha256": digest(data)}


def make_config(mode, renew, transport, idle=False, monitor=False, notify=None):
    names = [n for n in (renew or "").split(",")] if renew else []
    if len(names) > 32 or len(set(names)) != len(names) or not all(NAME.match(n) for n in names):
        raise Refused("--cpa-renew aceita até 32 nomes únicos, separados por vírgulas")
    if transport and (not SAFE_PATH.match(transport) or os.path.normpath(transport) != transport):
        raise Refused("--transport-home tem de ser um caminho absoluto simples")
    if notify and not monitor:
        raise Refused("--notify só tem efeito com --monitor")
    extra = {"idle": idle, "monitor": monitor, "notify": notify}
    return {"version": 1, "mode": mode, "cpaRenew": names, "transportHome": transport or ""} | {k: v for k, v in extra.items() if v}


def load_config(lay):
    c = read_json(lay.config, "config.json do serviço")
    if c is None:
        raise Refused("serviço por instalar")
    base, n = {"version", "mode", "cpaRenew", "transportHome"}, c.get("notify")
    if (not base <= set(c) <= base | {"idle", "monitor", "notify"} or c["version"] != 1 or c["mode"] not in ("auto", "start", "watch")
            or any(type(c.get(k, False)) is not bool for k in ("idle", "monitor"))
            or n is not None and (not isinstance(n, dict) or set(n) != {"path", "sha256"} or not all(isinstance(v, str) for v in n.values()))):
        raise Refused("config.json do serviço inválido")
    return make_config(c["mode"], ",".join(c["cpaRenew"]), c["transportHome"], c.get("idle", False), c.get("monitor", False), n)


def chosen(lay, a):
    """As opções de um install. As de proteção, se omitidas, mantêm-se: uma atualização nunca as retira em silêncio."""
    have = soft_json(lay.config)
    idle, monitor = (have.get(k, False) if v is None else v for k, v in (("idle", a.idle), ("monitor", a.monitor)))
    notify = have.get("notify") if a.notify is None else pin(a.notify) if a.notify else None
    return make_config(a.mode, a.cpa_renew, a.transport_home, idle, monitor, notify if monitor or a.notify else None)


# ---------------------------------------------------------------- supervisores

def call(*argv, timeout=120):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(argv, 127, "", type(e).__name__)


def expect(r):
    if r.returncode:
        raise Failed(f"{Path(r.args[0]).name} {' '.join(map(str, r.args[1:]))}: {(r.stderr or r.stdout).strip()[:300]}")


class Systemd:
    def __init__(self, lay):
        self.file = lay.systemd / UNIT
        self.old = lay.systemd / OLD_UNIT
        self.timer = lay.systemd / WATCH_TIMER
        default = f"/run/user/{os.getuid()}"
        self.foreign = os.environ.get("XDG_RUNTIME_DIR", default) == default and not own_home(lay)
        self.hint = f"systemctl --user status {UNIT}"

    def ctl(self, *args):
        return call(SYSTEMCTL, "--user", *args)

    def unit(self, lay, argv, idle=False):
        # Sem trabalho aprovado, nem o gestor nem o que ele lance precisam de rede.
        limits = (f"MemoryMax={IDLE_MEMORY_MB}M\nMemorySwapMax=0\nTasksMax={IDLE_TASKS}\nCPUQuota={IDLE_CPU}%\n"
                  f"LimitNOFILE={IDLE_FILES}\nLimitCORE=0\nOOMPolicy=continue\nRestrictAddressFamilies=AF_UNIX\n") if idle else ""
        return ("# Gerado por scripts/service/fleet_service.py. Ver docs/service.md.\n"
                "[Unit]\nDescription=Gestor Fleet (utilizador)\n"
                # A espera entre falhas é do programa. O systemd nunca desiste do gestor.
                "StartLimitIntervalSec=0\n"
                f"\n[Service]\nType=simple\nExecStart={' '.join(argv)}\nEnvironment=HOME={lay.home}\n"
                f"Restart=always\nRestartSec=10\nKillMode=mixed\nTimeoutStopSec={STOP_WAIT + 15}\n"
                f"UMask=0077\nNoNewPrivileges=yes\n{limits}"
                "\n[Install]\nWantedBy=default.target\n").encode()

    def monitor_units(self, lay, argv):
        note = "# Gerado por scripts/service/fleet_service.py. Ver docs/service.md.\n"
        return {
            self.timer.with_name(WATCH_SERVICE): (
                f"{note}[Unit]\nDescription=Vigilância do gestor Fleet (utilizador)\n"
                f"\n[Service]\nType=oneshot\nExecStart={' '.join(argv)}\nEnvironment=HOME={lay.home}\n"
                # 3: há alertas abertos. A passagem correu bem.
                f"SuccessExitStatus=3\nTimeoutStartSec=240\nUMask=0077\nNoNewPrivileges=yes\n"
                f"MemoryMax={IDLE_MEMORY_MB}M\nTasksMax={IDLE_TASKS}\nCPUQuota={IDLE_CPU}%\n").encode(),
            self.timer: (f"{note}[Unit]\nDescription=Vigilância do gestor Fleet (utilizador)\n"
                         f"\n[Timer]\nOnCalendar=minutely\nAccuracySec=10s\n"
                         "\n[Install]\nWantedBy=timers.target\n").encode(),
        }

    def problem(self, lay):
        if self.foreign:
            return FOREIGN
        if self.ctl("show", "-p", "Version").returncode:
            return "o systemd do utilizador não responde nesta sessão"
        return None

    def loaded(self):
        if self.foreign:
            return False
        r = self.ctl("show", UNIT, "-p", "ActiveState")
        return r.returncode == 0 and r.stdout.strip() not in ("ActiveState=inactive", "ActiveState=failed")

    def activate(self):
        expect(self.ctl("daemon-reload"))
        expect(self.ctl("enable", UNIT))
        expect(self.ctl("start", UNIT))
        if self.timer.exists():
            expect(self.ctl("enable", "--now", WATCH_TIMER))

    def monitoring(self):
        return not self.foreign and self.ctl("is-active", "--quiet", WATCH_TIMER).returncode == 0

    def stop(self):
        if not self.foreign and self.timer.exists():
            expect(self.ctl("stop", WATCH_TIMER, WATCH_SERVICE))
        if self.loaded():
            expect(self.ctl("stop", UNIT))

    def deactivate(self):
        self.stop()
        for unit in (self.timer, self.file):
            if not self.foreign and unit.exists():
                expect(self.ctl("disable", unit.name))

    def forget(self):
        if not self.foreign:
            self.ctl("daemon-reload")
            self.ctl("reset-failed", UNIT)
            self.ctl("reset-failed", WATCH_SERVICE)

    def warnings(self):
        r = call(LOGINCTL, "show-user", str(os.getuid()), "-p", "Linger", "--value")
        if r.returncode == 0 and r.stdout.strip() != "yes":
            return ["sem linger o serviço para no fim da sessão e não arranca com a máquina: loginctl enable-linger"]
        return []


class Launchd:
    def __init__(self, lay):
        self.file = lay.agents / f"{LABEL}.plist"
        self.old = lay.agents / f"{OLD_LABEL}.plist"
        self.watch = lay.agents / f"{LABEL}.monitor.plist"
        self.domain = f"gui/{os.getuid()}"
        self.foreign = not own_home(lay)
        self.hint = f"launchctl print {self.domain}/{LABEL}"

    def unit(self, lay, argv, idle=False):
        # O macOS não tem um teto de memória por serviço. `health` mede-a e avisa.
        limits = {n: {"NumberOfFiles": IDLE_FILES, "Core": 0} for n in ("SoftResourceLimits", "HardResourceLimits")}
        return plistlib.dumps((limits | {"Nice": 5, "LowPriorityIO": True} if idle else {}) | {
            "Label": LABEL, "ProgramArguments": argv, "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
            "ExitTimeOut": STOP_WAIT + 15, "Umask": 0o077, "ProcessType": "Standard",
            "EnvironmentVariables": {"HOME": str(lay.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
            "StandardOutPath": str(lay.log), "StandardErrorPath": str(lay.log),
        }, sort_keys=True)

    def monitor_units(self, lay, argv):
        return {self.watch: plistlib.dumps({
            "Label": self.watch.stem, "ProgramArguments": argv, "RunAtLoad": True, "StartInterval": WATCH_EVERY, "Umask": 0o077,
            "ProcessType": "Background", "Nice": 5,
            "EnvironmentVariables": {"HOME": str(lay.home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
            "StandardOutPath": "/dev/null", "StandardErrorPath": str(lay.log),
        }, sort_keys=True)}

    def problem(self, lay):
        if self.foreign:
            return FOREIGN
        if call(LAUNCHCTL, "print", self.domain).returncode:
            return "sem sessão gráfica do utilizador: o LaunchAgent não pode arrancar"
        return None

    def job(self, label):
        return not self.foreign and call(LAUNCHCTL, "print", f"{self.domain}/{label}").returncode == 0

    def loaded(self):
        return self.job(LABEL)

    def monitoring(self):
        return self.job(self.watch.stem)

    def activate(self):
        for file in (self.file, self.watch):
            if file.exists() and not self.job(file.stem):
                expect(call(LAUNCHCTL, "bootstrap", self.domain, str(file)))

    def stop(self):
        for file in (self.watch, self.file):
            self.remove(file.stem)

    def remove(self, label):
        # bootout regressa antes de o processo terminar. Um bootstrap imediato falharia.
        if not self.job(label):
            return
        r = call(LAUNCHCTL, "bootout", f"{self.domain}/{label}")
        end = time.monotonic() + STOP_WAIT + 30
        while self.job(label):
            if time.monotonic() > end:
                expect(r)
                raise Failed("o launchd não terminou o serviço no prazo")
            time.sleep(0.5)

    def deactivate(self):
        self.stop()

    def forget(self):
        pass

    def warnings(self):
        return ["o LaunchAgent só arranca depois de iniciar sessão no Mac"]


def own_home(lay):
    return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir) == str(lay.home)


def supervisor(lay):
    kind = {"Darwin": Launchd, "Linux": Systemd}.get(platform.system())
    if not kind:
        raise Refused(f"sistema não suportado: {platform.system()}")
    return kind(lay)


# ---------------------------------------------------------------- execução supervisionada

class Runner:
    """Mantém um único `fleet daemon`. O launchd ou o systemd mantêm este processo."""

    def __init__(self, lay, handover=None):
        self.inherited = () if handover is None else (handover,)
        self.lay, self.stop, self.child, self.failures = lay, False, None, 0
        self.me = {"pid": os.getpid(), "birth": birth(os.getpid())}
        self.state = {"version": 1, "state": "starting", "runner": self.me, "child": None, "restarts": 0, "lastExit": None}

    def note(self, state, reason="", **extra):
        self.state.update({"state": state, "reason": reason, "at": now_iso(), "nextAt": None, "watching": None, **extra})
        try:
            write_json(self.lay.run, self.state)
        except OSError as e:
            self.say(f"run.json: {type(e).__name__}")

    def say(self, text):
        with contextlib.suppress(OSError):
            if self.lay.log.exists() and self.lay.log.stat().st_size > MAX_LOG:
                os.replace(self.lay.log, self.lay.log.with_suffix(".log.1"))
            fd = os.open(self.lay.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(f"{now_iso()} {text}\n")

    def on_signal(self, *_):
        self.stop = True
        if self.child:
            with contextlib.suppress(OSError):
                self.child.terminate()

    def pause(self, seconds, until=lambda: False):
        end = time.monotonic() + seconds
        while not self.stop and not until() and time.monotonic() < end:
            time.sleep(0.25)

    def stamp(self):
        """Muda quando a política é trocada, para não esperar pelo fim do intervalo depois de a corrigires."""
        try:
            st = os.lstat(self.lay.policy)
        except OSError:
            return None
        return st.st_ino, st.st_mtime_ns, st.st_size

    def reap(self):
        """Um gestor de um executor morto continuaria titular sem supervisão."""
        old = soft_json(self.lay.run).get("child")
        if not alive(old):
            return
        self.say(f"a terminar o gestor anterior {old['pid']}")
        self.note("reaping", child=old)
        for sig, wait in ((signal.SIGTERM, STOP_WAIT), (signal.SIGKILL, 10)):
            with contextlib.suppress(OSError):
                os.kill(old["pid"], sig)
            self.pause(wait, lambda: not alive(old))
            if self.stop or not alive(old):
                return

    def once(self, mode, version, config, passive=False):
        """Um ciclo de vida do daemon. Devolve (razão, segundos).

        Com `passive`, `watching` só passa a verdadeiro quando o próprio Fleet
        anuncia que leu a réplica e está à espera da eleição.
        """
        started, since = time.monotonic(), time.time()
        log = os.open(self.lay.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        ready, tail = None, b"\n"
        if passive:
            # O mesmo ficheiro que o filho escreve, mesmo que o registo rode.
            ready = os.open(self.lay.log, os.O_RDONLY | os.O_NOFOLLOW)
            os.lseek(ready, 0, os.SEEK_END)
        extra = ["--notify-ready"] if passive else []
        try:
            self.child = subprocess.Popen([version["path"], "daemon", mode, "--json", *extra], env=child_env(self.lay, config), cwd=self.lay.home,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, pass_fds=self.inherited)
        finally:
            os.close(log)
        pid = self.child.pid
        self.note("running", child={"pid": pid, "birth": birth(pid)}, mode=mode, watching=False if passive else None,
                  fleet={"version": version["version"], "sha256": version["sha256"]}, since=now_iso(since)[:-1] + f"{since % 1:.6f}Z"[1:])
        self.say(f"fleet {version['version']} daemon {mode} pid {pid}")
        deadline, look = None, 0
        while self.child.poll() is None:
            if config.get("idle") and deadline is None and time.monotonic() >= look:
                look = time.monotonic() + 1
                why = drift(self.lay, config)
                # Um efeito já começado termina primeiro. O ciclo seguinte recusa a política.
                if why and not busy(self.lay):
                    self.say(f"a parar o gestor: {why}")
                    self.child.terminate()
                    deadline = time.monotonic() + STOP_WAIT
            if self.stop and deadline is None:
                self.child.terminate()  # cobre um sinal recebido durante o arranque
                deadline = time.monotonic() + STOP_WAIT
            if deadline and time.monotonic() > deadline:
                self.child.kill()
            if ready is not None and not self.state["watching"]:
                tail = tail[-len(READY):] + os.read(ready, 65536)
                if READY in tail:
                    self.state["watching"] = True
                    with contextlib.suppress(OSError):
                        write_json(self.lay.run, self.state)
            time.sleep(0.1)
        if ready is not None:
            os.close(ready)
        code, raw = self.child.returncode, b""
        os.set_blocking(self.child.stdout.fileno(), False)
        with contextlib.suppress(OSError):
            raw = os.read(self.child.stdout.fileno(), 65536)
        self.child.stdout.close()
        self.child = None
        reason = f"signal_{-code}" if code < 0 else f"exit_{code}"
        with contextlib.suppress(ValueError, KeyError, IndexError, TypeError, AttributeError):
            reason = json.loads(raw)["reasons"][0]["code"]
        report = soft_json(self.lay.report)
        if code and report.get("pid") == pid and report.get("state") == "stopped" and report.get("reason"):
            reason += f" ({str(report['reason'])[:200]})"
        return reason, time.monotonic() - started

    def loop(self):
        lay = self.lay
        self.reap()
        while not self.stop:
            if (lay.prefix / "service.hold").exists():
                self.note("hold", "instalação do Fleet em curso", child=None)
                self.pause(BACKOFF)
                continue
            if lay.suspended.exists():
                self.note("suspended", str(soft_json(lay.suspended).get("reason", "")), child=None)
                self.pause(3600, lambda: not lay.suspended.exists())
                continue
            protection, policy = None, self.stamp()
            try:
                config = load_config(lay)
                mode, version, view = check(lay, config)
                protection = replica_state(lay, version, view).get("protection")
                if protection == "superseded":
                    write_json(lay.suspended, {"reason": SUPERSEDED, "at": now_iso()})
                    self.say(f"suspenso: {SUPERSEDED}")
                    continue
                if self.stop:
                    break
                if self.state["state"] == "blocked":
                    self.failures = 0  # uma recusa resolvida não atrasa a retoma de uma queda posterior
                # Uma promoção já iniciada não pode voltar a anunciar uma reserva.
                reason, seconds = self.once(mode, version, config, mode == "watch" and protection == "passive")
            except (Refused, OSError) as e:
                state, reason, seconds = "blocked", str(e), 0
            else:
                if self.stop:
                    break
                state = "backoff"
                self.state["restarts"] += 1
                self.state["lastExit"] = {"at": now_iso(), "reason": reason, "seconds": round(seconds)}
                if reason.split(" ")[0] in DELIBERATE:
                    write_json(lay.suspended, {"reason": reason, "at": now_iso()})
                    self.say(f"suspenso: {reason}")
                    continue
            self.failures = 1 if seconds >= STABLE else self.failures + 1
            wait = min(REPLACING_MAX if protection == "replacing" else BACKOFF_MAX, BACKOFF * 2 ** min(self.failures - 1, 10))
            self.say(f"{state}: {reason}. Nova tentativa em {wait} s")
            self.note(state, reason, child=None)
            self.state["nextAt"] = now_iso(time.time() + wait)
            with contextlib.suppress(OSError):
                write_json(lay.run, self.state)
            self.pause(wait, lambda: state == "blocked" and self.stamp() != policy)
        left = self.state["child"]
        self.note("stopped", child=left if alive(left) else None)
        self.say("parado de forma ordenada")
        return 0


def run_service(lay):
    os.umask(0o077)
    # Este bloqueio é distinto do .lock usado pelos comandos de controlo.
    # O filho conserva-o até sair mesmo se o supervisor for interrompido.
    with contextlib.ExitStack() as stack:
        guard = os.open(lay.prefix / ".handover.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        stack.callback(os.close, guard)
        try:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("transferência da base em curso")
        fd = os.open(lay.dir / ".run.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        stack.callback(os.close, fd)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("o serviço já está em execução")
        r = Runner(lay, guard)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, r.on_signal)
        return r.loop()


# ---------------------------------------------------------------- saúde

def renewal_health(lay, config, out):
    data = soft_json(lay.renewals).get("machines")
    for name in config["cpaRenew"]:
        rec = data.get(name) if isinstance(data, dict) else None
        if not isinstance(rec, dict):
            out["warnings"].append(f"renovação {name}: sem registo")
            continue
        until = parse_time(rec.get("expiresAt", ""))
        out["renewals"][name] = {k: rec.get(k) for k in ("status", "reason", "expiresAt", "nextAt")}
        if rec.get("stopped"):
            out["problems"].append(f"renovação {name} parada: {rec.get('reason')}")
        elif until and until - time.time() < EXPIRY:
            out["problems"].append(f"renovação {name}: a autorização termina em {rec['expiresAt']}")
        elif rec.get("status") != "ok":
            out["warnings"].append(f"renovação {name}: {rec.get('status')} {rec.get('reason')}")


def revocation_health(lay, out):
    if not os.path.lexists(lay.revocations):
        return
    data = soft_json(lay.revocations)
    if data.get("version") != 1 or not isinstance(data.get("machines"), dict):
        out["problems"].append("registo de revogações CPA ilegível")
        return
    for key, rec in data["machines"].items():
        if (not isinstance(rec, dict) or not isinstance(rec.get("name"), str)
                or not NAME.fullmatch(rec["name"]) or type(rec.get("generation")) is not int
                or key != f"{rec['name']}.{rec['generation']}"
                or any(type(rec.get(k, False)) is not bool for k in ("due", "done"))):
            out["problems"].append("registo de revogações CPA inválido")
            continue
        if rec.get("due") or rec.get("done"):
            out["revocations"][key] = {k: rec.get(k) for k in ("done", "reason", "checkedAt", "nextAt")}
            if not rec.get("done"):
                out["problems"].append(f"revogação CPA pendente em {key}")


def operation_health(lay, version, out):
    """Comunica recibos incertos sem tentar retomar trabalho."""
    try:
        remote = policy_view(lay)["remote"]
    except (Refused, OSError):
        out["warnings"].append("não foi possível identificar a autoridade das operações")
        return
    if remote:
        out["warnings"].append("agendador remoto. Consulta as operações com fleet status na autoridade")
        return
    data, why = fleet_json(lay, version, "status", timeout=5)
    ops = data.get("operations") if isinstance(data, dict) else None
    if why or not isinstance(ops, dict) or any(
        not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", key) or not isinstance(state, str)
        for key, state in ops.items()
    ):
        out["warnings"].append("não foi possível confirmar as operações pendentes com fleet status")
        return
    ids = sorted(key for key, state in ops.items() if state == "uncertain")
    if ids:
        out["uncertainOperations"] = ids
        out["warnings"].append(f"operações com resultado incerto ({len(ids)}). Consulta fleet operation get {ids[0]}")


def replica_health(lay, version, out, installing):
    """Diz se outra falha ainda tem sucessor. Só observa."""
    try:
        view = policy_view(lay)
    except (Refused, OSError):
        return ""
    if not view["site"]:
        return ""
    data = replica_state(lay, version, view)
    if not data:
        out["warnings"].append("não foi possível confirmar a proteção com fleet replica health")
        return ""
    keys = ("id", "site", "revision", "epoch", "digest", "promoted", "planned", "protection", "replacementStage", "awaitingEvidence")
    out["replica"] = {k: data[k] for k in keys if k in data}
    state = data["protection"]
    why = {
        "replacing": f"reposição da reserva em curso, etapa {data.get('replacementStage')}. A fila está parada e só existe uma cópia",
        "single": "titular sem reserva. Outra falha perde o inventário. Vê fleet replica rebuild em docs/operations.md",
        "unreachable": "a reserva não responde. O gestor não escreve até ela confirmar a cópia",
        "diverged": "a reserva tem outra revisão. O gestor não escreve. Compara os dois lados antes de intervir",
        "superseded": "a reserva foi promovida e esta origem nunca volta a ser titular. Usa uninstall",
        "unseeded": "réplica por inicializar. Usa fleet replica seed na origem",
    }.get(state)
    if state == "replacing" and data.get("awaitingEvidence"):
        why += ". Falta a prova de um pedido já registado. O serviço só a consulta, sem o repetir"
    if state == "pending":
        out["warnings"].append("há uma revisão por confirmar na reserva")
    if state == "passive" and not data.get("planned"):
        out["warnings"].append("reserva sem plano protection. Se for promovida, fica com uma só cópia")
    if why and not installing:
        out["problems"].append(why)
    return state


QUORUM = ("scripts/continuity/vault_quorum.py", "scripts/continuity/vault.py")


def vault_health(lay, policy, out):
    """Diz se os checkpoints sobrevivem a outra perda. Lê pela maioria, que atualiza cópias atrasadas."""
    data, why = {}, ""
    try:
        root = Path(active_version(lay)["path"]).parents[1]
        files = json.loads((root / "manifest.json").read_bytes())["files"]
        if any(digest((root / name).read_bytes()) != files[name]["sha256"] for name in QUORUM):
            raise ValueError
        r = subprocess.run([sys.executable, "-ISB", str(root / QUORUM[0]), "health", policy], stdin=subprocess.DEVNULL, cwd=lay.home,
                           env={"HOME": str(lay.home), "PATH": CHILD_PATH, "LANG": "C.UTF-8"}, capture_output=True, timeout=90, check=False)
        data = json.loads(r.stdout)
        why = data.get("reason", "")
    except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired):
        why = "módulo ausente, alterado ou sem resposta"
    keys = ("protection", "member", "members", "required", "copies", "absent", "epoch", "sequence", "sha256", "awaitingGrant", "separatePlaces")
    state = data.get("protection")
    out["checkpoints"] = {k: data[k] for k in keys if k in data}
    problem = {
        "confirmed": "",
        "reduced": "falta pelo menos uma cópia dos checkpoints. Substitui o recetor ausente antes de outra perda",
        "superseded": "este recetor foi substituído e nunca volta a votar",
    }.get(state, f"checkpoints sem maioria confirmada: {why}")
    if problem:
        out["problems"].append(problem)
        if out["state"] in ("holding", "waiting"):
            out["state"] = "degraded"
    if data.get("separatePlaces") is False:
        out["warnings"].append("há cópias dos checkpoints no mesmo disco. Uma só falha pode levar mais de uma")


def monitor_health(lay, sup, out):
    """Diz se alguém está a vigiar. Um alerta por entregar continua guardado."""
    seen = soft_json(lay.watch)
    at = parse_time(seen.get("checkedAt", ""))
    out["monitor"] = {"checkedAt": seen.get("checkedAt"), "open": len(seen.get("open") or {}), "pending": len(seen.get("pending") or []),
                      "coverage": seen.get("coverage")}
    if not sup.monitoring():
        out["problems"].append("a vigilância não está ativa: usa start")
    elif at is None:
        out["warnings"].append("a vigilância ainda não fez a primeira passagem")
    elif time.time() - at > 5 * WATCH_EVERY:
        out["problems"].append(f"sem vigilância desde {seen['checkedAt']}")
    if seen.get("pending"):
        out["warnings"].append(f"{len(seen['pending'])} alertas por entregar: {seen.get('delivery')}")


def health(lay, sup, installing=False, watching=False):
    """Observa sem alterar. `state` é holding, waiting, degraded, down ou absent."""
    out = {"state": "absent", "problems": [], "warnings": [], "renewals": {}, "revocations": {}}
    journal = soft_json(lay.journal)
    if not journal:
        return out
    if journal.get("status") != "installed" and not installing:
        out["problems"].append("instalação por concluir: usa rollback --apply")
    for path, info in journal.get("files", {}).items():
        try:
            if digest(Path(path).read_bytes()) != info["sha256"]:
                out["problems"].append(f"alterado depois da instalação: {path}")
        except OSError:
            out["problems"].append(f"em falta: {path}")
    out["loaded"] = sup.loaded()
    run, report = soft_json(lay.run), soft_json(lay.report)
    child = run.get("child")
    out.update({k: run.get(k) for k in ("mode", "restarts", "lastExit", "nextAt")})
    out["running"] = (run.get("fleet") or {}).get("version")
    out["state"] = "down"
    if not out["loaded"] or not alive(run.get("runner")):
        out["problems"].append("o serviço não está em execução")
        if alive(child):
            out["problems"].append(f"gestor sem supervisão, pid {child['pid']}")
        return out
    try:
        config = load_config(lay)
        version = active_version(lay)
    except (Refused, OSError) as e:
        out["problems"].append(str(e))
        return out
    if config.get("monitor") and not installing and not watching:
        monitor_health(lay, sup, out)
    if config.get("idle"):
        out["idle"], out["usage"] = True, usage(run["runner"]["pid"])
        if out["usage"] and out["usage"]["memoryMiB"] > IDLE_MEMORY_MB:
            out["problems"].append(f"o serviço usa mais de {IDLE_MEMORY_MB} MiB")
        why = drift(lay, config)
        if why and alive(child):
            out["problems"].append(why)
    if not alive(child):
        why = {"suspended": "suspenso pelo Fleet, resolve a causa e usa resume", "hold": "à espera da instalação"}
        if run.get("reason") == SUPERSEDED:
            why["suspended"] = "suspenso em definitivo"
        out["problems"].append(f"{why.get(run.get('state'), 'gestor parado')}: {run.get('reason')}")
        replica_health(lay, version, out, installing)
        return out
    if (run.get("fleet") or {}).get("sha256") != version["sha256"]:
        out["warnings"].append(f"versão {version['version']} instalada e {out['running']} em execução: usa restart")
    status, why = fleet_json(lay, version, "daemon", "status")
    out["state"] = "degraded"
    protection = replica_health(lay, version, out, installing)
    if run.get("watching") is not None:
        out["watching"] = run["watching"]
    if not isinstance(status, dict):
        out["problems"].append(f"daemon status: {why}")
        return out
    out.update({k: status.get(k) for k in ("active", "epoch", "role", "lastTick")})
    mine = report if report.get("pid") == child["pid"] else {}
    if mine.get("state") == "holding":
        if status.get("active") and status.get("epoch") == mine.get("epoch"):
            out["state"] = "holding"
        else:
            out["problems"].append("a titularidade deste gestor não está confirmada")
    elif run.get("watching") is False:
        out["problems"].append("o observador ainda não confirmou a leitura da réplica")
    elif status.get("active") or protection == "replacing":
        out["state"] = "waiting"
    elif run.get("mode") == "watch":
        # A ordem documentada arranca a reserva antes da origem.
        out["state"] = "waiting"
        out["warnings"].append("sem titular ativo: a reserva espera por ele ou está a medir a falha")
    else:
        out["problems"].append("sem titular ativo: o gestor está a observar o prazo de falha")
    if out["state"] == "holding":
        renewal_health(lay, config, out)
        revocation_health(lay, out)
        if not installing:
            operation_health(lay, version, out)
        if config["transportHome"]:
            t = soft_json(Path(config["transportHome"]) / "recovery-status.json")
            out["transport"] = t.get("status")
            if t.get("status") not in (None, "ok"):
                out["warnings"].append(f"recuperação do transporte: {t.get('status')} {t.get('reason')}")
    if out["problems"] and out["state"] in ("holding", "waiting"):
        out["state"] = "degraded"
    return out


# ---------------------------------------------------------------- vigilância

def observe(lay, sup, last):
    """(saúde, problemas abertos {id: alerta}, factos já consumados, cobertura da leitura)."""
    h, found, events, coverage = health(lay, sup, watching=True), {}, [], "service"
    if h["state"] in ("holding", "waiting", "degraded"):
        # Uma versão sem `fleet monitor` recusa o comando. Fica só a saúde do serviço.
        data, _ = fleet_json(lay, active_version(lay), "monitor", "--state", str(lay.source), timeout=150)
        if isinstance(data, dict) and isinstance(data.get("alerts"), list):
            coverage = "service+cli" if data.get("complete") is True else "incomplete"
            for x in data["alerts"]:
                if x["severity"] in ("warning", "critical"):
                    subject = x["subject"].get("id") or x["subject"].get("name") or ""
                    found[f"cli:{x['id']}"] = {"code": x["code"], "severity": x["severity"], "message": f"{x['message']} {subject}".strip(), "now": True}
    severity = "critical" if h["state"] in ("down", "absent") else "warning"
    uncertain = [w for w in h["warnings"] if "resultado incerto" in w] if coverage == "service" else []
    for text in h["problems"] + uncertain:
        # PIDs, horas e contagens não fazem um alerta novo.
        key = "service:" + digest(re.sub(r"\d+", "#", text).encode())[:16]
        found[key] = {"code": f"service_{h['state']}", "severity": severity, "message": text}
    before, epoch = last.get("epoch"), h.get("epoch")
    if h["state"] == "holding" and before and epoch and epoch > before:
        why = (h.get("lastExit") or {}).get("reason", "sem registo")
        events.append({"code": "manager_replaced", "severity": "warning", "message": f"o gestor voltou a arrancar, época {before} para {epoch}. Última saída: {why}"})
    return h, found, events, coverage


def deliver(config, events):
    """Entrega ao programa fixado. Devolve "" ou a razão da falha."""
    n = config.get("notify")
    if not n:
        return ""
    try:
        if pin(n["path"])["sha256"] != n["sha256"]:
            return "o programa de entrega mudou: revê-o e repete install --notify"
        r = subprocess.run([n["path"]], input=json.dumps({"version": 1, "events": events}, ensure_ascii=False).encode(), cwd="/", timeout=30,
                           env={"HOME": os.environ["HOME"], "PATH": CHILD_PATH, "LANG": "C.UTF-8"}, capture_output=True, check=False)
        return f"exit_{r.returncode}" if r.returncode else ""
    except (Refused, OSError, subprocess.TimeoutExpired) as e:
        return str(e) if isinstance(e, Refused) else type(e).__name__


def changing(lay):
    """Verdadeiro durante um install, stop ou restart. Larga logo o bloqueio para não os fazer recusar."""
    try:
        fd = os.open(lay.prefix / ".lock", os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def monitor(lay, sup, test=False):
    """Uma passagem: observa, compara com a anterior, guarda as mudanças e entrega-as.

    Um problema do serviço só abre à segunda passagem seguida. Um reinício rápido fica como facto,
    não como alerta aberto. Cada mudança é guardada antes de ser entregue e repetida até ser aceite.
    """
    config = load_config(lay)
    fd = os.open(lay.dir / ".monitor.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("outra passagem está em curso")
        last = soft_json(lay.watch)
        if changing(lay) and not test:
            return {"skipped": "alteração em curso", "open": last.get("open") or {}}
        now, before, events = now_iso(), last.get("open") or {}, []
        if test:
            h, coverage, current = {"state": last.get("state")}, last.get("coverage"), before
            events.append({"change": "test", "at": now, "code": "test", "severity": "info", "message": "ensaio de entrega, sem ação"})
        else:
            h, found, facts, coverage = observe(lay, sup, last)
            current = {}
            events += [{"change": "event", "at": now, **f} for f in facts]
            for key, alert in found.items():
                old = before.get(key, {})
                passes = old.get("passes", 0) + 1
                current[key] = {**alert, "since": old.get("since", now), "passes": passes, "announced": old.get("announced", False)}
                if not current[key]["announced"] and (alert.get("now") or passes >= 2):
                    current[key]["announced"] = True
                    events.append({"change": "opened", "at": now, "id": key, **{k: alert[k] for k in ("code", "severity", "message")}})
            for key, old in before.items():
                # Sem ler a CLI não se sabe se o que ela mostrava acabou.
                if key not in found and key.startswith("cli:") and coverage != "service+cli":
                    current[key] = old
                elif key not in found and old.get("announced"):
                    events.append({"change": "resolved", "at": now, "id": key, **{k: old[k] for k in ("code", "severity", "message")}})
        pending = ((last.get("pending") or []) + events)[-MAX_PENDING:]
        out = {"version": 1, "checkedAt": last.get("checkedAt") if test else now, "state": h["state"], "epoch": h.get("epoch") or last.get("epoch"),
               "coverage": coverage, "open": current, "pending": pending, "delivery": ""}
        write_json(lay.watch, out)
        if events:
            if lay.alerts.exists() and lay.alerts.stat().st_size > MAX_LOG:
                os.replace(lay.alerts, lay.alerts.with_suffix(".jsonl.1"))
            log = os.open(lay.alerts, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(log, "w") as f:
                f.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        if pending:
            out["delivery"] = deliver(config, pending)
            if not out["delivery"]:
                out["pending"] = []
            write_json(lay.watch, out)
        return out | {"events": events}
    finally:
        os.close(fd)


def busy(lay):
    """Trabalho que uma paragem agora deixaria incerto."""
    try:
        view, version = policy_view(lay), active_version(lay)
    except (Refused, OSError):
        return []
    if view["remote"]:
        return []  # o ciclo corre na autoridade
    run = soft_json(lay.run)
    if not alive(run.get("child")):
        return []
    found = []
    data, why = fleet_json(lay, version, "status")
    holder, _ = fleet_json(lay, version, "daemon", "status")
    if not isinstance(data, dict) or not isinstance(holder, dict):
        found.append(f"não consegui confirmar as operações em curso ({why})")
    else:
        for name in [k for k, v in (data.get("operations") or {}).items() if v == "running"]:
            op, _ = fleet_json(lay, version, "operation", "get", name)
            # De um titular perdido só resta esperar pela reserva. Parar não muda nada.
            if not isinstance(op, dict) or op.get("epoch") == holder.get("epoch"):
                found.append(f"operação em curso: {name}")
    if replica_state(lay, version, view).get("protection") == "replacing":
        found.append("reposição da reserva em curso")
    since = parse_time(run.get("since", "")) or 0
    machines = soft_json(lay.renewals).get("machines")
    for name, rec in (machines.items() if isinstance(machines, dict) else ()):
        at = parse_time(rec.get("checkedAt", "")) if isinstance(rec, dict) else None
        if at and rec.get("reason") == "renewal_in_flight" and at >= since and time.time() - at < 360:
            found.append(f"renovação em curso: {name}")
    return found


# ---------------------------------------------------------------- instalação reversível

@contextlib.contextmanager
def locked(lay):
    """O mesmo bloqueio de fleet_install.py: nunca as duas alterações ao mesmo tempo."""
    fd = os.open(lay.prefix / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("outra instalação está em curso")
        yield
    finally:
        os.close(fd)


def pick_python(choice):
    for p in [choice] if choice else ["/usr/bin/python3", sys.executable]:
        if p and SAFE_PATH.match(p) and call(p, "-I", "-B", "-c", "import sys, fcntl, plistlib; sys.exit(sys.version_info < (3, 9))").returncode == 0:
            return p
    raise Refused("falta um Python 3.9 ou posterior num caminho simples")


def snapshot(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        raise Refused(f"{path} não é um ficheiro do utilizador")
    return {"data": base64.b64encode(Path(path).read_bytes()).decode(), "mode": stat.S_IMODE(st.st_mode)}


def plan_install(lay, sup, config, python, start):
    plan = {"action": "install", "files": [], "warnings": [], "blockers": [], "start": start}
    block = plan["blockers"].append
    try:
        mode, version, view = check(lay, config)
        plan.update({"mode": mode, "version": version["version"], "failoverSeconds": view["failover"]})
        _, why = fleet_json(lay, version, "daemon", "status")
        if why:
            block(f"fleet daemon status: {why}")
    except (Refused, OSError) as e:
        block(str(e))
    if (lay.prefix / "service.hold").exists():
        block("instalação do Fleet em curso (service.hold)")
    if os.path.lexists(sup.old):
        block(f"{sup.old} já define um gestor: para-o e retira-o antes")
    if start:
        plan["inspect"] = sup.hint
        why = sup.problem(lay)
        if why:
            block(why)
    journal = read_json(lay.journal, "journal.json do serviço")
    if journal and journal["status"] != "installed":
        block("instalação anterior por concluir: usa rollback --apply")
    base = [pick_python(python), "-I", "-B", str(lay.runner)]
    units = {sup.file: sup.unit(lay, [*base, "run", "--prefix", str(lay.prefix)], bool(config.get("idle")))}
    if config.get("monitor"):
        units |= sup.monitor_units(lay, [*base, "monitor", "--prefix", str(lay.prefix)])
    files = {
        str(lay.runner): (Path(__file__).read_bytes(), 0o500),
        str(lay.config): ((json.dumps(config, indent=1, sort_keys=True) + "\n").encode(), 0o600),
        **{str(p): (data, 0o600) for p, data in units.items()},
    }
    known = (journal or {}).get("files", {})
    changed = {}
    for path, (data, mode) in files.items():
        prev = snapshot(path)
        have = digest(base64.b64decode(prev["data"])) if prev else None
        if prev and path not in known:
            block(f"{path} já existe e não foi criado por este programa")
        elif prev and have != known[path]["sha256"] and have != digest(data):
            block(f"{path} foi alterado depois da instalação")
        if have != digest(data):
            changed[path] = prev
            plan["files"].append(path)
    # Um ficheiro da configuração anterior que esta já não usa.
    plan["remove"] = sorted(p for p in known if p not in files)
    if journal:
        plan["action"] = "update" if changed or plan["remove"] else "none"
    if not plan["blockers"]:
        plan["warnings"] += sup.warnings()
    return plan, files, journal


def digests(journal, path):
    """O conteúdo escrito e o anterior, para uma instalação interrompida a meio."""
    prev = journal["previous"].get(path)
    have = journal["files"].get(path)
    return ({have["sha256"]} if have else set()) | ({digest(base64.b64decode(prev["data"]))} if prev else set())


def restore(lay, sup, journal, force=False, accepted=None):
    """Repõe `previous`. Só toca em ficheiros que ainda são os deste programa."""
    previous = journal["previous"]
    for path in previous:
        cur = snapshot(path)
        if cur and not force and digest(base64.b64decode(cur["data"])) not in (accepted or {}).get(path, digests(journal, path)):
            raise Conflict(f"{path} foi alterado depois da instalação: revê-o ou usa --force")
    for path, prev in previous.items():
        if prev is None:
            Path(path).unlink(missing_ok=True)
        else:
            write(path, base64.b64decode(prev["data"]), prev["mode"])
    sup.forget()
    if any(previous.values()):
        files = {p: {"sha256": digest(base64.b64decode(v["data"]))} for p, v in previous.items() if v}
        write_json(lay.journal, {"version": 1, "status": "installed", "files": files, "previous": dict.fromkeys(files),
                                 "createdDirs": journal["createdDirs"], "wasLoaded": False})
        return True
    for p in (lay.run, lay.report, lay.suspended, lay.log, lay.log.with_suffix(".log.1"), lay.dir / ".run.lock", lay.watch, lay.alerts,
              lay.alerts.with_suffix(".jsonl.1"), lay.source, lay.source.with_name(lay.source.name + ".lock"), lay.dir / ".monitor.lock", lay.journal):
        p.unlink(missing_ok=True)
    for d in reversed(journal["createdDirs"]):
        with contextlib.suppress(OSError):  # uma pasta com outros ficheiros fica
            os.rmdir(d)
    return False


def await_health(lay, sup, seconds):
    end = time.monotonic() + seconds
    h, good = None, 0
    while time.monotonic() < end:
        h = health(lay, sup, installing=True)
        # Duas leituras seguidas: um arranque que cai logo não conta.
        good = good + 1 if h["state"] in ("holding", "waiting") else 0
        if good >= 2:
            return h
        run = soft_json(lay.run)
        last = (run.get("lastExit") or {}).get("reason", "")
        if alive(run.get("runner")) and (run.get("state") in ("blocked", "suspended") or last.startswith("invalid_policy")):
            break  # repetir não muda uma recusa de configuração
        time.sleep(1)
    raise Failed("o serviço não ficou saudável: " + "; ".join((h or {}).get("problems") or ["sem resposta"]))


def make_dirs(path):
    created = []
    p = Path(path)
    while not p.exists():
        created.insert(0, str(p))
        p = p.parent
    for d in created:
        os.mkdir(d, 0o700)
    return created


@contextlib.contextmanager
def guard_turns(lay):
    """Keep clients in the manager's cgroup alive during planned changes."""
    root = lay.home / ".local/state/fleet/openai"
    with contextlib.ExitStack() as stack:
        try:
            fd = os.open(root / ".lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            if (root / "cli").exists():
                raise Refused("diário Codex incompleto")
        else:
            stack.callback(os.close, fd)
            try:
                # rollout.py can hold another shared lock. The adapter needs
                # an exclusive one before creating a client or supervisor.
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                for path in (root / "cli").glob("*"):
                    if path.suffix not in (".run", ".jsonl"):
                        continue
                    try:
                        log = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except FileNotFoundError:
                        continue
                    try:
                        fcntl.flock(log, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    finally:
                        os.close(log)
            except BlockingIOError:
                raise Refused("turno Codex em curso. Espera pelo fim ou usa fleet job cancel-turn") from None
        yield


def install(lay, sup, config, python=None, start=True, force=False):
    plan, _, _ = plan_install(lay, sup, config, python, start)
    if plan["blockers"]:
        raise Refused("; ".join(plan["blockers"]))
    with locked(lay), guard_turns(lay):
        plan, files, journal = plan_install(lay, sup, config, python, start)
        if plan["blockers"]:
            raise Refused("; ".join(plan["blockers"]))
        was = sup.loaded() if journal else False
        if plan["action"] == "none":
            if start and not was:
                sup.activate()
                plan["health"] = await_health(lay, sup, plan["failoverSeconds"] + 60)
            return plan
        if was:
            refuse_busy(lay, force)
        created = (journal or {}).get("createdDirs", [])
        for d in (lay.dir, sup.file.parent):
            created = created + make_dirs(d)
        os.chmod(lay.dir, 0o700)
        entry = {"version": 1, "status": "pending", "createdDirs": created, "wasLoaded": was,
                 "files": {p: {"sha256": digest(d)} for p, (d, _) in files.items()},
                 "previous": {p: snapshot(p) for p in [*files, *plan["remove"]]}}
        write_json(lay.journal, entry)
        try:
            if plan["remove"]:
                sup.deactivate()  # também esquece no arranque a unidade que vai sair
            elif was:
                sup.stop()
            for p in plan["remove"]:
                Path(p).unlink(missing_ok=True)
            for p, (data, mode) in files.items():
                write(p, data, mode)
            if start:
                sup.activate()
                plan["health"] = await_health(lay, sup, plan["failoverSeconds"] + 60)
            entry["status"] = "installed"
            write_json(lay.journal, entry)
        except BaseException as e:
            try:
                if start or was:
                    sup.deactivate()
                if restore(lay, sup, entry) and was:
                    sup.activate()
            except (Failed, Conflict, OSError) as again:
                raise Failed(f"{e}. A reversão também falhou ({again}): usa rollback --apply") from e
            if isinstance(e, Failed):
                raise Failed(f"{e}. Repus o estado anterior") from e
            raise
        return plan


def refuse_busy(lay, force):
    if force:
        return
    # Uma sonda de saúde dura segundos. Só recusa se o trabalho persistir.
    end = time.monotonic() + QUIET_WAIT
    found = busy(lay)
    while found and time.monotonic() < end:
        time.sleep(0.5)
        found = busy(lay)
    if found:
        raise Refused("; ".join(found) + ". Espera ou usa --force, que pode deixar a operação incerta")


def withdraw(lay, sup, everything, apply, force):
    """rollback repõe a configuração anterior. uninstall retira tudo."""
    journal = read_json(lay.journal, "journal.json do serviço")
    if not journal:
        raise Refused("serviço por instalar")
    accepted = {p: digests(journal, p) for p in journal["files"]}
    if everything:
        journal = journal | {"previous": dict.fromkeys(journal["files"]), "wasLoaded": False}
    back = any(journal["previous"].values())
    plan = {"action": "rollback" if back else "uninstall", "blockers": [] if force else busy(lay),
            "files": [("repor " if v else "apagar ") + p for p, v in journal["previous"].items()],
            "warnings": ["a política, o inventário e o registo das renovações ficam intactos"]}
    if not apply:
        return plan
    plan["blockers"] = []  # voltam a ser avaliados com o bloqueio na mão
    with locked(lay), guard_turns(lay):
        if sup.loaded():
            refuse_busy(lay, force)
        if sup.file.exists():
            sup.deactivate()
        child = soft_json(lay.run).get("child")
        if alive(child):
            raise Failed(f"o gestor {child['pid']} continua vivo sem supervisão: termina-o com kill -TERM")
        if restore(lay, sup, journal, force, accepted) and journal["wasLoaded"]:
            sup.activate()
            view = policy_view(lay)
            plan["health"] = await_health(lay, sup, view["failover"] + 60)
    return plan


def control(lay, sup, action, force):
    if not soft_json(lay.journal):
        raise Refused("serviço por instalar")
    with locked(lay), (guard_turns(lay) if action in ("stop", "restart") else contextlib.nullcontext()):
        if action == "resume":
            lay.suspended.unlink(missing_ok=True)
            return
        if action in ("stop", "restart") and sup.loaded():
            refuse_busy(lay, force)
            sup.stop()
        if action in ("start", "restart"):
            why = sup.problem(lay)
            if why:
                raise Refused(why)
            sup.activate()


# ---------------------------------------------------------------- CLI

def show(value, as_json):
    if as_json:
        print(json.dumps(value, indent=1, ensure_ascii=False, sort_keys=True))
        return
    for key, v in value.items():
        if key == "health":
            print(f"saúde: {v['state']}")
        elif isinstance(v, list):
            for x in v:
                print(f"{ {'blockers': 'BLOQUEIO', 'problems': 'PROBLEMA', 'warnings': 'AVISO', 'files': 'ficheiro'}.get(key, key)}: {x}")
        elif v not in (None, {}, ""):
            print(f"{key}: {json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v}")


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(prog="fleet_service.py", description="Gestor Fleet persistente por utilizador.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, text in (("install", "planear ou instalar o serviço"), ("rollback", "repor a configuração anterior do serviço"),
                       ("uninstall", "retirar o serviço"), ("health", "observar a saúde"), ("start", "arrancar"),
                       ("stop", "parar até ao próximo arranque da máquina"), ("restart", "reiniciar, por exemplo depois de atualizar"),
                       ("resume", "retomar depois de uma suspensão"), ("monitor", "uma passagem de vigilância, usada pela unidade"),
                       ("run", "processo do serviço, usado pela unidade")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--prefix")
        if name in ("install", "rollback", "uninstall"):
            s.add_argument("--apply", action="store_true")
        if name in ("install", "rollback", "uninstall", "health", "monitor"):
            s.add_argument("--json", action="store_true")
        if name == "monitor":
            s.add_argument("--test", action="store_true", help="entregar um alerta de ensaio")
        if name in ("install", "rollback", "uninstall", "stop", "restart"):
            s.add_argument("--force", action="store_true", help="parar mesmo com trabalho em curso")
        if name == "install":
            s.add_argument("--mode", choices=("auto", "start", "watch"), default="auto")
            s.add_argument("--cpa-renew", metavar="NOMES", help="máquinas com renovação CPA autorizada")
            s.add_argument("--transport-home", metavar="PASTA", help="pasta com recovery.json")
            s.add_argument("--idle", action=argparse.BooleanOptionalAction, help="sem trabalho: recusa uma política que o autorize e limita os recursos")
            s.add_argument("--monitor", action=argparse.BooleanOptionalAction, help="vigilância de minuto a minuto, noutro processo")
            s.add_argument("--notify", metavar="PROGRAMA", help="entrega os alertas em JSON por stdin. Vazio retira-o")
            s.add_argument("--python", help="Python 3.9+ usado pela unidade")
            s.add_argument("--no-start", action="store_true", help="escrever sem ativar")
        if name == "health":
            s.add_argument("--vault", metavar="FICHEIRO", help="quorum.json do recetor de checkpoints deste computador")
    a = p.parse_args(argv)
    try:
        lay = Layout(a.prefix)
        if a.cmd == "run":
            return run_service(lay)
        sup = supervisor(lay)
        if a.cmd == "health":
            if a.vault and not os.path.isabs(a.vault):
                raise Refused("--vault tem de ser um caminho absoluto")
            h = health(lay, sup)
            if a.vault:
                vault_health(lay, a.vault, h)
            show(h, a.json)
            return {"holding": 0, "waiting": 0, "degraded": 3}.get(h["state"], 4)
        if a.cmd == "monitor":
            m = monitor(lay, sup, a.test)
            if a.json:
                show(m, True)
            else:
                for key in m["open"]:
                    print(f"ALERTA: {m['open'][key]['message']}")
                if m.get("delivery"):
                    print(f"por entregar: {m['delivery']}")
            return 3 if m["open"] or m.get("delivery") else 0
        if a.cmd == "install":
            config = chosen(lay, a)
            if a.apply:
                plan = install(lay, sup, config, a.python, not a.no_start, a.force)
            else:
                plan = plan_install(lay, sup, config, a.python, not a.no_start)[0]
        elif a.cmd in ("rollback", "uninstall"):
            plan = withdraw(lay, sup, a.cmd == "uninstall", a.apply, a.force)
        else:
            control(lay, sup, a.cmd, getattr(a, "force", False))
            return 0
        show(plan, a.json)
        return 3 if plan["blockers"] else 0
    except Refused as e:
        print(f"recusado: {e}", file=sys.stderr)
        return 2
    except Conflict as e:
        print(f"conflito: {e}", file=sys.stderr)
        return 4
    except Failed as e:
        print(f"falhou: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
