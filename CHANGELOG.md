# Changelog

## 3.0.0 — 2026-12-29

- Set up a server or client through `install.py`. Preview the plan, update a versioned installation or remove managed files. The agent plugins, alert timer and Mac app are optional.
- Configure the menu bar app with your own pool names and order. Import names from the CLI on request, choose HTTPS or HTTP for each endpoint and keep management keys in Keychain. Long lists use a menu.
- Choose an IANA time zone with `CPA_TIMEZONE`. The new default is UTC. CLI messages, text reports and alerts are in English.
- Add source archives with checksums, isolated installation checks and CI for Linux and macOS.

### Upgrading from 2.x

Update the server before clients. Set the time zone explicitly in each shell and in the alert service to preserve previous reporting boundaries. Adapt scripts that parse text reports. The JSON fields and `cpa.quota.v1` event remain compatible. The Mac app uses a separate settings directory and Keychain service. Configure it explicitly and avoid running two notification sources for the same pools.

## 2.2.0

Added HTTPS webhook delivery alongside Pushover for scheduled alerts. The systemd user timer runs the CLI directly.
