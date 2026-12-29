---
name: status
description: Read the state of a CLIProxyAPI (CPA) installation with cpa-status, cpa-inventory and cpa-reauth. Use for usage, quotas, resets, alerts, which account served a request, or diagnosing a failure.
---

Written for CLIProxyAPI 8.1.27 and Usage Keeper 2.2.2. On another version, check what this skill says against that version's documentation before relying on it.

This skill only reads. To change an account, read the `accounts` skill; to change a pool or the server, the `setup` skill; to connect a client, the `clients` skill.

## The three commands

The commands are in `~/.local/bin`. They take the pool names from `~/.config/cpa-management/config.json`. On a client they ask the CPA server over SSH and print the same report.

| Command | What it answers |
|---|---|
| `~/.local/bin/cpa-status` | Usage since Monday, each account's state, the latest quotas and the alerts |
| `~/.local/bin/cpa-status --days N` | The same over the last N calendar days, today included (1 to 90) |
| `~/.local/bin/cpa-status --alerts` | State, quotas and alerts, without adding up usage |
| `~/.local/bin/cpa-status --request ID` | The account and model that served one request, by its exact request, execution or trace ID |
| `~/.local/bin/cpa-status --openrouter` | Adds the budget of the pool's OpenRouter key, asked of OpenRouter itself |
| `~/.local/bin/cpa-inventory` | Per pool: the port, the routing strategy, session affinity, the accounts with their priority and whether they are disabled, and whether the service is running |
| `~/.local/bin/cpa-inventory --pool POOL --accounts` | The same for one pool, with full addresses: for the user to run themselves, when they need to tell two accounts apart |
| `~/.local/bin/cpa-reauth --pool POOL --target TARGET` | Whether one account can be signed in again; the `accounts` skill has the protocol |

- `--pool POOL` narrows any of them to one pool. `--days`, `--request` and `--alerts` exclude each other, and `--request` refuses `--openrouter`.
- `cpa-status --json` prints the report as JSON; `cpa-inventory` always prints JSON. Read the JSON when you need a field the text leaves out, such as an account's `target`.
- For `cpa-status` and `cpa-inventory`, exit code 0 is a whole answer and 2 an answer with a pool named in `incomplete`. Any other code, or 2 with a usage message in place of a report, is no answer: the one-line message says what to check.
- Times, days and the week (from Monday) are in the time zone that heads the text report: `CPA_TIMEZONE` on the machine you run `cpa-status` from, an IANA name, or UTC when it is unset. For the user's own calendar day, set it for the one command: `CPA_TIMEZONE=America/New_York ~/.local/bin/cpa-status --days 1`. State the time zone when you report a time. An invalid one stops the command with a message that starts with `CPA_TIMEZONE`.

## Scheduled alerts

On the server, check the last result of `cpa-management-alerts.service` and the next run of its user timer. Use `--alerts` to diagnose quotas. Run `cpa-status --check-notify` with the service's channel, file paths and `CPA_TIMEZONE` to validate local settings without sending. The command defaults to Pushover. For webhook setup, follow the alert section of the plugin README. Keep the URL, token and credentials private. Only the scheduled service uses `--notify`. Preserve the existing reservations when switching channels or investigating an unconfirmed delivery.

## Reading a report

- An account is shown as `claude-1` or `codex-2` with a masked address (`m…@example.com`). The number is local to one run: use it to read that report, never to name an account later.
- The same number in two pools of one run is the same provider account signed in to both: a shared account. Its quota is one quota, shown once under the latest quotas; the JSON lists, in `quotas`, every pool that uses it.
- Several clients can use one pool, and so one account: an account's usage and quota are those of every client that reached it.
- A `…-historical-N` account in the usage rows is one the Keeper remembers and the pool no longer has.

**Usage** counts executions, failures and tokens, per pool, account and model. An execution is one attempt: a failed attempt can still have spent tokens, and one client request can be several executions.

**Quotas** come only from the provider's own readings, the latest per window. A percentage is always what is left. Never work a percentage out from tokens, and never add up the quota of a shared account across pools.

| Window | Provider | What it is |
|---|---|---|
| `5h`, `7d` | Claude | The five-hour and seven-day limits |
| `7d_oi` | Claude | A separate seven-day limit, under the name the provider gives it |
| `primary (Nh)`, `secondary (Nh)` | Codex | The provider's two limits, with the length it gives for each |

