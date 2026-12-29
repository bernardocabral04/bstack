#!/usr/bin/env python3
"""O servidor de gestão falso do ensaio (ADR 0016).

Responde neste Mac como a API de gestão de três pools, com contas fictícias,
para ensaiar as três ações com efeito na app montada, arrancada com
`--rehearsal <pasta>`. Só existe para o ensaio: não é instalado e não tem
testes próprios. Vale pela revisão de ser fiel à API verificada (ADR 0007 e
0011) e ao falso de `swift test`
(`Tests/CPAQuotasKitTests/Actions/Driver/ManagementAPIFake.swift`). As rotas
da API de gestão ficam escritas nos dois sítios: uma mudança na API pede as duas.

    scripts/rehearsal-server.py [--fixture <ficheiro>] [--folder <pasta>]
                                [--ports <personal>,<work>,<studio>]

- Arranca a partir de uma fixture dos testes Swift, na forma do `--fixture`
  (por omissão `Tests/CPAQuotasKitTests/Fixtures/rehearsal.json`), e resolve as
  mesmas horas relativas (`{{iso-20m}}`, `{{epoch+3d}}`) a cada resposta.
- Escuta só em `127.0.0.1`, numa porta por pool (por omissão 18317, 18318 e
  18319), e guarda o estado entre pedidos, em memória: arrancá-lo outra vez
  recomeça da fixture.
- Ao arrancar cria a pasta do ensaio (por omissão `local/rehearsal/`) e escreve
  lá as definições: a porta e uma chave fictícia nova por pool. Recusa, antes
  de escrever seja o que for, a pasta da app
  (`~/Library/Application Support/CPA Management v3 Quotas/`), a da app da Fleet
  (`CPA Quotas/`, ao lado) ou uma pasta dentro delas,
  mesmo por um atalho, e um caminho que o disco não deixa ler até ao fim (um
  ciclo de atalhos, mais de 32 seguidos, uma pasta sem permissão). O resto da
  pasta (o registo de alterações e a memória dos avisos) fica como está;
  apagar a pasta recomeça o ensaio do zero.
- Confere a chave fictícia em todas as rotas de gestão, menos na entrega do
  retorno do início de sessão, que o serviço protege pelo `state`.
- Diz a versão da fixture, que deixa reautenticar nos dois providers.

As rotas da API de gestão, sob `/v8/management`:

    GET    /credentials                 a listagem das contas
    PATCH  /credentials/status          {"name", "disabled"}
    PATCH  /credentials/fields          {"name", "priority"}; outra chave
                                        fica gravada como campo da conta
    GET    /oauth/auth-url              ?provider=&name=, com target_auth_id
    POST   /oauth/callback              {"provider", "redirect_url"}, ou
                                        {"state", "code"}
    GET    /oauth/status                ?state=: wait, ok ou error
    DELETE /oauth/session               ?state=: abandona o início de sessão

A página que faz de provider, em cada porta:

    GET /rehearsal/sign-in?state=       deixa escolher a identidade esperada
                                        ou outra, e devolve o browser à porta
                                        de retorno do provider (54545 no
                                        Claude, 1455 no Codex)

As duas alavancas, em cada porta, para o pool dessa porta:

    POST /rehearsal/fail-next-write[?skip=N][&status=S]
        A escrita seguinte do pool (ou a que vem depois de N aceites) é
        recusada com o estado S (500 por omissão; nunca 401 nem 403, que
        deixavam o pool sem acesso na app) e não se aplica.
    POST /rehearsal/delay?seconds=S[&route=write|listing|sign-in|any]
        A resposta seguinte a essa rota (por omissão, a uma escrita) chega S
        segundos depois de o pedido ter sido tratado: uma escrita atrasada já
        está aplicada. A app desiste ao fim de 5 s. Um atraso da listagem
        pode ser gasto por uma consulta da cadência ou pela abertura do painel.
    GET  /rehearsal/levers
        As alavancas por disparar.

Nenhuma linha que escreve leva uma chave: os pedidos aparecem com o método, o
caminho sem parâmetros e o estado da resposta.
"""

import argparse
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from stat import S_ISLNK
from urllib.parse import parse_qs, urlencode, urlsplit

