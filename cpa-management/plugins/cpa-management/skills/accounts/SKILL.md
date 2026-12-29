---
name: accounts
description: Manage the provider accounts of a CLIProxyAPI (CPA) pool. Use to add an account, sign one in again with cpa-reauth, disable or enable one, or change priorities.
---

Written for CLIProxyAPI 8.1.27 and Usage Keeper 2.2.2. On another version, check what this skill says against that version's documentation before relying on it.

An **account** here is a provider's OAuth sign-in (Claude or Codex) held by one pool, as a JSON file in that pool's accounts folder. The same provider account signed in to two pools is two accounts to manage and one quota to share.

## Every change

All four tasks change a server. Each follows the same frame:

1. **Read.** `~/.local/bin/cpa-inventory` and `~/.local/bin/cpa-status --alerts` (the `status` skill explains both). Note, for the pool you will change and for one you will not, each account's `disabled` and `priority`.
2. **Confirm.** Tell the user the pool, the provider, the account by its masked address, what will change, who it reaches (every client and session of that pool that uses the account), and what happens if it fails: a disabling, an enabling or a priority is put back as it was; a sign-in cannot be put back, as its section says. Wait for a yes. One yes covers one change.
3. **Change** only the target, in the way its section gives.
4. **Read again.** The target shows the change, and the other pool is as you noted it. Report what changed and what you could not verify. If a `disabled` or a `priority` is not what was confirmed, write the noted values back and say so.

An account lives in one pool: never copy an account file from one pool to another, and sign in to each pool separately.

## Secrets and addresses

- Show an account by its provider and masked address (`m…@example.com`), in what you run and in what you report. The pool's raw account listing, an account file and `~/.local/bin/cpa-inventory --pool POOL --accounts` all hold full addresses: the last is for the user to run themselves, the listing is read only through the filter below, and an account file is never read.
- Never print a token, a key, an authorization header, a raw configuration or the content of a request. A key goes from its file into a shell variable in the same command that uses it.
- `config.yaml` and a Keeper's `.env` hold keys: never open one, whole or in part, with anything but the commands of this skill. Of the `.env` the only one is the line that loads the key into a variable. The reader below is the only way into a pool's `config.yaml`: it prints these eight fields and no other, whatever the file holds, and `hidden` in place of a value that is not a plain one or has an `@` in it. A setting outside the list is the user's to read.

```sh
python3 -I -c 'import sys, yaml
SHOWN = ("server.host", "server.port", "routing.strategy", "routing.session-affinity", "routing.session-affinity-rebind-on",
         "routing.session-affinity-rebind-on-models", "management.allow-remote", "observability.usage.usage-statistics-enabled")
try: config = yaml.safe_load(open(sys.argv[1]))
except Exception: sys.exit("unreadable")
for path in SHOWN:
    value = config
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    items = value if isinstance(value, list) else [value]
    safe = all(item is None or type(item) in (bool, int) or (type(item) is str and "@" not in item) for item in items)
    print(path, "=", value if safe else "hidden")' /home/cpa/pools/alpha/config.yaml
```

## The management API

Disabling, enabling, priorities and adding go through the pool's own management API, on the CPA server, at `http://HOST:PORT/v8/management`, with the `server.host` and `server.port` of that pool's `config.yaml`. The key is the `CPA_MANAGEMENT_KEY` in the `.env` of that pool's Usage Keeper; the commands' configuration, `~/.config/cpa-management/config.json`, names both paths per pool and holds no key.

Every command below starts with these two lines, which load the key without printing it:

```sh
API=http://HOST:PORT/v8/management
KEY=$(sed -En 's/^(export[[:space:]]+)?CPA_MANAGEMENT_KEY=//p' /home/cpa/keepers/alpha/.env | tr -d "\"'")
```

**List the accounts**, one row each: a reference, the provider, the masked address, the state and the priority. The filter drops everything else the listing holds:

```sh
curl -sS -H "Authorization: Bearer $KEY" "$API/credentials" | python3 -I -c '
import hashlib, json, sys
for f in json.load(sys.stdin)["files"]:
    email = f.get("email") or "?"; local, _, domain = email.rpartition("@") if "@" in email else (email, "", "")
    print(hashlib.sha256(f["name"].encode()).hexdigest()[:8], f.get("provider"), local[:1] + "…@" + domain,
          "disabled" if f.get("disabled") else "enabled", "priority", f.get("priority", 0))'
```

**Pick the row.** A request selects an account by its `name`, the file name, which holds the full address. The reference stands for it: the command that sends a change turns the reference back into the `name` inside the shell.

