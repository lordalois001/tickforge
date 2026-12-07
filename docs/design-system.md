# GUI Design System

Visueller Stil und Design-Tokens für TickForge. **Verbindlich für jede neue GUI-Komponente.**

## Design-Prinzipien

1. **Dunkel mit hellblauen Akzenten** — schwarz/anthrazit Basis, helles Blau
   für Hervorhebung. Nie heller Hintergrund.
2. **Information first** — dichte aber lesbare Layouts. Trader brauchen viel
   Info auf einem Schirm.
3. **Minimal Chrome** — keine dicken Borders, keine 3D-Effekte, keine Schatten
   außer auf Floating-Elementen. Subtile Trennungen reichen.
4. **Konsistente Spacing-Skala** — 4 / 8 / 12 / 16 / 24 / 32 px. Keine willkürlichen Werte.
5. **Monospace für Zahlen** — Preise, PnL, Volumen immer in JetBrains Mono.
6. **Animationen sind dezent** — max. 150ms, nur für Hover/Selection. Niemals Slide-Ins,
   keine springenden Elemente.

## Farb-Tokens

Diese Werte sind die **einzige** Quelle der Wahrheit. Niemals hex-Codes
direkt in Widgets — immer via `theme.colors.X`.

### Hintergründe

| Token | Hex | Verwendung |
|---|---|---|
| `bg_primary` | `#0A0E14` | Hauptfenster, Chart-Hintergrund |
| `bg_secondary` | `#11161E` | Panels, Toolbars, Sidebars |
| `bg_elevated` | `#1A222D` | Dialoge, Tooltips, Dropdowns |
| `bg_hover` | `#1F2A38` | Hover-State auf Listen, Buttons |
| `bg_selected` | `#1E3A52` | Selektierte Zeilen, aktive Tabs |

### Borders & Trennlinien

| Token | Hex | Verwendung |
|---|---|---|
| `border_subtle` | `#1F2A38` | Standard-Trennlinien |
| `border_default` | `#2A3441` | Stärkere Trennung (Pane-Grenzen) |
| `border_accent` | `#2A5A7A` | Borders mit Akzentfarbe (focused inputs) |

### Akzente (das prägende Hellblau)

| Token | Hex | Verwendung |
|---|---|---|
| `accent_primary` | `#4FC3F7` | Hauptakzent (Logo, primary buttons, active indicators) |
| `accent_bright` | `#82D9FF` | Hover auf Akzent-Elementen, kritische Info |
| `accent_muted` | `#2A5A7A` | Backgrounds für Akzent-Tags, Selection-Highlight |

### Text

| Token | Hex | Verwendung |
|---|---|---|
| `text_primary` | `#E4E8EF` | Haupttext, Werte |
| `text_secondary` | `#8B97A8` | Labels, Captions, sekundärer Text |
| `text_disabled` | `#4A5568` | Disabled, Placeholder |
| `text_inverse` | `#0A0E14` | Text auf hellen Buttons (selten) |

### Trading-spezifisch

| Token | Hex | Verwendung |
|---|---|---|
| `bullish` | `#26A69A` | Up-Candle, positive PnL (Teal — harmoniert mit Blau) |
| `bearish` | `#EF5350` | Down-Candle, negative PnL |
| `neutral` | `#8B97A8` | Flat, keine Position |
| `warning` | `#FFA726` | Warnungen, riskante Aktionen |
| `error` | `#EF5350` | Fehler |
| `success` | `#66BB6A` | Bestätigungen, geschlossene Gewinn-Trades |

## Typografie

### Fonts

