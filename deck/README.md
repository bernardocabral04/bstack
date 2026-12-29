# BStack Deck

Deck is a read-only GPUI desktop app. Choose an installed tool's section in the sidebar, use the middle list to select a record and inspect it on the right. Every tool works independently.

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
| Fleet | `fleet list --json`, `fleet pool list --json`, `fleet status --json`, `fleet inspect NAME --json` | Machines, load, memory, job slots, disk, capacity limits, managed machine phases, machine groups and jobs |
| Agent Home | `agent-home capabilities` with optional `--context NAME`. Retries `capabilities resolve` on an argument error | Plugins, individual skills, enabling context and setup counts |
| CPA Management | `cpa-status --alerts --json`, `cpa-inventory --pool NAME --accounts` | Account emails, shared quotas, reset times, pool health and alerts |

Deck checks absolute PATH entries, then the user's `.local/bin`, plus `.agents/bin` for Agent Home. On macOS it also checks `/opt/homebrew/bin` and `/usr/local/bin`. With a system-only PATH, those user and Homebrew locations take priority so script interpreters work when launched from Finder. On Windows the commands must be available as `.exe` files. Only put trusted binaries in these directories.

## Find and inspect work

- **Pools** opens with ⌘⇧P on Mac or Ctrl+Shift+P on Windows. Select a pool to see ChatGPT and Claude accounts by email. Expand an account to see its quota reset times and unavailable readings. The account's health belongs to that pool. Shared memberships appear with the other pool names. An account with no reading still belongs to the pool. A quota record alone cannot create a membership.
- **Alerts** and **Needs attention** show the affected pools for each account alert. Select a pool name to reveal the corresponding member when present. If the report omits the scope, Deck looks up current memberships. If no pool can be identified, the alert says “Pool unknown”.
- **Machines** opens on **Active**. Busy machines and temporarily offline inventory entries stay visible. **Available** requires a verified free slot. **Archived** lists archived machines and pending cleanup separately. An **Unverified** archive lacks release evidence or a complete machine identity. These records retain their reservations and stay searchable as `archived_unverified`. On older Fleet versions Deck checks `fleet operation releases --json` and keeps the pending label if the anonymous cases cannot be classified together. Search can open a record in its corresponding tab. The CPU gauge shows load divided by core count. Fleet still makes the admission decision when you submit work.
- **Machine Groups** lists Fleet pools in the sidebar section between Machines and Jobs. Select a group to inspect its strategy, task routes and members in configured order. Click a machine with an inventory entry to open its details. Groups with no members stay visible. Search by machine or task and sort by group size.
- **Jobs → Machine activity** opens on **Running**. Each machine lists its observed executables, working directory names, root PIDs and elapsed times at the last refresh. A shell may show its current step after an arrow. Select a machine to inspect it or a managed job to see its record. Switch to **Slots** for occupancy. The two samples can differ when a job starts or finishes. Managed jobs may also occupy slots, so Deck keeps the counts separate.
- **Search** opens with ⌘K on Mac, Ctrl+K on Windows or /. A provider name or email finds matching pools and associated alerts. Use arrows to preview results and Enter to jump to their section. Escape collapses an expanded member or leaves search.
- **Sort** cycles through priority, name and original order. Machines favour free slots. Pools favour the lowest observed quota among their members.

Deck shows times in 24-hour format using the device’s time zone at the time of each event, including future quota resets. If the local offset is unavailable, Deck shows UTC and labels it explicitly.

Use Tab, Shift-Tab or 1–3 to switch installed tools, and ← or → for sections. ↑ and ↓, J and K, Home and End move through lists outside text entry. Use ⌘R on Mac, Ctrl+R on Windows or Refresh to update readings. When reads have finished, manual refresh also discovers newly installed tools. The menu bar or tray offers Show Deck, Refresh and Quit Deck. Closing the window quits the app.

## Live data

- Deck initially reads installed tools concurrently. Search and Needs attention also refresh across tools. A dedicated section reads its own tool only. Deck refreshes every 30 seconds while its window is visible and active. Reads already in progress finish in the background. Demo mode never starts a CLI.
- Fleet inspection can contact configured machines. To limit network traffic, each cycle probes at most the first 12 inventory entries in batches of four. Managed machines may also appear with their manager-reported phase. An offline or unverified reading is never shown as spare capacity.
- Opening Jobs refreshes Fleet. For verified, busy inventory machines only, Deck checks for the optional Fleet companion `fleet-jobs MACHINE --json` next to the Fleet executable. The companion may contact configured machines over SSH. Without it, the slots and managed jobs remain available. No raw command lines are displayed. Use demo mode to avoid sharing real directory names or job details.
- CPA can contact its configured services. Deck uses quota records already deduplicated by CPA. It shows gauges only for observed readings. The lowest observed percentage drives quota warnings, with warnings at 20% and critical status at 5%. An account health warning takes precedence. Partial reports remain labelled.
- Deck never submits jobs, changes configuration, or requests credentials. It invokes existing commands with closed standard input, respects their own authentication and discards error output. Individual reads allow 10 seconds for Fleet and Agent Home, 30 seconds for CPA, and up to 4 MiB of JSON. Generic errors replace failed readings. There is no local report cache on disk.
- Live views display account email addresses. When status masks addresses, Deck requests the pool inventory from the sibling CPA executable. Only one match by pool, provider and masked email can supply the full address. An ambiguous match or failed inventory leaves the address masked. Missing addresses appear as “Email unavailable”. Report-local numbers are never used to join separate command responses.
- Deck keeps addresses in memory and excludes them from diagnostics. Copy email on an alert writes the displayed address to the system clipboard. Use **Demo** for screenshots and screen sharing. Its email addresses are fictional.

The ChatGPT and Claude marks are bundled locally. See [provider icon credits](assets/providers/README.md).

## Verify

```sh
cargo fmt --check
cargo test --locked
cargo run --locked -- --smoke
cargo run --locked -- --smoke-ui
```

The first smoke check runs without a window. The UI check needs a desktop. It creates the tray, checks the capacity filter, group and job navigation and attention list, searches by keyboard, checks pool isolation and alert navigation, visits all three demo areas, scrolls the skills list and exits. For a visual check, render only the synthetic GPUI window into an existing directory.

```sh
mkdir -p target/visual
cargo run --locked --features visual-check -- --capture-demo target/visual
```

To check discovery and response parsing against the tools installed on this computer, run the opt-in test below. It can contact your configured machines and services. It prints section counts and skips missing tools. It fails if no supported tool is present. The regular tests and CI use synthetic data only.

```sh
cargo test --locked live_installed_tools -- --ignored --nocapture
```