- The row is the one with the provider and masked address the user named, as `cpa-inventory` and `cpa-status` show them.
- When two rows of one provider show the same masked address, ask the user which one, by its state and priority. If those are the same too, stop: you cannot tell them apart without their full addresses, and the user makes that change themselves.

**Send a change** to one row. `REF` is the row's reference, `CHANGE` the fields to set, and `ENDPOINT` is `credentials/status` or `credentials/fields`. It prints only the HTTP status, and 200 is done; a reference that matches no row, or more than one, sends nothing:

```sh
BODY=$(curl -sS -H "Authorization: Bearer $KEY" "$API/credentials" | python3 -I -c '
import hashlib, json, sys
name, = [f["name"] for f in json.load(sys.stdin)["files"] if hashlib.sha256(f["name"].encode()).hexdigest()[:8] == sys.argv[1]]
print(json.dumps({"name": name, **json.loads(sys.argv[2])}))' REF 'CHANGE') &&
curl -sS -o /dev/null -w '%{http_code}\n' -X PATCH -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d "$BODY" "$API/ENDPOINT"
```

- Stop at the first 401 or 403. Five rejected keys in a row block the caller's address for 30 minutes.
- Changes take effect in the same request, with no restart, and are written to the account's file. Prefer the API to editing the file: the pool writes to it too, when it renews tokens.
- Leave alone `GET /credentials/download` (it returns the tokens), `POST` and `DELETE /credentials`, and `POST /credentials/verify` (it spends quota).

## Disable or enable an account

Send `CHANGE` `{"disabled": true}` to `credentials/status`.

- A disabled account is left out of every later choice. Tell the user, before the yes, when it is the last account of its provider in the pool that can serve: the API does not stop you, and that provider's requests will fail.
- With session affinity on, a session bound to the account moves to another account on its next request, and stays there after the account is enabled again. If the pool's `routing.session-affinity-rebind-on` is `never`, or the session's model is listed in `routing.session-affinity-rebind-on-models`, the session fails instead of moving: read both settings, with the reader above, and say which of the two will happen. For `quota` the documentation does not say: tell the user it is unknown.
- `{"disabled": false}` enables it again. Disabling is the reversible way to take an account out of service: it keeps the file, the sign-in and the priority.
- A shared account is disabled per pool: the other pool keeps using it.

## Change priorities

`priority` is a whole number in the account's file. The pool serves a request from the accounts with the highest number among those available for it; an account with no `priority` has 0.

- Equal numbers share the work under `routing.strategy: round-robin`. Under `fill-first` they do not alternate: one account is used until it cannot serve.
- Session affinity outranks priority: a bound session stays on its account even when a higher one recovers. Priority decides new sessions, requests with no session, and where a session goes after its account fails.

One request per account: send `CHANGE` `{"priority": 2}`, the number written as a JSON number, to `credentials/fields`.

- The API saves whatever it is given: a value that is not a whole number leaves the account counting as 0.
- Confirm the whole new order at once, as a list from first to last, and write only the accounts whose number changes, those that go up before those that go down. Each request is visible to routing as soon as it lands.
- If a request fails midway, write the noted numbers back to the accounts already changed.

## Add an account

A sign-in cannot be put back. It saves whichever account signed in, and taking a saved account out again means deleting its file, which this skill leaves to the user. So the confirmation says, besides the frame above:

- which provider account the user will sign in with, and the priority it should get; a new account has priority 0 and serves as soon as it is saved;
- that if another account signs in by mistake, you will disable it, which is reversible, and the user removes it themselves.

1. List the accounts and keep the rows.
2. Start a sign-in on the pool, with `provider=claude` or `provider=codex`. This prints the `url` and the `state` and nothing else:

```sh
curl -sS -H "Authorization: Bearer $KEY" "$API/oauth/auth-url?provider=claude" | python3 -I -c '
import json, sys
answer = json.load(sys.stdin); print(answer["url"]); print(answer["state"])'
```

3. Give the user the `url`. They sign in, in any browser, with the intended account. The provider then sends the browser to a `localhost` address (port 54545 for Claude, 1455 for Codex) where nothing answers: the user copies the complete URL from the address bar and gives it to you. It carries a one-time code: use it once, in the next step, and repeat it nowhere.
4. Hand it to the same pool. The callback is the one request that takes no key:

```sh
curl -sS -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' \
  -d '{"provider": "claude", "redirect_url": "THE_COMPLETE_URL"}' "$API/oauth/callback"
```

5. Ask for the status, with the key, until it says `ok` or `error`; `wait` means it is still pending, and an accepted callback alone is not a saved account:

