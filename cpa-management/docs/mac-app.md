# CPA Quotas for Mac

A menu bar app that shows the quotas of your CLIProxyAPI pools and can enable, disable, reorder and sign in their Claude and Codex accounts. It reads each pool's management API directly. You choose the pools and their names. The CLI in `plugins/cpa-management` is optional.

## Build

You need macOS 26 and a Swift toolchain with the macOS 26 SDK. There are no third-party dependencies.

```sh
scripts/install.sh assemble   # builds and signs .build/bundle/CPA Quotas.app
scripts/install.sh install    # asks for pools and keys, checks the pools, installs and launches
scripts/install.sh uninstall  # removes the app and everything it stored
```

`install` only accepts a bundle assembled from the current commit with a clean tree, so commit first. The signature is ad hoc: the app is for the Mac that built it, and macOS may ask for Keychain access again after a rebuild.

To try the app without a real pool:

```sh
APP=".build/bundle/CPA Quotas.app/Contents/MacOS/CPAQuotas"
"$APP" --fixture Tests/CPAQuotasKitTests/Fixtures/sample-accounts.json  # static sample data

scripts/rehearsal-server.py          # a fake management API on 127.0.0.1; leave it running
"$APP" --rehearsal local/rehearsal   # in another terminal
```

## Configuration

`scripts/install.sh install` runs `scripts/keys.sh setup` the first time and keeps what is stored on later installs. You can run `scripts/keys.sh` yourself at any time:

```sh
scripts/keys.sh setup                # name the pools, then give an address, scheme, port and key for each
scripts/keys.sh setup alpha beta     # the same, with the names already given
scripts/keys.sh setup --import-cli   # the same, with the pool names of the CLI
scripts/keys.sh add gamma            # add a pool at the end
scripts/keys.sh edit alpha           # change the address, scheme, port or key; without a name, every pool
scripts/keys.sh rename alpha client-a
scripts/keys.sh remove beta          # asks first; removes the pool and its key from this Mac only
scripts/keys.sh list                 # pools, addresses and whether each has a key
```

- **Names** use lower-case letters, digits and hyphens, and start with a letter, as in the CLI.
- **Order** in the app is the order you give to `setup`. To change it, run `setup` with the names in the new order. Pools you do not name stay, after the others.
- **Answers:** an empty answer keeps the stored value. New pools use HTTPS and port 443 unless you answer otherwise. Nothing is stored until every question is answered.
- **Reopen the app** after adding, renaming, removing or reordering pools. It reads the list when it starts. A new address or key applies at the next refresh.

With no arguments, `keys.sh` runs setup on a new installation or edits the configured pools. Only `--legacy` offers the old fixed list and defaults new entries to plain HTTP.

### Names from the CLI

If `~/.config/cpa-management/config.json` exists, `setup` lists its pool names and asks whether to use them. It accepts both the server and the client form of that file. Only the names and their order are imported, once: later changes to the CLI configuration do not reach the app. You still give each address and key yourself. The script never opens the CLIProxyAPI or Usage Keeper files that a server configuration points to.

### Keys

- Key input is hidden. Keys go only to the Keychain, never to a file, a command argument or the output.
- If you change a pool's address, scheme or port and keep its stored key, the script asks before that key is used at the new address. Without a yes, nothing changes.
- If the Keychain or the settings file cannot be written, the script puts the earlier pools and keys back.
- All the keys share one Keychain item, which holds about 1,900 characters including the pool names. The script refuses a longer set.

### Renaming and removing

A rename keeps the address and the key. Entries already in the change log keep the old name. The script refuses to rename, remove or readdress a pool while the change log has an unfinished action for it: review that action in the app first.

### Where things are stored

| What | Where |
|---|---|
| Installed app | `~/Applications/CPA Management v3 Quotas.app` |
| Pool settings (`settings.json`), change log, notification memory | `~/Library/Application Support/CPA Management v3 Quotas/` |
| Management keys | Keychain, service `org.cpa-management.quotas`, account `management-keys` |
| Launch at login | `~/Library/LaunchAgents/org.cpa-management.quotas.plist` |

`settings.json` has one entry per pool: `{"alpha": {"address": "cpa.example.com", "port": 443, "scheme": "https", "order": 0}}`. An entry without `scheme`, from an earlier version, means HTTP; the next change made with `keys.sh` writes the missing fields.

`scripts/install.sh uninstall` removes all of this whatever the pools are called. It leaves the CLI and its configuration alone.

**Open Report** runs `~/.local/bin/cpa-status` in the default terminal. The command appears only when that file exists and is executable; `plugins/cpa-management/scripts/install.py` puts it there. The app does not call `cpa-inventory` or `cpa-reauth`: it signs accounts in through the management API.

## Compatibility

- Pools need CLIProxyAPI 8.0.48 or later. Signing in a Claude account needs 8.0.53.
- Prefer HTTPS, with a certificate this Mac trusts. Over plain HTTP the management key travels unencrypted, so use it only on a private network. macOS allows plain HTTP to an IP address, a name without a domain or a `.local` name, and blocks it to a full domain name.
- The app can be installed beside the Fleet app, which is also called CPA Quotas. They share no files, keys or preferences, and nothing is migrated between them. Both appear as "CPA Quotas" in the menu bar and System Settings. If both watch the same pools you get notifications twice; do not change accounts in both at once, because neither sees the other's change log.

## Limits

- Only Claude and Codex accounts are supported.
- Some source comments cite design notes (ADR, "facto", `DESIGN.md`) that are not in this repository.

## Tests

```sh
scripts/test.sh                                              # everything
swift test                                                   # the app
python3 -m unittest discover -s scripts/tests -p 'test*.py'  # the install scripts
```

The app and install script tests need a Mac. They use temporary folders and fake tools, never the real Keychain or a pool. `SharedCasesTests` reads `plugins/cpa-management/test/shared-cases.json`, so run them from the full repository.
