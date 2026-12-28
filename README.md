# CPA Management

See how much Claude and Codex quota is left across your [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) pools, which accounts need attention and when their limits reset. Use the command line on Linux or macOS, add an agent plugin, or check the menu bar on a Mac.

<p>
  <img src="docs/images/accounts.png" width="330" alt="Sample quotas for shared accounts with reset times and sign-in warnings">
  <img src="docs/images/work.png" width="330" alt="Dark mode with a second pool, a partial reading and disabled accounts">
</p>

Both panels show invented accounts. The totals combine available quota across accounts in one pool. A shared account can appear in more than one pool, so adding those pools together would count the same quota twice.

## Choose a starting point

- **CLI** — `cpa-inventory` lists pools and service health. `cpa-status` shows usage, quotas and reset times. `cpa-reauth` starts a sign-in only with an explicit target and `--start`.
- **Alerts** — a systemd user timer on the server checks remaining quota every 15 minutes. Choose [Pushover or an HTTPS webhook](plugins/cpa-management/README.md#scheduled-quota-alerts).
- **Agent plugin** — four skills cover status, setup, accounts and clients. The installer offers Claude Code and Codex. Other tools can load the [skills directory](plugins/cpa-management/skills) directly.
- **Mac app** — [CPA Quotas](docs/mac-app.md) connects directly to management endpoints, reads keys from Keychain and can change account state. Try the sample panel before entering credentials.

These components run independently of Agent Home, Fleet and T3 Code. This community project is independent of CLIProxyAPI and the providers.

## Try it offline

From a reviewed copy of the source, run `python3 -B scripts/smoke.py`. It installs, updates and removes a client in a temporary home using a simulated SSH server. It needs Python 3.9 or later and makes no network requests.

On macOS 26 or newer with the Swift toolchain, use a Git checkout for the app. This opens a local sample.

```sh
scripts/install.sh assemble
".build/bundle/CPA Quotas.app/Contents/MacOS/CPAQuotas" --fixture Tests/CPAQuotasKitTests/Fixtures/sample-accounts.json
```

## Set up the CLI

Use a Linux server running a systemd user service and [Usage Keeper](https://github.com/Willxup/cpa-usage-keeper) for each pool. Install PyYAML for the server's system Python. Clients need Python and SSH with a verified host key. Keep management access private. The [server guide](plugins/cpa-management/README.md#what-the-server-needs) lists the required files.

1. On the server, run `python3 install.py`. Review the detected pools and confirm the plan.
2. On each client, replace `cpa-alias` with its SSH alias for the server.

   ```sh
   python3 install.py --client cpa-alias --dry-run
   python3 install.py --client cpa-alias
   ```

3. Check the expected pools and look for an empty `incomplete` list. Keep the output private.

   ```sh
   ~/.local/bin/cpa-inventory
   ~/.local/bin/cpa-status --alerts --json
   ```

The installer stages the reviewed version under `~/.local/opt/cpa-management`. It keeps private settings in `~/.config/cpa-management`. Add `~/.local/bin` to your PATH. The Mac app can import the CLI's pool names and order once. Set the endpoints and keys on the Mac separately.

## Update or remove

Run `python3 install.py update` from the reviewed new version, server first. Reports default to UTC. For the same reporting days as 2.x, [set CPA_TIMEZONE](plugins/cpa-management/README.md#the-time-zone) in your shell and alert service before updating. Check the [migration notes](CHANGELOG.md).

Run `python3 install.py uninstall --dry-run` to review removal. Omit `--dry-run` to proceed. The CLI keeps private configuration and state. Removing the app with `--app` also removes its settings and keys.

[Installation options](docs/installation.md) · [Mac app](docs/mac-app.md) · [Security](SECURITY.md) · [Contributing and tests](CONTRIBUTING.md) · [MIT license](LICENSE)
