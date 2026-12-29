# BStack

BStack brings three independent tools and an optional desktop app into one repository. Run each component from its own directory.

| Tool | Purpose | First local check |
| --- | --- | --- |
| [Agent Home](agent-home/) | Manage instructions, skills and project context for coding agents. | `python3 -B -m unittest discover -s tests` |
| [Fleet](fleet/) | Manage machines, check resources and route work. | `(umask 077 && go test -timeout 25m ./...)` |
| [CPA Management](cpa-management/) | Inspect CLIProxyAPI pools, quota and alerts. | `python3 -B scripts/smoke.py` |

## BStack Deck

[Deck](deck/) is the optional desktop app for macOS and Windows. It discovers installed tools and reads their public command-line interfaces. Each tool works independently when Deck is closed or absent.

From `deck/`, use `cargo run --locked -- --demo` to explore a sample workspace or `cargo run --locked` to use your installed tools. The desktop workflow builds Deck from a separate checkout with only that directory.

## Work on one tool

In a fresh clone, choose a directory. For example, to work on Fleet alone, run the following from the repository root.

```sh
git sparse-checkout init --cone
git sparse-checkout set fleet
cd fleet
```

Each component owns its dependencies, tests, installation and versioning. The workflows check out only the component under test. Keep integrations optional and use the other tool's published interface. Keep machine inventories, identities, credentials, personal instructions and operational data outside this repository.

## Releases and history

Use tags such as `agent-home/v0.1.1`, `fleet/v1.0.0`, `cpa-management/v3.0.1` and `deck/v0.1.0`. A CPA Management tag runs the package checks and creates a draft for manual review. Its source archive contains only CPA Management. Existing upstream releases and installation paths stay in place until a separate cutover.

Agent Home and CPA Management keep their original Git histories and MIT licenses in their directories. The local Fleet import covers its command line tools, adapters, monitoring service, plugin, packaging and supporting tests. Historical machine reports, experimental runs and the superseded CPA plugin remain in the original workspace. Fleet's license needs confirmation before public distribution.