- **UI-Font:** [Inter](https://fonts.google.com/specimen/Inter) — Variable Font, modern, hervorragende Lesbarkeit
- **Mono-Font:** [JetBrains Mono](https://www.jetbrains.com/lp/mono/) — für Preise, Tabellen, Code

Beide kostenlos und werden in `assets/fonts/` ausgeliefert (nicht system-abhängig).

### Skalen

| Token | Größe | Weight | Verwendung |
|---|---|---|---|
| `font_display` | 24px | 600 | Page-Titles (selten) |
| `font_heading` | 16px | 600 | Section-Headings |
| `font_subheading` | 14px | 500 | Subsections, Card-Titles |
| `font_body` | 13px | 400 | Standard-UI-Text |
| `font_label` | 11px | 500 | Labels, Captions, Uppercase-Tabs |
| `font_mono_lg` | 14px | 500 | Große Preisanzeigen (Mono) |
| `font_mono` | 12px | 400 | Tabellen-Zellen, Werte (Mono) |
| `font_mono_sm` | 11px | 400 | Dichte Datenanzeigen (Mono) |

## Spacing-Skala

Immer Vielfache von 4:

| Token | Wert |
|---|---|
| `space_xs` | 4px |
| `space_sm` | 8px |
| `space_md` | 12px |
| `space_lg` | 16px |
| `space_xl` | 24px |
| `space_xxl` | 32px |

## Radien

| Token | Wert | Verwendung |
|---|---|---|
| `radius_sm` | 2px | Tags, kleine Badges |
| `radius_md` | 4px | Inputs, Cards, Panels |
| `radius_lg` | 6px | Buttons, prominente Cards |

Keine Radien über 6px. Keine vollkommenen Kreise außer Avataren/Icons.

## Schatten

Sparsam einsetzen. Nur auf Floating-Elementen (Dropdowns, Tooltips, Modals).

| Token | CSS-Wert |
|---|---|
| `shadow_sm` | `0 1px 2px rgba(0,0,0,0.4)` |
| `shadow_md` | `0 4px 8px rgba(0,0,0,0.5)` |
| `shadow_lg` | `0 8px 16px rgba(0,0,0,0.6)` |

## Komponenten-Patterns

### Buttons

**Primary** — Hauptaktion, eine pro Dialog/View:
```
bg: accent_primary
text: bg_primary
hover: accent_bright
padding: 8px 16px
radius: 6px
```

**Secondary** — Standardaktion:
```
bg: bg_elevated
text: text_primary
border: 1px solid border_default
hover: bg_hover
padding: 8px 16px
```

**Ghost** — Tertiäre Aktion, in Toolbars:
```
bg: transparent
text: text_secondary
hover: bg_hover, text_primary
```

**Destructive** — Löschen, Flatten-All:
```
bg: bearish
text: white
hover: brighter bearish
```

### Inputs

```
bg: bg_primary
text: text_primary
border: 1px solid border_subtle
focus: border 1px solid accent_primary
padding: 6px 10px
radius: 4px
font: font_body, oder font_mono für numerische
```

### Tabs

Active-Tab hat einen 2px-Underline in `accent_primary`. Kein Hintergrund-Wechsel,
keine Border-Box.

### Tabellen

- Header: `bg_secondary`, `text_secondary`, `font_label` (uppercase)
- Body: `bg_primary`, `text_primary`, `font_mono` für Zahlen-Spalten
- Row-Hover: `bg_hover`
- Row-Selected: `bg_selected` + Border-Left in `accent_primary`
- Zebra-Striping vermeiden (zu unruhig)

### Chart (pyqtgraph)

pyqtgraph braucht explizites Styling — Defaults sind grau und hässlich.
Pflicht-Konfiguration:

```python
chart.setBackground(theme.colors.bg_primary)
chart.getAxis("bottom").setPen(theme.colors.border_subtle)
chart.getAxis("left").setPen(theme.colors.border_subtle)
chart.showGrid(x=True, y=True, alpha=0.15)
# Candles: bullish/bearish Farben aus Theme
# Crosshair: accent_primary mit 0.5 alpha
```

### Status-Indikatoren

Pünktchen-Icons in Statusleisten:
- 🟢 `success` — verbunden, live
- 🟡 `warning` — verbinde, reconnecting
- 🔴 `error` — disconnected, fehlerhaft
- ⚪ `text_secondary` — inaktiv

Immer mit Label dahinter, nicht nur Farbe (Accessibility).

## Code-Organisation

```
src/tickforge/gui/theme/
├── colors.py          # Color-Tokens als Dataclass
├── typography.py      # Font-Tokens
├── spacing.py
├── stylesheet.py      # QSS-Builder, generiert globalen Stylesheet
├── pyqtgraph_theme.py # pyqtgraph-spezifische Anwendung
└── icons.py           # SVG-Icons mit Theme-Farben
```

Alle Komponenten importieren via:
```python
from tickforge.gui.theme import colors, fonts, spacing
```

Niemals hex-Codes direkt schreiben.

## Icons

Lucide-Icons als Quelle (MIT-Lizenz, konsistenter Stil).
Als SVG einbinden, Theme-Farben via `currentColor` injizieren.

Stroke-Width: 1.5 (default Lucide). Größen: 14/16/20/24px.

## Beispiel: kompletter Dialog

```
┌────────────────────────────────────────────────────────────┐
│ Backtest Configuration                                  ×  │  ← font_heading, text_primary
├────────────────────────────────────────────────────────────┤
│                                                            │
│   STRATEGY                                                 │  ← font_label, text_secondary, uppercase
│   [SmaCrossover ▾]                                         │  ← Input, font_body
│                                                            │
│   PARAMETERS                                               │
│   ┌──────────────┬─────────┐                              │
│   │ fast         │ [  10 ] │                              │
│   │ slow         │ [  30 ] │                              │  ← Tabelle, alternating
│   │ rsi_thresh   │ [ 30.0] │                              │     keine, mono für Werte
│   └──────────────┴─────────┘                              │
│                                                            │
│   DATE RANGE                                               │
│   From [2024-01-01]  To [2024-12-31]                       │
│                                                            │
│                                                            │
│                       [ Cancel ]  [ Run Backtest ]         │  ← Secondary + Primary
└────────────────────────────────────────────────────────────┘
   bg_elevated, radius_lg, shadow_lg
```
