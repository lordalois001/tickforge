# TickForge

A Python platform for backtests with 1-second accurate replay and a parameter optimizer.

## Features

- Desktop GUI (PySide6 + pyqtgraph), dark theme with light blue accents
- Data sources: CSV, Dukascopy Parquet and futures minute CSVs (`tickforge ingest futures --dir <folder>`)
- No market data in the repository: data lives only in your local database
- TimescaleDB for 1s OHLC + volume (total, tick count, buy/sell split, VWAP) with continuous aggregates for 1m/5m/15m
- Backtest engine with second-accurate order simulation, slippage and commission
- Replay mode: every backtest trade can be traced
- Parameter optimizer (grid / random / Bayesian via Optuna), parallelised
- Plugin system: strategies as single Python files in `strategies/`, loaded by the GUI automatically

## Planned (not implemented yet)

- Walk-forward analysis and Monte Carlo
- Regime detection (only the base class so far) and multi-strategy configurations (only JSON templates so far)
- ML subsystem
- Live trading (ProjectX/TopstepX) and MetaTrader 5 data

## Writing strategies & detectors

Strategies go in `strategies/`, detectors in `detectors/`. One file per class.
The GUI loads every class it finds into the dropdown menus.

- **How I work with Claude Code:** [`docs/workflow.md`](./docs/workflow.md)
- Strategy guide: [`docs/strategy-guide.md`](./docs/strategy-guide.md)
- Plugin system: [`docs/plugin-system.md`](./docs/plugin-system.md)
- Multi-strategy configurations: [`docs/configurations.md`](./docs/configurations.md)
- ML subsystem: [`docs/ml-subsystem.md`](./docs/ml-subsystem.md)
- GUI design system: [`docs/design-system.md`](./docs/design-system.md)

## Tech stack

- **GUI:** PySide6 + pyqtgraph
- **Data:** Polars, DuckDB, TimescaleDB
- **Performance:** Numba for indicator hot paths
- **Async:** asyncio + QtAsyncio
- **DB:** TimescaleDB (Postgres extension) via Docker

## Setup

### Requirements

- Python 3.12+
- Docker & Docker Compose
- `uv` package manager ([install](https://docs.astral.sh/uv/getting-started/installation/))
- `gh` CLI for GitHub workflows

### Getting started

```bash
# Clone the repo
git clone https://github.com/lordalois001/tickforge.git
cd tickforge

# Python env + dependencies
uv sync

# Pre-commit hooks
uv run pre-commit install

# Environment variables
cp .env.example .env
# edit .env and add your API keys

# Start TimescaleDB
docker compose up -d

# DB migrations
uv run alembic upgrade head

# Run the tests
uv run pytest
```

### Start the app

```bash
uv run tickforge gui
```

## Project structure

```
src/tickforge/
├── data/           # Data layer: sources, storage, aggregation
├── backtest/       # Backtest engine + replay
├── strategy/       # Strategy API + regime detection + switcher
├── indicators/     # SMA, EMA, RSI, etc.
├── optimization/   # Parameter optimizer (grid/random/Bayesian)
├── analysis/       # Walk-forward + Monte Carlo
├── ml/             # ML subsystem: models, features, training
├── discovery/      # Plugin discovery for strategies & detectors
├── gui/            # PySide6 GUI
│   └── theme/      # Design system: colours, fonts, stylesheets
├── broker/         # Order routing (ProjectX live, simulated in backtests)
└── utils/          # Helpers

strategies/         # User strategies (own files, plugin discovery)
detectors/          # User regime detectors (own files)
configurations/     # Multi-strategy configs as JSON (templates + built-ins)
models/             # Trained ML models (gitignored)
```

## Development

See [`CLAUDE.md`](./CLAUDE.md) for architecture, conventions and workflow details.

## License

[MIT](./LICENSE). The bundled file `lightweight-charts.standalone.production.js` is from TradingView and is licensed under [Apache 2.0](./src/tickforge/gui/web/LICENSE-lightweight-charts.txt).
