---
name: setup
description: Set up a CLIProxyAPI (CPA) server and its pools, and install the cpa-management commands. Use to build a server, add or reconfigure a pool with its Usage Keeper, or install the commands on the server or on a client.
---

Written for CLIProxyAPI 8.1.27 and Usage Keeper 2.2.2. On another version, check what this skill says against that version's documentation before relying on it.

A **pool** is one CLIProxyAPI instance: its own folder, `config.yaml`, accounts folder, port, management key and service, followed by its own Usage Keeper. The **CPA server** is the machine where the pools run. A **client** is any other machine that runs the commands: it reads nothing itself and asks the server over SSH.

## Confirmation

Everything below that changes a machine is the user's to approve. Before each change, show the user the exact command or the exact lines you will write, on which machine, and what it affects, then wait for a yes. One yes covers one change, and putting that change back if it fails: say so when you ask. Reading (listing folders, `systemctl --user status`, `~/.local/bin/cpa-inventory`) needs none.

## Secrets and addresses

- Never print a key, a password, a token, an authorization header or a raw configuration, never pass one through the conversation, and never commit one. Show an account's address masked (`m…@example.com`).
- A pool's `config.yaml`, a Keeper's `.env` and an account file hold them: never open one, whole or in part, with anything but the commands of this skill. An account file is never read: what the commands report of an account is all there is to know of it. The reader below is the only way into a pool's `config.yaml`: it prints these eight fields and no other, whatever the file holds, and `hidden` in place of a value that is not a plain one or has an `@` in it. A setting outside the list is the user's to read.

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

- Of a Keeper's `.env`, which is not YAML, the one field to read is the address it follows, shown as scheme, host and port, or as `hidden` when it holds anything else or the file cannot be read:

```sh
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
for line in text.split("\n"):
    found = re.match(r"(?:export\s+)?CPA_BASE_URL=(.*)", line)
    if found: print(address(found.group(1).strip().strip("\"").strip(chr(39))))' /home/cpa/keepers/alpha/.env
```

- Both readers hide a value by its form, not by what it is: that is their accepted limit. The first prints, in each of the eight fields, a value that is a number, `true`, `false`, empty, or text without an `@`, and a list whose every item is one of those. The second prints the host of `CPA_BASE_URL` when it has no `@` and only letters, digits, `.`, `:` and `-`, in lower case. A secret put in the host's place without an `@`, or written as a plain value in one of the eight fields, is printed.

- **A new key** is written as a placeholder and filled in by a command that prints nothing. Write `__MANAGEMENT_KEY__` wherever the key goes, then:

```sh
openssl rand -hex 24 | python3 -I -c 'import pathlib, sys
key = sys.stdin.read().strip(); assert key
paths = [pathlib.Path(name).expanduser() for name in sys.argv[2:]]
for path in paths:
    assert path.read_text().count(sys.argv[1]) == 1, path
for path in paths:
    path.write_text(path.read_text().replace(sys.argv[1], key))' __MANAGEMENT_KEY__ /home/cpa/pools/alpha/config.yaml /home/cpa/keepers/alpha/.env
```

  It puts the same new key in every file named, and writes none of them unless each has the placeholder exactly once. A password the user chooses, they type into the file themselves.

## What the server must have

Check each before building, and report what is missing:

| Requirement | Check |
|---|---|
| Python 3.9 or later | `python3 --version` |
| PyYAML for the system Python, such as the `python3-yaml` package on Debian and Ubuntu. A copy from `pip install --user` is not enough: the commands do not load it when a client asks the server. | `python3 -I -c 'import yaml'` |
| systemd user units, running without an open session | `systemctl --user status`, and `loginctl show-user "$USER" -p Linger` says `Linger=yes` |
| CLIProxyAPI 8.1.27 | The binary's version; install it as its documentation says: https://help.router-for.me/introduction/quick-start.html |
| Usage Keeper 2.2.2, one per pool | https://github.com/Willxup/cpa-usage-keeper, "Linux Binary" |

Each client needs Python 3.9 or later and an SSH alias for the server in `~/.ssh/config` that connects with a key, without a password prompt, and whose host key is already verified in `known_hosts`. The commands connect with strict host key checking and never accept a new host key themselves: the user connects once by hand, compares the fingerprint with the server's own, and accepts it.

## Build a pool

Do the steps in order, for one pool at a time. The examples use a pool named `alpha` under `/home/cpa`, with the layout of `scripts/config.server.example.json` in the plugin's folder; every name, path, address and port in them is a placeholder.

1. **Folders.** One folder for the pool (`/home/cpa/pools/alpha`), holding `config.yaml` and the accounts folder, and one for its Keeper (`/home/cpa/keepers/alpha`). Use real paths: the commands refuse a path with a symbolic link in it.

