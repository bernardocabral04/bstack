"""Adaptador stdio do T3. Sem registos de pedidos, respostas ou credenciais."""
import asyncio
import json
import os
import re
from pathlib import Path
import shutil
import signal
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_paths
import installation
import native_plugins
import plugin_runtime
import plugins
from skill_sources import tree_id

HOME = Path.home().resolve()
ROOT = Path(os.environ.get("AGENT_HOME_DIR") or HOME / ".agents")
if not ROOT.is_absolute() or ROOT.resolve() != ROOT:
    sys.exit("AGENT_HOME_DIR must be an absolute path without symlinks")
CODEX = Path(os.environ.get("CODEX_HOME") or HOME / ".codex").absolute()
THREADS = {"thread/start", "thread/resume", "thread/fork"}
LIMIT = 512 * 1024 * 1024


def executable():
    for path in (shutil.which("codex"), HOME / ".local/bin/codex", HOME / ".bun/bin/codex",
                 Path("/opt/homebrew/bin/codex")):
        if path and Path(path).is_absolute() and os.access(path, os.X_OK):
            return str(path)
    sys.exit("Codex indisponível.")


def filtered_id(folder, skills):
    dest, _ = plugin_runtime.filtered(folder, skills, {}, "codex", None, CODEX)
    return dest.parent.name + "@" + dest.parents[1].name


def selection(cwd):
    """Só acrescenta skills verificadas. O Codex continua a gerir os plugins globais."""
    if not cwd or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        return {}
    def read(name):
        return json.loads((ROOT / name).read_bytes())
    index = read("contexts/index.json")
    target = context_paths.resolve_path(index, HOME, None, True, Path(cwd).resolve())
    groups = plugins.Catalog(ROOT, read("config.json"), index, read("skills-lock.json"))
    if "codex" not in groups.active or CODEX != HOME / ".codex":
        return {}
    public = native_plugins.selection(groups)
    receipt = read(".local/native-codex.json")
    extra = {}
    for key, skills, agents, _ in groups.selected(target):
        if not skills or public.get(key):
            continue
        folder, docs = plugin_runtime.validate(groups, key, "codex")
        if len(skills) == len(groups.items[key]["skills"]) and len(agents) == len(docs):
            meta = receipt[key]
            version = meta["version"]
            cache = installation.directory(CODEX / "plugins/cache" / native_plugins.MARKET / key)
            if (list(cache.iterdir()) != [cache / version] or (cache / version).is_symlink()
                    or tree_id(folder).hex() != meta["tree"] or tree_id(cache / version).hex() != meta["tree"]):
                raise ValueError("Cache nativa divergente.")
            plugin_id = key + native_plugins.SUFFIX
        else:
            plugin_id = filtered_id(folder, skills)
        extra[plugin_id] = {key + ":" + s for s in skills}
    standalone = [s for s in groups.capabilities(target)["enabled"]["skills"]
                  if ":" not in s and s not in groups.global_skills]
    if standalone:
        for name in standalone:
            tree_id(groups.folder(name))
        extra[filtered_id(ROOT / "capabilities", standalone)] = {"standalone:" + s for s in standalone}
    return extra


async def resolve(cwd):
    try:
        return await asyncio.to_thread(selection, cwd)
    except Exception:
        print("Agent Home · seleção indisponível, mantidas as skills nativas.", file=sys.stderr)
        return {}


def encode(message):
    return json.dumps(message, separators=(",", ":")).encode() + b"\n"


async def stop(child):
    if child.returncode is None:
        child.terminate()
        try:
            await asyncio.wait_for(child.wait(), 2)
        except asyncio.TimeoutError:
            child.kill()
            await child.wait()


async def launch(command, env=None):
    return await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=LIMIT, env=env)


async def discover(binary, cwd, extra):
    """Sonda independente. Nunca ativa plugins de projeto no servidor partilhado."""
    args = [binary, "app-server"]
    for key in extra:
        args.extend(["-c", f"plugins.{key}.enabled=true"])
    env = {key: os.environ[key] for key in ("HOME", "PATH", "CODEX_HOME", "TMPDIR", "LANG")
           if key in os.environ}
    child = await launch(args, env)
    async def request(number, method, params):
        child.stdin.write(encode(dict(id=number, method=method, params=params)))
        while line := await child.stdout.readline():
            reply = json.loads(line)
            if reply.get("id") == number:
                return reply["result"]
        raise EOFError
    try:
        await request(1, "initialize", {"clientInfo": {"name": "agent-home", "version": "1"}})
        child.stdin.write(encode({"method": "initialized"}))
        result = await request(2, "skills/list", {"cwds": [cwd], "forceReload": True})
        return [s for row in result["data"] if row["cwd"] == cwd for s in row["skills"]
                if s["name"] in extra.get(s.get("pluginId"), ())]
    finally:
        await stop(child)