REPOSITORY = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURE = REPOSITORY / "Tests/CPAQuotasKitTests/Fixtures/rehearsal.json"
DEFAULT_FOLDER = REPOSITORY / "local/rehearsal"
# As pastas em `~/Library/Application Support` onde o ensaio nunca escreve: a
# desta app e a da app da Fleet, que é outra instalação.
APP_FOLDERS = ("CPA Management v3 Quotas", "CPA Quotas")
DEFAULT_PORTS = (18317, 18318, 18319)

# O único endereço: o ensaio nunca sai deste Mac.
ADDRESS = "127.0.0.1"
POOLS = ("personal", "work", "studio")
SETTINGS_FILE = "settings.json"

MANAGEMENT = "/v8/management"
LISTING = MANAGEMENT + "/credentials"
STATUS_WRITE = MANAGEMENT + "/credentials/status"
FIELDS_WRITE = MANAGEMENT + "/credentials/fields"
AUTH_URL = MANAGEMENT + "/oauth/auth-url"
CALLBACK = MANAGEMENT + "/oauth/callback"
SIGN_IN_STATUS = MANAGEMENT + "/oauth/status"
SIGN_IN_SESSION = MANAGEMENT + "/oauth/session"

# Para onde o provider devolve o browser depois do início de sessão.
RETURN_ADDRESS = {
    "claude": "http://localhost:54545/callback",
    "codex": "http://localhost:1455/auth/callback",
}
# O tempo que o serviço espera por um início de sessão.
SIGN_IN_WINDOW = 300
WRONG_ACCOUNT = "Authenticated account does not match target credential"

RELATIVE_TIME = re.compile(r"\{\{(iso|epoch)([+-])([0-9]{1,6})([smhd])\}\}")
UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def resolve_times(text, now):
    """Troca cada hora relativa da fixture pela hora que ela dá agora, como o
    transporte dos dados fictícios faz (`FixtureTransport.resolvingTimes`)."""

    def replace(match):
        kind, sign, number, unit = match.groups()
        offset = int(number) * UNIT_SECONDS[unit] * (-1 if sign == "-" else 1)
        moment = now + timedelta(seconds=offset)
        if kind == "iso":
            return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        return str(round(moment.timestamp()))

    return RELATIVE_TIME.sub(replace, text)


class Pool:
    """O estado de um pool: as contas, as sessões de início de sessão e as
    alavancas. Um só cadeado para os três pools: os pedidos tratam-se um de
    cada vez."""

    def __init__(self, name, port, key, answer):
        self.name = name
        self.port = port
        self.key = key
        self.status = answer.get("status", 200)
        self.headers = dict(answer.get("headers", {}))
        body = answer.get("body")
        if not isinstance(body, dict) or not isinstance(body.get("files"), list):
            raise ValueError(f"{name}: the fixture answer has no files")
        self.accounts = body["files"]
        # Os campos que uma escrita em `credentials/fields` trouxe a mais, por
        # conta: o serviço grava-os, mas a listagem que a app lê não os mostra.
        self.extra_fields = {}
        self.sessions = {}
        # As alavancas por disparar.
        self.failing_write = None
        self.delays = []

    def account(self, name):
        """A conta pelo `name`, ou pelo `id`, como o serviço a procura."""
        for account in self.accounts:
            if account.get("name") == name or account.get("id") == name:
                return account
        return None


LOCK = threading.Lock()


def json_answer(status, fields):
    return status, {"Content-Type": "application/json"}, json.dumps(fields).encode()


def error(status, message):
    return json_answer(status, {"error": message})


def body_fields(raw):
    try:
        fields = json.loads(raw or b"{}")
    except ValueError:
        return None
    return fields if isinstance(fields, dict) else None


# --- As rotas da API de gestão -------------------------------------------------


def listing(pool, query, body):
    text = json.dumps({"files": pool.accounts})
    resolved = resolve_times(text, datetime.now(timezone.utc)).encode()
    return pool.status, dict(pool.headers), resolved


