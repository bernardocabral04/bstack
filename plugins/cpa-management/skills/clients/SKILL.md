---
name: clients
description: Connect a coding client to a CLIProxyAPI (CPA) pool. Use to point Claude Code, Codex or OpenCode at a pool, give a client its access key, or check which pool a client uses.
---

Written for CLIProxyAPI 8.1.27 and Usage Keeper 2.2.2. On another version, check what this skill says against that version's documentation before relying on it.

A client reaches a pool with two things: the pool's **address**, `http://HOST:PORT`, and a **client key**, one of the pool's `access.api-keys`, written `__CLIENT_KEY__` below until a command fills it in. The address and the key decide the pool: a client uses the pool it points at, and no other. The client key is not a provider account and not the management key.

The examples use `http://HOST:PORT` and `MODEL` as placeholders, and a pool named `alpha` under `/home/cpa`; none of it is a real value.

## Secrets and addresses

- Never print a key, a token, an authorization header or a raw configuration, and never pass one through the conversation. Show an account's address masked (`m…@example.com`).
- The pool's `config.yaml` and each client's settings file hold keys: never open one, whole or in part, with anything but the commands of this skill, each of which touches the named fields only.
- The pool's address is `server.host` and `server.port` of its `config.yaml`, on the CPA server. The reader below is the only way into a pool's `config.yaml`: it prints these eight fields and no other, whatever the file holds, and `hidden` in place of a value that is not a plain one or has an `@` in it. A setting outside the list is the user's to read.

```sh
python3 -I -c 'import sys, yaml
SHOWN = ("server.host", "server.port", "routing.strategy", "routing.session-affinity", "routing.session-affinity-rebind-on",
         "routing.session-affinity-rebind-on-models", "management.allow-remote", "observability.usage.usage-statistics-enabled")
try: config = yaml.safe_load(open(sys.argv[1]))
except Exception: sys.exit("unreadable")
for path in SHOWN:
    value = config
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    items = value if isinstance(value, list) else [value]
    safe = all(item is None or type(item) in (bool, int) or (type(item) is str and "@" not in item) for item in items)
    print(path, "=", value if safe else "hidden")' /home/cpa/pools/alpha/config.yaml
```

## 1. Reach the pool

- A client on the CPA server uses the pool's own address.
- A client on another machine needs the pool to listen on an address that machine reaches (the `setup` skill, `server.host`), or an SSH tunnel to it: `ssh -N -L PORT:127.0.0.1:PORT cpa-alias`, and then the address is `http://127.0.0.1:PORT`.
- The pool speaks plain HTTP unless the user set up TLS for it: ask them. Keep it on a private network or behind the tunnel.

## 2. Give the client a key

Each client gets a key of its own, so one can be withdrawn without touching the others. The key is one more entry under `access.api-keys` in the pool's `config.yaml`.

Adding it changes the server: confirm with the user first, naming the pool and the client the key is for, and keep, as in "Change a pool that is running" in the `setup` skill, a private copy of `config.yaml` to put back (`cp -p`, outside any Git repository). The edit is made on a second copy, `COPY` below, made with `cp -p` beside the file. On the CPA server:

1. Add the entry, as a placeholder, to the copy you will put in place. It prints nothing, and stops if the file has no `api-keys:` list under `access:`, in which case the user adds the entry themselves:

```sh
python3 -I -c 'import pathlib, sys
path = pathlib.Path(sys.argv[1]); lines = path.read_text().splitlines(keepends=True)
start = lines.index("access:\n")
end = next((i for i in range(start + 1, len(lines)) if lines[i][:1] not in " #\n"), len(lines))
at, = [i for i in range(start, end) if lines[i].strip() == "api-keys:"]
lines.insert(at + 1, lines[at].replace("api-keys:", "  - \"__CLIENT_KEY__\"")); path.write_text("".join(lines))' COPY
```

2. Make the key in a file only its owner reads, and fill the placeholder from it:

```sh
(umask 077; openssl rand -hex 24 > ~/client-key.tmp)
python3 -I -c 'import pathlib, sys
key = sys.stdin.read().strip(); assert key
paths = [pathlib.Path(name).expanduser() for name in sys.argv[2:]]
for path in paths:
    assert path.read_text().count(sys.argv[1]) == 1, path
for path in paths:
    path.write_text(path.read_text().replace(sys.argv[1], key))' __CLIENT_KEY__ COPY < ~/client-key.tmp
```

3. Check that the copy parses, which prints nothing when it does, and write it over the file: `python3 -I -c 'import sys, yaml; yaml.safe_load(open(sys.argv[1]))' COPY 2>/dev/null && cp COPY /home/cpa/pools/alpha/config.yaml || echo 'not written'`. On `not written` the file is as it was: the copy does not parse, or could not be written. The pool reloads `config.yaml` when it is written, with no restart; if step 4 below still gets a 401 with the new key, restart the pool's unit, as its own confirmed change.
4. Run `~/.local/bin/cpa-inventory`: the pool is listed, running, and not in `incomplete`. If it is, put the private copy back and tell the user.

`~/client-key.tmp` stays until step 3 below has used it. To withdraw a client later, the user removes its entry themselves: the entries cannot be told apart without reading them.

## 3. Configure the client

On the client's machine. Each command writes only the fields shown into the user's existing file, with the key as the placeholder `__CLIENT_KEY__`, and prints nothing. Tell the user which file you changed.

**Claude Code**, in `~/.claude/settings.json`. The address has no `/v1`:

```sh
python3 -I -c 'import json, pathlib, sys
path = pathlib.Path(sys.argv[1]).expanduser(); data = json.loads(path.read_text()) if path.exists() else {}
data.setdefault("env", {}).update(ANTHROPIC_BASE_URL=sys.argv[2], ANTHROPIC_AUTH_TOKEN="__CLIENT_KEY__",
                                  CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY="1")
path.write_text(json.dumps(data, indent=2) + "\n"); path.chmod(0o600)' '~/.claude/settings.json' http://HOST:PORT
```

**OpenCode**, in `~/.config/opencode/opencode.json`. The address ends in `/v1`:

```sh
python3 -I -c 'import json, pathlib, sys
path = pathlib.Path(sys.argv[1]).expanduser()
data = json.loads(path.read_text()) if path.exists() else {"$schema": "https://opencode.ai/config.json"}
data.setdefault("provider", {}).setdefault("openai", {}).setdefault("options", {}).update(baseURL=sys.argv[2], apiKey="__CLIENT_KEY__")
data["model"] = sys.argv[3]
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps(data, indent=2) + "\n"); path.chmod(0o600)' '~/.config/opencode/opencode.json' http://HOST:PORT/v1 MODEL
```

**Codex**, in `~/.codex/config.toml`. The address ends in `/v1`. The user stays signed in to Codex with their own ChatGPT account, and `auth.json` is left as it is. The file needs these lines, the first two before any `[table]`:

```toml
model = "MODEL"
model_provider = "cliproxyapi"

[model_providers.cliproxyapi]
name = "OpenAI"
base_url = "http://HOST:PORT/v1"
wire_api = "responses"
requires_openai_auth = true
http_headers = { "X-Api-Key" = "__CLIENT_KEY__" }
```

First see what the file already sets, without its values: `grep -n -e '^model *=' -e '^model_provider *=' -e '^\[model_providers\.cliproxyapi\]' ~/.codex/config.toml | cut -d= -f1`. With a match, the user edits those lines themselves: a second `model` or a second table breaks the file. With no match, this puts the two lines at the top and the table at the end:

