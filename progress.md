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

**Phase:** Phase 0 ✅ + Phase 1a ✅ + Phase 1b ✅ — Daten-Layer steht. Bereit für **Phase 1c** (ProjectX-Source) oder **Phase 1e** (BarRepository + Caching, je nach Priorisierung).
**Branch:** `feature/p1-prep` (enthält jetzt die Architektur-Invarianten in CLAUDE.md UND Phase 1b — wird in einem Stück gemergt)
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

1. **PR `feature/p1-prep` öffnen** — bringt Architektur-Invarianten + ganzes Phase 1b auf main. CI-Pass abwarten, dann squash-mergen.
2. Lokal `git checkout main && git pull` (per CLAUDE.md Disziplin-Regel).
3. **Phase 1c — ProjectX Source** (Roadmap Zeile 37–41): `project-x-py` integrieren, historische Daten via REST, Live-Ticks via WebSocket, Symbol-Mapping ProjectX↔canonical.

Alternativ Phase 1e (BarRepository + BarBuilder für live-formende Bars) wenn wir zuerst die Read-Seite fertig machen wollen.

Vorschlag-Branch für Phase 1c: `feature/p1c-projectx-source`.

## ❓ Offene Fragen / Entscheidungen

- **Branch-Protection auf main**: GitHub Free erlaubt Branch-Protection und Rulesets nicht auf privaten Repos. Disziplin-basiert + lokaler pre-push-Hook. → unverändert offen.
- **Sekundärer DB-Port (5433) lokal** — meine `.env` benutzt 5433 weil 5432 auf meinem System belegt ist. `.env.example` bleibt 5432 für andere Clones. → unverändert.

## 🐛 Bekannte Probleme

- **Branch-Protection nicht aktiv (GitHub Free, privates Repo). Disziplin-basiert.** Direkter Commit/Push auf `main` ist per CLAUDE.md verboten, aber technisch nicht gesperrt. Ein lokaler `pre-push`-Hook (`.git/hooks/pre-push`, nicht versioniert) blockt versehentliche Direkt-Pushes. Beim nächsten Session-Start als Reminder lesen.

## 📝 Notizen für mich selbst

- Pre-commit-Hooks pinnen — Versions-Drift zwischen pre-commit-Pin und `uv sync`-Version führt zu CI-Roten lokal grün. Lieber gemeinsam bumpen.
- CAGGs unter Alembic brauchen `COMMIT`/`BEGIN` um das transactional-DDL-Wrapping. Siehe `migrations/versions/0003_continuous_aggregates.py`.
- TimescaleDB CAGG-Materialisierung überlebt `TRUNCATE bars_1s` — Integration-Tests müssen daher per-Test ein eindeutiges Time-Window benutzen.
- `pl.Float64` vs `pl.Float64()`: in Schemas immer Instanzen (mit `()`) verwenden, sonst pulled mypy `type[Float64]` raus.
- `INSERT ... ON CONFLICT DO UPDATE` zählt im Postgres-Command-Tag mit "INSERT 0 N" als inserted, nicht als skipped. Wenn man inserted vs. updated unterscheiden muss, braucht's ein `xmax = 0` Check pro Zeile.

---

## 📅 Session-Log (kurz)

| Datum | Phase | Was passiert |
|---|---|---|
| 2026-05-19 | 0 + 1a | Repo gebootstrapt, Settings + Alembic + 5 Migrations + Integration-Tests, PR #1 grün gemergt |
| 2026-05-19 | 1-prep | CLAUDE.md mit Architektur-Invarianten verdichtet (Datentypen, Symbol-Naming, Volumen-Semantik, Tick-Aggregation, Dukascopy-Schema, Testing- + CLI-Konventionen). Disziplin-Regeln gegen Direkt-Push auf main. |
| 2026-05-19 | 1b | Domain-Types + DataSource Protocol + TickAggregator (batch + incremental) + DukascopyParquetSource + CSVSource + Ingestion-Pipeline + CLI. 122 Tests grün, mypy/ruff sauber. |
