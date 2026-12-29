# Security and dependencies

Agent Home runs with your user's file permissions. Treat its checkout, private configuration, linked directories, adapter code and plugin sources as trusted inputs. Review updates before applying them. A context selects instructions and tools. It provides no access-control boundary.

## Before installing

- Back up agent settings and review the preview. Use a disposable OS account to try changes in isolation. Switching only the configuration directory still targets your user profiles.
- Keep credentials in the provider or the T3 Gateway. Avoid secrets in context files, examples, reports and task text. Review diagnostic output before sharing it.
- A plugin can contain instructions, scripts or references. Pinning a revision identifies the content you selected. It does not evaluate that content for safety.
- T3 adapters run locally and handle provider traffic. The optional project registration shares the configuration directory with the selected T3 environment. Use only a trusted environment.

## Dependencies

The Python runtime uses the standard library on Python 3.11+. The OpenCode adapter uses Node built-ins. Git, T3 Code, the agent executables and their accounts are supplied by the user. Public GitHub skill operations can run [skills](https://github.com/vercel-labs/skills) 1.11.0 (MIT) via npx. Private GitHub operations can use the installed GitHub CLI credential helper. These programs are distributed separately.

The test workflow uses [actions/checkout](https://github.com/actions/checkout) and [actions/setup-python](https://github.com/actions/setup-python), both MIT licensed and pinned by commit. The example uses original content. Third-party plugins retain their own licenses.

## Reporting

Send a minimal reproduction with dummy data to the repository owner privately. Include the operating system, Python version, T3 version and Agent Home revision. Never attach credentials, actual agent histories, private configuration archives or unredacted logs.