A window has one of three states in the JSON, and the text shows only the first:

| `state` | Meaning | What to say |
|---|---|---|
| `observed` | A current reading | The percentage, when it was read and when it resets |
| `stale` | The reading is older than its window or than 24 hours, or comes from the future | A current reading is missing |
| `reset-passed` | The reset time has passed with no reading since | The window has reset; the new value is unknown |

An account with no `observed` window prints `no current reading`. Give a reset time only when the provider gave one.

**Account state**, in the `status` field:

| `status` | Meaning |
|---|---|
| `active` | Can serve |
| `disabled` | Switched off by the operator |
| `reauth-required` | The provider refused to renew the sign-in: it has to be signed in again (`accounts` skill) |
| `token-expired` | The pool reports an expired token |
| `unavailable` | The pool has set it aside for now |
| `error` | The pool reports an error |
| `unknown` | The pool gave no state the commands know |

- `tokenExpired` (`token expired` in the text) is a separate fact: the access token's own expiry has passed. A pool renews tokens by itself, so on its own it is a sign to watch: read again after a few minutes. A sign-in is needed when the state is `reauth-required`, or when the token stays expired or the account's requests fail.
- A cooldown (`Paused MODEL HTTP until TIME`) pauses one model on one account until that time. The account still serves its other models.

**Alerts** are of three kinds: `health` (an account that is not `active`, or with an expired token), `quota` (a current reading at 20% or less is `warning`, at 5% or less `critical`) and `budget` (the same two levels for an OpenRouter key, with `--openrouter`).

**An incomplete pool** lists why:

| Issue | What could not be read |
|---|---|
| `configuration` | The pool's `config.yaml`, or its entry in the commands' configuration |
| `management` | The pool's management API: service down, wrong address or rejected key |
| `keeper` | The Usage Keeper's database |
| `no-accounts` | The accounts folder is empty |
| `account-metadata` | An account file the commands cannot read, or of a provider other than Claude and Codex |
| `unmatched-account` | An account file the running pool does not list |
| `unknown-status` | An account with no known state |
| `openrouter` | The OpenRouter budget |

## Answering

- **"How are we doing this week?"** Run `~/.local/bin/cpa-status`. Report the period, the usage per pool, the accounts at risk, the next resets, and what could not be verified. Go down to model and account only to explain a number or a failure.
- **"Which account served this request?"** Run `~/.local/bin/cpa-status --request ID`. The answer is only what the Keeper recorded for that exact ID. With `No match in the available history`, the account is unknown: say so.
- **A failure.** Follow the request from the client to the provider and name the hop that failed:
  1. *The client.* Which pool does it point at? The `clients` skill has, for each client, the command that reads the address from its settings file without printing the key beside it. A project name does not tell the pool.
  2. *The proxy.* `~/.local/bin/cpa-inventory`: is the service `active`, on the port the client uses?
  3. *The client's key.* A 401 on every request, whatever the model, points at the client's access key and not at a provider account.
  4. *The accounts.* `~/.local/bin/cpa-status --alerts --pool POOL`: state, cooldowns and quota of the accounts of that provider. For a usage limit, name the window, the account and the model, and whether the account is shared.
  5. *The provider.* An account that is `active`, with quota left, and still failing is refused upstream: `~/.local/bin/cpa-status --request ID` shows the HTTP status of each attempt.
- **Unexpected distribution.** Check in order: a prefix on the model name, which accounts can serve that model, their priorities (the highest number is preferred; equal numbers share the work under `round-robin`), and session affinity (`affinity: true` keeps a session on the account it started on, whatever the priorities).

## Limits

- Three kinds of secret stay apart: the clients' access keys, the providers' OAuth accounts, and the keys of outside providers. An account file being there proves neither a valid sign-in, nor quota, nor availability.
- A quota or access failure is a finding to report. Moving a client to another pool, account or provider is the user's decision.
- Diagnose from what the commands read. A request that spends quota (a test prompt, the management API's `credentials/verify`) needs the user's agreement first.
- Report the scope you verified, what differs from what was expected, the impact and the action you recommend. Show addresses masked. Never print a raw configuration, a token, a cookie, a key, an authorization header or the content of a request: a pool's `config.yaml`, a Keeper's `.env`, an account file and a client's settings file all hold one, so never open one, whole or in part: an account file is never read, and the `setup`, `accounts` and `clients` skills have the only commands that read the other three.
