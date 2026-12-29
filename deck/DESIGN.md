# Deck desktop

Use a three-column desktop window. The sidebar selects a section, the middle list keeps the selection visible and the inspector updates in place. On Mac the native window controls sit in the sidebar title area. Keep toolbar actions beside the selection. Only show installed tools. Sample data requires explicit demo mode.

## Interaction

Start with Machines when Fleet is installed, otherwise use the first available tool. Preserve selections by tool, section and record key. Each list and its inspector scroll independently.

In CPA Management, the pool owns the account list and local health. The same account can share quota readings across pools. Surface that relationship by name. Use the ChatGPT and Claude marks alongside email addresses. Keep transient account IDs internal. Search resolves provider names and emails to pools and scoped alerts. Keep the pool heading visible during account inspection. An alert can link to several pools. Following a link selects the specified pool and expands the affected account if it still belongs to that pool.

Keep unavailable capacity distinct from zero free slots. Never infer availability from an unknown machine identity or missing capacity. Show units alongside gauges and text alongside status colours.

## Visual language

Use a graphite sidebar, a system blue selection and neutral surfaces. Preserve the monochrome folded D mark in the Dock, sidebar and system tray.

Edit `assets/mark.svg` and run `python3 scripts/brand.py` with librsvg's `rsvg-convert` on PATH. The bundled PNGs keep normal builds independent of graphics tools. Check the mark at menu-bar size as well as Dock size.

Use the visual check described in the README at the standard window size and with `DECK_CAPTURE_MINIMUM=1` for the smaller layout. Only capture synthetic data.
