# Deck desktop

Deck answers two questions at a glance. Which machine, plugin or account needs attention? What evidence explains its state?

```
  Deck              Fleet              Agent Home            CPA        Refresh
  Machines   Jobs                        [machine]        [status]
  [machine]       [state]                CPU load     ||||||||||||   2.4 / 8
  [machine]       [state]                Memory       ||||||||||||   12 GiB
  [machine]       [state]                Job slots    ||||||||||||   1 / 3
                                         System details
  Source                           Keyboard shortcuts              Refresh age
```

A left-aligned instrument list gives the operator a stable selection as readings arrive. A wider inspector shows one resource at a time. An earlier overview with interchangeable totals would have hidden the difference between stale data, available quota and actual load. The inspector instead labels the direction of each meter, keeps units next to the value and never paints a missing reading as zero.

The palette pairs deep ink (#17202E) and slate (#212D3F) with ice (#F1F6FD), iris (#B4B5FF), sea glass (#61DABD) and amber (#FFBE78). The repeated narrow uprights in the Deck mark and the segmented meters are the visual signature. The rest stays quiet. System sans handles navigation and labels. Large semibold text anchors the current selection. Use icons alongside words and text alongside every status colour.

Each section belongs to its own CLI. A fresh request replaces one complete section, never another tool's records. Inspection uses public read commands only. No account actions or job submission are part of this interface.
