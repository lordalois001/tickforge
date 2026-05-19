# Progress

**Diese Datei ist das Gedächtnis über Sessions hinweg.** Jede Claude-Code-Session
liest sie zuerst und aktualisiert sie am Ende. So überlebt der Stand
Sessionwechsel, Internet-Ausfälle, und Pausen.

**Nicht zu verwechseln mit:**
- `docs/roadmap.md` — die langfristige Phasen-Liste (ändert sich selten)
- GitHub Issues — formelle Tasks mit Akzeptanzkriterien

`progress.md` ist das ARBEITS-Logbuch. Stichpunkt-artig, aktuell, nichts feierlich.

---

## 🎯 Aktueller Fokus

**Phase:** Phase 0 ✅ + 1a ✅ + 1b ✅ + 1e ✅ — Read-Pfad steht, gesamter Daten-Layer ist nutzbar. Nächster Schritt: **Phase 2** (Backtest-Engine) oder **Phase 1c** (ProjectX-Source, wenn Live-Trading vor Backtest priorisiert wird — eher nach Phase 2).
**Branch:** `feature/p1e-repository-barbuilder` — wird gleich gemergt
**Issue:** —

---

## ✅ Heute / diese Session erledigt

### Phase 1b — DataSource Interface + CSV + TickAggregator ✅
- Domain-Typen `src/tradeview/data/types.py`: `Tick`, `Bar`, `SymbolInfo`, `Timeframe` als `frozen=True, slots=True` Dataclasses; `AggressorSide` Literal-Alias (PEP 695); `AssetClass` StrEnum; `TICK_SCHEMA` / `BAR_SCHEMA` Polars-Schemas als Single Source of Truth zwischen Components.
- `tradeview.exceptions`: `TradeViewError` + `DataSourceError`, `IngestionError`, `SymbolNotFoundError`. Letzterer baut eine handlungsleitende Message mit dem genauen `tradeview symbols add ...` Befehl, inkl. Source-Hint im Kommentar.
- `tradeview.logging`: structlog-Setup (TTY-Human / Pipe-JSON Auto-Detection), `get_logger(__name__)` als einzige Logger-API.
- `DataSource` Protocol (`src/tradeview/data/sources/base.py`) — tick-only, zwei Yield-Modi: `stream_ticks` (AsyncIterator[Tick]) für Per-Tick-Konsum, `stream_ticks_batch` (AsyncIterator[pl.DataFrame]) für Bulk-Ingest. Symbol-Metadata wurde aus dem Protocol entfernt (lebt in `symbols`-Tabelle).
- `TickAggregator` (`src/tradeview/data/aggregation/tick_aggregator.py`): Batch-Pfad via Polars `group_by_dynamic`, Incremental-Pfad via `IncrementalAggregator` (per-Symbol stateful). Equivalence-Test zwischen den beiden ist pflichtig und grün. NULL-Propagation strikt: any-NULL → volume/vwap/buy/sell NULL.
- `DukascopyParquetSource` — liest `<root>/<SYMBOL>/YYYY-MM-DD.parquet`, akzeptiert auch direkt das Symbol-Verzeichnis. Mapping per CLAUDE.md-Tabelle, Dukascopy-Volumes bleiben als bid_volume/ask_volume auf Ticks erhalten aber NICHT als 1s-Volume (lot-indikativ ≠ Kontraktvolumen). last_price / aggressor_side = NULL.
- `CSVSource` mit Auto-Detection: `mt5tick` (erkannt an `last`+`flags`-Headern) und `generic_tick`. Aliases für gängige Header-Varianten (timestamp/datetime, bidprice, last/last_price/price, side/aggressor, …). Naive Timestamps → UTC.
- `IngestionPipeline.ingest(source, symbol, start, end)`: Symbol-Resolution → Dedup → Aggregator → Gap-Detection → COPY in Temp-Table → `INSERT ON CONFLICT (symbol_id, time)` DO NOTHING (Default) oder DO UPDATE (`--replace`, per-Row). `IngestionStats` mit Counters.
- `tradeview` CLI als Click-Group (`src/tradeview/cli/`): `tradeview symbols add/list`, `tradeview ingest dukascopy/csv`. `pyproject.toml` Entry-Point auf `tradeview.cli:main` umgestellt, `tradeview-ingest` entfernt.
- 122 Tests grün: 18 Aggregator (inkl. hypothesis property + batch/incremental equivalence), 10 Dukascopy, 11 CSV, 10 Ingestion-Helpers, 11 CLI-Smoke, 4 End-to-End-Integration gegen TimescaleDB, 19 Types, 6 Exceptions, 7 Logging, 4 DataSource-Protocol, plus Phase 1a Migration-Tests.
- mypy --strict grün, ruff clean (RUF012 + RUF009 + asyncpg-stubs sind in pyproject sauber gehandhabt). Pre-commit ruff auf v0.15.13 und mypy auf v1.20.2 gehoben (+pydantic-settings, sqlalchemy, polars, structlog, click in additional_dependencies).
- 8 Commits auf `feature/p1-prep`: scaffolding cleanups → types → exceptions+logging → DataSource Protocol → TickAggregator → Dukascopy → CSV → Ingestion → CLI → Integration-Tests.

## 🚧 Mitten drin

— nichts.

## 🔜 Direkt als Nächstes