2. **`config.yaml`.** Start from the `config.example.yaml` of the same CLIProxyAPI version, in the v8 layout (`config-version: 8`). The commands read the first five fields: both report the pool as incomplete without the first three, and the two `routing` rows say which checks them; the rest is what the pool, its Keeper and its clients need:

   | Field | Value |
   |---|---|
   | `server.host` | An explicit address: `127.0.0.1` when every client runs on the server, otherwise the server's address that the clients reach. Empty (all interfaces) is refused. Prefer `127.0.0.1` with the SSH tunnel of the `clients` skill when the user has no reason to open the port. |
   | `server.port` | A number of its own. Two pools never share a port. |
   | `oauth.auth-dir` | The absolute path of this pool's accounts folder, with no symbolic link. Two pools never share one. |
   | `routing.strategy` | `round-robin` or `fill-first`. Under `weighted-round-robin`, `cpa-inventory` reports the pool as incomplete; `cpa-status` does not check the strategy. |
   | `routing.session-affinity` | `true` or `false`, written out; `cpa-inventory` reports the pool as incomplete without it. |
   | `management.secret-key` | A key of this pool's own: write the placeholder `__MANAGEMENT_KEY__`, which step 3 fills. Empty switches the management API off, and the commands read the accounts through it. |
   | `management.allow-remote` | `false` when the pool listens on `127.0.0.1`. The pool treats only requests from the loopback address as local: when `server.host` is another address, the commands and the Keeper arrive as remote and need `true`. |
   | `observability.usage.usage-statistics-enabled` | `true`: the Keeper needs it. |
   | `access.api-keys` | The clients' keys. The example's three entries are public: replace them with the one entry `"__UNUSED_KEY__"`, which step 3 fills with a random key that no client has. The list is never left empty, as the documentation does not say what an empty one admits. The `clients` skill adds each client's key. |

   The commands know Claude and Codex OAuth accounts and, under the root `api-keys`, one `openai-compatibility` group named `openrouter`. With any other provider group, or an account file of another provider, `cpa-inventory` reports the pool as incomplete and `cpa-status` lists the file under `account-metadata`.

3. **The Keeper's `.env` and the management key.** Unpack the Keeper into its folder and write its `.env` from the `.env.example` of the same version:

   | Variable | Value |
   |---|---|
   | `CPA_BASE_URL` | Exactly `http://HOST:PORT`, with the `server.host` and `server.port` of this pool's `config.yaml` |
   | `CPA_MANAGEMENT_KEY` | The placeholder `__MANAGEMENT_KEY__` |
   | `LOGIN_PASSWORD` | A password for the Keeper's own page, which the user types into the file themselves; the Keeper refuses to start without one |
   | `APP_HOST`, `APP_PORT` | Where the Keeper's page listens: `127.0.0.1` unless the user wants it reachable, and a port of its own per Keeper |
   | `WORK_DIR` | Leave the default, `./data`: the commands read `data/app.db` in the Keeper's folder |

   `chmod 600` both files, then fill `__MANAGEMENT_KEY__` in both with the command of "Secrets and addresses", and `__UNUSED_KEY__` in `config.yaml` with the same command run again on that file alone. Do it before the pool first starts: CLIProxyAPI replaces the plain key in `config.yaml` with a hash when it starts, and the Keeper needs the original. Done when `grep -c -e __MANAGEMENT_KEY__ -e __UNUSED_KEY__` says 0 for both files.

   Write each line of the `.env` as `NAME=value`: the commands and the installer do not read a line that starts with `export`.

   Save the `.env` without a byte order mark (BOM). After one, the commands and the installer do not read the first line, the key `sed`s of this skill and the `accounts` skill find no key there, and the `CPA_BASE_URL` command of "Change a pool that is running" stops without writing when that variable is there.

4. **The two services.** A systemd user unit in `~/.config/systemd/user/` for the pool, one per pool, that names the pool's configuration:

```ini
[Unit]
Description=CLIProxyAPI pool alpha

[Service]
WorkingDirectory=%h/pools/alpha
ExecStart=%h/bin/cli-proxy-api --config %h/pools/alpha/config.yaml
Restart=on-failure

[Install]
WantedBy=default.target
```

   And one for its Keeper, with `WorkingDirectory` set to the Keeper's folder and `ExecStart` running `cpa-usage-keeper --env` with that folder's `.env`: the installer finds a Keeper in the folders the units name and beside each pool's folder.

   Then `systemctl --user daemon-reload` and `systemctl --user enable --now` on the pool's unit, then on the Keeper's. If lingering is off, `loginctl enable-linger "$USER"` keeps the units running after logout. Done when `systemctl --user is-active` says `active` for both and the Keeper's `data/app.db` exists.

5. **Accounts and clients.** Sign the provider accounts in with the `accounts` skill, and connect the clients with the `clients` skill.

