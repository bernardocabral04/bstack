# Deck desktop

Start with the decisions that span tools. Overview compares machines, collects exceptions and shows recent jobs, account quotas and active plugins. A missing tool removes its sections. A failed read keeps its section and explains what went wrong. Sample data appears only in explicit demo modes.

## Interaction

The sidebar always lands on a collection. A row opens its evidence, with a way back to the same collection. Search uses the same rows across tools. The identity of a selection is the tool, section and record key. A refresh can reorder a list without selecting the wrong record. A removed record closes the detail view.

Show confirmed free slots separately from CPU load and memory. Never infer a slot from an unavailable host or an unknown limit. Available only filters the machine comparison, leaving incidents and jobs visible. The table shows the lowest observed quota alongside the reset time of that window. Account health warnings take precedence.

## Visual language

A narrow graphite sidebar holds the navigation. The darker work surface uses horizontal alignment, quiet rules and system type. Short visual scales always have numeric labels. Colour communicates state, with a text equivalent. The folded D mark has one solid shape above a separate lower leaf. Use the same silhouette on the desktop, in the sidebar and in the system tray.

Edit `assets/mark.svg` and run `python3 scripts/brand.py` with librsvg's `rsvg-convert` on PATH. The bundled PNGs keep normal builds independent of graphics tools. Check the mark at menu-bar size as well as Dock size.

Use the visual check described in the README at the standard window size and with `DECK_CAPTURE_MINIMUM=1` for the smaller layout. Only capture synthetic data.
