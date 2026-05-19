# TradeView

Ein Python-basierter TradingView-Clone mit Backtest-Engine, Live-Trading und 1-Sekunden-genauem Replay.

## Features

- 📊 Desktop-GUI (PySide6 + pyqtgraph), Dark Theme mit hellblauen Akzenten
- 🔌 Multi-Source-Daten: CSV, MetaTrader 5, ProjectX/TopstepX
- 💾 TimescaleDB für 1s-OHLC + Volumen (Total, Tick-Count, Buy/Sell-Split, VWAP) mit Continuous Aggregates für 1m/5m/15m
- 🧪 Backtest-Engine mit sekundengenauer Order-Simulation
- ⏯️ Replay-Modus: jeder Backtest-Trade in Echtzeit nachvollziehbar
- 🎛️ Parameter-Optimizer (Grid / Random / Bayesian via Optuna), parallelisiert
- 🛡️ Walk-Forward Analyse & Monte Carlo Simulationen zur Overfit-Erkennung
- 🔀 Regime Detection (ADX, Volatility, Hurst, Session) & Strategy Switcher
- ⚙️ **Multi-Strategy Configurations**: per Klick zusammenbauen — "Strategie A bei Trend, Strategie B bei Range" — kein Code nötig, in Backtest/Replay/Live einsetzbar
- 🧠 ML-Subsystem: HMM, sklearn/XGBoost, PyTorch, Online Learning (river) für Regime/Signal-Modelle
- 🧩 Plugin-System: Strategien und Detektoren als einzelne Python-Files in `strategies/` und `detectors/` — GUI lädt automatisch
- 📈 Live-Trading über ProjectX-API

## Strategien & Detektoren schreiben

Strategien gehören in `strategies/`, Detektoren in `detectors/`. Jeweils ein File pro Klasse.
Die GUI lädt automatisch alle gefundenen Klassen in Dropdown-Menüs.

- **Wie ich mit Claude Code arbeite:** [`docs/workflow.md`](./docs/workflow.md)
- Anleitung für Strategien: [`docs/strategy-guide.md`](./docs/strategy-guide.md)
- Plugin-System: [`docs/plugin-system.md`](./docs/plugin-system.md)
- Multi-Strategy Configurations: [`docs/configurations.md`](./docs/configurations.md)
- ML-Subsystem: [`docs/ml-subsystem.md`](./docs/ml-subsystem.md)
- GUI Design-System: [`docs/design-system.md`](./docs/design-system.md)

## Tech-Stack

- **GUI:** PySide6 + pyqtgraph
- **Daten:** Polars, DuckDB, TimescaleDB
- **Performance:** Numba für Indikator-Hot-Paths
- **Async:** asyncio + QtAsyncio
- **DB:** TimescaleDB (Postgres-Extension) via Docker

## Setup

### Voraussetzungen

- Python 3.12+
- Docker & Docker Compose
- `uv` Package Manager ([install](https://docs.astral.sh/uv/getting-started/installation/))
- `gh` CLI für GitHub-Workflows

### Erste Schritte

```bash
# Repo klonen
git clone git@github.com:USER/tradeview.git
cd tradeview

# Python-Env + Dependencies
uv sync

# Pre-commit Hooks
uv run pre-commit install

# Environment-Variablen
cp .env.example .env
# .env editieren und API-Keys eintragen

# TimescaleDB starten
docker compose up -d

# DB-Migrations
uv run alembic upgrade head

# Tests laufen lassen
uv run pytest
```

### App starten

```bash
uv run tradeview
```

## Projektstruktur

```
src/tradeview/
├── data/           # Daten-Layer: Sources, Storage, Aggregation
├── backtest/       # Backtest-Engine + Replay
├── strategy/       # Strategy-API + Regime Detection + Switcher
├── indicators/     # SMA, EMA, RSI, etc.
├── optimization/   # Parameter-Optimizer (Grid/Random/Bayesian)
├── analysis/       # Walk-Forward + Monte Carlo
├── ml/             # ML-Subsystem: Models, Features, Training
├── discovery/      # Plugin-Discovery für Strategien & Detektoren
├── gui/            # PySide6-GUI
│   └── theme/      # Design-System: Farben, Fonts, Stylesheets
├── broker/         # Order-Routing (ProjectX live, simuliert im Backtest)
└── utils/          # Helpers

strategies/         # User-Strategien (eigene Files, plugin-discovery)
detectors/          # User-Regime-Detektoren (eigene Files)
configurations/     # Multi-Strategy Configs als JSON (Templates + Built-ins)
models/             # Trainierte ML-Modelle (gitignored)
```

## Entwicklung

Siehe [`CLAUDE.md`](./CLAUDE.md) für Architektur, Conventions und Workflow-Details.

## Lizenz

Privat — nicht zur Weitergabe.