def qualify_labels(row):
    # O T3 dá prioridade ao título de agents/openai.yaml sobre o nome qualificado.
    for skill in row["skills"]:
        plugin, _, market = (skill.get("pluginId") or "").partition("@")
        label = skill.get("interface")
        if (re.fullmatch(r"agent-home-(local|[0-9a-f]{20})", market) and skill["name"].startswith(plugin + ":")
                and label and label.get("displayName")):
            label["displayName"] = skill["name"]


async def augment(binary, row):
    extra = await resolve(row.get("cwd"))
    if not extra:
        return
    try:
        entries = await asyncio.wait_for(discover(binary, row["cwd"], extra), 5)
        names = {s["name"].casefold() for s in row["skills"]}
        row["skills"].extend(s for s in entries if s["name"].casefold() not in names)
    except Exception:
        print("Agent Home · consulta de skills incompleta.", file=sys.stderr)


def override(params, extra):
    config = dict(params.get("config") or {})
    for key in extra:
        if key not in (config.get("plugins") or {}) and "plugins." + key not in config:
            config.setdefault(f"plugins.{key}.enabled", True)
    if extra:
        params["config"] = config


class Bridge:
    def __init__(self, binary, child):
        self.binary = binary
        self.child = child
        self.pending = set()
        self.reads = {}

    async def cwd(self, params):
        if params.get("cwd") or not params.get("threadId"):
            return params.get("cwd")
        # Na retoma o T3 pode omitir a pasta, mesmo após reiniciar o servidor.
        token = "agent-home-" + uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.reads[token] = future
        self.child.stdin.write(encode(dict(id=token, method="thread/read",
            params=dict(threadId=params["threadId"], includeTurns=False))))
        try:
            return await asyncio.wait_for(asyncio.shield(future), 4)
        except asyncio.TimeoutError:
            return None

    async def requests(self, source):
        while raw := await source.readline():
            # Deixa passar as mensagens da conversa sem descodificar os seus conteúdos.
            if b'"thread/' not in raw and b'"skills/list"' not in raw:
                self.child.stdin.write(raw)
                await self.child.stdin.drain()
                continue
            message = json.loads(raw)
            method = message.get("method")
            if method == "skills/list":
                self.pending.add(message["id"])
            elif method in THREADS:
                params = message.get("params")
                if isinstance(params, dict):
                    extra = await resolve(await self.cwd(params))
                    if extra:
                        override(params, extra)
                        raw = encode(message)
            self.child.stdin.write(raw)
            await self.child.stdin.drain()

    async def responses(self):
        while raw := await self.child.stdout.readline():
            if self.pending or self.reads:
                message = json.loads(raw)
                if "method" not in message and "id" in message:
                    token = message["id"]
                    result = message.get("result") or {}
                    if token in self.reads:
                        self.reads.pop(token).set_result(result.get("thread", {}).get("cwd"))
                        continue
                    if token in self.pending:
                        self.pending.remove(token)
                        if "data" in result:
                            for row in result["data"]:
                                await augment(self.binary, row)
                                qualify_labels(row)
                            raw = encode(message)
            sys.stdout.buffer.write(raw)
            sys.stdout.buffer.flush()


async def run(binary, args):
    source = asyncio.StreamReader(limit=LIMIT)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(source), sys.stdin.buffer)
    child = await launch([binary, *args])
    bridge = Bridge(binary, child)
    current = asyncio.current_task()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, current.cancel)
    tasks = [asyncio.create_task(bridge.requests(source)), asyncio.create_task(bridge.responses())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        return child.returncode or 0
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await stop(child)


if __name__ == "__main__":
    binary = executable()
    args = sys.argv[1:]
    if args[:1] != ["app-server"] or any(a in ("--version", "--help", "-h") for a in args):
        os.execv(binary, [binary, *args])
    try:
        sys.exit(asyncio.run(run(binary, args)))
    except (asyncio.CancelledError, BrokenPipeError):
        pass
    except Exception:
        sys.exit("Agent Home · falhou a comunicação com o Codex.")
