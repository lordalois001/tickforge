# Roadmap

Diese Datei ist die Single Source of Truth für den Projekt-Fortschritt.
Aktualisiere sie wenn Phasen abgeschlossen werden.

**Legende:** ⬜ offen · 🟡 in Arbeit · ✅ fertig

---

## Phase 0 — Setup ⬜

- [ ] Repo initialisiert, alle Config-Files an Ort und Stelle
- [ ] `uv sync` läuft durch
- [ ] Pre-commit Hooks installiert
- [ ] Docker-Compose startet TimescaleDB sauber
- [ ] CI läuft grün auf einem trivialen Commit
- [ ] GitHub Branch-Protection auf `main` aktiviert

## Phase 1 — Daten-Fundament ⬜

### 1a · DB Schema
- [ ] Alembic-Setup
- [ ] Migration: `symbols`, `symbol_mappings`
- [ ] Migration: `bars_1s` (Hypertable) mit Volumen-Feldern: `volume`, `tick_count`, `buy_volume`, `sell_volume`, `vwap`
- [ ] Migration: Continuous Aggregates für 1m / 5m / 15m mit Volumen-Aggregation
- [ ] Migration: Compression-Policy
- [ ] Migration: Tabellen für Optimizer-Runs und Backtest-Results

### 1b · DataSource Interface + CSV
- [ ] `DataSource` Protocol + Datentypen (`Tick`, `Bar`, `SymbolInfo`)
- [ ] `Tick` mit Aggressor-Side-Info (für Buy/Sell-Volume-Split)
- [ ] `CSVSource` mit Format-Auto-Detection
- [ ] `TickAggregator`: Ticks → 1s-Bar inkl. Volumen-Splits, Tick-Count, VWAP
- [ ] `Ingestion`-Pipeline (Dedup, Gap-Detection, OHLC-Sanity)

### 1c · ProjectX Source
- [ ] `project-x-py` integriert
- [ ] Historische Daten via REST
- [ ] Live-Ticks via WebSocket
- [ ] Symbol-Mapping ProjectX ↔ canonical

### 1d · MT5 Source
- [ ] Interface-Stub für MT5
- [ ] **Architektur-Entscheidung:** Windows-Bridge vs. erstmal weglassen
- [ ] Implementation (je nach Entscheidung)

### 1e · DataAccess Repository
- [ ] `BarRepository` mit Polars-Queries
- [ ] `BarBuilder` für live-formende Bars
- [ ] Caching-Strategie

## Phase 2 — Backtest-Engine ⬜

- [ ] Event-Loop über 1s-Daten
- [ ] Intra-Bar Updates für höhere Timeframes
- [ ] Order-Matching gegen 1s-Bars (Stop, Limit, Market)
- [ ] Slippage- und Commission-Modell
- [ ] Event-Log für Replay
- [ ] Equity-Curve-Tracking
- [ ] Performance-Metriken (Sharpe, MaxDD, Win-Rate, etc.)

## Phase 3 — Strategy-API + Indikatoren ⬜

- [ ] `Strategy` Base-Class mit `on_bar`, `on_tick`
- [ ] `StrategyContext` (Order-API, Indicator-Access, State)
- [ ] Indicator Base-Class (inkrementell aktualisierbar)
- [ ] SMA, EMA, WMA
- [ ] RSI, MACD, Bollinger Bands
- [ ] ATR, Stochastic
- [ ] Numba-Hot-Paths für die teuren

## Phase 4 — GUI Grundgerüst ⬜

### Theme & Design System
- [ ] Theme-Module komplett (`tradeview.gui.theme` — schon angelegt)
- [ ] Inter & JetBrains Mono Fonts gebundled (`assets/fonts/`)
- [ ] Global QSS angewandt auf App-Start
- [ ] pyqtgraph-Theme angewandt
- [ ] Lucide-Icons-Helper mit Theme-Farb-Injektion

### Plugin Discovery
- [ ] `Registry` für Strategy-/Detector-Discovery aus Verzeichnissen
- [ ] Hot-Reload via `watchdog` im Dev-Mode
- [ ] Error-Handling für defekte Files (in GUI angezeigt)
- [ ] User-Verzeichnis konfigurierbar (`~/.tradeview/` Default)

### Hauptfenster
- [ ] PySide6-MainWindow mit QtAsyncio
- [ ] pyqtgraph Candle-Chart
- [ ] Crosshair + Tooltip (gestylt)
- [ ] Zoom / Pan / Auto-Scale
- [ ] Timeframe-Switch (1m/5m/15m)
- [ ] Symbol-Selector
- [ ] Volume-Pane
- [ ] Strategy-Picker-Dropdown (aus Discovery)
- [ ] Detector-Picker-Dropdown (optional, überschreibt Strategy-Class-Attribute)
- [ ] Auto-generierter Parameter-Editor aus Param-Deklarationen

