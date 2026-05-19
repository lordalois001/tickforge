# Multi-Strategy Configurations

Eine **Configuration** ist eine wiederverwendbare Komposition aus:
- einem `RegimeDetector` (welches Regime herrscht gerade?)
- einer Zuordnung "Regime → Strategie + Parameter"
- Regime-Change-Verhalten (was passiert wenn das Regime wechselt während eine Position offen ist?)

Configurations sind **GUI-Konstrukte** — du baust sie per Klick zusammen,
ohne Code zu schreiben. Sie werden als JSON in der DB gespeichert und können
in Backtest, Replay, Paper-Trading und Live-Trading genutzt werden.

## Regime-Vokabulare

**Jeder Detector definiert sein eigenes Set an Regimes.** Es gibt keine
globalen Regime-Labels — das wäre eine kaputte Abstraktion, denn ein
Trend-Detector und ein Breakout-Detector messen unterschiedliche Dinge.

Beispiele:

| Detector | Regime-Vokabular | Beschreibt |
|---|---|---|
| `AdxRegimeDetector` | `TREND_UP`, `TREND_DOWN`, `RANGE` | Trendstärke + Richtung |
| `VolatilityRegimeDetector` | `LOW_VOL`, `MID_VOL`, `HIGH_VOL` | Volatilitäts-Niveau |
| `BreakoutRegimeDetector` | `BREAKOUT_UP`, `BREAKOUT_DOWN`, `REVERSAL`, `CONSOLIDATION` | Bewegungs-Charakter |
| `SessionRegimeDetector` | `ASIA`, `LONDON`, `NY`, `OVERNIGHT` | Tageszeit-Phase |
| `BullBearRegimeDetector` | `BULL`, `BEAR` | grobe Marktrichtung |
| `HmmRegimeDetector` | `STATE_0`, `STATE_1`, `STATE_2`, ... | latente Zustände (User benennt sie um) |

Das ist **Feature, nicht Bug**: verschiedene Strategien wollen verschiedene
Aspekte des Marktes nach unterschiedlichen Kriterien filtern.

## Implikationen für die Architektur

### Detector exponiert sein Regime-Vokabular

```python
class RegimeDetector(ABC):
    regime_type: type[Enum]   # Pflicht-Attribute, der konkrete Enum

    @abstractmethod
    def classify(self, ctx: StrategyContext) -> Enum: ...

    @classmethod
    def regimes(cls) -> list[Enum]:
        """Alle möglichen Regime-Werte. GUI nutzt das für die Assignment-Tabelle."""
        return list(cls.regime_type)
```

### GUI: Assignment-Tabelle wird dynamisch generiert

Sobald der User einen Detector wählt, baut die GUI die Tabelle aus
`detector_cls.regimes()`:

```
Detector ausgewählt: ADX Trend Detector
→ GUI generiert Assignment-Zeilen für: TREND_UP, TREND_DOWN, RANGE

Detector gewechselt zu: Breakout Detector
→ GUI generiert Assignment-Zeilen für: BREAKOUT_UP, BREAKOUT_DOWN, REVERSAL, CONSOLIDATION
→ Warnung: "Bestehende Assignments passen nicht zum neuen Detector. Reset?"
```

### Validierung beim Speichern

```python
def validate_configuration(config: Configuration) -> list[ValidationError]:
    errors = []
    detector_cls = registry.get_detector(config.detector_class)

    # 1. Detector existiert?
    if detector_cls is None:
        errors.append(f"Detector '{config.detector_class}' nicht gefunden")
        return errors

    # 2. Alle Assignment-Keys sind valide Regime-Werte dieses Detectors
    valid_regimes = {r.name for r in detector_cls.regimes()}
    for regime_name in config.assignments:
        if regime_name not in valid_regimes:
            errors.append(
                f"Regime '{regime_name}' existiert nicht in {detector_cls.__name__}. "
                f"Verfügbar: {valid_regimes}"
            )

    # 3. Mindestens ein Assignment pro Regime (oder explizit "no strategy")
    for regime in detector_cls.regimes():
        if regime.name not in config.assignments:
            errors.append(
                f"Kein Assignment für Regime '{regime.name}'. "
                f"Optional: explizit 'no strategy' setzen."
            )

    # 4. Alle Strategien existieren
    for regime_name, assignment in config.assignments.items():
        if assignment.strategy is None:
            continue  # "no strategy" ist okay
        strat_cls = registry.get_strategy(assignment.strategy)
        if strat_cls is None:
            errors.append(f"Strategy '{assignment.strategy}' nicht gefunden")

    return errors
```