## Install the commands

For the full source release use `python3 install.py --dry-run` from its root and follow `docs/installation.md`. Run the approved setup on the server first and then on each client. Rerun that setup after adding a pool. Keep optional plugin, app and alert changes explicit. Use one installation method per machine.

### Standalone plugin only

Use this route only when the user has just the plugin folder and no versioned installation.

The installer is `scripts/install.py` in the plugin's folder, the one two levels above the folder of this file, beside `README.md`, its full description. Call it by its absolute path, written `PLUGIN` here, so it runs from wherever you are. Run it once per machine, the server first:

```sh
python3 PLUGIN/scripts/install.py                      # on the CPA server
python3 PLUGIN/scripts/install.py --client cpa-alias   # on each client, with the server's SSH alias
```

- It links `cpa-status`, `cpa-inventory` and `cpa-reauth` into `~/.local/bin`, pointing at its scripts. Existing versioned links stay with the staged release. It writes `~/.config/cpa-management/config.json`, readable by its owner only.
- On the server it proposes the pools from the systemd user units it finds and lets the user name them. A pool it leaves out is listed with the reason: no Keeper whose `CPA_BASE_URL` is the pool's address, or an accounts folder the commands would refuse. A pool an earlier run wrote is kept as written, with the same reason when the installer would now leave it out.
- On a client it asks the server for its name and the names of its pools.
- It stores no key, never starts, stops or changes a service, and can run again: after adding a pool, run it again on the server and then on each client.
- It asks questions on the terminal: the server's name and each pool's name. Let the user answer them. `--yes` accepts what it proposes (each pool named after its folder, or as an earlier run named it) and `--server NAME` sets the server's name; no option sets a pool's name.

If it finds no pool, write the configuration by hand from the README's "The configuration" section.

The commands use UTC until `CPA_TIMEZONE` is set. Ask the user which time zone they want their days and weeks in, and set it, as a confirmed change, from the README's "The time zone" section: in the shell profile of each machine and, when alerts are scheduled, in the alert service.

## Verify

1. `~/.local/bin/cpa-inventory` on the server: every pool is listed with `service` `active`, and `incomplete` is empty.
2. `~/.local/bin/cpa-status --alerts` on the server, then on each client: exit code 0, and the same pools.

The `status` skill says how to read both and what each reason for an incomplete pool means.

## Change a pool that is running

1. Name the pool and the setting. Tell the user which clients and sessions the change reaches: every client of that pool, and no other pool.
2. Keep a private copy of the pool's `config.yaml` that can be put back, outside any Git repository and readable by its owner only (`cp -p`, then `chmod 600`).
3. Change only the target, through the pool's own management API. A successful write changes the field and saves the whole `config.yaml` again in the latest v8 layout: a file in an older layout is migrated, a missing `server.server-id` is added, and the comments stay on a change of a single value. The pool then reloads it. A rejected write leaves the file unchanged. Tell the user, before the yes, that the file is saved again. The path after `config/` is the field's place in the file, and the body is the new value as JSON. This prints only the HTTP status, and 200 is done:

```sh
API=http://HOST:PORT/v8/management
KEY=$(sed -En 's/^(export[[:space:]]+)?CPA_MANAGEMENT_KEY=//p' /home/cpa/keepers/alpha/.env | tr -d "\"'")
curl -sS -o /dev/null -w '%{http_code}\n' -X PUT -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d 'true' "$API/config/routing/session-affinity"
```

   Stop at the first 401 or 403: five rejected keys in a row block the caller's address for 30 minutes. Never send `management.allow-remote` or `management.secret-key` through it: the API does not refuse them, and who may manage the pool is the user's to change, in the file, themselves. The API is not there when the pool is down: then the user makes the change in the file too.
4. Run `~/.local/bin/cpa-inventory` again. Check the pool you changed, one client of it, and one pool you did not change.
5. If something regressed, put the copy back, and tell the user what is left unverified.

A new entry in a list of keys is the one change made in the file: the `clients` skill has it. After a change of `server.host` or `server.port`, restart the pool's unit: the documentation does not say that a reload moves the listener. The pool's Keeper then needs the new `CPA_BASE_URL` and a restart, and every client of that pool needs the new address. This replaces that one line of the Keeper's `.env` and prints nothing:

```sh
python3 -I -c 'import pathlib, re, sys
path = pathlib.Path(sys.argv[1]); lines = path.read_text().splitlines(keepends=True)
at, = [i for i, line in enumerate(lines) if re.match(r"(?:export\s+)?CPA_BASE_URL=", line)]
lines[at] = lines[at].partition("CPA_BASE_URL=")[0] + "CPA_BASE_URL=" + sys.argv[2] + "\n"; path.write_text("".join(lines))' /home/cpa/keepers/alpha/.env http://HOST:PORT
```
