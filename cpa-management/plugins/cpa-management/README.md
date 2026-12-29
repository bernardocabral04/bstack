# CPA Management

A command-line tool for a CLIProxyAPI server (CPA) that runs one or more pools. It reads the pools and their Usage Keepers and tells you what they hold and how they are doing:

| Command | What it does |
|---|---|
| `cpa-status` | Usage, quotas, resets and alerts, per pool and per account |
| `cpa-inventory` | The pools, their accounts and whether each service is running |
| `cpa-reauth` | Signs an account in again when the provider asks for it |

Once installed, run a command with `--help` to see its options.

The plugin is self-contained: the three commands, the monitor, the optional Pushover and webhook helper and the installer are all in `scripts/`.

## What the server needs

The CPA server is the machine where the pools run. Only there do the commands read the pools. On it you need:

- Python 3.9 or later, with PyYAML installed for the system Python, such as the `python3-yaml` package on Debian and Ubuntu. A copy installed with `pip install --user` is not enough: the commands do not load it when a client asks the server.
- Each pool running as a systemd user unit, with its own `config.yaml`.
- A Usage Keeper per pool: a folder with the Keeper's `.env` and `data/app.db`. Its `CPA_BASE_URL` is exactly `http://HOST:PORT`, with the host and the port written in that pool's `config.yaml`. The same file holds the pool's `CPA_MANAGEMENT_KEY`; the installer checks that it is there and never copies it.

A client is any other machine you want to run the commands from. It reads nothing itself: it asks the server over SSH. On a client you need:

- Python 3.9 or later. PyYAML is not needed.
- An SSH alias for the server in `~/.ssh/config` that connects with a key, without a password prompt, and whose host key is already in `known_hosts`. Connect once by hand to check it.

## Install

For the full source release, use `python3 install.py` at the repository root. This gives you versioned commands, updates and optional integrations. Run it on the server first, then on clients. For removal use `python3 install.py uninstall` from the same release. It keeps the CLI configuration and state.

### Standalone plugin only

Use the following method only if you received the plugin folder on its own. Pick one installation method per machine.

The installer is `scripts/install.py`. Run it once per machine, from wherever this folder is. It does the same job in both cases below.

**As a plugin.** If your agent's plugin manager installed this plugin for Claude Code or Codex, the folder is already on the machine: it is the one that holds `scripts/install.py`. Run the installer from it.

**From an archive.** If you received this folder as an archive, unpack it somewhere it can stay, such as `~/.local/opt/cpa-management`.

Then, on the CPA server first:

```sh
python3 scripts/install.py
```

And on each client, with the SSH alias of the server:

```sh
python3 scripts/install.py --client cpa-alias
```

The installer:

1. Links `cpa-status`, `cpa-inventory` and `cpa-reauth` into `~/.local/bin`, pointing at this folder for a standalone install, and makes the three commands executable if the archive lost that. Existing versioned links stay on their current version. Add `~/.local/bin` to your `PATH` if it is not there.
2. Proposes the configuration, lets you change the names on the server, and writes it to `~/.config/cpa-management/config.json`, readable by you only. `--yes` accepts the proposal without asking, and on the server `--server NAME` sets the server's name.

On the server, the proposal comes from the folders it finds: it reads the unit files in `~/.config/systemd/user`, takes each folder with a pool's `config.yaml` that a unit names, and pairs it with the Usage Keeper folder whose `CPA_BASE_URL` is that pool's address. It looks for a Keeper in the folders the units name and beside each pool's folder. A pool with no Keeper, or one whose accounts folder the commands would refuse, is listed and left out, with the reason. Before it writes, the installer has the commands read the configuration.

On a client, it asks the server for its name and the names of its pools, so install on the server first.

The installer stores no key, and it never starts, stops or changes a service. It can run again at any time, with no option: a client follows the same server, and the server keeps the names you chose and adds the pools that are new. To turn a client into the server, run it there with `--server NAME`. It never drops a pool: one it does not find again, one it would now leave out (it says why), or one you wrote by hand, stays as it was written, and so do a unit and a Keeper you chose by hand for a pool it finds, while they still serve it. Remove a pool that is gone by editing the file. If you move this folder, run it again so the shortcuts point at the new place.

## The configuration

If the installer cannot find your pools, write `~/.config/cpa-management/config.json` by hand and run `chmod 600` on it. The commands refuse a file that others can read. `scripts/` holds an example of each form.

On the server (`scripts/config.server.example.json`):

| Field | What to fill in |
|---|---|
| `server` | A name for this server. Clients check that the server they reach says this name. |
| `pools[].name` | A name for the pool: lower-case letters, digits and hyphens, starting with a letter. |
| `pools[].config` | The pool's `config.yaml`, as an absolute path with no `~` and no symbolic link. The commands read the address, the port and the accounts folder from it. |
| `pools[].keeper` | The pool's Usage Keeper folder, written the same way. |
| `pools[].unit` | The pool's systemd user unit, such as `cliproxyapi-alpha.service`. |