```sh
python3 -I -c 'import pathlib, sys
path = pathlib.Path(sys.argv[1]).expanduser(); old = path.read_text() if path.exists() else ""
path.write_text(f"model = \"{sys.argv[3]}\"\nmodel_provider = \"cliproxyapi\"\n\n{old}\n[model_providers.cliproxyapi]\nname = \"OpenAI\"\n"
                f"base_url = \"{sys.argv[2]}\"\nwire_api = \"responses\"\nrequires_openai_auth = true\n"
                "http_headers = { \"X-Api-Key\" = \"__CLIENT_KEY__\" }\n"); path.chmod(0o600)' '~/.codex/config.toml' http://HOST:PORT/v1 MODEL
```

CLIProxyAPI's guide also has an "API mode" for Codex, with the key in `auth.json`: https://help.router-for.me/agent-client/codex.html

`MODEL` is a model name the pool lists (step 4). A pool can require a prefix on the name, or rename models: use the name as the pool lists it.

**Then fill the placeholder**, with the same command as in step 2, on the client's file. On the CPA server its input is `< ~/client-key.tmp`. On another machine the key crosses in a pipe, never through the conversation:

```sh
ssh cpa-alias 'cat ~/client-key.tmp' | python3 -I -c 'import pathlib, sys
key = sys.stdin.read().strip(); assert key
paths = [pathlib.Path(name).expanduser() for name in sys.argv[2:]]
for path in paths:
    assert path.read_text().count(sys.argv[1]) == 1, path
for path in paths:
    path.write_text(path.read_text().replace(sys.argv[1], key))' __CLIENT_KEY__ ~/.claude/settings.json
```

Then remove `~/client-key.tmp` on the server. Done when `grep -c __CLIENT_KEY__` says 0 for the client's file and the temporary file is gone.

## 4. Verify

1. From the client's machine, list the pool's models with the client's own key, loaded into a shell variable in the same command. The line for the client, whole:

```sh
# Claude Code
KEY=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["env"]["ANTHROPIC_AUTH_TOKEN"])' ~/.claude/settings.json) && curl -sS -H "Authorization: Bearer $KEY" http://HOST:PORT/v1/models
# Codex
KEY=$(sed -n 's/.*"X-Api-Key" *= *"\([^"]*\)".*/\1/p' ~/.codex/config.toml) && curl -sS -H "Authorization: Bearer $KEY" http://HOST:PORT/v1/models
# OpenCode
KEY=$(python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["provider"]["openai"]["options"]["apiKey"])' ~/.config/opencode/opencode.json) && curl -sS -H "Authorization: Bearer $KEY" http://HOST:PORT/v1/models
```

   The answer is the list of models, which holds no secret. A 401 is the key; no connection is step 1.
2. The user makes one request in the client. It spends quota, so it is theirs to make.
3. `~/.local/bin/cpa-status --days 1`, on the server or on any machine with the commands, shows the new execution under the intended pool and under no other. The `status` skill explains the report.

Done when the request shows in the intended pool.

## Which pool does a client use?

Read only the address from the client's own file. Each command prints the scheme, the host and the port, and `hidden` for an address that holds anything else, such as a name and a password, or for a file it cannot read:

```sh
# Claude Code
python3 -I -c 'import ipaddress, json, re, sys; from urllib.parse import urlsplit
def address(raw):
    try:
        u = urlsplit(raw); port = u.port; host = u.hostname or ""
        if "@" in raw or u.scheme not in ("http", "https") or not re.fullmatch(r"[A-Za-z0-9.:-]+", host): return "hidden"
        if "[" in u.netloc and not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](:[0-9]*)?", u.netloc): return "hidden"
        if "[" in u.netloc: host = f"[{ipaddress.IPv6Address(host)}]"
        return f"{u.scheme}://{host}" + (f":{port}" if port else "")
    except ValueError: return "hidden"
try: print(address(json.load(open(sys.argv[1]))["env"]["ANTHROPIC_BASE_URL"]))
except Exception: print("hidden")' ~/.claude/settings.json
# Codex: each model_provider and each base_url, with the table it is in (top before the first table)
python3 -I -c 'import ipaddress, re, sys; from urllib.parse import urlsplit
def address(raw):
    try:
        u = urlsplit(raw); port = u.port; host = u.hostname or ""
        if "@" in raw or u.scheme not in ("http", "https") or not re.fullmatch(r"[A-Za-z0-9.:-]+", host): return "hidden"
        if "[" in u.netloc and not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](:[0-9]*)?", u.netloc): return "hidden"
        if "[" in u.netloc: host = f"[{ipaddress.IPv6Address(host)}]"
        return f"{u.scheme}://{host}" + (f":{port}" if port else "")
    except ValueError: return "hidden"
try: text = open(sys.argv[1], encoding="utf-8-sig").read()
except Exception: print("hidden"); sys.exit()
STRING = r"(\"(?:\\.|[^\"\\\n])*\"|\x27[^\x27\n]*\x27)"
NAME = r"(?:[A-Za-z0-9_-]+|\"[A-Za-z0-9_.-]*\"|\x27[A-Za-z0-9_.-]*\x27)"
text = re.sub(r"\"\"\"(?:\\.|[^\\])*?\"{3,5}|\x27{3}.*?\x27{3,5}|" + STRING + r"|#[^\n]*",
              lambda m: m.group(1) or ("" if m.group()[0] == "#" else "\"\""), text, flags=re.S)
table, depth = "top", 0
for line in text.split("\n"):
    line = line.strip(); bare = re.sub(STRING, lambda m: m.group()[1:-1] if m.group()[1:-1] in ("model_provider", "base_url") else "", line)
    if depth == 0 and line.startswith("["):
        found = re.fullmatch(r"(\[\[?)\s*(" + NAME + r"(?:\s*\.\s*" + NAME + r")*)\s*(\]\]?)", line)
        table = re.sub(r"\s*\.\s*", ".", found.group(2)) if found and len(found.group(1)) == len(found.group(3)) else "unknown"
        continue
    plain = re.fullmatch(r"(?:model_provider|base_url)\s*=\s*([\"\x27])([^\"\x27\\]*)\1", line) if depth == 0 else None
    for key in re.findall(r"(?<![A-Za-z0-9_-])(model_provider|base_url)\s*=", bare):
        shown = "hidden"
        if plain and key == "base_url": shown = address(plain.group(2))
        elif plain and re.fullmatch(r"[A-Za-z0-9_.-]+", plain.group(2)): shown = plain.group(2)
        print(table, key, "=", shown)
    depth = max(0, depth + len(re.findall(r"[\[{]", bare)) - len(re.findall(r"[\]}]", bare)))' ~/.codex/config.toml
# OpenCode
python3 -I -c 'import ipaddress, json, re, sys; from urllib.parse import urlsplit
def address(raw):
    try:
        u = urlsplit(raw); port = u.port; host = u.hostname or ""
        if "@" in raw or u.scheme not in ("http", "https") or not re.fullmatch(r"[A-Za-z0-9.:-]+", host): return "hidden"
        if "[" in u.netloc and not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](:[0-9]*)?", u.netloc): return "hidden"
        if "[" in u.netloc: host = f"[{ipaddress.IPv6Address(host)}]"
        return f"{u.scheme}://{host}" + (f":{port}" if port else "")
    except ValueError: return "hidden"
try: print(address(json.load(open(sys.argv[1]))["provider"]["openai"]["options"]["baseURL"]))
except Exception: print("hidden")' ~/.config/opencode/opencode.json
```

For Codex, the address in use is the `base_url` of the table `model_providers.NAME`, where `NAME` is the `model_provider` of `top`, or of the table `profiles.PROFILE` when the user runs Codex with that profile. A table shown as `unknown` has a header the command does not read, and a value shown as `hidden` is one it does not read either, such as a `base_url` inside an inline table or written as a dotted or quoted key: the user reads those themselves.

Match its port with `~/.local/bin/cpa-inventory`, which lists each pool's port. A project name or a model name does not tell the pool.

Moving a client to another pool changes whose quota it spends: it is the user's decision, including when the current pool is failing or out of quota.
