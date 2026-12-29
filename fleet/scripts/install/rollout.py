#!/usr/bin/env python3
"""Ativa uma versão do Fleet nesta máquina com a ponte de skills e o serviço, e desfaz tudo em conjunto.

Junta o instalador, o Agent Home, os plugins nativos do Claude e do Codex e o serviço persistente. Usa os
programas do próprio pacote candidato. Sem --apply só mostra o plano. No HOME da conta exige um ensaio
aprovado do mesmo par de versões. Ver docs/rollout.md. Só usa a biblioteca padrão.
"""

import argparse
import base64
import contextlib
import fcntl
import importlib.util
import json
import os
import plistlib
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PLUGIN = "fleet"
SKILL = re.compile(r"^((?:[^/]+/)*)skills/([^/]+)/SKILL\.md$")
HEALTHY = ("holding", "waiting")
JOURNAL_WAIT = 10  # um adaptador OpenAI só ocupa o diário por instantes, exceto durante um lançamento
TOOLS = ("fleet_install.py", "fleet_service.py")
# Os dois clientes copiam o plugin para uma cache própria. O Codex fixa ainda a pasta da versão, sem seguir `current`.
HARNESSES = {
    "claude": {"marketplace": ".claude-plugin/marketplace.json", "install": "install", "remove": "uninstall"},
    "codex": {"marketplace": ".agents/plugins/marketplace.json", "install": "add", "remove": "remove"},
}

spec = importlib.util.spec_from_file_location("fleet_install", HERE / "fleet_install.py")
fi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fi)
Refused, Conflict = fi.Refused, fi.Conflict


class Failed(Exception):
    """Um passo não deu o resultado exigido."""


def need(ok, why):
    if not ok:
        raise Failed(why)


def checkpoint(step):
    """Ponto de teste entre passos. O ensaio substitui-o para interromper o processo."""


def command(path):
    """Prefixo para correr um programa do pacote. O ensaio do serviço substitui-o pelo supervisor de laboratório."""
    return [sys.executable, "-IB", str(path)]


def call(argv, timeout=900, **options):
    env = {k: v for k, v in os.environ.items() if k != "CPA_POOL_KEY"}
    try:
        return subprocess.run([str(a) for a in argv], env=env, capture_output=True, text=True, timeout=timeout,
                              check=False, stdin=subprocess.DEVNULL, **options)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f"{Path(str(argv[0])).name}: {type(e).__name__}")


def said(result):
    return (result.stderr or result.stdout).strip()[-400:]


def parsed(text, what):
    try:
        return json.loads(text)
    except ValueError:
        raise Failed(f"{what}: resposta que não é JSON")


def load(path, default=None):
    try:
        return json.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        raise Refused(f"{path} ilegível")


# ---------------------------------------------------------------- skills do pacote

def skill_layout(names, read):
    """Onde o pacote guarda as skills e que clientes sabem instalá-las. None se não as tiver."""
    found = {}
    for name in names:
        m = SKILL.match(name)
        if m:
            found.setdefault(m[1], []).append(m[2])
    if not found:
        return None
    if len(found) != 1:
        raise Refused(f"o pacote tem {len(found)} pastas de skills: só pode ter uma")
    root, skills = found.popitem()
    harnesses = []
    for name, h in HARNESSES.items():
        if h["marketplace"] not in names:
            continue
        doc = json.loads(read(h["marketplace"]))
        ids = [p.get("name") for p in doc.get("plugins", []) if isinstance(p, dict)]
        if doc.get("name") != PLUGIN or ids != [PLUGIN]:
            raise Refused(f"{h['marketplace']} tem de declarar só o plugin {PLUGIN}")
        harnesses.append(name)
    return {"root": f"{root}skills", "skills": sorted(skills), "harnesses": harnesses}


def skills_digest(folder):
    """Resumo das skills de uma pasta, para comparar cópias. None se não existir."""
    folder = Path(folder)
    files = sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []
    return fi.framed([(str(p.relative_to(folder)), p.read_bytes()) for p in files], always=True) if files else None


# Nestes comandos a palavra seguinte identifica a ação. Em "inspect caixa"
# ou "route tests" é um argumento e não faz parte da assinatura.
COMMAND_GROUPS = {
    "adapter", "checkpoint", "continuity", "daemon", "doctor", "inference", "inventory", "job",
    "mesh", "operation", "pool", "profile", "provision", "replica", "transport", "warm",
}


def skill_commands(text):
    """Comandos e subcomandos mencionados nos exemplos de código da skill."""
    code = re.findall(r"```[^\n]*\n(.*?)```", text, re.S) + re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
    pattern = r"(?:^|[\s;&|(/])fleet[ \t]+([a-z][a-z0-9-]*)(?:[ \t]+([a-z][a-z0-9-]*))?"
    return sorted({f"{cmd} {sub}" if cmd in COMMAND_GROUPS and sub else cmd
                   for c in code for cmd, sub in re.findall(pattern, c)})


def cli_commands(help_text):
    words = set()
    for line in help_text.splitlines():
        for part in line.split(" | ") if line.startswith("fleet ") else []:
            m = re.match(r"(?:fleet )?([a-z][a-z0-9|-]*)(?:\s+([a-z][a-z0-9|-]*))?", part.strip())
            if not m:
                continue
            for cmd in m[1].split("|"):
                words.add(cmd)
                if cmd in COMMAND_GROUPS and m[2]:
                    words.update(f"{cmd} {sub}" for sub in m[2].split("|"))
    return words


# ---------------------------------------------------------------- máquina

