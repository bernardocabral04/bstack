# BStack

BStack brings three tools into one repository. Pick the one you need and run its commands from its own directory.

| Tool | Purpose | First local check |
| --- | --- | --- |
| [Agent Home](agent-home/) | Manage instructions, skills and project context for coding agents. | `python3 -B -m unittest discover -s tests` |
| [Fleet](fleet/) | Manage machines, check resources and route work. | `(umask 077 && go test -timeout 25m ./...)` |
| [CPA Management](cpa-management/) | Inspect CLIProxyAPI pools, quota and alerts. | `python3 -B scripts/smoke.py` |

## Work on one tool

In a fresh clone, choose a directory. For example, to work on Fleet alone, run the following from the repository root.

```sh
git sparse-checkout init --cone
git sparse-checkout set fleet
cd fleet
```

Each tool owns its dependencies, tests, installation and versioning. The workflows check out only the component under test. Keep integrations optional and use the other tool's published interface. Keep machine inventories, identities, credentials, personal instructions and operational data outside this repository.

## Releases and history

Use tags such as `agent-home/v0.1.1`, `fleet/v1.0.0` and `cpa-management/v3.0.1`. A CPA Management tag runs the package checks and creates a draft for manual review. Its source archive contains only CPA Management. Existing upstream releases and installation paths stay in place until a separate cutover.

Agent Home and CPA Management keep their original Git histories and MIT licenses in their directories. The local Fleet import covers its command line tools, adapters, monitoring service, plugin, packaging and supporting tests. Historical machine reports, experimental runs, the legacy Apple clients and the superseded CPA plugin remain in the original workspace. Fleet's license needs confirmation before public distribution.
