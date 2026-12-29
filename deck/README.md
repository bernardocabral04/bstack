# BStack Deck

Deck is a read-only GPUI desktop app. Open Overview to find available machines, review alerts and check recent jobs. Select a row to inspect the underlying readings. Each tool works independently. Deck discovers installed commands on this computer and never needs a checkout of any other BStack component.

## Run locally

Use stable Rust with Cargo and a graphical desktop. On macOS, install the Xcode command line tools. On Windows, use the MSVC Rust target and the Visual Studio C++ build tools with a Windows SDK. Windows builds target native executables and still need validation on Windows. The desktop crate currently targets macOS and Windows only.

From this directory, preview the built-in synthetic workspace, then run with your installed commands.

```sh
cargo run --locked -- --demo
cargo run --locked
```

On macOS, build a local application bundle with a Dock icon. This creates an ad-hoc signed bundle in the build directory. It does not install a service, modify your tools, or notarize a release.

```sh
sh scripts/package-macos.sh
open target/release/Deck.app
```

Use `sh scripts/package-macos.sh --debug` for a faster development build under `target/debug`. To inspect a specific Agent Home context, launch the executable with a name, for example `target/release/Deck.app/Contents/MacOS/deck --context global`. With no override, Agent Home resolves the launch directory. Finder may provide a different directory and PATH from an interactive shell.

## What appears

| Area | Command interface | Readings |
| --- | --- | --- |
| Fleet | `fleet list --json`, `fleet status --json`, `fleet inspect NAME --json` | Machines, load, memory, job slots, disk, capacity limits, managed machine phases and jobs |
| Agent Home | `agent-home capabilities` with optional `--context NAME`. Retries `capabilities resolve` on an argument error | Plugins, individual skills, enabling context and setup counts |
| CPA Management | `cpa-status --alerts --json` | Shared quotas by account, reset times, pool health and alerts |

Deck checks absolute PATH entries, then the user's `.local/bin`, plus `.agents/bin` for Agent Home. On macOS it also checks `/opt/homebrew/bin` and `/usr/local/bin`. With a system-only PATH, those user and Homebrew locations take priority so script interpreters work when launched from Finder. On Windows the commands must be available as `.exe` files. Only put trusted binaries in these directories.

## Find and inspect work

- **Overview** compares up to five machines and shows the number of confirmed free slots in the inventory read by Deck. Choose **Available only** to keep machines with a verified reading, a known job limit and room for work. **View all** opens the full collection with the same filter. The CPU gauge shows load divided by core count. Fleet still makes the admission decision when you submit work.
- **Needs attention** collects unavailable machines, failed or blocked jobs, quota and account alerts, and pool problems. A quota alert already present in the list replaces its matching account warning. A normal busy machine stays in the capacity list.
- **Search** opens with ⌘K on Mac, Ctrl+K on Windows or /. Type or paste words to match names, sections, identifiers and field values across tools. Use arrows and Enter to open a result. Escape returns to the list, then to the previous section. Use Backspace to remove characters or reopen Search to clear the query.
- **Sort** cycles through the section's priority order, name and original order. Machines favour free slots. Accounts favour the lowest observed quota. Reset times use UTC.
- **Details** link jobs to machines, alerts to accounts and skills to plugins when the destination exists. Copy ID copies the displayed identifier. On alerts, Copy account copies the account name.

Use 0 for Overview, Tab, Shift-Tab or 1–3 to switch installed tools, and ← or → for sections. ↑ and ↓, J and K, Home and End move through tables. Use ⌘R on Mac, Ctrl+R on Windows or Refresh to update readings. When reads have finished, manual refresh also discovers newly installed tools. The menu bar or tray offers Show Deck, Refresh and Quit Deck. Closing the window quits the app.

## Live data

- Overview, Search and Needs attention read installed tools concurrently. A dedicated section reads its own tool only. Deck refreshes every 30 seconds while its window is visible and active. Reads already in progress finish in the background. Demo mode never starts a CLI.
- Fleet inspection can contact configured machines. To limit network traffic, each cycle probes at most the first 12 inventory entries in batches of four. Managed machines may also appear with their manager-reported phase. An offline or unverified reading is never shown as spare capacity.
- CPA can contact its configured services. Deck uses quota records already deduplicated by CPA. It shows gauges only for observed readings. The lowest observed percentage drives the account indicator, with warnings at 20% and critical status at 5%. An account health warning takes precedence. Partial reports remain labelled.
- Deck never submits jobs, changes configuration, or requests credentials. It invokes existing commands with closed standard input, respects their own authentication and discards error output. Individual reads allow 10 seconds for Fleet and Agent Home, 30 seconds for CPA, and up to 4 MiB of JSON. Generic errors replace failed readings. There is no local report cache on disk.
- Tool identifiers and context names may reveal private details. Deck excludes raw command diagnostics, account addresses and target identifiers from its display model. Use **Demo** for screenshots.

## Verify

```sh
cargo fmt --check
cargo test --locked
cargo run --locked -- --smoke
cargo run --locked -- --smoke-ui
```

The first smoke check runs without a window. The UI check needs a desktop. It creates the tray, checks the capacity filter and attention list, searches by keyboard, opens a result, returns to the list, visits all three demo areas, scrolls the skills list and exits. For a visual check, render only the synthetic GPUI window into an existing directory.

```sh
mkdir -p target/visual
cargo run --locked --features visual-check -- --capture-demo target/visual
```

To check discovery and response parsing against the tools installed on this computer, run the opt-in test below. It can contact your configured machines and services. It prints section counts and skips missing tools. It fails if no supported tool is present. The regular tests and CI use synthetic data only.

```sh
cargo test --locked live_installed_tools -- --ignored --nocapture
```