### Persistierung

Configurations werden in DB gespeichert (Tabelle `strategy_configurations`):

```sql
CREATE TABLE strategy_configurations (
    id              SERIAL PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    description     TEXT,
    detector_class  TEXT NOT NULL,         -- z.B. "AdxRegimeDetector"
    detector_params JSONB NOT NULL,        -- {"threshold": 25, "period": 14}
    assignments     JSONB NOT NULL,        -- siehe unten
    on_regime_change TEXT NOT NULL,        -- "close" | "hold" | "reverse"
    created_at      TIMESTAMPTZ DEFAULT now(),
    updated_at      TIMESTAMPTZ DEFAULT now()
);
```

`assignments`-JSONB-Format — Keys sind die Enum-Namen des Detector-spezifischen
Regime-Vokabulars:

```json
{
  "TREND_UP":   {"strategy": "TrendFollowing",  "params": {"fast": 10, "slow": 30}},
  "TREND_DOWN": {"strategy": "TrendFollowing",  "params": {"fast": 10, "slow": 30}},
  "RANGE":      {"strategy": "MeanReversion",   "params": {"rsi_period": 14}}
}
```

Beispiel mit Breakout-Detector und einem expliziten "kein Trade" für eine Phase:

```json
{
  "BREAKOUT_UP":    {"strategy": "MomentumChase", "params": {...}},
  "BREAKOUT_DOWN":  {"strategy": "MomentumChase", "params": {...}},
  "REVERSAL":       {"strategy": "FadeStrategy",  "params": {...}},
  "CONSOLIDATION":  {"strategy": null, "params": {}}
}
```

Das `null` bei `CONSOLIDATION` heißt: in dieser Phase macht der Switcher
nichts — keine Trades, bestehende Positionen werden gemäß
`on_regime_change` behandelt.

## Die Idee — kompletter GUI-Flow

```
┌─ Configuration: "My Breakout Setup" ────────────────────────────┐
│                                                                  │
│ Regime Detector: [Breakout Detector ▾]   ← Detector wählen      │
│   lookback: [50]   atr_mult: [2.0]       ← Detector-Params      │
│                                                                  │
│ Strategy Assignments (auto-generiert aus Detector):              │
│ ┌─────────────────┬──────────────────────┬───────────────────┐  │
│ │ Regime          │ Strategy             │ Params            │  │
│ │ BREAKOUT_UP     │ [Momentum Chase  ▾]  │ atr=1.5, qty=2    │  │
│ │ BREAKOUT_DOWN   │ [Momentum Chase  ▾]  │ (gleich)          │  │
│ │ REVERSAL        │ [Fade Strategy   ▾]  │ rsi=70, qty=1     │  │
│ │ CONSOLIDATION   │ [— No strategy — ▾]  │ —                 │  │
│ └─────────────────┴──────────────────────┴───────────────────┘  │
│                                                                  │
│ On regime change:                                                │
│   ( ) Close position immediately                                 │
│   (•) Hold until natural exit                                    │
│   ( ) Reverse if new strategy gives opposite signal              │
│                                                                  │
│ [ Validate ]  [ Save as... ]  [ Run Backtest ]  [ Deploy Live ] │
└──────────────────────────────────────────────────────────────────┘
```

Wenn der User den Detector wechselt:

```
┌─ ⚠ Warning ─────────────────────────────────────────────────────┐
│                                                                  │
│ Du hast den Detector gewechselt von:                            │
│   Breakout Detector  (BREAKOUT_UP, BREAKOUT_DOWN, REVERSAL,     │
│                       CONSOLIDATION)                             │
│ zu:                                                              │
│   ADX Trend Detector  (TREND_UP, TREND_DOWN, RANGE)             │
│                                                                  │
│ Die alten Assignments passen nicht. Was tun?                    │
│                                                                  │
│ [ Reset Assignments ]  [ Versuche zu mappen ]  [ Abbrechen ]    │
└──────────────────────────────────────────────────────────────────┘
```

"Versuche zu mappen" macht eine heuristische Best-Effort-Übersetzung (z.B.
BREAKOUT_UP → TREND_UP), aber zeigt das Ergebnis zur Bestätigung an.