class Machine:
    def __init__(self, prefix=None):
        self.lay = fi.Layout(prefix)
        self.home = self.lay.home
        self.dir = self.lay.prefix / "rollouts"
        self.agents = self.home / ".agents"
        self.service = self.lay.prefix / "service"
        self.own = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir) == str(self.home)

    def lock(self):
        return fi.Lock(SimpleNamespace(prefix=self.lay.prefix, lock=self.lay.prefix / ".rollout.lock"))

    def active(self):
        """Pasta da versão ativa, ou None."""
        current = fi.read_link(self.lay.current)
        return Path(current) if current else None

    def skills(self, root):
        """Skills de uma versão instalada."""
        if root is None:
            return None
        manifest = load(root / "manifest.json")
        if not manifest:
            raise Refused(f"{root.name} sem manifest.json")
        return skill_layout(manifest["files"], lambda n: (root / n).read_bytes())

    def journals(self):
        out = []
        for d in sorted(self.dir.iterdir()) if self.dir.is_dir() else []:
            j = load(d / "journal.json")
            if j:
                out.append(j)
        return out

    def last(self):
        """A última ativação por reverter."""
        left = [j for j in self.journals() if j["status"] != "reverted"]
        return left[-1] if left else None

    def save(self, journal):
        fi.atomic_write(self.dir / journal["id"] / "journal.json",
                        (json.dumps(journal, indent=2, sort_keys=True) + "\n").encode(), 0o600)

    def tool(self, tools, name, *args, ok=(0,)):
        r = call([*command(Path(tools) / name), *args, "--prefix", self.lay.prefix])
        need(r.returncode in ok, f"{name} {args[0]}: {said(r)}")
        return r

    def data(self, tools, name, *args, ok=(0,)):
        return parsed(self.tool(tools, name, *args, "--json", ok=ok).stdout, name)

    # ------------------------------------------------------------ Agent Home

    def bridge(self, layout):
        """Alterações para o Agent Home descobrir as skills da versão ativa. Não escreve."""
        config, plugin = self.agents / "config.json", self.agents / "capabilities/plugins" / PLUGIN
        if not config.is_file() or not plugin.parent.is_dir():
            raise Refused("sem Agent Home nesta conta: retira --agent-home")
        source = self.lay.current / layout["root"]
        spec = {"skills": {"source": "linked", "path": str(source.relative_to(self.home))}}
        manifest, link, steps = plugin / "agent-home.json", plugin / "skills", []
        if load(manifest) != spec:
            if os.path.lexists(manifest):
                raise Refused(f"{fi.public(manifest)} já declara outro plugin {PLUGIN}")
            steps.append({"path": str(manifest), "text": json.dumps(spec, indent=2) + "\n", "mode": 0o644})
        if fi.read_link(link) != str(source):
            if os.path.lexists(link):
                raise Refused(f"{fi.public(link)} aponta para outra origem")
            steps.append({"path": str(link), "link": str(source)})
        raw = config.read_text()
        text = declared(raw)
        if text != raw:
            steps.append({"path": str(config), "text": text, "mode": stat.S_IMODE(config.stat().st_mode)})
        return steps

    def agent_home(self):
        """O que o Agent Home responde sobre o plugin. None sem Agent Home ou sem declaração."""
        exe = self.agents / "bin/agent-home"
        if not exe.is_file() or not os.path.lexists(self.agents / "capabilities/plugins" / PLUGIN / "agent-home.json"):
            return None
        r = call([exe, "plugins", "show", PLUGIN], cwd=self.home, timeout=60)
        need(r.returncode == 0, f"agent-home plugins show: {said(r)}")
        return parsed(r.stdout, "agent-home").get(PLUGIN)

    # ------------------------------------------------------------ plugins nativos

    def harness(self, name):
        """Cópia que o cliente tem do plugin. None se não estiver instalado."""
        if name == "claude":
            base = self.home / ".claude"
            entries = (load(base / "plugins/installed_plugins.json", {}).get("plugins") or {}).get(f"{PLUGIN}@{PLUGIN}")
            if not entries:
                return None
            enabled = (load(base / "settings.json", {}).get("enabledPlugins") or {}).get(f"{PLUGIN}@{PLUGIN}", False)
            source = (load(base / "plugins/known_marketplaces.json", {}).get(PLUGIN) or {}).get("source") or {}
            return {"enabled": enabled is True, "copy": Path(entries[0]["installPath"]) / "skills", "source": source.get("path")}
        try:
            text = (self.home / ".codex/config.toml").read_text()
        except FileNotFoundError:
            return None
        body = toml_table(text, f'plugins."{PLUGIN}@{PLUGIN}"')
        if body is None:
            return None
        source = re.search(r'^source\s*=\s*"([^"]*)"', toml_table(text, f"marketplaces.{PLUGIN}") or "", re.M)
        copies = sorted((self.home / f".codex/plugins/cache/{PLUGIN}/{PLUGIN}").glob("*/skills"))
        return {"enabled": re.search(r"^enabled\s*=\s*true", body, re.M) is not None,
                "copy": copies[-1] if copies else None, "source": source[1] if source else None}

    def harness_do(self, name, *args):
        exe = shutil.which(name)
        need(exe, f"{name} não está no PATH")
        r = call([exe, "plugin", *args], cwd=self.home)
        need(r.returncode == 0, f"{name} plugin {' '.join(args[:2])}: {said(r)}")

    def harness_add(self, name):
        self.harness_do(name, "marketplace", "add", str(self.lay.current))
        self.harness_do(name, HARNESSES[name]["install"], f"{PLUGIN}@{PLUGIN}")

    def harness_remove(self, name):
        if self.harness(name):
            self.harness_do(name, HARNESSES[name]["remove"], f"{PLUGIN}@{PLUGIN}")
        # Uma instalação interrompida pode deixar só o marketplace.
        known = (PLUGIN in load(self.home / ".claude/plugins/known_marketplaces.json", {}) if name == "claude" else
                 toml_table(read_text(self.home / ".codex/config.toml"), f"marketplaces.{PLUGIN}") is not None)
        if known:
            self.harness_do(name, "marketplace", "remove", PLUGIN)

    # ------------------------------------------------------------ serviço

    def service_options(self):
        """Argumentos que repetem a configuração instalada, incluindo o Python da unidade."""
        c = load(self.service / "config.json")
        journal = load(self.service / "journal.json")
        if not c or not journal:
            raise Refused("serviço instalado sem configuração legível")
        python = None
        for f in map(Path, journal["files"]):
            if f.suffix == ".plist":
                python = plistlib.loads(f.read_bytes())["ProgramArguments"][0]
            elif f.suffix == ".service":
                m = re.search(r"^ExecStart=(\S+)", f.read_text(), re.M)
                python = m and m[1]
        if not python:
            raise Refused("não consegui ler o Python da unidade do serviço")
        out = ["--mode", c["mode"], "--python", python]
        if c.get("cpaRenew"):
            out += ["--cpa-renew", ",".join(c["cpaRenew"])]
        if c.get("transportHome"):
            out += ["--transport-home", c["transportHome"]]
        return out

    def service_health(self, tools):
        return self.data(tools, "fleet_service.py", "health", ok=(0, 3, 4))

    def service_wait(self, tools):
        manager = (fi.read_policy(self.lay)[0] or {}).get("manager") or {}
        seconds = manager.get("failoverSeconds")
        end, good, state = time.monotonic() + (seconds if isinstance(seconds, int) else 60) + 60, 0, None
        while time.monotonic() < end and good < 2:
            state = self.service_health(tools)
            good = good + 1 if state["state"] in HEALTHY else 0
            time.sleep(1)
        need(good >= 2, f"o serviço não ficou saudável: {'; '.join(state['problems'][:3]) or state['state']}")

    def service_digest(self):
        journal = load(self.service / "journal.json")
        return None if journal is None else fi.sha256_bytes(json.dumps(journal, sort_keys=True).encode())

    # ------------------------------------------------------------ turnos Codex

    def codex_states(self):
        """Pastas de estado do adaptador OpenAI. O gestor usa sempre a primeira."""
        out = [self.home / ".local/state/fleet/openai"]
        xdg = os.environ.get("XDG_STATE_HOME")
        if xdg and Path(xdg) / "fleet/openai" not in out:
            out.append(Path(xdg) / "fleet/openai")
        return out

    def codex_turns(self):
        """Bloqueios por turnos Codex cujo cliente ou supervisor está vivo.

        São processos destacados, mas ficam no cgroup do gestor, e o systemd mata-o inteiro ao parar o
        serviço. A prova é a do adaptador: `.jsonl` e `.run` ficam bloqueados enquanto eles vivem. Um
        turno pode continuar depois de a operação que o lançou ter terminado.
        """
        try:
            busy = {f.stem for state in self.codex_states() for kind in ("*.jsonl", "*.run")
                    for f in (state / "cli").glob(kind) if held(f)}
        except OSError as e:
            return [f"não consegui confirmar se há turnos Codex em curso ({type(e).__name__})"]
        return [f"{len(busy)} turno(s) Codex em curso: espera que terminem ou cancela-os com fleet job cancel-turn"] if busy else []

    @contextlib.contextmanager
    def without_codex(self):
        """Recusa com turnos em curso e impede novos enquanto o serviço para, com o bloqueio do diário do adaptador."""
        with contextlib.ExitStack() as stack:
            for state in self.codex_states():
                try:
                    fd = os.open(state / ".lock", os.O_RDWR | os.O_NOFOLLOW)
                except FileNotFoundError:
                    continue  # o adaptador nunca correu com este estado
                except OSError as e:
                    raise Refused(f"não consegui bloquear novos turnos Codex ({type(e).__name__})")
                stack.callback(os.close, fd)
                end = time.monotonic() + JOURNAL_WAIT
                # The service tool takes the same shared lock. Both exclude
                # the adapter, which starts a turn under an exclusive lock.
                while not locked(fd, fcntl.LOCK_SH):
                    if time.monotonic() >= end:
                        raise Refused("há um pedido Codex a ser lançado: repete quando terminar")
                    time.sleep(0.1)
            found = self.codex_turns()
            if found:
                raise Refused("; ".join(found))
            yield

    # ------------------------------------------------------------ caminho do agente

    def agent(self, expected=None):
        """O que um agente encontra: `fleet` pelo PATH numa shell, a skill e comandos que a CLI conhece."""
        active = self.active()
        need(active, "sem versão ativa")
        r = call(["/bin/sh", "-c", "command -v fleet && exec fleet profile show default --json"], cwd=self.home, timeout=60)
        need(r.returncode == 0, "o agente não consegue correr `fleet` pelo PATH")
        where, _, answer = r.stdout.partition("\n")
        need(os.path.realpath(where) == str(active / "bin/fleet"), f"o agente encontra {fi.public(where)}, que não é a versão ativa")
        shell = os.environ.get("SHELL", "")
        if os.path.isabs(shell) and os.access(shell, os.X_OK):
            # O Codex corre cada comando numa shell de login, que pode reordenar o PATH.
            r = call([shell, "-lc", "command -v fleet"], cwd=self.home, timeout=60)
            login = (r.stdout.strip().splitlines() or [""])[-1]
            need(os.path.realpath(login) == str(active / "bin/fleet"),
                 f"numa shell de login o agente encontra {fi.public(login) or 'nenhum fleet'}, que não é a versão ativa")
        profile = (parsed(answer, "fleet profile").get("data") or {}).get("digest")
        need(profile and (expected is None or profile == expected), "a CLI do agente devolve outro perfil")
        layout, out = self.skills(active), {"fleet": fi.public(where), "profile": profile, "skills": []}
        if layout:
            with tempfile.TemporaryDirectory(prefix="fleet-rollout-") as empty:
                r = subprocess.run([str(active / "bin/fleet"), "--help"], env={"HOME": empty, "PATH": "/usr/bin:/bin"},
                                   capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL)
            known = cli_commands(r.stdout + r.stderr)
            for name in layout["skills"]:
                text = (active / layout["root"] / name / "SKILL.md").read_text()
                missing = [c for c in skill_commands(text) if c not in known]
                need(not missing, f"a skill {name} usa comandos que esta CLI não tem: {', '.join(missing)}")
                out["skills"].append(f"{PLUGIN}:{name}")
        return out