def write(pool, path, fields):
    """As duas escritas. Cada uma aplica-se no próprio pedido."""
    if fields is None:
        return error(400, "invalid body")
    name = fields.get("name")
    if not isinstance(name, str) or not name:
        return error(400, "name is required")
    if path == STATUS_WRITE and not isinstance(fields.get("disabled"), bool):
        return error(400, "disabled is required")
    account = pool.account(name)
    if account is None:
        return error(404, "auth file not found")
    lever = pool.failing_write
    if lever is not None:
        if lever["skip"] > 0:
            lever["skip"] -= 1
        else:
            pool.failing_write = None
            log(pool, f"lever: write refused with {lever['status']}")
            return error(lever["status"], "rehearsal: write failed")
    if path == STATUS_WRITE:
        disabled = fields["disabled"]
        account["disabled"] = disabled
        # Reativar devolve a conta a ativa, sem a mensagem nem a marca de indisponível.
        account["status"] = "disabled" if disabled else "active"
        if not disabled:
            account["unavailable"] = False
        return json_answer(200, {"status": "ok", "disabled": disabled})
    for field, value in fields.items():
        if field == "name":
            continue
        if field == "priority" and isinstance(value, int) and not isinstance(value, bool):
            account["priority"] = value
        else:
            # O serviço grava como campo da conta qualquer outra chave que
            # receba, e não valida o valor. Fica à parte, como no falso de
            # `swift test`: a app só envia `name` e `priority`.
            pool.extra_fields.setdefault(account["name"], {})[field] = value
            log(pool, f"write: kept an extra field {field!r}")
    return json_answer(200, {"status": "ok"})


def auth_url(pool, query, body):
    provider = first(query, "provider")
    name = first(query, "name")
    if provider not in RETURN_ADDRESS:
        return error(400, "unsupported provider")
    account = None
    if name:
        account = pool.account(name)
        if account is None:
            return error(404, "auth file not found")
        if account.get("provider") != provider:
            return error(400, "provider does not match target credential")
    state = secrets.token_urlsafe(16)
    pool.sessions[state] = {
        # Sem `name` a sessão não tem alvo, e a resposta não traz `target_auth_id`.
        "name": account["name"] if account else None,
        "provider": provider,
        "status": "wait",
        "error": None,
        "started": time.monotonic(),
        "codes": {},
    }
    url = f"http://{ADDRESS}:{pool.port}/rehearsal/sign-in?{urlencode({'state': state})}"
    answer = {"status": "ok", "url": url, "state": state}
    if account:
        answer["target_auth_id"] = account["id"]
    return json_answer(200, answer)


def callback(pool, query, body):
    fields = body_fields(body) or {}
    state = fields.get("state")
    code = fields.get("code")
    returned = fields.get("redirect_url")
    if isinstance(returned, str):
        returned_query = parse_qs(urlsplit(returned).query)
        state = state or first(returned_query, "state")
        code = code or first(returned_query, "code")
    session = pool.sessions.get(state or "")
    if session is None:
        return error(404, "unknown or expired state")
    if not code:
        return error(400, "code is required")
    expire(session)
    if session["status"] != "wait":
        return error(409, "oauth flow is not pending")
    identity = session["codes"].get(code)
    if identity == "expected":
        session["status"] = "ok"
        account = pool.account(session["name"]) if session["name"] else None
        if account is not None:
            # A conta volta a ter um token válido, com os campos do operador intactos.
            account.update(
                {
                    "status": "active",
                    "unavailable": False,
                    "requires_sign_in": False,
                    "renewal_state": "renewal_verified",
                    "access_token_expires_at": "{{iso+8h}}",
                }
            )
    elif identity == "other":
        # Outra identidade: o serviço recusa sem gravar nada.
        session["status"] = "error"
        session["error"] = WRONG_ACCOUNT
    else:
        # Um código que esta sessão não deu não se troca por um token.
        session["status"] = "error"
        session["error"] = "Failed to exchange authorization code"
    return json_answer(200, {"status": "ok"})


def sign_in_status(pool, query, body):
    session = pool.sessions.get(first(query, "state") or "")
    if session is None:
        return error(404, "unknown or expired state")
    expire(session)
    answer = {"status": session["status"]}
    if session["error"]:
        answer["error"] = session["error"]
    return json_answer(200, answer)


def sign_in_session(pool, query, body):
    if pool.sessions.pop(first(query, "state") or "", None) is None:
        return error(404, "unknown or expired state")
    return json_answer(200, {"status": "ok"})


def expire(session):
    """Ao fim de 5 minutos sem retorno, o serviço dá o início de sessão por falhado."""
    if session["status"] == "wait" and time.monotonic() - session["started"] > SIGN_IN_WINDOW:
        session["status"] = "error"
        session["error"] = "Timeout waiting for OAuth callback"


