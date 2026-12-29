# Synthetic management responses

Write all examples by hand. Use invented accounts on example.com, example.org or a .test domain. Never copy a real API response. `RealDataGuardTests.swift` checks this directory and the rest of the checkout. Swift tests read these files as resources under `Bundle.module`.

## Sample mode

The [Mac guide](../../../docs/mac-app.md) explains how to open a sample. Each fixture has a JSON object keyed by sample pool ID (`personal`, `work`, `studio`). Each entry supplies an optional HTTP status (default 200), optional string headers and a body. An object becomes JSON, a string is sent verbatim and an omitted body is empty.

```json
{
  "personal": {
    "status": 200,
    "headers": {"Content-Type": "application/json", "X-CPA-VERSION": "8.1.27"},
    "body": {"files": [{"name": "claude-ana@example.com", "access_token_expires_at": "{{iso+8h}}"}]}
  }
}
```

The fixture transport reads the file on every request. A missing or malformed pool appears unreachable. An unreadable file affects every pool. The rehearsal server needs all three entries with a list in each `body.files`.

## Relative times

Write a quoted placeholder with an `iso` (UTC timestamp) or `epoch` (seconds since 1970) prefix, a mandatory sign, one to six digits and a unit of seconds, minutes, hours or 24-hour days. Examples include `"{{iso-20m}}"`, `"{{epoch+3d}}"` and `"{{iso+0s}}"`. The reader substitutes these relative to the read time before decoding JSON. Other strings remain unchanged.

See [panel states](sample-states/README.md) and [notifications](sample-notifications/README.md) for multi-step checks.
