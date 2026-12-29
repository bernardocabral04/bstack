# BStack

BStack brings three independent tools and an optional desktop app into one repository. Run each component from its own directory. You can install one component without installing the others.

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

## Releases

Use tags such as `agent-home/v0.1.1`, `fleet/v1.0.0`, `cpa-management/v3.0.1` and `deck/v0.1.0`. A CPA Management tag runs the package checks and creates a draft for manual review. Its source archive contains only CPA Management.

[Agent Home 0.1.0](https://github.com/bernardocabral04/bstack/releases/tag/agent-home/v0.1.0) and [CPA Management 3.0.0](https://github.com/bernardocabral04/bstack/releases/tag/cpa-management/v3.0.0) preserve their original commits. At these two tags, run installation commands from the repository root. The CPA Management release includes the original source archive and SHA-256 checksum.

## License

BStack is licensed under the [MIT License](LICENSE). Each component includes its own license so it can be distributed separately. Agent Home and CPA Management retain their original copyright notices. Third-party dependencies and the [provider icons in Deck](deck/assets/providers/README.md) retain their respective licenses. Trademarks belong to their owners.
