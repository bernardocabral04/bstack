# Agent Home core

Local context resolution, plugin selection and installation for coding agents. Python 3.11+ on Linux or macOS. A local configuration works without a fleet, hosted database or account.

## First use

Clone the code outside the private configuration directory. Start with a new, empty location. The CLI refuses to initialize an existing directory.

```sh
export AGENT_HOME_DIR="$HOME/.config/my-agent-home"
bin/agent-home init
bin/agent-home plugins load
bin/agent-home install
```

Edit AGENTS.md and config.json. The initial target is Codex. Review all changes first. Running `install --apply` writes user settings, links rules and installs selected skills for the active harnesses. Check with `install --check`. Keep your configuration under private version control and secrets outside it. The CLI uses ~/.agents by default. Use a single checkout to administer each user.

## Project settings

Map a context such as org/demo to a list of project paths relative to the user home in contexts/index.json. Put instructions in contexts/org/context.md and contexts/org/demo/context.md. Read the inherited text with `bin/agent-home context org/demo`. Add per-context plugin selections and exclusions under capabilities in each context's config.json.

A local plugin lives at capabilities/plugins/NAME and needs an agent-home.json declaring the skill source and included names, skills/NAME/SKILL.md for each skill, and plugin manifests for any active native harness. Check the effective selection with `plugins resolve --context org/demo`. For third-party content review the pinned source and each change before applying it.

## Scope

This extraction supplies the shared Python modules and a small CLI. Native Claude Code and Codex installation uses the user profile. The optional workspace and Antigravity adapters expect a standard ~/.agents layout and a host application to launch them. Machine-specific bootstrap, provider credentials, gateway registration and deployment policies belong to the operator. Run `python3 -B -m unittest discover -s tests` for isolated smoke tests.
