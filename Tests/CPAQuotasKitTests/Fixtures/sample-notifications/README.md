# Sample notifications

Start the [sample app](../../../../docs/mac-app.md) with a temporary copy of `start.json`. Replace that copy with one of the files below and refresh manually or wait for the two-minute refresh. Each launch begins with no remembered state. Existing conditions at startup are silent.

| File | Expected notification | Consecutive refreshes | Sound |
|---|---|---|---|
| quota-20.json | 18% left in 7d | 1 | No |
| quota-5.json | 4% left in 7d, replaces the previous warning | 1 | Yes |
| shared-quota.json | A single notification covering three pools | 1 | No |
| reauthentication.json | Token expired in Work and sign-in required in Studio | 2 | Yes |
| model-pause.json | A paused Claude model in Personal | 2 | No |
| unreachable.json | Work unreachable since the first failed read | 2 | Yes |

Every sample notification has a separate identifier and the subtitle “Sample data”. Times depend on the refresh time. Returning to `start.json` withdraws alerts for sign-in, model pauses and unreachable pools at the next refresh. Quota memory lasts until 24 hours after reset.

## Manual checks on a test Mac

- Check the first authorization prompt, then restart. Expect no second prompt. If permission is denied, check the “Notifications off” footer and Open Settings button in both appearances. A refresh after enabling notifications clears the warning without replaying missed notifications.
- Check banner text, grouping, sound and delivery while the panel is open. Focus may silence banners. Clicking should dismiss the notification. Returning to the baseline should withdraw both sign-in notifications.
- Quit with a sample alert delivered. A fresh sample launch should withdraw the previous alert, including after a reboot. Sample mode must leave no notification memory file on disk.

`SampleNotificationsFixtureTests.swift` checks titles, bodies, subtitles and sounds. It cannot verify system delivery. See the [fixture format](../README.md).