def first(query, name):
    values = query.get(name)
    return values[0] if values else None


# --- A página que faz de provider ----------------------------------------------
#
# Os textos desta página são de uma ferramenta de desenvolvimento, e não da
# interface da app: ficam fora da TXT-1 e da tabela «Vocabulário» do ADR 0003.


def sign_in_page(pool, query):
    state = first(query, "state") or ""
    session = pool.sessions.get(state)
    if session is None:
        return page(404, "<p>Unknown or expired sign-in.</p>")
    account = (pool.account(session["name"]) if session["name"] else None) or {}
    email = escape(str(account.get("email", "the expected account")))
    links = "".join(
        f'<p><a href="/rehearsal/sign-in/return?{escape(urlencode({"state": state, "identity": identity}))}">'
        f"{label}</a></p>"
        for identity, label in (("expected", f"Sign in as {email}"), ("other", "Sign in as another account"))
    )
    return page(200, f"<h1>Rehearsal sign-in · {escape(pool.name)}</h1>{links}")


def sign_in_return(pool, query):
    """A escolha na página: o browser volta à porta de retorno do provider, com
    um código que diz ao servidor que identidade entrou."""
    session = pool.sessions.get(first(query, "state") or "")
    identity = first(query, "identity")
    if session is None or identity not in ("expected", "other"):
        return page(404, "<p>Unknown or expired sign-in.</p>")
    code = f"rehearsal-{identity}-{secrets.token_urlsafe(8)}"
    session["codes"][code] = identity
    state = first(query, "state")
    location = RETURN_ADDRESS[session["provider"]] + "?" + urlencode({"code": code, "state": state})
    return 302, {"Location": location, "Content-Length": "0"}, b""


def page(status, content):
    html = f"<!doctype html><meta charset='utf-8'><title>Rehearsal sign-in</title>{content}"
    return status, {"Content-Type": "text/html; charset=utf-8"}, html.encode()


# --- As alavancas ----------------------------------------------------------------


def lever_fail_next_write(pool, query):
    try:
        skip = int(first(query, "skip") or 0)
        status = int(first(query, "status") or 500)
    except ValueError:
        return error(400, "skip and status are numbers")
    # 401 e 403 deixavam o pool sem acesso na app até a chave mudar, isto é,
    # até o servidor arrancar outra vez: não são uma escrita que falha.
    if skip < 0 or not 400 <= status <= 599 or status in (401, 403):
        return error(400, "skip is 0 or more and status is 400 to 599, but not 401 or 403")
    pool.failing_write = {"skip": skip, "status": status}
    return json_answer(200, levers(pool))


def lever_delay(pool, query):
    route = first(query, "route") or "write"
    try:
        seconds = float(first(query, "seconds") or "")
    except ValueError:
        return error(400, "seconds is a number")
    if route not in ("write", "listing", "sign-in", "any") or not 0 < seconds <= 600:
        return error(400, "route is write, listing, sign-in or any, and seconds is up to 600")
    pool.delays.append({"route": route, "seconds": seconds})
    return json_answer(200, levers(pool))


def levers(pool):
    return {"pool": pool.name, "failNextWrite": pool.failing_write, "delays": pool.delays}


def route_of(method, path):
    """A rota a que uma alavanca de atraso se aplica."""
    if method == "GET" and path == LISTING:
        return "listing"
    if method == "PATCH" and path in (STATUS_WRITE, FIELDS_WRITE):
        return "write"
    if path.startswith(MANAGEMENT + "/oauth/"):
        return "sign-in"
    return None


def take_delay(pool, route):
    if route is None:
        return 0
    for index, delay in enumerate(pool.delays):
        if delay["route"] in (route, "any"):
            del pool.delays[index]
            return delay["seconds"]
    return 0


# --- O servidor ------------------------------------------------------------------

ROUTES = {
    ("GET", LISTING): listing,
    ("GET", AUTH_URL): auth_url,
    ("GET", SIGN_IN_STATUS): sign_in_status,
    ("DELETE", SIGN_IN_SESSION): sign_in_session,
}


def log(pool, line):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {pool.name}: {line}", flush=True)


