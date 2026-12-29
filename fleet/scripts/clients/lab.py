#!/usr/bin/env -S python3 -IB
"""Prepara os clientes oficiais do laboratório do Fleet nesta máquina, com login próprio e sem browser.

    lab.py start FORNECEDOR            tudo o que pede uma pessoa, de seguida. Retoma onde ficou. Só num terminal
    lab.py survey                      o que existe e o que falta. Só lê
    lab.py prepare FORNECEDOR [CLIENTE]  pasta privada, definições e ligação ao cliente oficial
    lab.py login FORNECEDOR            login oficial na pasta dedicada. Só num terminal, com uma pessoa
    lab.py environment                 abre a CLI do Codex para escolher o ambiente. Só num terminal
    lab.py configure FORNECEDOR        confirma a conta e escreve a configuração. Só num terminal
    lab.py configure anthropic hosted  o mesmo para sessões alojadas pela Anthropic, em qualquer plano
    lab.py deliver anthropic URL [PORTA]  as sessões alojadas enviam os resultados para URL. `off` volta ao modo manual
    lab.py capacity anthropic          separa a quota do que a conta consegue criar. Não gasta turnos
    lab.py costs FORNECEDOR            regista o que a página da conta mostra sobre compras. Só num terminal
    lab.py budget FORNECEDOR           prova de que um turno cabe na quota incluída. Não gasta turnos
    lab.py plan FORNECEDOR             tudo o que a janela real exige, numa só leitura. Nunca envia
    lab.py simulate openai [CONTA/PROJETO]  percurso de um turno contra um serviço local
    lab.py undo FORNECEDOR             retira o que `prepare` e `configure` criaram

FORNECEDOR é openai ou anthropic. Cada comando escreve um objeto JSON, sem emails, IDs ou credenciais, e
sai com 0 quando o estado é `ok`. Os IDs só aparecem no terminal de quem confirma a conta. Usa os
adaptadores do Fleet como processos e nunca lê ficheiros de credenciais. `prepare`, a partir de um checkout,
guarda uma cópia do adaptador OpenAI só para o laboratório. A instalação do Fleet não muda.

Nenhum comando envia trabalho a um fornecedor. O único turno autorizado pertence à janela de uma hora com
o executor de scripts/availability/relay_operator.py. `simulate` só corre sem rede para fora.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import termios
import threading
import time
import tomllib

HOME = Path(os.environ.get("HOME") or Path.home()).resolve()
CONFIG = HOME / ".config/fleet"
TOOLS = HOME / ".local/share/fleet-clients"
FLEET = HOME / ".local/opt/fleet/current"
ADAPTERS = Path(os.environ["FLEET_LAB_ADAPTERS"]) if os.environ.get("FLEET_LAB_ADAPTERS") else None
COPY = TOOLS / "adapters"  # o adaptador OpenAI do checkout que correu `prepare`
VERSIONS = {"openai": "0.177.4", "anthropic": "2.1.346"}
FOLDERS = {"openai": CONFIG / "codex-lab", "anthropic": CONFIG / "claude-work"}
# O Fleet e os adaptadores só leem estes ficheiros com FLEET_OPENAI_CONFIG ou FLEET_ANTHROPIC_CONFIG. Uma
# chamada normal continua a dar `config_missing`, para ninguém gastar o turno da janela por engano.
FILES = {"openai": CONFIG / "openai-lab.json", "anthropic": CONFIG / "anthropic-lab.json"}
REPLIES = HOME / ".local/state/fleet/anthropic-replies"
LOGIN_FILES = {"openai": "auth.json", "anthropic": ".credentials.json"}
CODEX_SETTINGS = 'cli_auth_credentials_store = "file"\nforced_login_method = "chatgpt"\n'
# A imagem privada confirmada na RC58. A VM verifica o executável, por isso outro ambiente não passa.
IMAGE = {"fleetPath": "/workspace/.lab-tools/bin/fleet",
         "fleetSha256": "7b118578537b0c050d412a42c747258c8a7cfb8285595e9d0cd5b206f2c2a02e",
         "fleetProfile": "sha256:551048dbecdc4435de065a54bc255395a53c40c43fa7e4d9700ddff31e3a3e40"}
WINDOW_LIMIT = 7200  # o máximo do adaptador. A janela de uma hora não cabe na predefinição de 1800
SIMULATION_LIMIT = 300
REVIEW = 600  # segundos que vale a confirmação de uma pessoa, como em tests/cloud/rc61/dispatch.py
COSTS = {p: TOOLS / f"{p}-costs.json" for p in VERSIONS}
# O que só a página da conta mostra. Nenhum dos dois clientes diz se a compra automática está ligada.
PAGES = {"openai": ("https://chatgpt.com/codex/settings/usage", "a recarga automática de créditos (automatic reload)"),
         "anthropic": ("https://claude.ai/settings/usage", "o interruptor dos créditos de utilização (Usage credits)")}
ANSWERS = {"desligado": "off", "ligado": "on", "ausente": "not_shown"}
OWN_ENVIRONMENTS = ("team", "enterprise")  # os planos com ambientes próprios, em beta
PLANS = ("pro", "max", "ultra", *OWN_ENVIRONMENTS)  # os planos com sessões cloud e rotinas
MAX_USED = 50  # percentagem já gasta de qualquer janela de quota, acima da qual nada deve começar


class Stop(Exception):
    def __init__(self, reason, status="blocked", **fields):
        self.out = {"status": status, "reason": reason, **fields}


# Processos ---------------------------------------------------------------------


def environ(provider=None, **extra):
    """Só o indispensável. Chaves de API, tokens e CPA_POOL_KEY de quem chama nunca passam."""
    env = {"HOME": str(HOME), "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
           "LANG": "C.UTF-8", "TERM": os.environ.get("TERM", "dumb"), **extra}
    if provider == "openai":
        env["CODEX_HOME"] = str(FOLDERS["openai"])
    if provider == "anthropic":
        env |= {"CLAUDE_CONFIG_DIR": str(FOLDERS["anthropic"]), "DISABLE_AUTOUPDATER": "1"}
    return env


def client(provider):
    return TOOLS / {"openai": "codex", "anthropic": "claude"}[provider]


def run(provider, *args, text="", timeout=60):
    try:
        return subprocess.run([str(client(provider)), *args], input=text, capture_output=True, text=True,
                              errors="replace", timeout=timeout, env=environ(provider), cwd="/")
    except (OSError, subprocess.TimeoutExpired):
        raise Stop("client_unavailable") from None


def adapter(provider, *args, request=None, config=None, timeout=300):
    base = ADAPTERS or (COPY if (COPY / provider).is_dir() else FLEET / "adapters")
    entry = base / provider / f"fleet-{provider}-cli"
    extra = {f"FLEET_{provider.upper()}_CONFIG": str(config or FILES[provider])}
    try:
        done = subprocess.run([sys.executable, "-IB", str(entry), *args], capture_output=True, text=True, cwd="/",
                              input=json.dumps(request) if request else "", timeout=timeout, env=environ(**extra))
        out = json.loads(done.stdout)
        out["status"], out["version"]
        return out
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        # Durante um pedido, uma resposta perdida nunca autoriza outro.
        raise Stop("adapter_unavailable", "uncertain" if request else "blocked") from None


def version(provider, path):
    try:
        done = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=60, cwd="/",
                              env=environ(provider), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = re.search(r"\d+\.\d+\.\d+", done.stdout)
    return found.group() if found and not done.returncode else ""


# Ficheiros -----------------------------------------------------------------------


def write(path, text):
    """Cria um ficheiro privado, completo ou nenhum. Nunca substitui um que exista."""
    draft = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    with open(draft, "x", opener=lambda p, f: os.open(p, f, 0o600)) as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.link(draft, path)
    finally:
        draft.unlink()


def replace(path, value):
    draft = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    with open(draft, "x", opener=lambda p, f: os.open(p, f, 0o600)) as out:
        out.write(json.dumps(value, indent=1) + "\n")
        out.flush()
        os.fsync(out.fileno())
    draft.replace(path)


def private(path):
    try:
        info = path.lstat()
    except OSError:
        return None
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def record():
    try:
        return json.loads((TOOLS / "record.json").read_text())
    except FileNotFoundError:
        return {}


def created(provider, path):
    """Anota antes de criar, para uma interrupção nunca deixar nada que `undo` desconheça."""
    data = record()
    paths = data.setdefault(provider, [])
    if str(path) not in paths:
        paths.append(str(path))
        replace(TOOLS / "record.json", data)


def prepared(provider):
    if not private(FOLDERS[provider]) or not client(provider).exists():
        raise Stop("not_prepared", next=f"prepare {provider}")


def signed_in(provider):
    if provider == "openai":
        return run(provider, "login", "status").returncode == 0
    try:
        return json.loads(run(provider, "auth", "status", "--json").stdout).get("loggedIn") is True
    except (ValueError, AttributeError):
        raise Stop("login_unreadable") from None


def person():
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise Stop("terminal_required")


def say(text):
    print(text, file=sys.stderr, flush=True)


def question(text, default=""):
    print(f"{text}{f' [{default}]' if default else ''}: ", end="", file=sys.stderr, flush=True)
    line = sys.stdin.readline()
    if not line:
        raise Stop("not_confirmed")
    return line.strip() or default


# Preparação ------------------------------------------------------------------------


def native(path):
    """O binário do pacote npm, quando `codex` é o lançador em JavaScript. Dispensa o Node."""
    if path.name != "codex.js":
        return path
    package = path.parent.parent
    system = {"Darwin": "apple-darwin", "Linux": "unknown-linux-musl"}.get(platform.system(), "?")
    found = [p for root in (package / "node_modules/@openai", package.parent)
             for p in root.glob(f"codex-*/vendor/*{system}/bin/codex")]
    machine = {"arm64": "aarch64", "x86_64": "x86_64", "aarch64": "aarch64"}.get(platform.machine(), "?")
    return next((p for p in found if p.parent.parent.name.startswith(machine)), path)


def candidates(provider):
    if provider == "openai":
        places = [HOME / ".local/bin/codex", HOME / ".bun/bin/codex", Path("/opt/homebrew/bin/codex"),
                  Path("/usr/local/bin/codex")]
    else:
        places = [HOME / ".local/share/claude/versions" / VERSIONS[provider], HOME / ".local/bin/claude"]
    for place in places:
        if place.exists():
            yield native(place.resolve()) if provider == "openai" else place.resolve()


def prepare(provider, chosen=""):
    folder = FOLDERS[provider]
    if folder.is_symlink() or folder.exists() and (not private(folder) or str(folder) not in record().get(provider, [])):
        raise Stop("folder_foreign")  # não foi criada aqui, por isso não é minha para mudar
    for path in (CONFIG, TOOLS):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not private(path):
            raise Stop("folder_insecure")
    created(provider, folder)
    folder.mkdir(mode=0o700, exist_ok=True)
    if provider == "openai" and not (folder / "config.toml").exists():
        write(folder / "config.toml", CODEX_SETTINGS)
    if provider == "anthropic" and not REPLIES.exists():
        created(provider, REPLIES)
        REPLIES.mkdir(mode=0o700, parents=True)
    link = client(provider)
    if not link.exists():
        paths = [Path(chosen).resolve()] if chosen else candidates(provider)
        found = next((p for p in paths if version(provider, p) == VERSIONS[provider]), None)
        if not found:
            raise Stop("client_version_missing", wanted=VERSIONS[provider])
        created(provider, link)
        link.unlink(missing_ok=True)
        link.symlink_to(found)
    elif version(provider, link) != VERSIONS[provider]:
        raise Stop("client_version_mismatch", wanted=VERSIONS[provider])
    source = Path(__file__).resolve().parents[2] / "adapters" / provider
    if provider == "openai" and (source / "fleet-openai-cli").is_file():
        created(provider, COPY)
        shutil.rmtree(COPY, ignore_errors=True)
        shutil.copytree(source, COPY / provider, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    copy = TOOLS / "lab.py"
    if Path(__file__).resolve() != copy:
        copy.unlink(missing_ok=True)
        shutil.copyfile(__file__, copy)
        copy.chmod(0o500)
    return {"status": "ok", "reason": "prepared", "client": VERSIONS[provider], "next": f"start {provider}"}


def login(provider):
    person()
    prepared(provider)
    if signed_in(provider):
        # Repetir o login oficial começa por apagar o que existe.
        raise Stop("already_signed_in", next=f"start {provider}")
    args = {"openai": ["login", "--device-auth"], "anthropic": ["auth", "login", "--claudeai"]}[provider]
    say("Confirma a conta do laboratório, não a de uso diário. O código pode ser aprovado noutro dispositivo.")
    code = subprocess.call([str(client(provider)), *args], env=environ(provider), cwd="/", stdout=sys.stderr)
    if code or not signed_in(provider):
        raise Stop("login_incomplete")
    secret = FOLDERS[provider] / LOGIN_FILES[provider]
    if secret.exists() and secret.stat().st_mode & 0o077:
        raise Stop("login_file_exposed")
    return {"status": "ok", "reason": "signed_in",
            "next": "environment" if provider == "openai" else "costs anthropic"}


def environment():
    person()
    prepared("openai")
    if not signed_in("openai"):
        raise Stop("login_missing", next="login openai")
    empty = TOOLS / "empty"
    created("openai", empty)
    empty.mkdir(mode=0o700, exist_ok=True)
    say("Prime Ctrl+X e depois E, escolhe o ambiente privado e sai com Ctrl+C. Não escrevas nenhuma mensagem.")
    # Quem prime Ctrl+C duas vezes para sair não interrompe o que falta. O cliente mantém o seu próprio sinal.
    before = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        subprocess.call([str(client("openai")), "--enable", "tui_multi_backend", "--cloud"], env=environ("openai"),
                        cwd=empty, stdout=sys.stderr)
        time.sleep(2)
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    finally:
        signal.signal(signal.SIGINT, before)
    if not saved_environment():
        raise Stop("environment_not_chosen")
    return {"status": "ok", "reason": "environment_chosen", "next": "configure openai"}


def saved_environment():
    """O ID que a CLI oficial guardou na pasta dedicada, se só houver um."""
    try:
        found = tomllib.loads((FOLDERS["openai"] / "config.toml").read_text())["tui"]["default_cloud_environments"]
        ids = {value for users in found.values() for value in users.values() if isinstance(value, str)}
    except (OSError, ValueError, KeyError, AttributeError):
        return ""
    return ids.pop() if len(ids) == 1 else ""


def configure(provider, mode=""):
    if mode and (provider, mode) != ("anthropic", "hosted"):
        raise Stop("mode_unknown")
    person()
    prepared(provider)
    if FILES[provider].exists():
        raise Stop("config_exists", next=f"plan {provider}")
    if not signed_in(provider):
        raise Stop("login_missing", next=f"login {provider}")
    value = openai_target() if provider == "openai" else anthropic_target(bool(mode))
    draft = CONFIG / f".{provider}-candidate.json"
    draft.unlink(missing_ok=True)
    write(draft, json.dumps(value, indent=2) + "\n")
    try:
        # O adaptador instalado decide se a configuração serve, antes de ela existir no sítio final.
        found = adapter(provider, "check", config=draft)
        checks = found.get("checks", {"config": found.get("reason", "invalid")})
        if provider == "openai" and found["status"] != "ok":
            wide = checks.get("config") == "config_invalid" and "~" in value["targets"]["cli"]["envId"]
            raise Stop("environment_id_unsupported" if wide else "check_failed", checks=checks)
        if provider == "anthropic" and checks.get("login") != "ok":
            raise Stop("check_failed", checks=checks)
        created(provider, FILES[provider])
        write(FILES[provider], draft.read_text())
    finally:
        draft.unlink(missing_ok=True)
    return {"status": "ok", "reason": "configured", "checks": checks, "next": f"{'capacity' if mode else 'plan'} {provider}"}


def confirm(lines):
    for name, value in lines:
        say(f"  {name}: {value or 'desconhecido'}")
    if question("É a conta do laboratório? Escreve sim") != "sim":
        raise Stop("not_confirmed")


def openai_target():
    who = adapter("openai", "whoami", str(client("openai")), str(FOLDERS["openai"]))
    if who["status"] != "ok":
        raise Stop(who.get("reason", "account_unreadable"))
    confirm([("Workspace", who["name"]), ("Plano", who["plan"]), ("ID do workspace", who["workspace"]),
             ("ID do utilizador", who["user"])])
    env = saved_environment()
    if env:
        say("Ambiente escolhido na CLI oficial.")
    else:
        env = question("ID do ambiente privado (asenvcfg_…)")
    # Um só turno: sem seguimento de recuperação e sem a tarefa Git, que gastaria um turno próprio.
    target = {"client": "codex-cli", "envId": env, "workspace": who["workspace"], "user": who["user"],
              "t3Path": "/usr/local/bin/t3", "t3Version": "0.1.16", "fetchT3": True,
              "recoverTurn": False, "turnLimit": WINDOW_LIMIT, **IMAGE}
    return {"version": 1, "defaultTarget": "cli", "targets": {"cli": target},
            "codex": {"path": str(client("openai")), "version": VERSIONS["openai"], "home": str(FOLDERS["openai"])}}


def anthropic_account():
    try:
        who = json.loads(run("anthropic", "auth", "status", "--json").stdout)
        if who["loggedIn"] is not True:
            raise Stop("login_missing", next="login anthropic")
        who["email"].casefold(), who["orgId"].casefold()
        return who
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Stop("login_unreadable") from None


def anthropic_target(hosted=False):
    who = anthropic_account()
    plan = str(who.get("subscriptionType") or "")
    confirm([("Conta", who.get("email")), ("Organização", who.get("orgName")), ("Plano", plan)])
    if not hosted and plan not in OWN_ENVIRONMENTS:
        # Só estes planos têm ambientes próprios, a única criação sem terminal deste cliente.
        raise Stop("plan_without_environments", next="configure anthropic hosted")
    cli = {"path": str(client("anthropic")), "version": VERSIONS["anthropic"], "account": who.get("email"),
           "configDir": str(FOLDERS["anthropic"]), "organization": who.get("orgId"), "replies": str(REPLIES)}
    pool = "" if hosted else question("ID do ambiente próprio (ccpool_…), ou vazio se ainda não existir")
    if pool:
        checkout = Path(question("Pasta do checkout de teste")).expanduser()
        origin = subprocess.run(["git", "-C", str(checkout), "config", "--local", "--get-all", "remote.origin.url"],
                                capture_output=True, text=True, env=environ()).stdout.strip()
        say(f"  Repositório: {origin or 'desconhecido'}")
        cli["create"] = {"environmentId": pool, "checkout": str(checkout), "origin": origin,
                         "ref": question("Ramo", "main")}
    return {"version": 1, "t3Version": "0.1.16", "targets": {"default": {"cli": cli}}}


def deliver(provider, url, port="18991"):
    """Muda só o envio dos resultados na configuração do laboratório. Não arranca o recetor nem abre portas."""
    if provider != "anthropic":
        raise Stop("provider_unsupported")
    prepared(provider)
    try:
        value = json.loads(FILES[provider].read_text())
        cli = value["targets"]["default"]["cli"]
        own = "create" in cli
    except FileNotFoundError:
        raise Stop("config_missing", next="configure anthropic hosted") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("config_invalid") from None
    if own:
        raise Stop("own_environment_has_receiver")  # os ambientes próprios têm um recetor com prova mais forte
    if url == "off":
        cli.pop("delivery", None)
        replace(FILES[provider], value)
        return {"status": "ok", "reason": "delivery_off", "results": "person", "next": f"capacity {provider}"}
    if not re.fullmatch("[0-9]{4,5}", port):
        raise Stop("port_invalid")
    cli["delivery"] = {"url": url.rstrip("/"), "port": int(port)}
    draft = CONFIG / f".{provider}-candidate.json"
    replace(draft, value)
    try:
        # O recetor ainda pode estar parado. Só importa que o adaptador aceite a configuração.
        checks = adapter(provider, "check", config=draft).get("checks")
        if not checks or "delivery" not in checks:
            raise Stop("delivery_unsupported")  # endereço inválido, ou um adaptador anterior à RC65
        replace(FILES[provider], value)
    finally:
        draft.unlink(missing_ok=True)
    return {"status": "ok", "reason": "delivery_on", "results": "delivery", "delivery": checks["delivery"],
            "next": f"capacity {provider}"}


# Quota incluída ----------------------------------------------------------------------


def usage():
    """Uma leitura oficial, `account/rateLimits/read`. Não abre conversas nem gasta turnos."""
    process = subprocess.Popen([str(client("openai")), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=environ("openai"), cwd="/")
    timer = threading.Timer(60, process.kill)
    timer.start()

    def ask(number, method, params):
        process.stdin.write(json.dumps({"id": number, "method": method, "params": params}).encode() + b"\n")
        process.stdin.flush()
        while line := process.stdout.readline(1 << 20):
            message = json.loads(line)
            if message.get("id") == number and "method" not in message:
                return message["result"]
        raise ValueError("no answer")

    try:
        ask(0, "initialize", {"clientInfo": {"name": "fleet_lab", "title": "Fleet", "version": "1"},
                              "capabilities": {"experimentalApi": True}})
        process.stdin.write(b'{"method":"initialized"}\n')
        # Sem `supportsLunaReserve`, que registaria uma alternativa quando a quota acaba.
        return ask(1, "account/rateLimits/read", {"excludeResetCreditDetails": True})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Stop("budget_unreadable") from None
    finally:
        timer.cancel()
        try:
            process.stdin.close()
            process.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()
        process.stdout.close()


def verdict(found, workspace):
    """Razões para não enviar. Uma lista vazia é a prova. Um valor ausente conta sempre como recusa."""
    reasons = []

    def need(condition, reason):
        if not condition and reason not in reasons:
            reasons.append(reason)

    buckets = [found.get("rateLimits"), *(found.get("rateLimitsByLimitId") or {}).values()]
    buckets = [b if isinstance(b, dict) else {} for b in buckets]
    need(found.get("accountId") == workspace, "budget_account_unconfirmed")
    need(found.get("ordinaryUsageAllowed") is True, "included_usage_unconfirmed")
    for bucket in buckets:
        need(bucket.get("rateLimitReachedType") is None and bucket.get("spendControlReached") is not True, "limit_reached")
        # Com créditos, a OpenAI pode gastá-los sem perguntar quando a quota incluída acaba.
        credits = bucket.get("credits")
        need(bucket is not buckets[0] or isinstance(credits, dict), "credits_unconfirmed")
        if isinstance(credits, dict):
            need(credits.get("hasCredits") is False and credits.get("unlimited") is False, "credits_available")
        for window in (bucket.get("primary"), bucket.get("secondary")):
            if window is not None:
                used = window.get("usedPercent")
                need(type(used) in (int, float) and 0 <= used <= MAX_USED, "allowance_low")
    # Os planos por créditos não têm janelas. Nesses, qualquer turno é despesa.
    need(isinstance(buckets[0].get("primary") or buckets[0].get("secondary"), dict), "included_window_missing")
    return reasons


def target():
    try:
        cfg = json.loads(FILES["openai"].read_text())
        return cfg["targets"][cfg["defaultTarget"]]
    except FileNotFoundError:
        raise Stop("config_missing", next="configure openai") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("config_invalid") from None


def claude_usage():
    """Uma leitura oficial, `/usage` em stream-json. O cliente responde sem modelo, por isso não gasta turnos."""
    done = run("anthropic", "-p", "/usage", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
               "--setting-sources", "user", "--strict-mcp-config", "--no-chrome", timeout=120)
    try:
        found = [m["usage_report"] for m in map(json.loads, done.stdout.splitlines()) if m.get("usage_report")]
        return (found[0].get("rate_limits") or {}) if len(found) == 1 and not done.returncode else {}
    except (ValueError, AttributeError):
        raise Stop("budget_unreadable") from None


def claude_verdict(found):
    """Como `verdict`. O cliente repete a última leitura durante um minuto. Se o serviço falhar depois disso,
    devolve dados até uma hora antigos, mas com `limits` a null. Só as linhas do serviço provam que é recente."""
    rows, credits = found.get("limits"), found.get("extra_usage")
    enabled = credits.get("is_enabled") if isinstance(credits, dict) else None
    if not isinstance(rows, list):
        return ["credits_available" if enabled is True else "credits_unconfirmed", "allowance_unconfirmed"]
    rows = [r if isinstance(r, dict) else {} for r in rows]
    reasons = []
    if enabled is not False:
        reasons.append("credits_available" if enabled is True else "credits_unconfirmed")
    if not any(r.get("kind") and not r.get("scope") for r in rows):
        reasons.append("included_window_missing")
    if not all(type(r.get("percent")) in (int, float) and 0 <= r["percent"] <= MAX_USED for r in rows):
        reasons.append("allowance_low")
    return reasons


def claude_quota(found):
    """Só a quota: `exhausted` passa com o tempo, `unknown` exige nova leitura. Nenhum fala da capacidade."""
    rows = found.get("limits")
    rows = [r for r in rows if isinstance(r, dict) and r.get("kind") and not r.get("scope")] if isinstance(rows, list) else []
    credits = found.get("extra_usage")
    enabled = credits.get("is_enabled") if isinstance(credits, dict) else None
    out = {"credits": "on" if enabled is True else "off" if enabled is False else "unknown"}
    if not rows or not all(type(r.get("percent")) in (int, float) and 0 <= r["percent"] <= 100 for r in rows):
        return {"state": "unknown", **out}
    spent = [r for r in rows if r["percent"] >= 100]
    if spent:
        # Só fica livre quando a última destas janelas for reposta. Uma data em falta fica a null.
        return {"state": "exhausted", "resetsAt": [r.get("resets_at") for r in spent], **out}
    return {"state": "low" if max(r["percent"] for r in rows) > MAX_USED else "available", **out}


def capacity(provider):
    """Duas perguntas independentes: há quota agora, e há forma de criar uma sessão? Esperar só resolve a primeira."""
    if provider != "anthropic":
        raise Stop("use_budget", next=f"budget {provider}")
    prepared(provider)
    plan_name = anthropic_account().get("subscriptionType")
    try:
        cli = json.loads(FILES[provider].read_text())["targets"]["default"]["cli"]
        configured = "own_environment" if "create" in cli else "routine" if "routine" in cli else "person"
    except FileNotFoundError:
        configured = "missing"
    except (OSError, ValueError, KeyError, TypeError):
        raise Stop("config_invalid") from None
    quota = claude_quota(claude_usage())
    blockers = [] if quota["state"] == "available" else [f"quota_{quota['state']}"]
    if quota["credits"] != "off":
        blockers.append("credits_available" if quota["credits"] == "on" else "credits_unconfirmed")
    # Segundo a documentação de cada plano. A conta ou a organização podem ter a opção desligada.
    supported = ["person", "routine"] if plan_name in PLANS else []
    if plan_name in OWN_ENVIRONMENTS:
        supported.append("own_environment")
    if not supported:
        blockers.append("plan_unknown")
    if configured == "own_environment" and configured not in supported:
        blockers.append("plan_without_environments")
    if configured in ("missing", "person"):
        blockers.append({"missing": "config_missing", "person": "creation_needs_person"}[configured])
    out = {"plan": plan_name, "quota": quota, "sends": False, "blockers": blockers,
           "creation": {"configured": configured, "supported": supported}}
    if not blockers:
        # A chave "routine" no JSON não confirma a conta, o cliente ou o acesso à rotina.
        try:
            check = adapter(provider, "check")
        except Stop:
            check = {}
        missing = {k for k, v in (check.get("checks") or {}).items() if v not in ("ok", "not_configured")}
        if missing == {"delivery"}:
            blockers.append("delivery_unavailable")  # cria, mas o resultado perdia-se: o recetor ou o endereço falham
        elif check.get("status") != "ok" or check.get("create") != configured:
            blockers.append("creation_unconfirmed")
        else:
            out["results"] = check["results"]
    if blockers:
        raise Stop("not_ready", **out)
    return {"status": "ok", "reason": "ready_to_create", **out}


def account_ref(provider):
    if provider == "openai":
        ids = [target().get("workspace"), target().get("user")]
    else:
        who = anthropic_account()
        ids = [who["orgId"], who["email"].casefold()]
    return hashlib.sha256(json.dumps([provider, *ids]).encode()).hexdigest()[:24]


def costs(provider):
    """O que uma pessoa vê na página da conta. É uma declaração, não uma prova do fornecedor."""
    person()
    prepared(provider)
    if not signed_in(provider):
        raise Stop("login_missing", next=f"start {provider}")
    ref = account_ref(provider)
    if provider == "anthropic":
        who = anthropic_account()
        confirm([("Conta", who["email"]), ("Organização", who.get("orgName")), ("Plano", who.get("subscriptionType"))])
    page, item = PAGES[provider]
    say(f"Abre {page} num browser com a sessão desta mesma conta. Não alteres nada.")
    answer = ANSWERS.get(question(f"Como está {item}? Escreve desligado, ligado ou ausente").lower())
    if not answer:
        raise Stop("not_confirmed")
    created(provider, COSTS[provider])
    replace(COSTS[provider], {"accountRef": ref, "state": answer, "checkedAt": int(time.time())})
    if answer != "off":
        raise Stop(f"auto_purchase_{answer}")
    return {"status": "ok", "reason": "auto_purchase_off", "validSeconds": REVIEW, "next": f"budget {provider}"}


def purchase(provider):
    """O estado da compra automática, declarado por uma pessoa há menos de dez minutos e para esta conta."""
    try:
        seen = json.loads(COSTS[provider].read_text())
        if seen["accountRef"] == account_ref(provider) and seen["state"] in ANSWERS.values():
            fresh = 0 <= time.time() - seen["checkedAt"] <= REVIEW
            return seen["state"] if fresh or seen["state"] != "off" else "expired"
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return "unconfirmed"


def budget(provider):
    prepared(provider)
    if provider == "anthropic":
        plan_name = anthropic_account().get("subscriptionType")
        found = claude_usage()
        reasons = claude_verdict(found)
        windows = [{"kind": r.get("kind"), "usedPercent": r.get("percent"), "resetsAt": r.get("resets_at")}
                   for r in found.get("limits") or [] if isinstance(r, dict)]
    else:
        workspace = target().get("workspace")
        found = usage()
        reasons = verdict(found, workspace)
        main = found.get("rateLimits") or {}
        plan_name = main.get("planType")
        windows = [{"minutes": w.get("windowDurationMins"), "usedPercent": w.get("usedPercent"), "resetsAt": w.get("resetsAt")}
                   for w in (main.get("primary"), main.get("secondary")) if isinstance(w, dict)]
    bought = purchase(provider)
    # Na OpenAI, o envio exige à parte a revisão do operador. Na Anthropic esta é a única barreira.
    if bought == "on" or bought != "off" and provider == "anthropic":
        reasons.append(f"auto_purchase_{bought}")
    out = {"plan": plan_name, "windows": windows, "maxUsedPercent": MAX_USED, "autoPurchase": bought}
    if reasons:
        raise Stop("budget_unproven", reasons=reasons, **out)
    return {"status": "ok", "reason": "included_allowance", **out}


def plan(provider):
    """A decisão antes da janela. A quota muda com qualquer uso da conta, por isso vale só no momento."""
    prepared(provider)
    if not FILES[provider].exists():
        raise Stop("config_missing", next=f"configure {provider}")
    found = adapter(provider, "check")
    out = {"checks": found.get("checks", found.get("reason")), "sends": False}
    out |= {k: found[k] for k in ("accountRef", "projectRef") if k in found}
    if found["status"] != "ok":
        raise Stop("check_failed", **out)
    if provider == "openai" and (target().get("recoverTurn") is not False or target().get("firstTask")
                                 or target().get("turnLimit", 0) <= 3600):
        raise Stop("config_not_for_window", **out)
    try:
        allowance = budget(provider)
    except Stop as stop:
        raise Stop(stop.out["reason"], budget=stop.out, **out) from None
    return {"status": "ok", "reason": "ready_for_window", "turns": 1, "checkedAt": int(time.time()), "budget": allowance, **out}


def start(provider):
    """Tudo o que pede uma pessoa, por ordem. Cada passo concluído fica feito se a sequência parar."""
    person()
    prepared(provider)
    if not signed_in(provider):
        if provider == "openai":
            say("O login por código tem de estar ativo na segurança da conta ChatGPT ou nas permissões do workspace.")
        say("Abre um browser com a sessão da conta do laboratório. O pedido de login só começa depois do Enter.")
        question("Enter para continuar")
        login(provider)
    if provider == "openai":
        if not FILES[provider].exists():
            if not saved_environment():
                question("Segue-se a escolha do ambiente na CLI oficial. Enter para abrir")
                environment()
            configure(provider)
        costs(provider)
        return plan(provider)
    costs(provider)
    out = budget(provider)
    # Só Team e Enterprise têm ambientes próprios. Nos outros planos, uma pessoa cria a sessão num terminal.
    own = out["plan"] in OWN_ENVIRONMENTS
    return {**out, "sends": False, "create": "own_environment" if own else "interactive_only"}


# Simulação ---------------------------------------------------------------------------


def isolated():
    """Só existe a interface local. Numa máquina com rede, ou fora de Linux, a resposta é não."""
    try:
        rows = Path("/proc/net/dev").read_text().splitlines()[2:]
    except OSError:
        return False
    return [row.split(":")[0].strip() for row in rows] == ["lo"]


def simulate(provider, approved=""):
    if provider != "openai" or not isolated():
        raise Stop("turn_reserved_for_window", next=f"plan {provider}")
    prepared(provider)
    with open(TOOLS / "simulation.lock", "a", opener=lambda p, f: os.open(p, f, 0o600)) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Stop("simulation_running") from None
        return one_turn(approved)


def one_turn(approved):
    path, config = TOOLS / "simulation.json", TOOLS / "simulation-config.json"
    state = json.loads(path.read_text()) if path.exists() else None

    def keep(**fields):
        state.update(fields)
        replace(path, state)

    def ask(action):
        return adapter("openai", config=config, timeout=SIMULATION_LIMIT + 300, request={
            "version": 1, "provider": "openai", "action": action, "requestId": state["requestId"], "name": "rc61-lab",
            "generation": 1, "port": 18900, "externalId": state.get("externalId", ""),
            "environmentId": state.get("environmentId", ""), "profile": {"tools": {"git": "required"}, "os": "linux"}})

    def stop(answer):
        keep(last=answer.get("reason", ""))
        raise Stop(answer.get("reason") or "unexpected", answer["status"], step=state["step"])

    # Um pedido anterior resolve-se primeiro, sem quota e sem poder enviar nada.
    if state and state["step"] == "create":
        found = ask("lookup")
        if found["status"] == "ok":
            keep(step="bootstrap", externalId=found["externalId"])
        elif (found["status"], found.get("reason")) not in (("failed", "not_created"), ("failed", "not_found"),
                                                            ("blocked", "client_not_submitted")):
            stop(found)
    if not state or state["step"] == "create":
        ready = plan("openai")
        refs = f"{ready['accountRef']}/{ready['projectRef']}"
        if approved != refs or state and state["refs"] != refs:
            raise Stop("approval_required", approve=refs, budget=ready["budget"])
        if not state:
            value = json.loads(FILES["openai"].read_text())
            value["targets"][value["defaultTarget"]] |= {"firstTask": "git-roundtrip-v1", "turnLimit": SIMULATION_LIMIT}
            replace(config, value)
            state = {"requestId": "rc61-" + secrets.token_hex(8), "refs": refs, "step": "create"}
            replace(path, state)
        made = ask("create")
        if made["status"] != "ok":
            stop(made)
        keep(step="bootstrap", externalId=made["externalId"])
    if state["step"] == "bootstrap":
        end = time.monotonic() + SIMULATION_LIMIT + 300
        while (found := ask("bootstrap"))["status"] == "blocked" and found.get("reason") == "turn_running" \
                and time.monotonic() < end:
            time.sleep(1)
        if found["status"] != "ok":
            stop(found)
        keep(step="verify", environmentId=found["environmentId"])
    if state["step"] == "verify":
        found = ask("verify")
        if found["status"] != "ok" or found.get("verified") is not True:
            stop(found)
        keep(step="done")
    return {"status": "ok", "reason": "turn_receipt", "simulated": True, "turns": 1}


# Situação e reversão --------------------------------------------------------------------


def survey():
    out = {"status": "ok", "system": f"{platform.system()}-{platform.machine()}".lower(),
           "fleet": os.path.basename(os.path.realpath(FLEET)) if FLEET.exists() else "missing",
           "containerEngine": next((e for e in ("podman", "docker") if shutil.which(e)), "missing"), "providers": {}}
    for provider in VERSIONS:
        paths = [client(provider)] if client(provider).exists() else candidates(provider)
        found = [version_offline(provider, p) for p in paths]
        ready = private(FOLDERS[provider]) and client(provider).exists()
        state = {"client": VERSIONS[provider] in found, "prepared": bool(ready), "login": "absent", "config": "missing"}
        if ready:
            state["login"] = "signed_in" if signed_in(provider) else "absent"
        if FILES[provider].exists():
            check = adapter(provider, "check")
            state["config"] = check["status"]
            state["checks"] = check.get("checks", check.get("reason"))
        steps = [(state["client"], "client"), (ready, "prepare"), (state["login"] == "signed_in", "login"),
                 (state["config"] != "missing", "configure" if provider == "openai" else "costs"),
                 (state["config"] == "ok", "check")]
        state["next"] = next((name for done, name in steps if not done), "plan")
        out["providers"][provider] = state
    return out


def version_offline(provider, path):
    """`--version` numa pasta descartável, para `survey` não criar nada na pasta dedicada."""
    base = HOME / f".fleet-lab-{secrets.token_hex(4)}"
    base.mkdir(mode=0o700)
    try:
        done = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=60, cwd="/",
                              stdin=subprocess.DEVNULL,
                              env=environ(CODEX_HOME=str(base), CLAUDE_CONFIG_DIR=str(base), DISABLE_AUTOUPDATER="1"))
        found = re.search(r"\d+\.\d+\.\d+", done.stdout)
        return found.group() if found else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""
    finally:
        shutil.rmtree(base, ignore_errors=True)


def undo(provider):
    data = record()
    if not data.get(provider):
        return {"status": "ok", "reason": "nothing_to_undo"}
    if client(provider).exists() and private(FOLDERS[provider]) and signed_in(provider):
        # Terminar a sessão na conta é uma decisão de quem a abriu.
        raise Stop("signed_in", next={"openai": "codex logout", "anthropic": "claude auth logout"}[provider])
    if (FOLDERS[provider] / LOGIN_FILES[provider]).exists():
        raise Stop("login_file_present")
    allowed = {FOLDERS[provider], FILES[provider], client(provider), REPLIES, TOOLS / "empty", COPY, COSTS[provider]}
    for name in reversed(data[provider]):
        path = Path(name)
        if path not in allowed:
            raise Stop("record_invalid")
        if path == REPLIES and path.exists() and any(path.iterdir()):
            raise Stop("replies_present")
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    del data[provider]
    if data:
        replace(TOOLS / "record.json", data)
    else:
        for name in ("record.json", "lab.py", "simulation.lock", "simulation.json", "simulation-config.json"):
            (TOOLS / name).unlink(missing_ok=True)
        TOOLS.rmdir()
    return {"status": "ok", "reason": "undone"}


COMMANDS = {"start": (start, 1, 1), "costs": (costs, 1, 1), "survey": (survey, 0, 0), "environment": (environment, 0, 0), "prepare": (prepare, 1, 2),
            "login": (login, 1, 1), "configure": (configure, 1, 2), "capacity": (capacity, 1, 1),
            "deliver": (deliver, 2, 3), "budget": (budget, 1, 1),
            "plan": (plan, 1, 1), "simulate": (simulate, 1, 2), "undo": (undo, 1, 1)}


def main(args):
    os.umask(0o077)
    command, low, high = COMMANDS.get(args[0] if args else "", (None, 0, 0))
    rest = args[1:]
    if command is None or not low <= len(rest) <= high or low and rest[0] not in VERSIONS:
        print(__doc__.strip(), file=sys.stderr)
        return os.EX_USAGE
    try:
        out = command(*rest)
    except Stop as stop:
        out = stop.out
    except KeyboardInterrupt:
        out = {"status": "blocked", "reason": "interrupted"}
    print(json.dumps({"version": 1, **out}, ensure_ascii=False))
    return 0 if out["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
