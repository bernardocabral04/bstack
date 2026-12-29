# Security policy

Security fixes target the latest stable release on the 3.x line. Until 3.0.0 ships, report issues against the release candidate on the default branch.

## Reporting a problem

Use **Security → Report a vulnerability** on the repository. If private reporting is unavailable, ask the maintainer for a private channel without sharing details publicly. Include the version, operating system, affected component, expected behaviour and a minimal reproduction with invented data.

Keep real account names, machine addresses, logs, screenshots, tokens, callback URLs, configuration files and database contents out of issues and patches. If a secret was shared, revoke or rotate it at its issuer and check where it was used.

## Operating boundaries

- Run as a dedicated, unprivileged user. The server reads private pool configuration, management credentials and usage records. An SSH login as that user can access those resources. Verify the host fingerprint independently.
- Keep CPA management and the Keeper on loopback or a trusted private network. Use a protected tunnel for plain HTTP. For direct remote access from the Mac app use HTTPS with a trusted certificate. Verify the endpoint before entering or reusing a key.
- Treat management keys as write-capable. Use separate client keys for inference. Protect the Mac login and Keychain. The locally built app is ad hoc signed and runs outside the App Sandbox.
- Protect the server, alert configuration and state directories. Check who controls the receiving endpoint before enabling delivery. A quota notification can reveal activity and reset times.
- Review a release and its installation plan before running it. Installing a skill gives an agent instructions for privileged operations. Review each real change separately. Test with fixtures and an isolated home directory.
