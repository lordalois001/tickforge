# Plugin-System: Strategien & Detektoren

TradeView lädt Strategien und Regime-Detektoren als **eigene Python-Files**
zur Laufzeit aus zwei Verzeichnissen. Die GUI listet alle gefundenen
Klassen in Dropdown-Menüs auf — neue hinzufügen heißt: File ablegen, fertig.

## Verzeichnisse

```
<repo>/strategies/              ← versioniert mit dem Repo (Beispiele, Built-ins)
<repo>/detectors/               ← versioniert mit dem Repo (Beispiele, Built-ins)

~/.tradeview/strategies/        ← User-Verzeichnis, NICHT im Repo
~/.tradeview/detectors/         ← User-Verzeichnis, NICHT im Repo
```

Beide werden gescannt. Das User-Verzeichnis ist konfigurierbar via Settings
oder `TRADEVIEW_USER_DIR` Env-Variable.

**Warum zwei Pfade?**
- Repo-Pfad: Standard-Implementierungen, Beispiele, Things du teilen würdest
- User-Pfad: dein privater Code, der nichts im Git zu suchen hat (eigene
  Strategien, proprietäre Logik)

## File-Konvention

Eine Klasse pro File ist Konvention, nicht hart erzwungen. Filename =
snake_case der Klasse erleichtert Discovery.

```python
# strategies/sma_crossover.py
from tradeview.strategy import Strategy

class SmaCrossover(Strategy):
    name = "SMA Crossover"           # Display-Name in der GUI
    description = "Klassisches MA-Crossover-System"
    author = "Du"
    version = "1.0.0"
    ...
```

Falls eine Klasse nicht in der GUI erscheinen soll: Class-Attribute
`hidden = True` setzen (z.B. für Base-Classes).

## Discovery-Mechanik

```python
class Registry:
    def discover_strategies(self) -> dict[str, type[Strategy]]:
        """Scannt alle konfigurierten Verzeichnisse,
        importiert .py-Files dynamisch, findet Strategy-Subclasses."""

    def discover_detectors(self) -> dict[str, type[RegimeDetector]]: ...
```

Implementation: `importlib.util.spec_from_file_location` pro Datei,
`inspect.getmembers` für Subclass-Discovery, Caching mit Datei-mtime.

**Import-Fehler ruinieren nicht die App** — defekte Files werden geloggt,
in der GUI mit Fehler-Symbol angezeigt, aber andere Files laden normal.

## Hot Reload

Im Dev-Mode: `watchdog` beobachtet beide Verzeichnisse. File-Change →
Discovery erneut, GUI-Dropdowns aktualisieren sich live.

Im Prod-Mode (Live-Trading): Hot-Reload **deaktiviert**. Strategien sind
gepinnt auf den Zustand beim Start des Live-Runs. Reload nur über expliziten
"Reload Strategies"-Button, der bestätigt werden muss wenn eine Live-Strategie
aktiv ist.

## GUI-Integration

Dropdown-Aufbau im Strategy-Selector:

```
┌─ Strategy ─────────────────────────────┐
│ ▾ My Strategies                        │
│   • SMA Crossover (v1.0.0)             │
│   • ATR Trend Follower (v1.2.0)        │
│   • ML Signal (v0.3.0)                 │
│ ▾ Built-in Strategies                  │
│   • Buy and Hold                       │
│ ⚠ Errors (2)                           │
│   • broken_strat.py: ImportError       │
└────────────────────────────────────────┘
```

Auto-Refresh-Indicator wenn ein File geändert wurde.

## Parameter-UI-Generation

Strategien deklarieren ihre Params via Class-Attribute
(`IntParam`/`FloatParam`/`CategoricalParam`). Die GUI generiert daraus
automatisch das Parameter-Editor-Panel:

- `IntParam(low=5, high=50)` → `QSpinBox` mit Range
- `FloatParam(low=0.0, high=1.0, step=0.01)` → `QDoubleSpinBox` oder Slider
- `CategoricalParam(choices=[...])` → `QComboBox`

User editiert Werte → Strategy wird mit den Werten instanziiert →
Backtest/Live nutzt diese Instanz.

## Strategy- vs. Detector-Pairing

Strategien und Detektoren sind **separate Konzepte**, aber eine Strategie
kann ihren Detector als Class-Attribute fest verbacken:

```python
# strategies/trend_strategy.py
from tradeview.strategy import Strategy
from detectors.adx_trend import AdxTrendDetector

class TrendStrategy(Strategy):
    detector = AdxTrendDetector(threshold=25)
    ...
```

Oder via GUI zur Laufzeit zuweisen — der "Strategy Editor" hat ein
optionales "Regime Detector"-Feld:

```
┌─ Strategy Configuration ──────────────────────────────┐
│ Strategy:        [TrendStrategy ▾]                    │
│ Regime Detector: [None ▾]   ← optional, überschreibt  │
│                  ┌─────────┐  Class-Attribute         │
│                  │ None    │                          │
│                  │ ADX     │                          │
│                  │ HMM     │                          │
│                  │ Session │                          │
│                  └─────────┘                          │
│ Parameters:                                           │
│   fast: [10]   slow: [30]                            │
└───────────────────────────────────────────────────────┘
```

Wenn der User einen Detector zuweist, wird `strategy.detector` zur Laufzeit
durch die GUI-Auswahl überschrieben. Das macht das Mix-and-Match einfach
ohne Code zu schreiben.

## Beispiel-Dateien

Im Repo unter `strategies/` und `detectors/`:

- `strategies/sma_crossover.py` — kanonisches Crossover-Beispiel
- `strategies/atr_breakout.py` — komplexeres Bracket-Beispiel mit Param-Range
- `strategies/_template.py` — kopierbares Template mit allen Hooks
- `detectors/adx_trend.py` — Trend/Range via ADX
- `detectors/session.py` — Asia/London/NY-Session
- `detectors/_template.py` — kopierbares Template

Files die mit `_` beginnen werden im Discovery ignoriert (für Templates,
Helpers, etc.).
