# Changes

## 0.1.0

First release candidate for Linux and macOS.

- Initialize a private configuration and select Codex, Claude Code, OpenCode or Antigravity.
- Resolve inherited instructions and plugin selections from a workspace or linked worktree.
- Install native plugins, preview changes and check local T3 catalogs.
- Review pinned GitHub skills, select individual updates and prepare T3 delegation payloads.
- Try a project-specific proofreading skill with the included example.

### Limits

T3 provider paths and environment values require a one-time manual setup. The optional project registration calls the local T3 CLI. Provider logins, Gateway changes, hosted sync and fleet management remain outside this release. Some validation messages are still in Portuguese. The automated tests use simulated agent processes and do not verify live model sessions.
