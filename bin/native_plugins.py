"""Instala os plugins dos dois catálogos locais, sem executar CLIs nos hooks."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil

from installation import directory, json_text, present, target
from plugin_runtime import validate
from plugins import require
from skill_sources import tree_id

MARKET = "agent-home-local"
SUFFIX = "@" + MARKET


def selection(groups):
    """Só ativa no utilizador um plugin inteiro e invariável em todos os âmbitos."""
    scopes = [None, *(Path(key) for key in groups.contexts)]
    complete = []
    for scope in scopes:
        complete.append({key for key, skills, agents, _ in groups.selected(scope)
                         if (skills or agents) and len(skills) == len(groups.items[key]["skills"])
                         and len(agents) == len(groups.items[key]["delegations"])})
    return {key: all(key in names for names in complete) for key in sorted(set.union(*complete))}


def parse_toml(text):
    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib
        except ImportError:
            raise ValueError("Para configurar o Codex usa Python 3.11+ ou instala tomli.") from None

    try:
        return tomllib.loads(text)
    except ValueError:
        raise ValueError("Preservada configuração TOML inválida no Codex.") from None


def remote_blocks(settings, cache):
    """O Codex pode carregar os plugins da conta depois da primeira consulta de skills."""
    names = settings.get("disabledRemotePlugins", [])
    require(isinstance(names, list) and all(isinstance(s, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]*", s)
            for s in names), "Revê harnesses.codex.disabledRemotePlugins em config.json.")
    blocked = set(names)
    if settings.get("features", {}).get("remote_plugin") is False and cache.is_dir():
        blocked.update(p.name for p in cache.iterdir() if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", p.name)
                       and not p.is_symlink() and p.is_dir())
    return [name + "@openai-curated-remote" for name in sorted(blocked)]


def codex_config(text, root, enabled, previous=(), blocked=()):
    """O TOML identifica as entradas. Só reescreve as linhas que o Agent Home possui."""
    expected = parse_toml(text)
    market = {"source_type": "local", "source": str(root)}
    markets = expected.get("marketplaces", {})
    plugins = expected.get("plugins", {})
    require(isinstance(markets, dict) and isinstance(plugins, dict), "Preservada configuração do Codex.")
    require(MARKET not in markets or markets[MARKET] == market, "Preservado marketplace externo no Codex.")
    owned = {key + SUFFIX for key in set(previous) | set(enabled)}
    current = {key: value for key, value in plugins.items() if key.endswith(SUFFIX)}
    require((not current or MARKET in markets) and current.keys() <= owned,
            "Preservado registo personalizado no Codex.")
    current.update({key: plugins[key] for key in blocked if key in plugins})
    require(all(
        isinstance(spec, dict) and set(spec) == {"enabled"} and isinstance(spec["enabled"], bool)
        for spec in current.values()), "Preservado registo personalizado no Codex.")

    # Mantém tabelas intercaladas, comentários e formatação de terceiros. A comparação
    # final também protege contra falsos cabeçalhos dentro de strings multilinha.
    desired = {key + SUFFIX: {"enabled": flag} for key, flag in enabled.items()}
    desired.update({key: {"enabled": False} for key in blocked})
    lines = text.splitlines(keepends=True)
    kept = []
    section = None
    seen = set()
    for line in lines:
        stripped = line.strip()
        if stripped in ("# agent-home-local begin", "# agent-home-local end"):
            continue
        if stripped.startswith("["):
            section = None
            match = re.fullmatch(r"""\[\s*(marketplaces|plugins)\s*\.\s*(["']?)([\w@-]+)\2\s*\]\s*(?:#.*)?""", stripped)
            if match:
                name, key = match[1], match[3]
                if (name == "marketplaces" and key == MARKET) or (name == "plugins" and key in current):
                    section = key
                    seen.add(key)
        if section and stripped and not stripped.startswith("#"):
            if section == MARKET and enabled:
                kept.append(line)
            elif section in desired:
                if not stripped.startswith("["):
                    line = re.sub(r"^(\s*enabled\s*=\s*)(?:true|false)\b",
                                  lambda m: m[1] + str(desired[section]["enabled"]).lower(), line)
                kept.append(line)
            continue
        kept.append(line)

    require(seen == set(current) | ({MARKET} if MARKET in markets else set()),
            "Preservado formato personalizado no Codex.")
    result = "".join(kept)
    additions = []
    if enabled and MARKET not in markets:
        additions.extend([f"[marketplaces.{MARKET}]", 'source_type = "local"',
                          "source = " + json.dumps(str(root), ensure_ascii=False)])
    for key, spec in desired.items():
        if key not in current:
            additions.extend([f'[plugins."{key}"]', 'enabled = ' + str(spec["enabled"]).lower()])
    if additions:
        if result and not result.endswith("\n"):
            result += "\n"
        result += "\n".join(additions) + "\n"

    for key in current:
        del plugins[key]
    plugins.update(desired)
    if enabled:
        markets[MARKET] = market
        expected.update(marketplaces=markets, plugins=plugins)
    else:
        markets.pop(MARKET, None)
        if blocked:
            expected["plugins"] = plugins
    actual = parse_toml(result)
    for name in ("plugins", "marketplaces"):
        if expected.get(name) == {} and name not in actual:
            del expected[name]
    require(actual == expected, "Preservada configuração personalizada no Codex.")
    return result


def codex_features(text, features):
    """Fixa as funcionalidades declaradas em [features] sem tocar nas restantes linhas."""
    require(isinstance(features, dict) and all(re.fullmatch("[a-z0-9_]+", str(key)) and isinstance(flag, bool)
            for key, flag in features.items()), "Revê harnesses.codex.features em config.json.")
    expected = parse_toml(text)
    table = expected.get("features", {})
    require(isinstance(table, dict), "Preservada configuração do Codex.")
    pending = {key: flag for key, flag in features.items() if table.get(key) is not flag}
    if not pending:
        return text
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start = next((i for i, line in enumerate(lines)
                  if re.fullmatch(r"\[\s*features\s*\]\s*(?:#.*)?", line.strip())), None)
    if start is None:
        lines.append("[features]\n")
        start = len(lines) - 1
    stop = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    for i in range(start + 1, stop):
        match = re.match(r"(\s*([a-z0-9_]+)\s*=\s*)(?:true|false)\b", lines[i])
        if match and match[2] in pending:
            lines[i] = match[1] + str(pending.pop(match[2])).lower() + lines[i][match.end():]
    lines[start + 1:start + 1] = [f"{key} = {str(flag).lower()}\n" for key, flag in pending.items()]
    result = "".join(lines)
    expected["features"] = {**table, **features}
    require(parse_toml(result) == expected, "Preservada configuração personalizada no Codex.")
    return result


def claude_config(plan, home, root, enabled, versions, fixed=None):
    """`fixed` são as definições booleanas declaradas em harnesses.claude.settings."""
    fixed = fixed or {}
    require(isinstance(fixed, dict) and all(re.fullmatch("[A-Za-z][A-Za-z0-9]*", str(key)) and isinstance(flag, bool)
            for key, flag in fixed.items()), "Revê harnesses.claude.settings em config.json.")
    config = home / ".claude"
    settings = config / "settings.json"
    markets = config / "plugins/known_marketplaces.json"
    installed = config / "plugins/installed_plugins.json"
    user = plan.read_json(settings)
    user.update(fixed)
    known = plan.read_json(markets)
    registry = plan.read_json(installed, {"version": 2, "plugins": {}})
    require(registry.get("version") == 2 and isinstance(registry.get("plugins"), dict),
            "Formato do registo de plugins do Claude desconhecido.")
    flags = user.setdefault("enabledPlugins", {})
    extra = user.setdefault("extraKnownMarketplaces", {})
    entries = registry["plugins"]
    source = dict(source="directory", path=str(root))
    require(isinstance(flags, dict) and isinstance(extra, dict)
            and (MARKET not in extra or extra[MARKET].get("source") == source)
            and (MARKET not in known or known[MARKET].get("source") == source
                 and known[MARKET].get("installLocation") == str(root)),
            "Preservado marketplace externo no Claude.")
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if enabled:
        extra.setdefault(MARKET, dict(source=source))
        known.setdefault(MARKET, dict(source=source, installLocation=str(root), lastUpdated=now))
    else:
        extra.pop(MARKET, None)
        known.pop(MARKET, None)
    for identifier in set(entries) | set(flags):
        if not identifier.endswith(SUFFIX):
            continue
        key = identifier[:-len(SUFFIX)]
        rows = entries.get(identifier, [])
        require(not rows or len(rows) == 1 and rows[0].get("scope") == "user"
                and Path(rows[0]["installPath"]).parent == config / "plugins/cache" / MARKET / key,
                f"Preservada instalação personalizada no Claude de {key}.")
        if key not in enabled:
            entries.pop(identifier, None)
            flags.pop(identifier, None)
    for key, active in enabled.items():
        identifier = key + SUFFIX
        flags[identifier] = active
        previous = entries.get(identifier) or [{}]
        version = versions[key]
        path = config / "plugins/cache" / MARKET / key / version
        if previous[0].get("installPath") != str(path) or previous[0].get("version") != version:
            entries[identifier] = [dict(scope="user", version=version, installPath=str(path),
                installedAt=previous[0].get("installedAt", now), lastUpdated=now,
                entryDeclarations=dict(strict=True, relativeSource="./plugins/" + key))]
    for path, data in ((markets, known), (installed, registry), (settings, user)):
        plan.write_json(path, data)


def old_cache(path, src):
    """Só adota a vista anterior se todas as ligações e o manifesto coincidirem."""
    manifest = Path(".codex-plugin/plugin.json")
    links = {p.name: p for p in src.iterdir() if p.is_dir() and not p.name.startswith(".")}
    return ({p.name for p in path.iterdir()} == set(links) | {".codex-plugin"}
            and directory(path / manifest).read_bytes() == (src / manifest).read_bytes()
            and set((path / manifest.parent).iterdir()) == {path / manifest}
            and all(target(path / k) == v for k, v in links.items()))


class Plan:
    def __init__(self):
        self.original = {}
        self.files = {}
        self.copies = {}
        self.previous = {}

    def read(self, path):
        directory(path)
        if path not in self.original:
            self.original[path] = path.read_bytes() if path.exists() else None
        return self.original[path]

    def read_json(self, path, default=None):
        data = self.read(path)
        doc = json.loads(data) if data is not None else (default or {})
        require(isinstance(doc, dict), f"Revê {path}")
        return doc

    def write_json(self, path, data):
        if self.read_json(path) != data:
            self.files[path] = json_text(data).encode()

    def __bool__(self):
        return bool(self.files or self.copies)

    def apply(self, tx):
        for dest, (src, digest) in self.copies.items():
            if src:
                new = tx.stage / ("native-" + str(len(tx.undo)))
                shutil.copytree(src, new, symlinks=True)
                require(tree_id(new).hex() == digest, f"O conteúdo de {src.name} mudou.")
            if dest in self.previous:
                old = tx.stage / ("cache-" + str(len(tx.undo)))
                tx.move(dest, old)
                expected = self.previous[dest]
                require(old_cache(old, src) if expected is None else tree_id(old).hex() == expected,
                        f"A cache mudou durante a instalação em {dest}.")
            if src:
                tx.move(new, dest)
        for path, data in self.files.items():
            new = tx.stage / ("config-" + str(len(tx.undo)))
            new.write_bytes(data)
            new.chmod(0o600)
            require((path.read_bytes() if present(path) else None) == self.original[path],
                    f"Alteração concorrente em {path}. Repete a operação.")
            if self.original[path] is not None:
                old = tx.stage / ("original-" + str(len(tx.undo)))
                tx.move(path, old)
                require(not old.is_symlink() and old.read_bytes() == self.original[path],
                        f"Alteração concorrente em {path}. Repete a operação.")
            tx.move(new, path)


def build(groups, home, harnesses=()):
    plan = Plan()
    root = groups.root / "capabilities"
    wanted = selection(groups)
    for harness in ("codex", "claude"):
        if harnesses and harness not in harnesses:
            continue
        if not groups.config["harnesses"].get(harness, {}).get("nativePlugins"):
            continue
        receipt = groups.root / f".local/native-{harness}.json"
        old = plan.read_json(receipt)
        if harness not in groups.active and not old:
            continue
        cache = home / f".{harness}/plugins/cache" / MARKET
        items, enabled, versions, state = [], {}, {}, {}
        for key, active in wanted.items() if harness in groups.active else ():
            folder, docs = validate(groups, key, harness, skip_missing=True)
            if docs is None:
                continue
            meta = json.loads((folder / f".{harness}-plugin/plugin.json").read_bytes())
            version = meta["version"]
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", version), f"Versão inválida em {key}.")
            versions[key] = version
            enabled[key] = active
            digest = tree_id(folder).hex()
            state[key] = dict(version=version, tree=digest)
            source = "./plugins/" + key
            if harness == "codex":
                items.append(dict(name=key, source=dict(source="local", path=source), category="Developer Tools",
                                  policy=dict(installation="AVAILABLE", authentication="ON_INSTALL")))
            else:
                items.append(dict(name=key, source=source, version=version, description=meta.get("description", key)))
        for key in sorted(old.keys() | state.keys()):
            require(re.fullmatch("[a-z0-9][a-z0-9-]*", key), "Recibo nativo inválido.")
            folder = root / "plugins" / key
            parent = directory(cache / key)
            dest = parent / versions[key] if key in state else None
            if parent.exists():
                for path in parent.iterdir():
                    directory(path)
                    previous = old.get(key, {})
                    if harness == "codex" and path == dest and not previous and old_cache(path, folder):
                        plan.previous[path] = None
                        continue
                    digest = tree_id(path).hex()
                    if path == dest and digest == state[key]["tree"]:
                        dest = None
                        continue
                    require(previous == dict(version=path.name, tree=digest),
                            f"Cache nativa divergente em {path}. Preservada.")
                    plan.previous[path] = digest
                    plan.copies[path] = (None, None)
            if dest:
                plan.copies[dest] = (folder, state[key]["tree"])
        plan.write_json(receipt, state)
        if harness == "codex":
            plan.write_json(root / ".agents/plugins/marketplace.json",
                            dict(name=MARKET, interface=dict(displayName="Agent Home"), plugins=items))
            path = home / ".codex/config.toml"
            text = (plan.read(path) or b"").decode()
            settings = groups.config["harnesses"][harness] if harness in groups.active else {}
            blocked = remote_blocks(settings, cache.parent / "openai-curated-remote")
            desired = codex_config(text, root, enabled, old, blocked)
            if harness in groups.active:
                desired = codex_features(desired, settings.get("features", {}))
            if text != desired:
                plan.files[path] = desired.encode()
        else:
            plan.write_json(root / ".claude-plugin/marketplace.json",
                            dict(name=MARKET, owner=dict(name="Agent Home"), plugins=items))
            claude_config(plan, home, root, enabled, versions, groups.config["harnesses"][harness].get("settings")
                          if harness in groups.active else None)
    return plan