```sh
curl -sS -H "Authorization: Bearer $KEY" "$API/oauth/status?state=STATE" | python3 -I -c '
import json, sys
print(json.load(sys.stdin).get("status"))'
```

   The pool waits five minutes for the callback. To give up, cancel with the key too: `curl -sS -o /dev/null -w '%{http_code}\n' -X DELETE -H "Authorization: Bearer $KEY" "$API/oauth/session?state=STATE"`. A cancelled sign-in saves nothing.
6. List the accounts again and compare with step 1. A masked address is the first letter and the domain, so it does not prove which account a row is:
   - *One new row.* Run `~/.local/bin/cpa-inventory --pool POOL`. Two accounts of that provider with the same `identity` number are one provider account in two files: the account was already in the pool and its file name came out different, as after a change of Codex plan. Tell the user, and disable the one they choose. Otherwise it is a new account: have the user confirm, from the row's masked address, that it is the one they signed in with, and set its priority, as its own confirmed change.
   - *One new row that the user says is not their account.* The wrong account signed in. Disable it, tell the user it is in the pool disabled, and that removing it is theirs to do.
   - *No new row.* The account was already in the pool and its file was replaced with the new sign-in. It keeps its priority and its state.

The user can also do the sign-in themselves on the server, in a terminal, with the CLIProxyAPI binary: `cli-proxy-api --config POOL_CONFIG --claude-login --no-browser` (or `--codex-login`); the running pool picks the new file up by itself. Step 6 applies the same.

## Sign an account in again

A sign-in is needed when `cpa-status` shows an account as `reauth-required`: the provider refused to renew it, and it will not recover by itself. An expired token alone (`token expired`, with any other state) is not yet that: the pool renews tokens by itself, so read again after a few minutes, and treat it as needing a sign-in only if it stays expired or the account's requests fail. `cpa-reauth` accepts both cases and refuses every other.

It renews that one account in that one pool, and the pool refuses any other identity without saving anything. Signing in elsewhere (another pool, another machine, the provider's own client) does not renew it. It needs CLIProxyAPI 8.0.48 or later for Codex and 8.0.53 or later for Claude.

The command speaks a private protocol of JSON lines and prints no report. It runs on the server or on a client alike.

1. **The target.** `~/.local/bin/cpa-status --alerts --pool POOL --json`: the account's `target`, under `pools.POOL.accounts`, is 64 hexadecimal characters that tie the request to that account in that pool. Take it fresh each time.
2. **Ask.** `~/.local/bin/cpa-reauth --pool POOL --target TARGET` prints one line and changes nothing:

```json
{"pool": "alpha", "provider": "claude", "email": "m…@example.com", "eligible": true}
```

   With `"eligible": false` the account does not need a sign-in: stop.
3. **Confirm** with the user, showing that line: the account, the provider and the pool.
4. **Start.** `--start` begins the sign-in. Its input and output must both be pipes or files, never a terminal, and the input must stay open. A named pipe holds it across separate shell calls:

```sh
d=$(mktemp -d) && mkfifo "$d/in" && echo "$d"
sleep 300 > "$d/in" &
~/.local/bin/cpa-reauth --pool POOL --target TARGET --start < "$d/in" > "$d/out" 2> "$d/err" &
```

   A later shell call has no `$d`: use the folder the first line printed in its place. The first line of `$d/out` is `{"status": "authorize", "url": "…"}`.
5. **Sign in.** Give the user the `url`. As in "Add an account", they sign in with the account of step 2 and copy the complete `localhost` URL from the address bar.
6. **Answer** within 280 seconds of the start, with one JSON line on the command's input:

```sh
printf '%s\n' '{"redirect": "THE_COMPLETE_URL"}' > "$d/in"
```

7. **Result.** The command prints one last line and exits:

   | Output | Meaning |
   |---|---|
   | `{"status": "adopted"}`, exit 0 | The pool saved the renewed sign-in for that account and is using it |
   | `{"status": "cancelled"}`, exit 0 | No answer came in time; the sign-in was cancelled and nothing changed |
   | No JSON, any other exit code | Refused or failed, with a one-line message in `$d/err`: another identity signed in, the account changed since step 2, the URL was not the provider's, or the pool did not confirm. The sign-in was cancelled. On a client, an SSH failure ends the same way. |

   After a refusal or a failure, read the pool again before saying that nothing changed, and take a new target before trying again. Remove `$d` when done.

A renewed account keeps its priority, and a disabled account stays disabled. `cpa-reauth` refuses a disabled account: enable it first, as its own confirmed change.