def locked(fd, kind):
    try:
        fcntl.flock(fd, kind | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def held(path):
    """Se um processo vivo tem o bloqueio exclusivo do ficheiro."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        return not locked(fd, fcntl.LOCK_SH)
    finally:
        os.close(fd)


def read_text(path):
    try:
        return Path(path).read_text()
    except FileNotFoundError:
        return ""


def toml_table(text, name):
    """Corpo de uma tabela simples do config.toml do Codex. O Python 3.9 não lê TOML."""
    m = re.search(rf"^\[{re.escape(name)}\][ \t]*\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
    return m[1] if m else None


def declared(raw):
    """Acrescenta o plugin à seleção global sem reformatar o config.json."""
    data = json.loads(raw)
    selected = (data.get("capabilities") or {}).get("plugins")
    if not isinstance(selected, list):
        raise Refused("config.json do Agent Home sem capabilities.plugins")
    if PLUGIN in selected:
        return raw
    selected.append(PLUGIN)
    for m in re.finditer(r'"plugins"\s*:\s*\[([^\[\]]*)\]', raw):
        body = m[1].rstrip()
        text = raw[:m.start(1)] + body + (", " if body.strip() else "") + json.dumps(PLUGIN) + raw[m.start(1) + len(body):]
        try:
            if json.loads(text) == data:
                return text
        except ValueError:
            continue
    raise Refused(f"não consegui acrescentar {PLUGIN} ao config.json do Agent Home: declara-o à mão")


# ---------------------------------------------------------------- ativação

def unpack_tools(blobs, folder):
    for name in TOOLS:
        data = blobs.get(f"libexec/{name}")
        if data is None:
            raise Refused(f"o pacote não inclui libexec/{name}")
        fi.atomic_write(Path(folder) / name, data, 0o500)
    return Path(folder)


def rehearsed(m, path, manifest, sha):
    """Confirma que o ensaio aprovado é deste par de versões e deste sistema."""
    if path is None:
        return ["falta --rehearsal: ensaia este par de versões com `rehearse` antes de ativar na conta"]
    r = load(path)
    if not isinstance(r, dict) or r.get("kind") != "fleet-rollout-rehearsal" or r.get("ok") is not True:
        return ["o ensaio indicado não está aprovado"]
    active = m.active()
    known = m.lay.load_state()["versions"].get(active.name, {}).get("bundle") if active else None
    out = []
    if (r.get("to") or {}).get("bundleSha256") != sha or r.get("target") != f"{manifest['os']}-{manifest['arch']}":
        out.append("o ensaio é de outro pacote ou de outro sistema")
    if (r.get("from") or {}).get("bundleSha256") != known:
        out.append("o ensaio partiu de outra versão, diferente da que está ativa")
    return out


def prepare(m, bundle, sha, options, tools):
    """Valida tudo sem escrever no HOME."""
    manifest, blobs = fi.read_bundle(bundle, sha)
    unpack_tools(blobs, tools)
    layout = skill_layout(blobs, blobs.__getitem__)
    active = m.active()
    plan = {"action": "activate", "from": active.name if active else None, "to": fi.version_name(manifest), "bundleSha256": sha,
            "skills": layout and layout["skills"], "steps": [], "blockers": [], "warnings": []}
    block, warn = plan["blockers"].append, plan["warnings"].append
    last = m.last()
    if last and last["status"] != "active":
        block(f"ativação {last['id']} por concluir: usa rollback --apply")
    if m.own:
        plan["blockers"] += rehearsed(m, options.rehearsal, manifest, sha)
    install = m.data(tools, "fleet_install.py", "install", str(Path(bundle).resolve()), "--sha256", sha, "--launcher", "--pin-policy", ok=(0, 3))
    plan["blockers"] += install["blockers"]
    plan["warnings"] += install["warnings"]
    plan["steps"] += [f"{s['kind']} {fi.public(s['path'])}" for s in install["steps"]]
    before = m.data(tools, "fleet_install.py", "snapshot", ok=(0, 5))
    plan["blockers"] += before["problems"]
    live = before["engine"]["live"]
    states = [r["status"] for k in ("operations", "jobs") for r in live[k].values()] if live else []
    if any(s in ("queued", "running") for s in states):
        block("há operações ou trabalhos em curso: espera que terminem")
    if "uncertain" in states:
        warn(f"{states.count('uncertain')} registo(s) com resultado incerto: a ativação não os altera")
    plan["blockers"] += m.codex_turns()
    want = {"bridge": [], "harness": {}, "service": None}
    if options.agent_home:
        if layout is None:
            block("o pacote não inclui skills: retira --agent-home")
        else:
            try:
                want["bridge"] = m.bridge(layout)
                plan["steps"] += [f"ponte {fi.public(s['path'])}" for s in want["bridge"]]
            except Refused as e:
                block(str(e))
    for name in HARNESSES:
        have = m.harness(name)
        if have and not have["enabled"]:
            warn(f"plugin {PLUGIN} desativado no {name}: fica como está")
        elif have or name in options.harness:
            if not layout or name not in layout["harnesses"]:
                block(f"o pacote não tem o plugin {PLUGIN} para o {name}")
            elif not shutil.which(name):
                block(f"{name} não está no PATH")
            else:
                want["harness"][name] = bool(have)
                plan["steps"].append(f"plugin {name} ({'renovar' if have else 'instalar'})")
    if load(m.service / "journal.json"):
        health = m.service_health(tools)
        loaded = bool(health.get("loaded"))
        want["service"] = {"existed": True, "loaded": loaded, "options": m.service_options()}
        plan["steps"].append("serviço (atualizar e reiniciar)" if loaded else "serviço (atualizar, continua parado)")
        if loaded and health["state"] not in HEALTHY:
            block(f"o serviço não está saudável ({health['state']}): resolve-o antes de atualizar")
    elif options.service:
        want["service"] = {"existed": False, "loaded": False, "options": ["--mode", "auto"]}
        plan["steps"].append("serviço (instalar e arrancar)")
        if not (fi.read_policy(m.lay)[0] or {}).get("manager"):
            block("a política privada não define `manager`, exigido pelo serviço")
    return plan, want, before, layout


def write_bridge(m, journal, steps):
    for s in steps:
        path, dirs = Path(s["path"]), []
        fi.make_dir(path.parent, dirs)
        for d in dirs:
            os.chmod(d, 0o755)  # o Agent Home é um clone Git partilhado entre harnesses
        old = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        entry = {"path": str(path), "dirs": dirs, "link": s.get("link"),
                 "after": None if "link" in s else fi.sha256_bytes(s["text"].encode()),
                 "before": None if old is None else base64.b64encode(old).decode(), "mode": s.get("mode")}
        journal["bridge"].append(entry)
        m.save(journal)
        if "link" in s:
            fi.atomic_link(path, s["link"])
        else:
            fi.atomic_write(path, s["text"].encode(), s["mode"])
        checkpoint("bridge")


def bridge_blockers(journal):
    out = []
    for e in journal["bridge"]:
        path = Path(e["path"])
        if e["link"]:
            ok = not os.path.lexists(path) or (path.is_symlink() and os.readlink(path) == e["link"])
        else:
            now = fi.sha256_file(path) if path.is_file() and not path.is_symlink() else None
            before = None if e["before"] is None else fi.sha256_bytes(base64.b64decode(e["before"]))
            ok = now in (e["after"], before)
        if not ok:
            out.append(f"{fi.public(path)} mudou depois da ativação")
    return out


def undo_bridge(m, journal):
    for e in reversed(journal["bridge"]):
        path = Path(e["path"])
        if e["before"] is not None:
            fi.atomic_write(path, base64.b64decode(e["before"]), e["mode"])
        elif os.path.lexists(path):
            path.unlink()
        for d in reversed(e["dirs"]):
            try:
                os.rmdir(d)
            except OSError:
                pass
    journal["bridge"] = []
    m.save(journal)


def check_active(m, tools, want, layout, before):
    """Só declara a versão ativa se a instalação, os dados, a ponte e o serviço concordarem."""
    state = m.data(tools, "fleet_install.py", "verify", ok=(0, 5))
    need(not state["problems"], "; ".join(state["problems"][:3]))
    seen = m.agent(state.get("profile"))
    kept = fi.preserved(before, m.data(tools, "fleet_install.py", "snapshot", ok=(0, 5)))
    need(not kept["problems"], "; ".join(kept["problems"][:3]))
    source = skills_digest(m.active() / layout["root"]) if layout else None
    if want["bridge"]:
        answer = m.agent_home()
        if answer is not None:
            need(answer.get("available") and set(answer["skills"]) == set(seen["skills"]) and answer.get("scope"),
                 "o Agent Home não mostra as skills desta versão")
    for name in want["harness"]:
        have = m.harness(name)
        need(have and have["copy"] and skills_digest(have["copy"]) == source, f"o {name} ficou com outra versão das skills")
    return seen, kept["warnings"]


def activate(m, bundle, sha, options):
    with tempfile.TemporaryDirectory(prefix="fleet-rollout-") as tmp:
        plan = prepare(m, bundle, sha, options, tmp)[0]
        if not options.apply or plan["blockers"]:
            return plan
    with m.lock(), tempfile.TemporaryDirectory(prefix="fleet-rollout-") as tmp:
        plan, want, before, layout = prepare(m, bundle, sha, options, tmp)
        if plan["blockers"]:
            return plan
        if not plan["steps"]:
            return plan
        number = max([int(j["id"].split("-")[0]) for j in m.journals()], default=0) + 1
        journal = {"format": 1, "id": f"{number:04d}-{fi.new_tx_id()}", "status": "running", "from": plan["from"], "to": plan["to"],
                   "stack": m.lay.load_state()["stack"], "bridge": [], "harness": want["harness"], "service": want["service"], "started": []}
        folder = m.dir / journal["id"]
        fi.make_dir(folder / "tools")
        tools = folder / "tools"
        for name in TOOLS:
            fi.atomic_write(tools / name, (Path(tmp) / name).read_bytes(), 0o500)
        fi.atomic_write(folder / "before.json", json.dumps(before).encode(), 0o600)
        m.save(journal)

        def begin(step):
            journal["started"].append(step)
            m.save(journal)

        try:
            begin("install")
            m.data(tools, "fleet_install.py", "install", str(Path(bundle).resolve()), "--sha256", sha, "--launcher", "--pin-policy", "--apply")
            checkpoint("install")
            begin("bridge")
            write_bridge(m, journal, want["bridge"])
            begin("harness")
            for name in want["harness"]:
                m.harness_remove(name)
                m.harness_add(name)
                checkpoint("harness")
            if want["service"]:
                s = want["service"]
                s["digest"] = m.service_digest()
                with m.without_codex():  # um turno pode ter começado depois do plano
                    begin("service")
                    start = s["loaded"] or not s["existed"]
                    done = m.data(tools, "fleet_service.py", "install", *s["options"], *([] if start else ["--no-start"]), "--apply")
                    s["changed"] = done["action"] != "none"
                    s["digest"] = m.service_digest()
                    m.save(journal)
                    restart = not s["changed"] and s["loaded"]
                    if restart:
                        m.tool(tools, "fleet_service.py", "restart")
                if restart:
                    m.service_wait(tools)
                checkpoint("service")
            plan["agent"], more = check_active(m, tools, want, layout, before)
            plan["warnings"] += more
            journal["status"] = "active"
            m.save(journal)
        except BaseException as e:
            if isinstance(e, (Failed, Refused, Conflict, OSError, ValueError, KeyError)):
                try:
                    undo(m, journal)
                except (Failed, Refused, Conflict, OSError) as again:
                    raise Failed(f"{e}. A reversão parou ({again}): corrige e usa rollback --apply")
                raise Failed(f"{e}. Repus a versão anterior")
            raise
        plan["id"] = journal["id"]
        return plan


# ---------------------------------------------------------------- reversão

def own_transactions(m, journal):
    """Transações do instalador criadas por esta ativação."""
    stack = m.lay.load_state()["stack"]
    if stack[:len(journal["stack"])] != journal["stack"]:
        # Uma transação anterior já saiu da pilha: nada aqui é desta ativação.
        raise Refused("o instalador reverteu versões anteriores a esta ativação: usa fleet_install.py")
    return stack[len(journal["stack"]):]


def plan_undo(m, journal):
    tools = m.dir / journal["id"] / "tools"
    out = {"action": "rollback", "id": journal["id"], "from": journal["to"], "to": journal["from"], "steps": [],
           "blockers": bridge_blockers(journal), "warnings": []}
    mine = own_transactions(m, journal)
    if len(mine) > 1:
        out["blockers"].append("há instalações posteriores a esta ativação: reverte-as primeiro com fleet_install.py")
    elif mine:
        install = m.data(tools, "fleet_install.py", "rollback", ok=(0, 3))
        # O registo pode ter o instalador de um pacote anterior a estas recusas.
        out["blockers"] += dict.fromkeys(install["blockers"] + fi.plan_rollback(m.lay)[0]["blockers"])
        out["steps"] += [f"{s['kind']} {fi.public(s['path'])}" for s in install["steps"]]
    out["steps"] += [f"ponte {fi.public(e['path'])}" for e in journal["bridge"]]
    out["steps"] += [f"plugin {name}" for name in journal["harness"] if "harness" in journal["started"]]
    s = journal["service"]
    if s and "service" in journal["started"]:
        out["steps"].append("serviço (repor)" if s["existed"] else "serviço (retirar)")
        if journal["status"] == "active" and m.service_digest() != s["digest"]:
            out["blockers"].append("o serviço foi reinstalado depois desta ativação: reverte-o primeiro com fleet_service.py")
    elif not s and m.service_digest():
        # Um serviço que já existisse teria ficado no registo. Trocar a versão deixaria este a correr outra.
        out["blockers"].append("há um serviço instalado depois desta ativação: retira-o primeiro com fleet_service.py uninstall")
    # Numa ativação interrompida sem um serviço por parar, reverter não mata nenhum processo.
    if journal["status"] == "active" or s and "service" in journal["started"] and not s.get("stopped"):
        out["blockers"] += m.codex_turns()
    return out, mine


def undo(m, journal):
    """Para o serviço, repõe a ponte e a versão e só depois volta a arrancar. Pode repetir-se após uma interrupção."""
    plan, mine = plan_undo(m, journal)
    if plan["blockers"]:
        raise Refused("; ".join(plan["blockers"]))
    tools = m.dir / journal["id"] / "tools"
    s = journal["service"] if "service" in journal["started"] else None
    if s and not s.get("stopped"):
        with m.without_codex():
            if not s["existed"]:
                if m.service_digest():
                    m.data(tools, "fleet_service.py", "uninstall", "--apply")
            else:
                m.tool(tools, "fleet_service.py", "stop")
        s["stopped"] = True
    if journal["status"] == "active":
        # A referência é o estado de agora: a política e o inventário podem ter mudado de forma legítima desde a ativação.
        fi.atomic_write(tools.parent / "before.json", json.dumps(m.data(tools, "fleet_install.py", "snapshot", ok=(0, 5))).encode(), 0o600)
    journal["status"] = "reverting"
    m.save(journal)
    checkpoint("undo-service")
    harnesses = journal["harness"] if "harness" in journal["started"] else {}
    for name in harnesses:
        m.harness_remove(name)
    undo_bridge(m, journal)
    if mine:
        m.data(tools, "fleet_install.py", "rollback", "--apply")
    checkpoint("undo-install")
    old = m.skills(m.active())
    for name, had in harnesses.items():
        if had and old and name in old["harnesses"]:
            m.harness_add(name)
        elif had:
            plan["warnings"].append(f"{name}: a versão reposta não tem o plugin {PLUGIN}, por isso ficou retirado")
    if s and s["existed"]:
        # `changed` falta se o processo morreu a meio: o diário do serviço diz se há algo a repor.
        service = load(m.service / "journal.json") or {}
        if s.get("changed", service.get("status") != "installed" or m.service_digest() != s["digest"]) and any(service.get("previous", {}).values()):
            m.data(tools, "fleet_service.py", "rollback", "--apply")
        if s["loaded"]:
            m.tool(tools, "fleet_service.py", "start")
            m.service_wait(tools)
    active = m.active()
    if (active.name if active else None) != journal["from"]:
        raise Failed("a versão ativa não é a anterior")
    if active:
        state = m.data(tools, "fleet_install.py", "verify", ok=(0, 5))
        need(not state["problems"], "; ".join(state["problems"][:3]))
    kept = fi.preserved(load(m.dir / journal["id"] / "before.json"), m.data(tools, "fleet_install.py", "snapshot", ok=(0, 5)))
    need(not kept["problems"], "; ".join(kept["problems"][:3]))
    plan["warnings"] += kept["warnings"]
    journal["status"] = "reverted"
    m.save(journal)
    return plan


def rollback(m, apply):
    journal = m.last()
    if not journal:
        raise Refused("não há ativações para reverter")
    if not apply:
        return plan_undo(m, journal)[0]
    with m.lock():
        return undo(m, m.last())


# ---------------------------------------------------------------- diagnóstico

def diagnose(m, release=None, path=None):
    """Compara o que cada componente está a usar com a versão ativa. Não altera nada."""
    found = []

    def add(part, detail, action, level="problem"):
        found.append({"part": part, "level": level, "detail": fi.public(detail), "action": action})

    def guarded(part, fn):
        try:
            fn()
        except (Refused, Failed, OSError, ValueError, KeyError, TypeError) as e:
            add(part, str(e) if isinstance(e, (Refused, Failed)) else f"ilegível ({type(e).__name__})", "corrige o ficheiro indicado")

    state = fi.verify(m.lay, None, release)
    out = {"format": 1, "kind": "fleet-diagnosis", "version": state.get("version"), "bundleSha256": state.get("bundleSha256"), "found": found}
    for p in state["problems"]:
        add("instalação", p, "corre fleet_install.py verify e reverte ou reinstala")
    active = m.active()
    if active is None or not (active / "manifest.json").is_file():
        return out
    cli = str(m.lay.current / "bin/fleet")

    def install():
        if state.get("launcher") != cli:
            add("lançador", f"{m.lay.launcher} não aponta para a versão ativa", "repete a ativação ou corrige a ligação")
        for p in state.get("running") or []:
            if p["version"] != active.name:
                add("processo", f"o processo {p['pid']} ainda usa {p['version']}", "reinicia o serviço ou termina o trabalho")
        if state.get("running") is None:
            add("processo", "não consegui listar os processos do Fleet", "confirma à mão", "warning")
        for w in state["warnings"]:
            if "service.tripped" in w or "ilegível" in w:
                add("instalação", w, "vê docs/install.md", "warning")

    def on_path():
        seen = []
        for d in (path if path is not None else os.environ.get("PATH", "")).split(os.pathsep):
            f = Path(d or ".") / "fleet"
            if os.access(f, os.X_OK) and f.is_file() and str(f) not in seen:
                seen.append(str(f))
        if not seen:
            add("PATH", "nenhum `fleet` no PATH", "acrescenta ~/.local/bin ao PATH dos agentes")
        for i, f in enumerate(seen):
            real = Path(os.path.realpath(f))
            if real == active / "bin/fleet":
                continue
            which = real.relative_to(m.lay.versions).parts[0] if fi.is_inside(real, m.lay.versions) else f"cópia {fi.sha256_file(real)[:12]}"
            if i == 0:
                add("PATH", f"{f} é usado antes da versão ativa ({which})", "retira-o ou põe ~/.local/bin primeiro")
            else:
                add("PATH", f"{f} é outra cópia, escondida pela ativa ({which})", "retira-a se já não for usada", "warning")

    def policy():
        node = fi.read_policy(m.lay)[0]
        versions = {}
        for p in fi.policy_refs(node, m.lay.versions) if node else []:
            name = Path(p).relative_to(m.lay.versions).parts[0]
            versions[name] = versions.get(name, 0) + 1
        for name, n in sorted(versions.items()):
            if name != active.name:
                add("política", f"{n} adaptador(es) fixados em {name}", "atualiza com --pin-policy numa ativação revista")

    def agent_home_env():
        values = {"ambiente": os.environ.get("AGENT_HOME_FLEET_CLI")}
        text = m.lay.bridge.read_text() if m.lay.bridge.is_file() else ""
        line = re.search(r"^AGENT_HOME_FLEET_CLI='([^']*)'", text, re.M)
        values[fi.public(m.lay.bridge)] = line[1] if line else None
        for where, value in values.items():
            if value and value != cli:
                add("Agent Home", f"AGENT_HOME_FLEET_CLI em {where} aponta para {value}", f"usa {fi.public(cli)}")

    def skills():
        layout = m.skills(active)
        source = skills_digest(active / layout["root"]) if layout else None
        plugin = m.agents / "capabilities/plugins" / PLUGIN
        if not layout:
            add("skills", "a versão ativa não inclui skills", "os agentes só têm a CLI", "warning")
        if os.path.lexists(plugin):
            link = fi.read_link(plugin / "skills") if os.path.islink(plugin / "skills") else None
            if not layout:
                add("Agent Home", f"declara o plugin {PLUGIN}, que a versão ativa não tem", "reverte a ponte ou ativa uma versão com skills")
            elif link != str(m.lay.current / layout["root"]):
                add("Agent Home", f"as skills vêm de {link or 'uma cópia local'}", "confirma a origem linked do catálogo publicado e aplica a revisão do Agent Home")
            else:
                answer = m.agent_home()
                if answer is not None and not answer.get("scope"):
                    add("Agent Home", f"plugin {PLUGIN} declarado mas fora da seleção", "confirma a seleção global no catálogo publicado do Agent Home")
        elif layout and m.agents.is_dir():
            add("Agent Home", f"plugin {PLUGIN} por declarar", "aplica o catálogo publicado do Agent Home segundo docs/rollout.md#agent-home", "warning")
        for name in HARNESSES:
            have = m.harness(name)
            if not have:
                if layout and name in layout["harnesses"] and shutil.which(name):
                    add(name, f"plugin {PLUGIN} por instalar", "depois do catálogo do Agent Home, consulta o plano de scripts/install/clients.py install", "warning")
                continue
            if not have["enabled"]:
                add(name, f"plugin {PLUGIN} desativado", "ativa-o no cliente se o quiseres usar", "warning")
            if not source or not have["copy"] or skills_digest(have["copy"]) != source:
                add(name, "a cópia das skills é de outra versão", "repete a ativação e abre uma sessão nova")
            if have["source"] and os.path.realpath(have["source"]) != str(active):
                add(name, f"o marketplace aponta para {have['source']}", "repete a ativação")

    def service():
        journal = load(m.service / "journal.json")
        if not journal:
            return
        own, packaged = m.service / "fleet_service.py", active / "libexec/fleet_service.py"
        if packaged.is_file() and fi.file_state(own) != fi.sha256_file(packaged):
            add("serviço", "o supervisor instalado é de outra versão", "atualiza-o com uma ativação ou com fleet_service.py install")
        health = m.service_health(own.parent)
        if health.get("running") and health["running"] != state.get("version"):
            add("serviço", f"o gestor corre {health['running']}", "usa fleet_service.py restart")
        for p in health["problems"]:
            add("serviço", p, "vê fleet_service.py health")

    def pending():
        last = m.last()
        if last and last["status"] != "active":
            add("ativação", f"{last['id']} por concluir", "usa rollback --apply")

    for part, fn in (("instalação", install), ("PATH", on_path), ("política", policy), ("Agent Home", agent_home_env), ("skills", skills),
                     ("serviço", service), ("ativação", pending)):
        guarded(part, fn)
    guarded("agente", lambda: out.update(agent=m.agent(state.get("profile"))))
    return out


# ---------------------------------------------------------------- ensaio

CRASH = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("rollout", sys.argv[1])
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
r.checkpoint = lambda step: os._exit(9) if step == sys.argv[2] else None
sys.exit(r.main(sys.argv[3:]))
"""


def full_tree(home, prefix):
    """Conteúdo, destino e permissões de tudo, exceto os registos das próprias transações."""
    out, skip = {}, {prefix / n for n in ("transactions", "rollouts", ".lock", ".rollout.lock")}
    for root, dirs, files in os.walk(home):
        dirs[:] = [d for d in dirs if Path(root, d) not in skip]
        for n in dirs + files:
            p = Path(root, n)
            if p in skip:
                continue
            st = os.lstat(p)
            kind = os.readlink(p) if p.is_symlink() else fi.sha256_file(p) if p.is_file() else "pasta"
            out[str(p.relative_to(home))] = (kind, stat.S_IMODE(st.st_mode))
    return out


def same(before, after):
    names = sorted(n for n in before.keys() | after.keys() if before.get(n) != after.get(n))
    need(not names, f"{len(names)} caminho(s) diferentes, a começar por {names[0] if names else ''}")


def rehearse(new, old=None):
    """Ativa e reverte num HOME descartável, com os programas dos pacotes. Não ensaia o serviço."""
    spec = importlib.util.spec_from_file_location("rehearse", HERE / "rehearse.py")
    base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base)
    steps = []
    report = {"format": 1, "kind": "fleet-rollout-rehearsal", "target": f"{new['manifest']['os']}-{new['manifest']['arch']}",
              "from": old and {"version": old["manifest"]["version"], "bundleSha256": old["sha"]},
              "to": {"version": new["manifest"]["version"], "bundleSha256": new["sha"]},
              "skills": bool(skill_layout(new["blobs"], new["blobs"].__getitem__)), "service": "por ensaiar", "ok": False, "steps": steps}
    if old:
        data = base.rehearse(old, new)
        steps += [dict(s, step=f"dados: {s['step']}") for s in data["steps"]]
        if not data["ok"]:
            return report
    with tempfile.TemporaryDirectory(prefix="fleet-rollout-") as d:
        lab = base.Lab(Path(os.path.realpath(d)), old or new, new)
        lab.env["PATH"] = f"{lab.home}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        me = [sys.executable, "-IB", Path(__file__).resolve()]
        flags = ["--agent-home"] if report["skills"] else []
        seen = {}

        def start():
            if old:
                base.seed(lab)
            root = lab.home / ".agents"
            (root / "capabilities/plugins").mkdir(parents=True)
            (root / "config.json").write_text('{\n  "capabilities": {"plugins": ["agent-home"]}\n}\n')
            for p in (root / "config.json", root, root / "capabilities", root / "capabilities/plugins"):
                p.chmod(0o755 if p.is_dir() else 0o644)
            seen["tree"] = tree()

        def tree():
            out = full_tree(lab.home, lab.prefix)
            # Numa primeira instalação ficam só o prefixo e o registo vazio do instalador.
            if not old and not os.path.lexists(lab.current) and not (load(lab.prefix / "state.json") or {}).get("versions"):
                for p in (lab.prefix / "state.json", lab.prefix, *lab.prefix.parents):
                    if fi.is_inside(p, lab.home):
                        out.pop(str(p.relative_to(lab.home)), None)
            return out

        def go(*extra):
            return lab.data(*me, "activate", new["path"], "--sha256", new["sha"], *flags, "--json", *extra)

        def plan():
            go()
            same(seen["tree"], tree())
            need(not (lab.prefix / "rollouts").exists(), "o plano escreveu no prefixo")

        def crash():
            lab.call(sys.executable, "-IB", "-c", CRASH, me[-1], "bridge" if flags else "install", "activate", new["path"],
                     "--sha256", new["sha"], *flags, "--apply", expected=(9,))
            state = lab.data(*me, "diagnose", "--json", expected=(5,))
            need(any(f["part"] == "ativação" for f in state["found"]), "o diagnóstico não assinalou a interrupção")
            back()

        def up():
            done = go("--apply")
            need(done["agent"]["fleet"] == "~/.local/bin/fleet", "o agente não encontra a CLI pelo lançador")
            state = lab.data(*me, "diagnose", "--json")
            need(state["version"] == new["manifest"]["version"], "o diagnóstico indica outra versão")

        def stale():
            other = lab.root / "antigo"
            other.mkdir()
            (other / "fleet").write_bytes(((old or new)["blobs"])["bin/fleet"])
            (other / "fleet").chmod(0o700)
            lab.env["PATH"], keep = f"{other}:{lab.env['PATH']}", lab.env["PATH"]
            try:
                state = lab.data(*me, "diagnose", "--json", expected=(5,))
            finally:
                lab.env["PATH"] = keep
            need({"PATH", "agente"} <= {f["part"] for f in state["found"] if f["level"] == "problem"}, "o diagnóstico não viu a cópia antiga")

        def back():
            lab.data(*me, "rollback", "--apply", "--json")
            same(seen["tree"], tree())

        for name, fn in (("preparar o HOME com dados, política e Agent Home", start), ("planear sem alterar nada", plan),
                         ("interromper a ativação, diagnosticar e recuperar", crash), ("ativar e seguir o caminho do agente", up),
                         ("detetar uma CLI antiga à frente no PATH", stale), ("reverter conteúdo, ligações e permissões", back)):
            begun, entry = time.monotonic(), {"step": f"ativação: {name}", "ok": False}
            steps.append(entry)
            try:
                fn()
                entry["ok"] = True
            except (Failed, base.Failed, Refused, OSError, KeyError, TypeError, ValueError) as e:
                entry["reason"] = fi.public(str(e).replace(str(lab.root), "ENSAIO") or type(e).__name__)
            entry["seconds"] = round(time.monotonic() - begun, 2)
            if not entry["ok"]:
                return report
    report["ok"] = True
    return report