## Backtest mit Configuration

Im Backtest-Dialog gibt's eine Auswahl:

```
Run Type: ( ) Single Strategy
          (•) Configuration

Configuration: [My Breakout Setup ▾]
```

Klick auf "Single Strategy" → klassischer Backtest mit einer Strategie.
Klick auf "Configuration" → der Switcher wird zur Strategie und läuft als ganzes.

Im Replay siehst du dann zusätzlich:
- Hintergrundfarbe des Charts färbt sich nach aktuellem Regime ein.
  **Die Farben kommen vom Detector** — jeder Detector definiert ein
  Color-Mapping pro Regime-Wert (in seiner Klasse oder als JSON-Override
  in der Configuration)
- Marker wann das Regime gewechselt hat
- Eine zusätzliche Pane unten zeigt die "Regime-Timeline" — wie lange wurde
  welches Regime erkannt
- Trade-Marker zeigen welche Sub-Strategie den Trade gemacht hat (z.B. mit
  unterschiedlichen Farben oder Tags)

### Detector-spezifische Regime-Farben

```python
class BreakoutRegimeDetector(RegimeDetector):
    regime_type = BreakoutRegime

    # Optional: Default-Farben für die GUI. User kann in der Config überschreiben.
    regime_colors = {
        BreakoutRegime.BREAKOUT_UP:   "#26A69A",   # bullish-teal
        BreakoutRegime.BREAKOUT_DOWN: "#EF5350",   # bearish-red
        BreakoutRegime.REVERSAL:      "#FFA726",   # warning-amber
        BreakoutRegime.CONSOLIDATION: "#8B97A8",   # neutral
    }
```

## Live-Deploy

Bei "Deploy Live" wird die Configuration zum aktiven Live-Setup. Wichtige
Garantien:

- Nur **eine Sub-Strategie ist aktiv** zu jedem Zeitpunkt. Keine Überlappung,
  keine konkurrierenden Orders.
- Wenn das aktuelle Regime auf `null` mapped ("no strategy"): keine neuen Trades.
- Bei Regime-Wechsel mitten in einer offenen Position greift das gewählte
  `on_regime_change`-Verhalten.
- Die Configuration ist **versioniert** — wenn du sie änderst während live
  trading läuft, kommt eine Warnung und du musst neu deployen.

## Mehrere Configurations vergleichen

Im Configurations-Tab kannst du zwei oder mehr Configurations parallel
backtesten — z.B. um zu sehen ob "Breakout-basiertes Switching" oder
"Trend-basiertes Switching" auf deinen Daten besser performt. Die
Ergebnisse landen nebeneinander mit identischen Daten/Periode.

## Beispiel-Configurations als Templates

Im Repo unter `configurations/` einige Built-in-Beispiele als JSON:

- `trend_or_range.json` — ADX-Detector, Trend-Follow vs. Mean-Reversion
  (Vokabular: TREND_UP/TREND_DOWN/RANGE)
- `breakout_or_fade.json` — Breakout-Detector, Momentum-Chase vs. Fade
  (Vokabular: BREAKOUT_UP/BREAKOUT_DOWN/REVERSAL/CONSOLIDATION)
- `session_split.json` — Session-Detector, verschiedene Strategien für
  NY/London/Asia (Vokabular: ASIA/LONDON/NY/OVERNIGHT)
- `volatility_adaptive.json` — Vol-Detector, andere Strategie bei High-Vol
  vs. Low-Vol (Vokabular: LOW_VOL/MID_VOL/HIGH_VOL)
- `bull_bear.json` — einfacher Bull/Bear-Detector mit zwei Strategien
  (Vokabular: BULL/BEAR)
- `regime_off.json` — kein Switcher, einfach eine Strategie immer aktiv
  (für Vergleichs-Backtests)

User-Configurations werden in der DB gespeichert, JSON-Export ist trotzdem
möglich (für Backup, Sharing).

## Multi-Detector-Setups (später)

In einer späteren Phase ggf. erweitern: zwei Detektoren parallel, kombiniert
zu einem zusammengesetzten Regime (z.B. "TREND_UP + HIGH_VOL"). Das gibt
Cartesian-Product-Regimes und vervielfacht die Assignment-Tabelle —
typischerweise overkill, aber theoretisch mächtig. **Erstmal ein Detector
pro Configuration**, das ist schon ausreichend für 95% der Use-Cases.
