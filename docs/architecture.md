# Architektur

## Schichten-Diagramm

```
┌─────────────────────────────────────────────────────────────┐
│                    GUI Layer                                │
│             PySide6 + pyqtgraph                             │
│   MainWindow │ ChartPane │ OrderPanel │ ReplayController    │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│                Application Layer                            │
│   BacktestRunner │ ReplayEngine │ LiveSession               │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│                  Domain Layer                               │
│   Strategy │ StrategyContext │ Indicator │ OrderBook        │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│                    Data Layer                               │
│   DataSource │ BarRepository │ BarBuilder │ TickAggregator  │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│                Infrastructure                               │
│   TimescaleDB │ CSVLoader │ ProjectXClient │ MT5Bridge      │
└─────────────────────────────────────────────────────────────┘
```

## Wichtige Designentscheidungen

### Eine Strategy-API für Live und Backtest

Strategien kennen weder die DB noch Broker-APIs. Sie sehen nur einen `StrategyContext`:

```python
class StrategyContext:
    def current_bar(self, timeframe: Timeframe) -> Bar: ...
    def history(self, timeframe: Timeframe, n: int) -> pl.DataFrame: ...
    def indicator(self, name: str) -> Indicator: ...
    def buy(self, qty: int, order_type: OrderType = ..., price: float | None = None) -> Order: ...
    def sell(self, qty: int, ...) -> Order: ...
    def position(self) -> Position: ...
    def now(self) -> datetime: ...
```

Im Backtest gibt es einen `BacktestContext`, der gegen historische Daten arbeitet und Orders simuliert.
Im Live-Modus gibt es einen `LiveContext`, der den echten Broker anspricht.
Beide implementieren `StrategyContext`. Die Strategie merkt keinen Unterschied.

### 1-Sekunden-genauer Backtest

Der Backtester iteriert über 1s-Bars. Bei jedem Tick:

1. `TickEvent` zu Strategy via `on_tick()` (falls implementiert).
2. `BarBuilder` updated die aktuelle 1m/5m/15m Bar (open fix, high/low/close updaten).
3. Pending Orders werden gegen den 1s-OHLC geprüft.
4. Bei Bar-Close: `on_bar()` mit der abgeschlossenen Bar.

Das eliminiert die typischen Backtest-Fehler durch Bar-Close-Approximation.

### Replay aus Event-Log, nicht durch Re-Simulation

Jeder Backtest schreibt einen vollständigen Event-Log:

```
2024-01-15T09:30:00Z BAR_CLOSE 1m {open: 100, ...}
2024-01-15T09:30:00Z INDICATOR rsi=45.3
2024-01-15T09:30:01Z ORDER_PLACED #42 BUY 2 LIMIT 99.50
2024-01-15T09:30:15Z ORDER_FILLED #42 @ 99.50
...
```

Der Replay liest diesen Log und spult durch — kein Re-Run der Strategie, also deterministisch und schnell.

### TimescaleDB Continuous Aggregates

1m/5m/15m Bars werden nicht in Python aggregiert, sondern als Continuous Aggregates in TimescaleDB.
Der einzige Aggregations-Code in Python ist der `BarBuilder` für die aktuell laufende, noch nicht abgeschlossene Bar.

### Regime Detection als separates Konzept (Composition statt Inheritance)

Regime-Detection ist **kein** Bestandteil einer Strategie, sondern ein eigenständiges Konzept im Domain-Layer.
Strategien wissen nichts von Regimes; sie sind einfach Strategien. Ein `RegimeDetector` klassifiziert
Marktphasen unabhängig. Der `StrategySwitcher` ist eine Meta-Strategy die einen Detector + n Sub-Strategien
hält und basierend auf dem erkannten Regime entscheidet welche Sub-Strat aktiv ist.

Vorteile:
- Detector isoliert testbar und wiederverwendbar
- Sub-Strategien einzeln backtestbar, optimierbar, live nutzbar
- Optimierung wird hierarchisch (kleinere Suchräume) statt monolithisch
- Switcher implementiert selbst das `Strategy`-Interface — nach außen ist's wieder "nur eine Strategie"

## Modul-Übersicht

### `tickforge.data`

- `sources/` — `DataSource`-Protocol, `CSVSource`, `MT5Source`, `ProjectXSource`
- `storage/` — DB-Layer, `BarRepository`, Migrations
- `aggregation/` — `TickAggregator` (Ticks→1s), `BarBuilder` (1s→Nm, live)

### `tickforge.backtest`

- `engine.py` — Haupt-Event-Loop
- `matching.py` — Order-Matching gegen Bars
- `event_log.py` — Event-Serialisierung
- `metrics.py` — Sharpe, MaxDD, etc.

### `tickforge.strategy`

- `base.py` — `Strategy` Base-Class
- `context.py` — `StrategyContext` Protocol, Impls
- `regime.py` — `RegimeDetector` Base, Built-in Detectors
- `switcher.py` — `StrategySwitcher` Meta-Strategy

### `tickforge.indicators`

- `base.py` — `Indicator` Base
- `moving_averages.py`, `oscillators.py`, etc.

### `tickforge.gui`

