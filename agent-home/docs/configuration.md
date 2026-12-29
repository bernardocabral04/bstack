# Private configuration

Keep your configuration separate from the program checkout. Start with `agent-home init` in the [quick start](../README.md). Every path below is relative to `AGENT_HOME_DIR`.

| Path | Purpose |
| --- | --- |
| `AGENTS.md` | Shared instructions for active agents |
| `config.json` | Active agents, integration paths and global selections |
| `contexts/index.json` | Context names mapped to workspace paths relative to your home |
| `contexts/team/context.md` | Parent instructions |
| `contexts/team/site/context.md` | Additional project instructions |
| `contexts/team/site/config.json` | Project selection and exclusions |
| `capabilities/plugins/` | Plugin manifests, local skills and resources |
| `skills-lock.json` | Reviewed GitHub source revisions |
| `.local/` | Machine-specific installation receipts, reports and archives |

Run `agent-home context` from a workspace. The closest registered directory wins. A linked Git worktree can inherit its main checkout's context. A short name works when unambiguous. Use the full path if two contexts share a name.

## Scopes

The [demo](../examples/demo) enables a local plugin only in `team/site`. To enable it more broadly and exclude it from one project, use these commands.

```sh
agent-home plugins enable editorial --context team
agent-home plugins disable editorial --context team/site
agent-home capabilities --context team/site
```

An explicit exclusion is stored under `capabilities.exclude`. Exclude a single skill with its qualified name.

```json
{"capabilities":{"exclude":{"skills":["editorial:proofread"]}}}
```

Run `agent-home t3`, review the plan, then run `agent-home t3 --apply` and `agent-home t3 --check`. MCP selections describe desired capabilities. Manage live MCP servers separately in the T3 Gateway.

## Sources

- **Local** plugins belong in your private configuration. Follow the [editorial manifest](../examples/demo/capabilities/plugins/editorial/agent-home.json), including the sibling native manifests for Claude Code and Codex.
- **Linked** skills are maintained by another installer. Use a home-relative skills directory, for example `{"skills":{"source":"linked","path":"tools/demo/skills","include":["inspect"]}}`. The external installer manages native Claude Code and Codex discovery.
- **GitHub** plugins use a pinned source. Review the upstream content and license before downloading or enabling it. Public downloads use Node.js and npx. For a private repository add `--private` and configure GitHub CLI on the machine.

Replace the sample owner, repository, skill and change numbers with the values you reviewed.

```sh
agent-home plugins add OWNER/REPO --name docs --skill summarize
agent-home plugins show docs
agent-home plugins enable docs --context team/site
agent-home t3 --apply
agent-home plugins discover docs --details
agent-home plugins approve REPORT_ID --change 1
agent-home plugins approve REPORT_ID --change 1 --apply
agent-home t3 --apply
agent-home t3 --check
```

## Across machines

Use a private repository for your configuration. Review each staged file, including any external content and its redistribution terms. Keep secrets, receipts, generated catalogs and machine-specific symlinks out of Git. The default ignore file covers local state and generated marketplaces. Add rules for your downloaded content and links as needed.

Clone the configuration on each machine, install the same program revision, export the two variables from the quick start and run the T3 setup. Skip `init` for an existing configuration. Use the same sequence after updating a checkout. Review existing settings manually if installation reports a conflict.
