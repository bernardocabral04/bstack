"""Catálogo privado. A seleção de cada sessão depende só do contexto pedido."""
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
from urllib.parse import urlsplit

import skill_sources
import capabilities as caps
from capabilities import names, require


def fleet_inventory():
    """Only trust the installed Fleet CLI and its validated, active inventory."""
    def query(command):
        raw = subprocess.check_output([Path.home() / ".local/bin/fleet", "inventory", command, "--json"],
                                      stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        result = json.loads(raw)
        require(result.get("version") == 1 and result.get("status") == "ok"
                and result.get("source") == "fleet-inventory" and isinstance(result.get("data"), dict),
                "Invalid Fleet inventory response.")
        return result["data"]

    status = query("status")
    require(status.get("active") is True and status.get("effective") == "fleet-inventory"
            and not status.get("override"), "Activate the native Fleet inventory first.")
    data = query("export")
    require(isinstance(data.get("machines"), dict) and isinstance(data.get("devices"), dict),
            "Incomplete Fleet inventory.")
    return data


def skill_id(plugin, skill, separator=":"):
    require(separator in (":", "_"), f"Invalid skill separator: {separator}")
    return f"{plugin}{separator}{skill_sources.short(skill)}"


def description(file):
    return description_lines(file.read_text().splitlines(), limit=30)


def description_lines(lines, limit=None):
    for i, line in enumerate(lines[:limit]):
        if not line.startswith("description:"):
            continue
        value = line[12:].strip()
        if re.fullmatch(r"[>|][+-]?(?:\s+#.*)?", value):
            block = []
            for part in lines[i+1:]:
                if part and not part[0].isspace():
                    break
                if part.strip():
                    block.append(part.strip())
            return " ".join(block)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            if value[0] == '"':
                try:
                    return " ".join(json.loads(value).split())
                except ValueError:
                    return value[1:-1]
            return value[1:-1].replace("''", "'")
        return value
    return ""


PROFILE_NAME = re.compile(r"""name:[ \t]+(["']?)([a-z0-9][a-z0-9_-]*)\1(?:[ \t]+#.*)?[ \t]*""")


def parse_profile(data, key, profile):
    """O nome é um identificador simples, opcionalmente entre aspas."""
    header, sep, body = data.decode("utf-8").replace("\r\n", "\n").partition("\n---\n")
    lines = header.splitlines()
    fields = [line for line in lines if re.match(r"^name[ \t]*:", line)]
    match = PROFILE_NAME.fullmatch(fields[0]) if len(fields) == 1 else None
    require(header.startswith("---\n") and sep and match and match[2] == profile and body.strip(),
            f"Invalid profile in {key}: {profile}")
    return " ".join(description_lines(lines).split()), body.strip()


def server(spec):
    """Só referências a variáveis, sem credenciais nos manifestos."""
    require(isinstance(spec, dict), "Invalid MCP server")
    if "url" in spec:
        require(isinstance(spec["url"], str), "Invalid MCP URL")
        url = urlsplit(spec["url"])
        if "oauth" in spec:
            oauth = spec["oauth"]
            require(isinstance(oauth, dict) and set(oauth) == {"clientId"} and
                    isinstance(oauth["clientId"], str) and re.fullmatch(r"[a-zA-Z0-9._-]+", oauth["clientId"]),
                    "Specify only the public OAuth client ID.")
        require(set(spec) <= {"url", "headers", "oauth"} and url.scheme == "https" and url.hostname
                and url.username is None and not url.query and not url.fragment, "Invalid MCP URL")
        fields = spec.get("headers", {})
    else:
        require(set(spec) <= {"command", "args", "env", "enabled"} and
                isinstance(spec.get("enabled", True), bool) and isinstance(spec.get("command"), str)
                and spec["command"] and isinstance(spec.get("args", []), list)
                and all(isinstance(s, str) for s in spec.get("args", [])), "Invalid MCP command")
        fields = spec.get("env", {})
    require(isinstance(fields, dict) and all(isinstance(v, str) and
            re.fullmatch(r"(?:Bearer )?\$\{[A-Za-z_][A-Za-z_0-9]*\}", v)
            for v in fields.values()), "Use environment variable references for headers and env.")
    return spec


def resource_spec(selection, entries):
    root, resources = selection.get("root"), names(selection.get("resources"), "resources")
    require(isinstance(root, str) and re.fullmatch(r"[\w-]+(?:/[\w-]+)*", root)
            and resources and all(skill_sources.resource_name(n) for n in resources)
            and len({n.lower() for n in resources}) == len(resources),
            "Specify a relative root and distinct resource directories outside skills.")
    commits = {spec["commit"] for spec in entries.values()}
    require(len(commits) == 1 and all(re.fullmatch(re.escape(root) + r"/skills/[\w-]+/SKILL\.md",
                                                   spec["skillPath"]) for spec in entries.values()),
            "Skills with shared resources must use the same root and revision.")
    spec = dict(root=root, resources=sorted(resources), repo=selection["repo"], commit=commits.pop())
    if selection.get("private"):
        spec["private"] = True
    return spec


class Catalog:
    def __init__(self, root, config, index, lock, machine=None):
        self.root = root
        self.config = config
        self.manifests = {}
        self.entries = skill_sources.locked(lock)
        self.local_skills = set()
        require("plugins" not in config, "Use capabilities in the global and context config.json files.")
        self.index = index
        self.contexts = caps.contexts(root, index)
        self.scopes = {"global": config.get("capabilities", {})}
        self.scopes.update({key: doc.get("capabilities", {}) for key, doc in self.contexts.items()})
        self.items = {}
        self.owners = {}
        self.linked = {}
        self.linked_views = {}
        self.resources = {}
        self.private_sources = set()
        self.profiles = {}
        self.servers = {}
        self.mcp_names = {}     # seletor do contexto → nome no T3
        self.mcp_services = {}  # nome no T3 → serviço
        self.members = {}
        self.independent = caps.independent(root)
        self.agents = {}
        self.roles = {}
        for path in sorted((root / "capabilities/plugins").glob("*/agent-home.json")):
            name = path.parent.name
            require(name != "standalone" and path.resolve() == path and re.fullmatch(r"[a-z0-9][a-z0-9-]*", name),
                    f"Invalid manifest: {path}")
            spec = json.loads(path.read_bytes())
            self.manifests[path] = spec
            require(isinstance(spec, dict) and spec and set(spec) <= {"skills", "mcps", "instructions", "delegations"},
                    f"Invalid fields in {name}")
            selected = self.select(name, spec["skills"]) if "skills" in spec else []
            roles = spec.get("delegations", {})
            require(isinstance(roles, dict) and (not roles or
                    "agents" in self.resources.get(name, {}).get("resources", [])),
                    f"Profiles for {name} require the agents resource.")
            for profile, role in roles.items():
                require(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", profile) and profile not in self.profiles
                        and role in ("design", "research", "review"),
                        f"Invalid or duplicate delegation profile in {name}: {profile}")
                self.profiles[profile] = name
            for skill in selected:
                require(skill not in self.owners, f"Duplicate skill: {skill}")
                self.owners[skill] = name
            mcps = spec.get("mcps", {})
            require(isinstance(mcps, dict), f"Invalid MCP servers in {name}")
            for key, value in mcps.items():
                self.register_mcp(key, value)
            note = None
            if "instructions" in spec:
                note = path.parent / "instructions.md"
                require(spec["instructions"] == note.name and note.is_file() and note.resolve() == note,
                        f"Invalid instructions in {name}")
            origin = spec.get("skills", {})
            self.items[name] = dict(skills=selected, mcps=mcps, instructions=note, delegations=roles,
                                    source=origin.get("source"), repo=origin.get("repo"))
            self.members[name] = dict(skills=[skill_id(name, n) for n in selected],
                                      agents=[f"{name}:{n}" for n in roles], mcps=list(mcps))
        self.read_independent()
        available = dict(plugins=self.items, mcps=self.servers, agents=set(self.agents),
                         skills={n for n, owner in self.owners.items() if owner == "standalone"})
        for members in self.members.values():
            for kind in ("skills", "agents"):
                available[kind].update(members[kind])
        caps.validate(self.scopes, available, self.mcp_names)
        self.excluded, self.active = self.selection(machine)
        for key, folder in self.linked.items():
            if folder.is_dir():
                self.members[key]["skills"] = [skill_id(key, p.parent.name)
                    for p in sorted(folder.glob("*/SKILL.md")) if p.is_file()]
        base = self.capabilities(None)["enabled"]
        self.always = set(base["plugins"])
        public = set(base["skills"])
        for scope in self.contexts:
            selection = self.capabilities(Path(scope))["enabled"]
            self.always.intersection_update(selection["plugins"])
            public.intersection_update(selection["skills"])
        self.global_ids = public
        self.global_skills = {s for s, owner in self.owners.items()
                              if (s if owner == "standalone" else skill_id(owner, s)) in public}

    def register_mcp(self, key, spec):
        require(re.fullmatch(r"[\w.-]+", key) and isinstance(spec, dict), f"Invalid MCP server: {key}")
        transport = server({k: v for k, v in spec.items() if k != "profiles"})
        names = {key: key}
        if "profiles" in spec:
            profiles = spec["profiles"]
            require(set(transport) == {"url"} and isinstance(profiles, dict) and profiles,
                    f"Profiles for {key} require an HTTPS URL without headers and at least one identity.")
            names = {}
            for profile, options in profiles.items():
                require(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", profile) and options == {},
                        f"Invalid MCP profile in {key}.")
                # O nome original só é reutilizado por seleção explícita de :default.
                names[f"{key}:{profile}"] = key if profile == "default" else f"{key}-{profile}"
        # Reserva também o nome sem perfil para detetar instalações anteriores.
        used = {name.casefold() for name in self.mcp_services}
        for name in {key, *names.values()}:
            require(name.casefold() not in used, f"Invalid or duplicate MCP server: {name}")
            self.mcp_services[name] = key
        self.servers[key] = transport
        self.mcp_names.update(names)

    def read_independent(self):
        for path, data in self.independent.items():
            if path.name == "SKILL.md":
                name = path.parent.name
                require(not name.startswith("ns__") and name not in self.owners and name not in self.entries,
                        f"Duplicate or reserved skill: {name}")
                self.owners[name] = "standalone"
                self.local_skills.add(name)
            elif path.suffix == ".json":
                self.register_mcp(path.stem, json.loads(data))
            else:
                name = path.stem
                header = data.decode().replace("\r\n", "\n").partition("\n---\n")[0]
                roles = [line[5:].strip() for line in header.splitlines() if line.startswith("role:")]
                require(name not in self.profiles and len(roles) == 1 and roles[0] in ("design", "research", "review"),
                        f"Invalid or duplicate standalone profile: {name}")
                self.roles[name] = roles[0]
                self.agents[name] = parse_profile(data, "standalone", name)

    def selection(self, machine):
        # O hook do Git lê o mesmo catálogo em isolamento, sem importar código da frota.
        rules = self.config.get("machineExclusions", {})
        active = self.config["active"]
        require(isinstance(rules, dict), "Invalid machine exclusions.")
        if not rules:
            return set(), active
        fleet = fleet_inventory()["machines"]
        if machine is None:
            host = socket.gethostname().split(".")[0].lower()
            machine = next((k for k, v in fleet.items() if v["host"] == host), None)
            if machine is None and sys.platform == "darwin":
                local = subprocess.check_output(["/usr/sbin/scutil", "--get", "LocalHostName"],
                                                text=True, timeout=3).strip().lower()
                env = (Path.home() / ".t3/userdata/environment-id").read_text().strip()
                machine = next((k for k, v in fleet.items()
                                if v["host"] == local and v["environment"] == env), None)
        for key, spec in rules.items():
            require(key in fleet and isinstance(spec, dict) and set(spec) <= {"plugins", "harnesses"},
                    f"Invalid machine exclusion in {key}")
            hidden = set(names(spec.get("plugins", []), key))
            skip = set(names(spec.get("harnesses", []), key))
            require(hidden <= self.items.keys(),
                    f"Invalid plugin exclusion in {key}")
            require(skip <= self.config["harnesses"].keys() and set(active) - skip,
                    f"Check the harnesses in {key}. Keep at least one active.")
        spec = rules.get(machine, {})
        return set(spec.get("plugins", [])), [h for h in active if h not in spec.get("harnesses", [])]

    def select(self, name, skills):
        require(isinstance(skills, dict), f"Invalid selection in {name}")
        source = skills.get("source")
        if source == "linked":
            value = skills.get("path")
            require(set(skills) <= {"source", "path", "include"} and isinstance(value, str) and Path(value).parts
                    and not Path(value).is_absolute() and ".." not in Path(value).parts,
                    f"Set the home-relative skills path in {name}.")
            # Preserva a ligação à versão corrente, sem fixar o destino de um symlink.
            self.linked[name] = Path.home().resolve() / value
            include = names(skills.get("include", []), name)
            require(all(skill_sources.KEY.fullmatch(s) and not s.startswith("ns__") for s in include),
                    f"Invalid external skill in {name}")
            self.linked_views[name] = include
            return []
        if source == "local":
            require(set(skills) == {"source", "include"} and skills["include"],
                    f"Specify local skills for {name}")
            selected = names(skills["include"], name)
            for skill in selected:
                require(skill_sources.KEY.fullmatch(skill) and not skill.startswith("ns__")
                        and skill not in self.entries,
                        f"Invalid local skill or duplicate external skill: {skill}")
                file = self.root / "capabilities/plugins" / name / "skills" / skill / "SKILL.md"
                require(file.resolve() == file and file.is_file(), f"Invalid local skill: {file}")
            self.local_skills.update(selected)
            return selected

        repo = skills.get("repo")
        require(source == "github" and isinstance(repo, str)
                and isinstance(skills.get("private", False), bool)
                and set(skills) <= {"source", "repo", "include", "exclude", "pending", "root", "resources", "private"},
                f"Invalid source in {name}. Use local, linked with path, or github with repo.")
        if skills.get("private"):
            self.private_sources.add(repo)
        available = {}
        for k, spec in self.entries.items():
            if spec["source"] == repo and skill_sources.namespace(k) in ("", name):
                short = skill_sources.short(k)
                require(short not in available, f"Duplicate skill in {name}: {short}")
                available[short] = k
        inc = skills.get("include", "*")
        inc = list(available) if inc == "*" else names(inc, name)
        exc = names(skills.get("exclude", []), name)
        names(skills.get("pending", []), name)
        require(inc and set(inc) <= set(available) and set(exc) <= set(inc),
                f"Check the source and selection for {name} in skills-lock.json")
        selected = [available[s] for s in inc if s not in exc]
        if "root" in skills or "resources" in skills:
            self.resources[name] = resource_spec(skills, {s: self.entries[s] for s in selected})
        return selected

    def unchanged(self):
        return (json.loads((self.root / "config.json").read_bytes()) == self.config
                and json.loads((self.root / "contexts/index.json").read_bytes()) == self.index
                and caps.contexts(self.root, self.index) == self.contexts
                and caps.independent(self.root) == self.independent
                and json.loads((self.root / "skills-lock.json").read_bytes()) == {"version": 2, "skills": self.entries}
                and {p: json.loads(p.read_bytes()) for p in (self.root / "capabilities/plugins").glob("*/agent-home.json")}
                == self.manifests)

    def folder(self, skill):
        if self.owners[skill] == "standalone":
            return self.root / "capabilities/skills" / skill
        return self.root / "capabilities/plugins" / self.owners[skill] / "skills" / skill_sources.short(skill)

    def capabilities(self, target):
        unavailable = {k: "machineExclusions" for k in sorted(self.excluded)}
        for key, folder in self.linked.items():
            if not folder.is_dir():
                unavailable.setdefault(key, "unavailable on this machine")
        return caps.resolve(self.scopes, self.members, target, unavailable, self.mcp_names)

    def resolve(self, target):
        return self.capabilities(target)["enabled"]["plugins"]

    def selected(self, target, *, linked=False):
        active = self.capabilities(target)["enabled"]
        # Conserva a ordem das instruções globais e só depois acrescenta os componentes avulsos.
        keys = dict.fromkeys(active["plugins"])
        for kind in ("skills", "agents"):
            keys.update(dict.fromkeys(name.split(":")[0] for name in active[kind] if ":" in name))
        for key in keys:
            item = self.items[key]
            available = self.linked_views.get(key, item["skills"]) if linked else item["skills"]
            skills = [skill_sources.short(s) for s in available if skill_id(key, s) in active["skills"]]
            agents = [a for a in item["delegations"] if f"{key}:{a}" in active["agents"]]
            if key in active["plugins"] or skills or agents:
                yield key, skills, agents, key in active["plugins"]

    def mcps(self, target=None, selection=None):
        active = (selection or self.capabilities(target))["enabled"]["mcps"]
        base = self.capabilities(None)["enabled"]["mcps"] if target else {}
        plan = {self.mcp_names[k]: self.servers[k.partition(":")[0]] for k in active if k not in base}
        for key in sorted(base.keys() - active.keys()):
            plan[self.mcp_names[key]] = {"enabled": False}
        return plan

    def profile_docs(self, key, folder=None):
        """Só os perfis escolhidos no manifesto podem fornecer instruções."""
        folder = folder or self.root / "capabilities/plugins" / key
        docs, issues = {}, {}
        for profile in self.items[key]["delegations"]:
            file = folder / "agents" / (profile + ".md")
            try:
                require(file.resolve() == file and file.is_file(), f"Missing profile {profile} in {key}.")
                docs[profile] = parse_profile(file.read_bytes(), key, profile)
            except (OSError, ValueError, RuntimeError):
                issues[profile] = f"Profile unavailable in {key}: {profile}. Check the file and its header."
        return docs, issues

    def profile_issues(self, plugin=None, pending=()):
        for key in sorted(set(self.profiles.values()) - self.excluded - set(pending)):
            if not plugin or plugin == key:
                yield from self.profile_docs(key)[1].values()

    def verified_plugin(self, key):
        entries = {s: self.entries[s] for s in self.items[key]["skills"]}
        pending, _, moves = skill_sources.inspect(self, entries)
        require(not pending and not moves and not skill_sources.resource_plan(self, key),
                f"pending versions in {key}")
        return self.profile_docs(key)

    def delegation(self, target, profile, task):
        key = self.profiles.get(profile)
        identifier = f"{key}:{profile}" if key else profile
        require(identifier in self.capabilities(target)["enabled"]["agents"],
                f"Profile unavailable in this context: {profile}")
        require(task.strip(), "Specify the task to delegate.")
        if identifier in self.agents:
            _, body = self.agents[identifier]
            role = self.roles[identifier]
        else:
            key, profile = identifier.split(":")
            docs, issues = self.verified_plugin(key)
            if profile in issues:
                raise ValueError(issues[profile])
            _, body = docs[profile]
            role = self.items[key]["delegations"][profile]
        return dict(title=profile, role=role,
                    task=f"{body}\n\nWork in read-only mode. Do not edit files or delegate.\n\n{task.strip()}")

    def load(self, target, details=False):
        """As instruções vêm do clone privado, nunca da pasta do projeto."""
        parts = []
        active = self.capabilities(target)["enabled"]
        for name, skills, agents, full in self.selected(target, linked=True):
            item = self.items[name]
            if item["source"] == "github":
                try:
                    docs, issues = self.verified_plugin(name)
                except (OSError, ValueError) as error:
                    print(f"{name} unavailable · {error}", file=sys.stderr)
                    continue
                for profile in agents:
                    if profile in issues:
                        print(issues[profile], file=sys.stderr)
                docs = {p: doc for p, doc in docs.items() if p in agents}
                if docs:
                    parts.append(f"T3 delegation profiles · {name} · agent-home delegation PROFILE --task -")
                    for profile, (summary, _) in docs.items():
                        role = item["delegations"][profile]
                        parts.append(f"{profile} ({role}) · {summary or name}")
            if full and item["instructions"]:
                parts.append(item["instructions"].read_text().strip())
            if not skills:
                continue
            if not details and (len(skills) > 1 or name in self.always):
                path = self.root / "capabilities/plugins" / name / "skills/<nome>/SKILL.md"
                ids = ", ".join(skill_id(name, s) for s in skills)
                parts.append(f"{name} · {path} · {ids}")
                continue
            for skill in skills:
                folder = self.root / "capabilities/plugins" / name / "skills" / skill
                file = folder / "SKILL.md"
                parts.append(" · ".join(filter(None, (skill_id(name, skill), description(file), str(file)))))
        for name in active["skills"]:
            if ":" not in name:
                file = self.folder(name) / "SKILL.md"
                parts.append(" · ".join(filter(None, (name, description(file), str(file)))))
        for name, (summary, _) in self.agents.items():
            if name in active["agents"]:
                parts.append(f"{name} ({self.roles[name]}) · {summary} · agent-home delegation {name} --task -")
        return "\n".join(parts)

    def describe(self, enabled, keys, selection=None):
        result = {}
        for key in keys:
            item = self.items[key]
            result[key] = {"scope": enabled.get(key), "source": item["source"],
                           "skills": {skill_id(key, s): None if s in self.local_skills else self.entries[s]["commit"]
                                      for s in item["skills"]},
                           "mcps": list(item["mcps"]),
                           "instructions": str(item["instructions"]) if item["instructions"] else None}
            if item["repo"]:
                result[key]["repo"] = item["repo"]
            if item["delegations"]:
                result[key]["delegations"] = item["delegations"]
            if key in self.resources:
                result[key].update(self.resources[key])
            if key in self.linked:
                folder = self.linked[key]
                result[key]["path"] = str(folder.relative_to(Path.home().resolve()))
                result[key]["available"] = folder.is_dir()
                result[key]["skills"] = {skill_id(key, p.parent.name): None
                                         for p in sorted(folder.glob("*/SKILL.md")) if p.is_file()}
            if selection is not None:
                row = result[key]
                row["skills"] = {s: v for s, v in row["skills"].items() if s in selection["skills"]}
                row["mcps"] = [s for s in selection["mcps"] if s.partition(":")[0] in item["mcps"]]
                if "delegations" in row:
                    row["delegations"] = {s: v for s, v in row["delegations"].items()
                                          if f"{key}:{s}" in selection["agents"]}
        return result