- `main.py` — App-Entry
- `windows/` — Hauptfenster
- `panes/` — Chart, OrderPanel, Replay, Positions
- `models/` — Qt-Models für Tabellen

### `tickforge.broker`

- `base.py` — `Broker` Protocol
- `simulated.py` — Backtest-Broker
- `projectx.py` — Live ProjectX-Broker

### `tickforge.optimization`

- `params.py` — `IntParam`, `FloatParam`, `CategoricalParam` für Strategy-Parameter-Deklaration
- `optimizer.py` — `Optimizer` Base, `GridSearch`, `RandomSearch`, `BayesianOptimizer` (Optuna-basiert)
- `runner.py` — parallelisierte Backtest-Ausführung (`ProcessPoolExecutor`)
- `storage.py` — Optimizer-Run-Persistierung in DB
- `objectives.py` — Zielfunktionen (Sharpe, Calmar, Custom-Multi-Objective)

### `tickforge.analysis`

- `walk_forward.py` — Walk-Forward Analyse (Anchored & Rolling)
- `monte_carlo.py` — Trade-Shuffle, Bootstrap, Noise-Injection, Synthetic-Paths
- `overfitting.py` — Aggregierte Metriken (z.B. WFE — Walk-Forward Efficiency)
- `reports.py` — Report-Generation für Analyse-Ergebnisse

### `tickforge.ml`

- `models/` — Model-Interface + Implementierungen (sklearn, hmm, torch, river)
- `features/` — FeaturePipeline-Base und Built-ins
- `training/` — Trainer pro Backend, Label-Strategien, CV-Splitter
- `registry.py` — ModelRegistry für Load/Save/Versioning

Details siehe `ml-subsystem.md`.

## Volumen-Daten im Detail

Das Schema speichert mehrere Volumen-Metriken pro Bar:

| Feld | Beschreibung | Quellen mit Daten |
|---|---|---|
| `volume` | Total Volume (Anzahl Kontrakte/Shares) | alle |
| `tick_count` | Anzahl Trades in der Bar | MT5, ProjectX |
| `buy_volume` | Volumen zu Ask-Preis | ProjectX (Level 2) |
| `sell_volume` | Volumen zu Bid-Preis | ProjectX (Level 2) |
| `vwap` | Volume-Weighted Avg Price (intra-bar) | abgeleitet |

Felder sind nullable — Quellen ohne diese Info liefern NULL. Continuous Aggregates aggregieren entsprechend (sum für volume/tick_count/buy/sell, volume-gewichteter Avg für vwap).

## Optimization & Analyse-Subsystem

### Strategy-Parameter-Deklaration

```python
class MaCrossover(Strategy):
    fast = IntParam(default=10, range=(5, 50))
    slow = IntParam(default=30, range=(20, 200))
    rsi_filter = FloatParam(default=30.0, range=(20.0, 40.0), step=0.5)

    def on_bar(self, ctx):
        ...
```

Parameter werden via Class-Level-Attribute deklariert und sind via `Strategy.parameters()` introspektierbar.
Der Optimizer nutzt diese Metadaten, um Suchräume zu bauen — der User definiert keinen Suchraum doppelt.

### Optimizer-Modi

- **Grid Search** — vollständig, deterministisch. Sinnvoll bis ~3 Parameter.
- **Random Search** — n Samples, oft effizienter als Grid bei vielen Dims.
- **Bayesian (Optuna TPE)** — lernt aus History, gut bei teuren Backtests.

Alle drei laufen über dieselbe API; Optuna ist der Backend.

### Walk-Forward Analyse

- **Anchored:** In-Sample wächst, OOS rollt. Realistisch für "alle bisherigen Daten verfügbar".
- **Rolling:** In-Sample bleibt fixe Größe, schiebt sich. Realistisch für "nur letzte N Monate relevant".

Workflow: für jedes Fenster optimieren → mit Best-Params OOS-Backtest → alle OOS-Segmente konkatenieren → vergleichen mit In-Sample-Performance.
Kennzahl: **Walk-Forward Efficiency** (WFE) = OOS-Performance / IS-Performance. Werte deutlich unter 1 deuten auf Overfit.

### Monte Carlo Simulationen

Vier Modi, alle einzeln aktivierbar:

1. **Trade Shuffle** — n × historische Trades randomisiert → n × Equity-Curves → Verteilung von MaxDD, finalem Return, etc.
2. **Bootstrap Resampling** — Trades mit Zurücklegen, gleiche Anzahl → Konfidenzintervalle für Sharpe.
3. **Noise Injection** — kleine zufällige Preisstörungen (z.B. ±0.5 Tick), Strategie nochmal laufen lassen → Sensitivitätsanalyse.
4. **Synthetic Paths** — Block-Bootstrap auf 1s-Returns generiert neue Preispfade → Strategie auf "ähnlichen aber neuen" Märkten testen.

### Performance-Überlegungen

- Optimizer und MCS sind embarrassingly parallel → `ProcessPoolExecutor`.
- Single-Backtest sollte zügig sein, sonst werden 1000-Trial-Optimizations unbenutzbar.
- Optuna unterstützt Pruning — schlechte Trials früh abbrechen.
- Backtest-Ergebnisse cachen (Hash über Daten + Params + Strategy-Version).
