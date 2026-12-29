# Install CPA Management

`install.py` sets up one machine. Run it on the CPA server first, then on each client. It copies nothing from one machine to another and downloads nothing: what it installs is the checkout you run it from, so review that first.

## What you need

- Python 3.9 or later.
- **On the CPA server**: PyYAML for the system Python and one systemd user unit per pool, as the [server guide](../plugins/cpa-management/README.md#what-the-server-needs) describes.
- **On a client**: an SSH alias for the server that connects with a key, without a password, and with its host key already verified.

Run it as the user who owns the home folder, without `sudo`.

## Set up

```sh
python3 install.py --dry-run --client cpa-alias   # see the plan first, if you want
python3 install.py
```

It finds out what this machine is, in this order:

1. The configuration of an earlier run.
2. A CLIProxyAPI pool or a Usage Keeper named by your systemd user units. The machine is then the server.
3. Your answer. Without questions, it stops and asks for an option.

`--client SSH_ALIAS` and `--server NAME` decide it for you, whatever is found.

Then it asks about the optional parts, shows the plan and waits for a yes. Until then nothing is written. A client does connect to its server before the plan, to read the names of the pools.

| Part | Where it goes |
|---|---|
| The version | `~/.local/opt/cpa-management/versions/VERSION`, with `current` as the link to the one in use |
| The three commands | `~/.local/bin`, as links through `current` |
| The configuration | `~/.config/cpa-management/config.json`, readable by you only |

Check the result with `~/.local/bin/cpa-status --alerts`.

## Optional parts

None of them is installed unless you say yes or name it. A plugin this installation already registered is refreshed on every run; `--no-claude` or `--no-codex` skips that.

| Option | What it does |
|---|---|
| `--claude`, `--codex` | Adds this installation as a local marketplace of that tool and installs the plugin. The tool's own command does the work. |
| `--alerts` | On the CPA server, enables the systemd user timer that checks the quotas every 15 minutes. |
| `--app` | On a Mac, runs `scripts/install.sh install` for the [menu bar app](mac-app.md). |

A part you ask for by name and that cannot be installed stops the setup before any change. If one fails later, the commands stay installed, the others go on, and the exit code is 1. Run `install.py` again to retry.

**Alerts.** Write the private file of your channel first: Pushover or a webhook, as in [Scheduled quota alerts](../plugins/cpa-management/README.md#scheduled-quota-alerts). `--alert-channel webhook` also writes the service's `channel.conf`, when there is none. The installer checks the channel on this machine, sends nothing, and enables the timer only if the check passes. Once the timer is on, real notifications can go out, and the first run can be immediate. If another unit of yours already sends these alerts, remove it first. Run `loginctl enable-linger` to keep the timer going while you are logged out.

**The app.** The checkout must have no uncommitted changes and a bundle assembled from its current commit, which `scripts/install.sh assemble` builds. Its installer asks for the addresses and management keys of the pools, so omit `--yes` during app setup or update. Quit and reopen the app after changing the pool list.

## Without questions

```sh
python3 install.py --yes --server my-server --alerts --alert-channel webhook
python3 install.py --yes --client cpa-alias --claude --codex
```

`--yes` accepts the proposed names and installs only the optional parts you name. The exit code is 0 when all is done, 1 when something is not, and 2 for options that do not go together.

`--dry-run` works with every command. It writes nothing and does not contact the CPA server. It does ask the Claude Code, Codex and systemd commands what they have. It shows an optional part only when you name it.

## Update

Get and review the new version, then, on the server first:

```sh
python3 install.py update
```

It installs the new version beside the old one, moves `current` to it, refreshes the plugins this installation registered and reloads the alert units. The configuration stays as it is, and a timer you turned off stays off. It stops if the new version would refuse your configuration. The app is updated only with `--app`.

Older versions stay on disk. To go back, run `python3 scripts/stage.py --apply` from a checkout of the older version. The plugins then need their own refresh.

To add a pool or a plugin to an existing installation, run `python3 install.py` again instead. It keeps the names you chose and never drops a pool.

## Uninstall

```sh
python3 install.py uninstall
```

It stops the timer, removes the plugins, the commands and the versions, and lists what it keeps:

- `~/.config/cpa-management`, with the configuration and the private files of the channels, and `~/.local/state/cpa-management`. Delete them yourself if you no longer need them.
- A version you changed, or one older than 3.0, which has no record to compare with. Delete its folder by hand.
- The menu bar app and its keys, unless you add `--app`.

If a step fails, it stops with the commands still in place. Correct it and run it again.

## What it does not touch

It stops before any change when it finds a command with its name that it did not make. It never replaces a unit or a marketplace of yours either: that part is not offered, and naming it stops the setup. It never replaces a configuration that is a link to a file of yours. When a new configuration would lose something of the earlier one, that one stays beside it as `config.json.bak`. It never prints a key, and never starts, stops or changes a pool.

If you installed before from a plugin folder or an archive, your three shortcuts lead straight there, and `install.py` stops at them. Verify the three links under `~/.local/bin` belong to the older installation and move only those links aside before retrying. Your configuration is reused. The other way round needs nothing: the [installer inside the plugin](../plugins/cpa-management/README.md#install) keeps the shortcuts of a versioned installation.