## Phase 5 — Backtest-Replay ⬜

- [ ] Replay-Controller mit Play/Pause/Speed
- [ ] Timeline-Slider
- [ ] Trade-Marker auf Chart
- [ ] Equity-Curve-Pane synchron
- [ ] Order-Book-Pane (offene Orders zum Zeitpunkt)
- [ ] Schritt-für-Schritt-Modus (1s, 1bar, 1trade)

## Phase 5b — Parameter-Optimizer ⬜

- [ ] `Param`-Klassen (`IntParam`, `FloatParam`, `CategoricalParam`)
- [ ] Strategy-Parameter-Introspektion (`Strategy.parameters()`)
- [ ] `Optimizer` Base-Class
- [ ] `GridSearchOptimizer`
- [ ] `RandomSearchOptimizer`
- [ ] `BayesianOptimizer` (Optuna-basiert)
- [ ] `ProcessPoolExecutor`-Integration für Parallelisierung
- [ ] Result-Caching (Hash über Daten + Params + Strategy-Version)
- [ ] DB-Persistierung von Optimizer-Runs
- [ ] GUI: Optimizer-Fenster
  - [ ] Strategie-Auswahl + Parameter-Range-Editor
  - [ ] Objective-Auswahl (Sharpe, Calmar, Custom)
  - [ ] Live-Progress
  - [ ] Result-Tabelle mit Sortierung
  - [ ] Heatmap für 2-Parameter-Visualisierung
  - [ ] Optuna-Dashboard-Embed (optional)

## Phase 5c — Walk-Forward & Monte Carlo ⬜

### Walk-Forward
- [ ] `WalkForwardAnalysis`-Klasse (Anchored & Rolling)
- [ ] In-Sample/OOS-Splitting konfigurierbar
- [ ] Optimizer pro IS-Fenster ausführen
- [ ] OOS-Performance aggregieren
- [ ] Walk-Forward-Efficiency-Kennzahl

### Monte Carlo
- [ ] Trade-Shuffle Simulation
- [ ] Bootstrap Resampling (mit Zurücklegen)
- [ ] Noise-Injection (Preisstörung)
- [ ] Synthetic-Path-Generation (Block-Bootstrap)
- [ ] Konfidenzintervalle für Metriken

### GUI
- [ ] Walk-Forward-Tab: IS/OOS-Visualisierung, WFE-Plot
- [ ] Monte Carlo-Tab: Equity-Curve-Fan-Chart, Sharpe-Verteilung, MaxDD-Verteilung
- [ ] Overfit-Score: aggregierte Bewertung aus WFE + MCS-Streuung

## Phase 5d — Regime Detection & Multi-Strategy Configurations ⬜

### Regime Detectors (`tradeview.strategy.regime`)
- [ ] `RegimeDetector` Base-Class mit `classify()` Methode
- [ ] `AdxRegimeDetector` (Trend Up/Down/Range)
- [ ] `VolatilityRegimeDetector` (ATR-Quantile: low/mid/high vol)
- [ ] `HurstRegimeDetector` (Trend vs. Mean-Reverting)
- [ ] `SessionRegimeDetector` (Asia/London/NY-Session)
- [ ] `HmmRegimeDetector` (Hidden Markov Model, mehrere Regimes)
- [ ] Regime-Validation-Tool: Vergleich Detector-Output mit manueller Annotation

### Strategy Switcher
- [ ] `StrategySwitcher` als Meta-Strategy
- [ ] Regime-Change-Verhalten konfigurierbar (close/hold/reverse)
- [ ] Hierarchische Optimization-Workflow dokumentieren

### Configurations (das Kern-User-Feature)
- [ ] DB-Schema: `strategy_configurations`
- [ ] `Configuration`-Domain-Klasse: serialisierbar zu/von JSON
- [ ] Validierung:
  - [ ] Detector existiert
  - [ ] Strategien existieren
  - [ ] Assignment-Keys sind valide Regime-Werte des gewählten Detectors (Vokabular-Match)
  - [ ] Alle Regimes des Detectors haben ein Assignment (oder explizit `null`)
  - [ ] Param-Werte in deklarierten Ranges
- [ ] Support für `null`-Strategy ("kein Trading in diesem Regime")
- [ ] Built-in-Configurations beim ersten Start importieren
- [ ] Heuristisches Vokabular-Mapping bei Detector-Wechsel (Best-Effort)
- [ ] Configurations können in Backtest/Replay/Paper/Live verwendet werden — überall wo "Strategy" wählbar ist, gibt's auch "Configuration"