def side(path, sha):
    path = Path(path).resolve()
    if sha is None:
        try:
            sha = Path(f"{path}.sha256").read_text().split()[0]
        except (OSError, IndexError):
            raise Refused(f"falta o resumo de {path.name}")
    manifest, blobs = fi.read_bundle(path, sha)
    if (manifest["os"], manifest["arch"]) != fi.host_target():
        raise Refused(f"{path.name} é para {manifest['os']}/{manifest['arch']}: ensaia numa máquina desse destino")
    return {"path": path, "sha": sha, "manifest": manifest, "blobs": blobs}


# ---------------------------------------------------------------- CLI

def show(value):
    if value.get("kind") == "fleet-diagnosis":
        print(f"versão ativa: {value['version'] or '-'}")
        for f in value["found"]:
            print(f"{'DIVERGÊNCIA' if f['level'] == 'problem' else 'AVISO'} {f['part']}: {f['detail']}. {f['action']}.")
        if value.get("agent"):
            print(f"agente: {value['agent']['fleet']} {' '.join(value['agent']['skills']) or 'sem skills'}")
    elif value.get("kind") == "fleet-rollout-rehearsal":
        for s in value["steps"]:
            print(f"{'PASSOU' if s['ok'] else 'FALHOU'} {s['step']} ({s.get('seconds', 0)} s)" + (f": {s['reason']}" if "reason" in s else ""))
        print("ensaio aprovado" if value["ok"] else "ensaio interrompido")
    else:
        print(f"{value['action']}: {value['from'] or '-'} -> {value['to'] or '-'}")
        for s in value["steps"]:
            print(f"  {s}")
        for w in value["warnings"]:
            print(f"  AVISO: {w}")
        for b in value["blockers"]:
            print(f"  BLOQUEIO: {b}")
        if not value["applied"] and not value["blockers"]:
            print("Sem alterações. Repete com --apply." if value["steps"] else "Nada a fazer.")


