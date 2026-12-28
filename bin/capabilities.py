"""Resolução pura da seleção declarada no clone privado do Agent Home."""
import json
from pathlib import Path
import re

KINDS = ("plugins", "skills", "agents", "mcps")
COMPONENTS = KINDS[1:]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def names(items, label):
    require(isinstance(items, list) and all(isinstance(s, str) for s in items)
            and len(items) == len(set(items)), f"Lista inválida em {label}")
    return items


def documents(root, pattern):
    for path in sorted(root.glob(pattern)):
        require(path.resolve() == path and path.is_file(), f"Ficheiro inválido ou redirecionado: {path}")
        yield path, path.read_bytes()


def contexts(root, index):
    valid = set()
    for key in index:
        path = Path(key)
        require(not path.is_absolute() and ".." not in path.parts and path.parts, "Contexto inválido.")
        valid.update(str(p) for p in (path, *path.parents) if p != Path("."))
    directory = root / "contexts"
    result = {}
    for path, data in documents(directory, "**/config.json"):
        scope = str(path.parent.relative_to(directory))
        require(scope in valid and scope != "global", f"Âmbito desconhecido: {scope}")
        doc = json.loads(data)
        require(isinstance(doc, dict) and set(doc) <= {"capabilities"}, f"Configuração inválida em {scope}")
        result[scope] = doc
    # glob não percorre diretórios simbólicos. Não ignores uma exclusão redirecionada.
    for scope in valid:
        path = directory / scope / "config.json"
        require(path.resolve() == path, f"Configuração redirecionada em {scope}")
    return result


def independent(root):
    folder = root / "capabilities"
    result = {}
    for pattern in ("skills/*/SKILL.md", "agents/*.md", "mcps/*.json"):
        for path, data in documents(folder, pattern):
            name = path.parent.name if path.name == "SKILL.md" else path.stem
            require(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name), f"Nome inválido: {path}")
            result[path] = data
    return result


def validate(scopes, available, mcp_names):
    for scope, selection in scopes.items():
        require(isinstance(selection, dict) and set(selection) <= {*KINDS, "exclude"},
                f"Capabilities inválidas em {scope}")
        exclude = selection.get("exclude", {})
        require(isinstance(exclude, dict) and set(exclude) <= set(KINDS), f"Exclusões inválidas em {scope}")
        for rules in (selection, exclude):
            for kind in KINDS:
                values = rules.get(kind, [])
                require(isinstance(values, list), f"Lista inválida em {scope}: {kind}")
                if kind == "mcps" and rules is selection:
                    services = set()
                    for key in values:
                        require(isinstance(key, str) and key in mcp_names,
                                f"MCP ou perfil desconhecido em {scope}: {key}")
                        service = key.partition(":")[0]
                        require(service not in services, f"Escolhe um só perfil de {service} em {scope}.")
                        services.add(service)
                    continue
                for key in values:
                    require(isinstance(key, str) and key in available[kind], f"{kind} desconhecido em {scope}: {key}")


def resolve(scopes, members, target, unavailable, mcp_names):
    enabled = {k: {} for k in KINDS}
    excluded = {k: {} for k in KINDS}
    # Uma exclusão individual sobrevive à reativação do plugin inteiro.
    individual = {k: {} for k in COMPONENTS}
    identities = {}

    def disable(plugin, origin):
        enabled["plugins"].pop(plugin, None)
        excluded["plugins"][plugin] = origin
        for kind, keys in members[plugin].items():
            for key in keys:
                enabled[kind].pop(key, None)
                if kind == "mcps":
                    identities.pop(key, None)
                excluded[kind][key] = individual[kind].get(key, origin)

    chain = ["global"]
    if target:
        chain.extend(str(p) for p in reversed((target, *target.parents)) if p != Path("."))
    for scope in chain:
        selection = scopes.get(scope, {})
        for plugin in selection.get("plugins", []):
            enabled["plugins"].setdefault(plugin, scope)
            excluded["plugins"].pop(plugin, None)
            for kind, keys in members[plugin].items():
                for key in keys:
                    if key not in individual[kind]:
                        enabled[kind].setdefault(key, scope)
                        excluded[kind].pop(key, None)
        deny = selection.get("exclude", {})
        for kind in COMPONENTS:
            for selector in selection.get(kind, []):
                key = selector
                if kind == "mcps" and ":" in selector:
                    key = selector.partition(":")[0]
                    identities[key] = selector
                    enabled[kind][key] = scope
                else:
                    enabled[kind].setdefault(key, scope)
                excluded[kind].pop(key, None)
                individual[kind].pop(key, None)
            for key in deny.get(kind, []):
                if kind == "mcps":
                    identities.pop(key, None)
                individual[kind][key] = excluded[kind][key] = scope
                enabled[kind].pop(key, None)
        for plugin in deny.get("plugins", []):
            disable(plugin, scope)
    for plugin, reason in unavailable.items():
        disable(plugin, reason)
    # O plugin ativa o serviço. Só uma escolha explícita ativa uma identidade.
    missing = {}
    for key, origin in list(enabled["mcps"].items()):
        if key not in mcp_names:
            del enabled["mcps"][key]
            if key in identities:
                enabled["mcps"][identities[key]] = origin
            else:
                missing[key] = origin
    result = dict(context=chain[-1], enabled=enabled, excluded=excluded)
    if missing:
        result["missingMcpProfiles"] = missing
    return result