### GUI
- [ ] Configurations-Tab: Liste aller gespeicherten Configurations
- [ ] Configuration-Editor:
  - [ ] Detector-Picker mit auto-generiertem Parameter-Editor
  - [ ] **Assignment-Tabelle dynamisch aus `Detector.regime_type` generiert** — bei Detector-Wechsel werden Zeilen neu aufgebaut
  - [ ] Strategy-Dropdown pro Zeile inkl. "— No strategy —" Option
  - [ ] Auto-generierter Parameter-Editor pro Strategy-Zelle
  - [ ] On-regime-change Radio-Buttons
  - [ ] Save / Save-As / Delete / Duplicate / Export-JSON / Import-JSON
  - [ ] Warnung bei Detector-Wechsel ("Vokabulare matchen nicht")
- [ ] Backtest-Dialog: Wahl zwischen "Single Strategy" und "Configuration"
- [ ] Regime-Visualisierung: Hintergrundfarbe der Charts aus `Detector.regime_colors`
- [ ] Regime-Change-Marker im Replay
- [ ] Trade-Marker zeigen welche Sub-Strategie den Trade gemacht hat

## Phase 5e — ML-Subsystem (Core) ⬜

### Foundation
- [ ] `Model`-Interface + Persistenz-Layer
- [ ] DB-Schema: `ml_models`, `ml_training_runs`
- [ ] `ModelRegistry` für Load/Save/Versioning
- [ ] `FeaturePipeline` Base-Class mit `transform_batch`/`transform_online`
- [ ] Equivalence-Test-Helper für Pipelines (Train/Serve-Skew-Check)

### Label-Strategien
- [ ] `TripleBarrierLabels` (López de Prado)
- [ ] `FixedHorizonLabels`
- [ ] `RegimeAnnotationLabels` (manuell gelabelt)

### Cross-Validation
- [ ] `TimeSeriesSplit` Wrapper
- [ ] `PurgedKFold` für Label-Leakage-Schutz
- [ ] `CombinatorialPurgedKFold`

### Trainer
- [ ] `SklearnTrainer` (XGBoost, LightGBM, RandomForest, Logistic)
- [ ] `HmmTrainer` (hmmlearn)
- [ ] `TorchTrainer` (PyTorch, optional dep)
- [ ] `RiverTrainer` (Online Learning)

### Integration
- [ ] `MLRegimeDetector` — lädt Modell, klassifiziert
- [ ] `MLStrategy` — lädt Modell, generiert Signale
- [ ] Backtest funktioniert mit ML-Modellen (Performance-optimiert)
- [ ] Beispiel-Feature-Pipelines (TrendFeatures, MicrostructureFeatures, VolatilityFeatures)

### CLI
- [ ] `tradeview train` — Modell trainieren via CLI
- [ ] `tradeview models list/show/delete`

## Phase 5f — ML GUI Integration ⬜

- [ ] Models-Tab: Liste mit Filter/Sort
- [ ] New-Model-Wizard (Type → Features → Labels → Data → CV → Train)
- [ ] Live-Training-Progress (Loss-Plot, Fold-Metriken)
- [ ] Model-Compare-View (side-by-side Metrics, Feature-Importance, OOS-Backtest)
- [ ] Feature-Pipeline-Editor (Python-Code direkt im GUI)
- [ ] Confusion-Matrix-Visualisierung
- [ ] SHAP-Values für sklearn/XGBoost-Modelle

## Phase 6 — ProjectX-Integration (Live) ⬜

- [ ] Live-Tick-Stream → Aggregator → DB
- [ ] Live-Chart-Update aus DB-Stream
- [ ] Order-Routing (Market, Limit, Stop)
- [ ] Position-Tracking
- [ ] Account-Info (Balance, Margin)
- [ ] Heartbeat / Reconnect-Logik

## Phase 7 — Live-Trading-UI ⬜

- [ ] Order-Panel (Buy/Sell, Qty, Type, Price)
- [ ] Position-Pane
- [ ] PnL-Anzeige real-time
- [ ] Notfall-Flatten-Button
- [ ] Risk-Limits (Max Position, Daily Loss)
- [ ] Confirmation-Dialogs für Live-Orders

## Phase 8 — Drawings & Indikator-UI ⬜

- [ ] Trendlinien (interaktiv)
- [ ] Rechtecke, Fibonacci
- [ ] Indikator-hinzufügen-Dialog
- [ ] Indikator-Parameter-Editor
- [ ] Layout-Persistierung