def main(argv=None):
    os.umask(0o077)
    os.environ.pop("CPA_POOL_KEY", None)
    p = argparse.ArgumentParser(prog="rollout.py", description="Ativação e reversão conjuntas do Fleet, das skills e do serviço.")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("diagnose", help="encontrar versões divergentes, sem alterar nada")
    d.add_argument("--release")
    d.add_argument("--release-sha256")
    r = sub.add_parser("rehearse", help="ensaiar num HOME descartável")
    r.add_argument("--from", dest="old", help="pacote da versão ativa. Omite-o só se ainda não houver instalação")
    r.add_argument("--from-sha256")
    r.add_argument("--to", dest="new", required=True)
    r.add_argument("--to-sha256")
    r.add_argument("--out", help="ficheiro novo com o relatório para --rehearsal")
    a = sub.add_parser("activate", help="planear ou ativar um pacote")
    a.add_argument("bundle")
    a.add_argument("--sha256", required=True)
    a.add_argument("--rehearsal", help="relatório de rehearse, obrigatório no HOME da conta")
    a.add_argument("--agent-home", action="store_true", help="declarar as skills no Agent Home")
    a.add_argument("--harness", action="append", choices=sorted(HARNESSES), default=[], help="instalar o plugin nativo")
    a.add_argument("--service", action="store_true", help="instalar o serviço se ainda não existir")
    b = sub.add_parser("rollback", help="planear ou reverter a última ativação")
    for s in (a, b):
        s.add_argument("--apply", action="store_true")
    for s in (d, a, b):
        s.add_argument("--prefix")
    for s in (d, r, a, b):
        s.add_argument("--json", action="store_true")
    o = p.parse_args(argv)
    try:
        if o.cmd == "rehearse":
            new, old = side(o.new, o.to_sha256), side(o.old, o.from_sha256) if o.old else None
            if o.out and os.path.lexists(o.out):
                raise Refused("--out já existe")
            result = rehearse(new, old)
            if o.out:
                fi.atomic_write(Path(o.out).resolve(), (json.dumps(result, indent=2, ensure_ascii=False) + "\n").encode(), 0o600)
            code = 0 if result["ok"] else 5
        else:
            m = Machine(o.prefix)
            if o.cmd == "diagnose":
                if bool(o.release) != bool(o.release_sha256):
                    raise Refused("--release e --release-sha256 usam-se em conjunto")
                result = diagnose(m, fi.load_release(o.release, o.release_sha256) if o.release else None)
                code = 5 if any(f["level"] == "problem" for f in result["found"]) else 0
            else:
                result = activate(m, o.bundle, o.sha256, o) if o.cmd == "activate" else rollback(m, o.apply)
                result["applied"] = o.apply and not result["blockers"]
                code = 3 if result["blockers"] else 0
    except (Refused, Conflict, Failed, OSError) as e:
        code, word = {Conflict: (4, "conflito"), Failed: (5, "falhou")}.get(type(e), (2, "recusado"))
        if o.json:
            print(json.dumps({"format": 1, "kind": "fleet-refused", "reason": fi.public(e)}, ensure_ascii=False))
        print(f"{word}: {fi.public(e)}", file=sys.stderr)
        return code
    if o.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        show(result)
    return code


if __name__ == "__main__":
    sys.exit(main())