def handler_for(pool):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "rehearsal-server"

        def do_GET(self):
            self.handle_request("GET")

        def do_POST(self):
            self.handle_request("POST")

        def do_PATCH(self):
            self.handle_request("PATCH")

        def do_DELETE(self):
            self.handle_request("DELETE")

        def handle_request(self, method):
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            with LOCK:
                answer = self.answer(method, path, query, body)
                delay = take_delay(pool, route_of(method, path)) if path.startswith(MANAGEMENT) else 0
            if delay:
                log(pool, f"lever: answer to {method} {path} delayed {delay:g} s")
                time.sleep(delay)
            status, headers, content = answer
            log(pool, f"{method} {path} {status}")
            try:
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                if "Content-Length" not in headers:
                    self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                # Quem pediu já desistiu: a app corta aos 5 s.
                log(pool, f"{method} {path}: the client had already left")

        def answer(self, method, path, query, body):
            if path.startswith("/rehearsal/"):
                return self.rehearsal(method, path, query)
            if not path.startswith(MANAGEMENT + "/"):
                return error(404, "not found")
            # A entrega do retorno não passa pela chave de gestão: protege-a o `state`.
            if (method, path) == ("POST", CALLBACK):
                return callback(pool, query, body)
            authorization = self.headers.get("Authorization", "")
            given = authorization[len("Bearer "):] if authorization.startswith("Bearer ") else ""
            given = given or self.headers.get("X-Management-Key", "")
            if not given:
                return error(401, "missing management key")
            if not secrets.compare_digest(given, pool.key):
                return error(401, "invalid management key")
            if method == "PATCH" and path in (STATUS_WRITE, FIELDS_WRITE):
                return write(pool, path, body_fields(body))
            route = ROUTES.get((method, path))
            return route(pool, query, body) if route else error(404, "not found")

        def rehearsal(self, method, path, query):
            if (method, path) == ("GET", "/rehearsal/sign-in"):
                return sign_in_page(pool, query)
            if (method, path) == ("GET", "/rehearsal/sign-in/return"):
                return sign_in_return(pool, query)
            if (method, path) == ("POST", "/rehearsal/fail-next-write"):
                return lever_fail_next_write(pool, query)
            if (method, path) == ("POST", "/rehearsal/delay"):
                return lever_delay(pool, query)
            if (method, path) == ("GET", "/rehearsal/levers"):
                return json_answer(200, levers(pool))
            return error(404, "not found")

        def log_message(self, format, *args):
            # Cada pedido já fica escrito, sem os parâmetros: não se repete aqui.
            pass

    return Handler


def write_settings(folder, pools):
    """As definições da pasta do ensaio: a porta e a chave fictícia de cada pool."""
    folder.mkdir(parents=True, exist_ok=True)
    settings = {pool.name: {"address": ADDRESS, "port": pool.port, "key": pool.key} for pool in pools}
    path = folder / SETTINGS_FILE
    temporary = folder / (SETTINGS_FILE + ".tmp")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        json.dump(settings, file, indent=2)
        file.write("\n")
    temporary.replace(path)
    return path


def identity(path):
    """A identidade de uma pasta no disco: o dispositivo e o inode. Dois caminhos
    para a mesma pasta (um atalho, `/System/Volumes/Data`, outras maiúsculas)
    dão a mesma. `None` quando o caminho não existe."""
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_dev, status.st_ino


# O maior número de atalhos seguidos, o mesmo do sistema (`MAXSYMLINKS`): como
# ele, desiste de um ciclo.
MAXIMUM_LINKS = 32


def physical_path(path):
    """Um caminho completo tal como o disco o lê, como faz a app (`PhysicalPath`):
    a pasta mais funda que existe, sem atalhos, e os nomes que lhe faltam, sem
    `.` nem `..`. Resolve um nome de cada vez: um atalho troca-se pelo destino,
    mesmo pendente, e um «..» sobe a partir de onde o caminho chegou no disco.

    `None` quando o disco não o deixa ler até ao fim: mais atalhos seguidos do
    que o sistema segue (um ciclo, ou uma cadeia longa), um nome que não se
    consegue ler por outra razão que não faltar, ou um atalho ilegível."""
    pending = [name for name in path.split("/") if name][::-1]
    current, rest, links = "/", [], 0
    while pending:
        name = pending.pop()
        if name == ".":
            continue
        if name == "..":
            # Numa parte que ainda não existe, «..» desfaz o nome anterior.
            if rest:
                rest.pop()
            else:
                current = os.path.dirname(current)
            continue
        if rest:
            rest.append(name)
            continue
        candidate = os.path.join(current, name)
        try:
            status = os.lstat(candidate)
        except FileNotFoundError:
            rest.append(name)
            continue
        except OSError:
            # Só um nome que falta fica por criar; outra falha não se lê.
            return None
        if S_ISLNK(status.st_mode):
            if links >= MAXIMUM_LINKS:
                return None
            try:
                target = os.readlink(candidate)
            except OSError:
                return None
            links += 1
            if target.startswith("/"):
                current = "/"
            pending += [name for name in target.split("/") if name][::-1]
            continue
        current = candidate
    return current, rest


