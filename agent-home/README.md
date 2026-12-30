# Agent Home

Keep one set of instructions, contexts and skills for your coding agents in [T3 Code](https://t3.codes/). Select a plugin for a whole team, narrow it to one project or exclude a skill in a subfolder. Each agent gets the selection for its working directory.

The program lives in this repository. Your instructions and plugin choices live in a separate directory you control. You can version that directory privately and reuse it across machines. Fleet is optional. If you configure machine-specific exclusions, Agent Home resolves the host against the active native inventory using `~/.local/bin/fleet inventory status` and `inventory export`. An unavailable or inactive inventory stops that selection.

## Try it

Use Linux or macOS with Git, Python 3.11 or later, T3 Code on your PATH and at least one installed agent. The default agent is Codex. The local example needs no model calls or downloads after cloning.

```sh
git clone --filter=blob:none --sparse https://github.com/bernardocabral04/bstack.git
cd bstack
git sparse-checkout set agent-home
cd agent-home
export PATH="$PWD/bin:$PATH"
export AGENT_HOME_DIR="$HOME/.config/agent-home"
agent-home init
agent-home t3
```

Choose a **new directory** for `init`. It refuses to overwrite an existing one. Keep the two exports in your shell configuration with the absolute path to this checkout. Without `AGENT_HOME_DIR` the default is `~/.agents`. Use a single configuration per OS user. Changing this variable alone does not isolate your agent profiles.

For several agents, replace the init command with this one.

```sh
agent-home init --harness codex --harness claude --harness opencode --harness agy
```

### Add your first project

On a fresh configuration only, copy the [example](examples/demo) from this checkout. It maps `~/Projects/demo-site` to `team/site`. The site inherits team writing rules and adds a proofreading skill.

```sh
cp -R examples/demo/. "$AGENT_HOME_DIR/"
agent-home context team/site
agent-home plugins load --context team/site
agent-home plugins load --context global
```

The site lists `editorial:proofread`. The global selection is empty. Edit `contexts/index.json` in your private directory to point to a real project, using paths relative to your home directory. From a project folder you can omit the context name.

### Connect T3 Code

Review the paths and settings in the preview before applying. Back up your existing agent settings first.

```sh
agent-home t3
agent-home t3 --apply
agent-home t3 --check
```

Use the printed paths in your [T3 provider settings](docs/t3.md) to enable project-specific discovery. The command manages local rules, plugin caches and catalogs. You retain control of provider profiles, credentials and the MCP Gateway. If you also want a T3 project for the private configuration directory, use `agent-home t3 --add-project --apply` once.

## Manage a workspace

- Run `agent-home overview` for a read-only JSON inventory of contexts, project folders, selections and their origins. Use `--context NAME` to choose the initial context. The inventory includes plugin metadata and change counts from matching saved discovery reports. It omits connector settings and instruction bodies.
- Use `agent-home overview --instructions NAME` for the private rule chain or `agent-home overview --context NAME --agent ID` for a selected profile. Keep this output private. Use `agent-home overview --check` to verify local integrations without installing anything.
- Run `agent-home capabilities` to inspect the effective selection and its origins.
- Run `agent-home plugins resolve --context team/site` to inspect the plugin list.
- Run `agent-home run claude` from the workspace for a local session with the selected plugins.
- Follow the [configuration guide](docs/configuration.md) for private version control, exclusions, sources and updates.

## Development

The tests use disposable profiles and stand-ins for provider processes. Run them with Python, Git and Node.js 22 or later. No account is needed.

```sh
python3 -B -m unittest discover -s tests
node tests/opencode.mjs
```

See [security and dependencies](SECURITY.md) and the [MIT license](LICENSE).