On a client (`scripts/config.client.example.json`):

| Field | What to fill in |
|---|---|
| `server` | The name the server gives itself in its own configuration. |
| `ssh` | The SSH alias of the server. Its presence is what makes this machine a client. |
| `pools` | The names of the server's pools. |

The names and the number of pools are yours to choose. The file holds no address, port, key or account.

## The time zone

The commands use UTC unless `CPA_TIMEZONE` names another time zone, as an IANA name in its exact spelling:

```sh
export CPA_TIMEZONE=America/New_York
```

It decides where a day and the week (from Monday) start for usage, and the zone of every time in the text, the JSON and the alerts. Days follow the zone's daylight saving changes. The JSON keeps its fields: each time carries its UTC offset.

- **At the terminal**, on the server or on a client, set it in your shell profile. A client sends its own time zone with each request, so the report follows the machine you ask from.
- **For scheduled alerts**, set it in the service on the server, as shown below. The service does not read your shell profile.

An empty or unknown name stops `cpa-status` with a message, before it reads a pool or sends anything. The names come from the machine's time zone database: if a valid one is refused, install the system's `tzdata` package. A client's time zone has to be known to the server too.

## Update from 2.x

Update the server first, then each client: a 3.x client refuses a report that a 2.x server gives in another time zone. Two things change for you:

- Reports, `--help` and alert texts are in English. The JSON fields, the `cpa.quota.v1` event and the exit codes are the same, so scripts that read the JSON keep working; scripts that read the text need a change.
- Version 2.x used one fixed time zone, the one on the first line of its text report. Set `CPA_TIMEZONE` to it, at the terminal and in the alert service, to keep days and weeks where they were. Alerts already sent are not repeated.

## Scheduled quota alerts

The server runs `cpa-status --notify` every 15 minutes under its user timer. Choose one delivery channel with `CPA_ALERT_CHANNEL`. The default is `pushover`. Each channel reads its own private file on the server. Keep real URLs, tokens and credentials out of Git, logs and command arguments.

- **Pushover** uses `~/.config/cpa-management/pushover.conf` with one assignment per line for `PUSHOVER_USER_KEY` and `PUSHOVER_APP_TOKEN`. Set `CPA_PUSHOVER_CONFIG` to use another absolute path.
- **Webhook** uses `~/.config/cpa-management/webhook.json`. Set `CPA_WEBHOOK_CONFIG` to use another absolute path. Create a regular file owned by the service user with mode 0600. Use an HTTPS URL without embedded credentials or a fragment. A query string is allowed. Omit `bearerToken` when the receiver needs no Authorization header.

```json
{"url":"https://example.org/alerts","bearerToken":"example"}
```

Validate the local configuration before switching. This command checks the channel, its private file and the time zone. It makes no network requests and reserves no thresholds.

```sh
CPA_ALERT_CHANNEL=webhook ~/.local/bin/cpa-status --check-notify
```

To activate the webhook or set the time zone of the alerts, save the lines you need in `~/.config/systemd/user/cpa-management-alerts.service.d/channel.conf` and run `systemctl --user daemon-reload`. If using a custom path, set it for both the check and the service. To switch back, validate the Pushover file, change the channel to `pushover` and reload.

```ini
[Service]
Environment=CPA_ALERT_CHANNEL=webhook
Environment=CPA_TIMEZONE=America/New_York
```

A webhook receives one JSON POST per batch. The body contains `event` (`cpa.quota.v1`), `text` (a short summary) and `alerts` (an array). Each item contains `provider`, `window`, `level`, `remainingPercent`, `observedAt` and `resetAt`. Times are in the service's time zone and include a UTC offset. Account identifiers, addresses and pool names stay on the server. The receiver must respond with HTTP 2xx. The client uses a 10-second socket timeout and follows no redirects.

Both channels share one reservation per account, window and threshold (20% and 5% remaining). A failed configuration check reserves nothing. Once a send starts, its reservation persists even if delivery is uncertain. Check the user journal and receiver before intervening. Changing channels does not replay old alerts or trigger a fallback send.

## Remove a standalone plugin installation

Check that the three shortcuts in `~/.local/bin` point to this folder before removing those links. Keep your configuration under `~/.config/cpa-management` unless you intend to delete private settings too. Besides those, the installer only created `~/.local`, `~/.local/bin` and `~/.config` if they were missing, and made `cpa-status`, `cpa-inventory` and `cpa-reauth` executable in this folder, when they were not.

## Tests

```sh
python3 -m unittest discover --start-directory test
```

The tests run in temporary folders with fictitious data, without network and without SSH.
