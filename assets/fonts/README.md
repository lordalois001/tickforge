# Bundled GUI fonts

The TradeView GUI ships its own copies of **Inter** (UI) and
**JetBrains Mono** (numerals, code) so the look is identical across
operating systems. Both fonts are SIL Open Font Licensed.

This directory is intentionally empty in version control — the binary
`.ttf` files are pulled at setup time via:

```bash
./scripts/download_fonts.sh
```

If the files are missing when the GUI launches, `tradeview.gui.fonts`
falls back to the system default sans/mono and emits a structlog
`fonts.bundled.missing` warning — the app still runs, just with a
slightly off-brand typeface.