def comparable_name(name):
    """Um nome que ainda não existe, como o disco do Mac o compara: sem
    distinguir maiúsculas nem a forma dos acentos. Dobra as maiúsculas como o
    Unicode as dobra, e não só para minúsculas: o «ſ» conta como «s»."""
    return unicodedata.normalize("NFC", name).casefold()


def is_inside_app_folder(folder, name):
    """A pasta é a pasta da app com o nome dado, ou fica dentro dela. Escrever aí as
    definições do ensaio levava a app do dia a dia a enviar as chaves de
    gestão verdadeiras a este servidor.

    `folder` é o caminho que se vai escrever, já lido no disco por
    `physical_path`. Compara pela identidade, e não pelo texto: sobe da pasta
    mais funda que existe até `/` e, se uma delas é a pasta da app, recusa. Com
    a pasta da app ainda por criar, compara com a sua pasta mais funda que
    existe, seguida dos nomes que lhe faltam, como faz a app
    (`Rehearsal.isInside`). Sem caminho no disco para uma das duas pastas, ou
    sem identidade para uma pasta a comparar, não se arrisca: recusa."""
    app = physical_path(str(Path.home() / "Library/Application Support" / name))
    if app is None or folder is None:
        return True
    app_existing, app_missing = app
    app_identity = identity(app_existing)
    if app_identity is None:
        return True
    missing = [comparable_name(name) for name in app_missing]
    path, below = folder
    while True:
        here = identity(path)
        if here is None or (here == app_identity and [comparable_name(name) for name in below][: len(missing)] == missing):
            return True
        parent = os.path.dirname(path)
        if parent == path:
            return False
        below = [os.path.basename(path)] + below
        path = parent


def parse_ports(text):
    ports = tuple(int(port) for port in text.split(","))
    if len(ports) != 3 or len(set(ports)) != 3 or not all(1024 <= port <= 65535 for port in ports):
        raise argparse.ArgumentTypeError("three different ports from 1024 to 65535")
    return ports


def main(arguments):
    parser = argparse.ArgumentParser(description="The fake management server of the rehearsal.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER)
    parser.add_argument("--ports", type=parse_ports, default=DEFAULT_PORTS)
    options = parser.parse_args(arguments)
    # O caminho que se confere é o que se escreve, lido no disco. Antes de
    # escrever seja o que for: o ensaio nunca chega ao que a app guardou. Um
    # caminho relativo junta-se como texto, para os «..» se lerem no disco.
    folder = physical_path(os.path.join(os.getcwd(), os.path.expanduser(str(options.folder))))
    if folder is None:
        parser.error("--folder cannot be read on disk: a loop of links, too many links or no permission")
    if any(is_inside_app_folder(folder, name) for name in APP_FOLDERS):
        parser.error("--folder cannot use the app's folder")
    folder = Path(folder[0]).joinpath(*folder[1])

    fixture = json.loads(options.fixture.read_text(encoding="utf-8"))
    pools = []
    for name, port in zip(POOLS, options.ports):
        if name not in fixture:
            parser.error(f"the fixture has no {name} pool")
        key = f"rehearsal-{name}-{secrets.token_hex(8)}"
        pools.append(Pool(name, port, key, fixture[name]))

    servers = [ThreadingHTTPServer((ADDRESS, pool.port), handler_for(pool)) for pool in pools]
    settings = write_settings(folder, pools)
    for server in servers:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Rehearsal folder: {settings.parent}")
    for pool in pools:
        print(f"{pool.name}: http://{ADDRESS}:{pool.port}")
    print("Ctrl-C stops the server.", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        for server in servers:
            server.shutdown()
            server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
