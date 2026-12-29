# Panel states

Launch the [sample app](../../../../docs/mac-app.md) against a temporary copy of a [fixture](../README.md). Replace the copy and refresh to test transitions. `SampleStatesFixtureTests.swift` checks each row.

| File | Expected display |
|---|---|
| old-readings.json | Old and future readings, reset windows with no new reading and totals marked as estimates |
| partial.json | An unknown account state in Work and an unreadable account omitted from Studio |
| unreachable.json | Work unreachable. After sample-normal.json the last accounts remain visible |
| no-access.json | Personal is readable, Work rejected the key and Studio blocked the Mac for 30 minutes |
| no-access-everywhere.json | No data. Each tab has a warning and explains its own failure |
| nothing-answers.json | No data on launch. After sample-normal.json the last reading remains and the footer reports a failed refresh |

The sample always supplies a fake key and answers immediately or refuses the connection. Previews and wording tests cover missing keys and timeouts.