**Phase 2 — Backtest-Engine** (Roadmap Zeile 52–60). Mit `BarRepository.get_bars(Timeframe.S1, …)` + `BarBuilder` haben wir den Read-Pfad und die Live-formende-Bar-Logik beieinander; der Backtester kann jetzt:

1. 1s-Bars aus `bars_1s` streamen (event-loop iteriert über `BarRepository.get_bars` chunkweise oder cursor-basiert)
2. Pro Timeframe einen `BarBuilder.push_bar`-Konsumenten halten — der Backtester sieht so dieselbe Live-Logik wie der Live-Pfad
3. Order-Matching gegen die 1s-OHLC, Slippage/Commission, Event-Log
4. Equity-Curve + Metriken (Sharpe, MaxDD, etc.)

Vorschlag-Branch: `feature/p2-backtest-engine`.

ProjectX (1c) und MT5 (1d) bleiben nach Phase 2 — Live-Schreibpfad ohne Strategie ist verfrüht.

## ❓ Offene Fragen / Entscheidungen

- **Branch-Protection auf main**: GitHub Free erlaubt Branch-Protection und Rulesets nicht auf privaten Repos. Disziplin-basiert + lokaler pre-push-Hook. → unverändert offen.
- **Sekundärer DB-Port (5433) lokal** — meine `.env` benutzt 5433 weil 5432 auf meinem System belegt ist. `.env.example` bleibt 5432 für andere Clones. → unverändert.

## 🐛 Bekannte Probleme

- **Branch-Protection nicht aktiv (GitHub Free, privates Repo). Disziplin-basiert.** Direkter Commit/Push auf `main` ist per CLAUDE.md verboten, aber technisch nicht gesperrt. Ein lokaler `pre-push`-Hook (`.git/hooks/pre-push`, nicht versioniert) blockt versehentliche Direkt-Pushes. Beim nächsten Session-Start als Reminder lesen.
- **Infinite Leverage als Phase-2-Vereinfachung im Backtest.** Es gibt aktuell keine Margin- oder Position-Limits, der Backtester nimmt jeden Order an. Eine echte `RiskEngine` (Margin, Reg-T, Daily-Loss-Limit, Max-Position-Size) kommt in **Phase 7** vor Live-Trading. Bis dahin: Strategien die in der Realität geblockt würden, laufen im Backtest trotzdem durch — Performance-Zahlen sind nur unter Annahme "Konto immer ausreichend kapitalisiert" gültig.

## 📝 Notizen für mich selbst

- Pre-commit-Hooks pinnen — Versions-Drift zwischen pre-commit-Pin und `uv sync`-Version führt zu CI-Roten lokal grün. Lieber gemeinsam bumpen.
- CAGGs unter Alembic brauchen `COMMIT`/`BEGIN` um das transactional-DDL-Wrapping. Siehe `migrations/versions/0003_continuous_aggregates.py`.
- TimescaleDB CAGG-Materialisierung überlebt `TRUNCATE bars_1s` — Integration-Tests müssen daher per-Test ein eindeutiges Time-Window benutzen.
- `pl.Float64` vs `pl.Float64()`: in Schemas immer Instanzen (mit `()`) verwenden, sonst pulled mypy `type[Float64]` raus.
- `INSERT ... ON CONFLICT DO UPDATE` zählt im Postgres-Command-Tag mit "INSERT 0 N" als inserted, nicht als skipped. Wenn man inserted vs. updated unterscheiden muss, braucht's ein `xmax = 0` Check pro Zeile.
- asyncpg `numeric → float` Codec ist Text-only und schließt das binäre `COPY`-Encoding aus. Lösung: `create_pool(numeric_as_float=False)` für Write-Pools (Ingestion), Default `True` für Read-Pools (Repository).
- BarBuilder VWAP-Equivalence (Tick-Pfad vs 1s-Bar-Pfad) funktioniert nur, weil `vwap_1s · volume_1s = Σ(price · vol)` pro Sekunde — sum of (vwap*volume) über Sekunden = Σ über Ticks. Bei den buy/sell_volume-Splits dieselbe Logik. Test-Pflicht für jede weitere Roll-up-Logik.

---

## 📅 Session-Log (kurz)

| Datum | Phase | Was passiert |
|---|---|---|
| 2026-05-19 | 0 + 1a | Repo gebootstrapt, Settings + Alembic + 5 Migrations + Integration-Tests, PR #1 grün gemergt |
| 2026-05-19 | 1-prep | CLAUDE.md mit Architektur-Invarianten verdichtet (Datentypen, Symbol-Naming, Volumen-Semantik, Tick-Aggregation, Dukascopy-Schema, Testing- + CLI-Konventionen). Disziplin-Regeln gegen Direkt-Push auf main. |
| 2026-05-19 | 1b | Domain-Types + DataSource Protocol + TickAggregator (batch + incremental) + DukascopyParquetSource + CSVSource + Ingestion-Pipeline + CLI. 122 Tests grün, mypy/ruff sauber. |
| 2026-05-19 | 1e | BarRepository (get_bars / latest_bar / tail / gap_check) + shared asyncpg pool helper (NUMERIC→float Codec) + BarBuilder (push_tick + push_bar + warmup) mit pflichtigem Equivalence-Test. `tradeview bars head` CLI. 163 Tests grün. |
