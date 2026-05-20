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

**Phase:** Phase 0 ✅ + 1a ✅ + 1b ✅ + 1e ✅ + 2 ✅ — Backtest-Engine fertig, **End-to-End-validiert gegen reale Dukascopy-Daten + Performance-Fix applied**. Wartet auf Merge-Go.
**Branch:** `feature/p2-backtest-engine` (PR #5)
**Open follow-ups:** GitHub Issues #6 (ORDER_PLACED Event), #7 (fill-time-spread Doku)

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

PR #5 (Phase 2) wartet auf Merge-Go nach erfolgreichem End-to-End-Validation-Lauf + Performance-Fix.

## 🔜 Direkt als Nächstes

Nach Merge von PR #5: **Phase 3 — Strategy API + Indikatoren** (Roadmap Zeile 62–70).

1. `Param`-Klassen (`IntParam`, `FloatParam`, `CategoricalParam`) für Strategy-Parameter-Deklaration
2. `Strategy.parameters()` Introspektion
3. `Indicator` Base-Class — inkrementell aktualisierbar
4. SMA, EMA, WMA — die mathematisch trivialen zuerst
5. RSI, MACD, Bollinger Bands
6. ATR, Stochastic
7. Numba-Hot-Paths wo Loops nötig sind

Volle `on_tick`-Strategie-API kommt mit hier dazu (Phase 2 ist on_bar-only).

Vorschlag-Branch: `feature/p3-strategy-api-indicators`.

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
- Backtest equity-Doppelzählung ist der häufigste Bug. Genau eine Disziplin: realized → cash, equity = cash + unrealized. Property-Tests auf Broker-Ebene UND Engine-Ebene fangen Drift. Niemals `sum(realized)` zusätzlich aufaddieren.
- `OrderStatus.INACTIVE` für Bracket-Children vor Parent-Fill — sonst sehen sie aus wie pending und der Matcher feuert sie zu früh.
- Same-bar SL+TP-Konflikt im Bracket: Engine sortiert Fills nach `(STOP, STOP_LIMIT, MARKET, LIMIT)` Priorität und prüft `order.status is PENDING` vor jedem `apply_fill`. SL fillt zuerst, OCO cancelt TP, TPs raw-fill wird skipped. So bleibt match_orders pure (kein OCO-Wissen) und die Konflikt-Auflösung lebt im Engine.
- Trade entry-Preis für partial closes nach grown position: Synth-Fill mit `avg_entry_price` statt original fill.price. Sonst driftet Trade.gross_pnl von cash-side realized.
- Latency-Invariante: Order in `on_bar` hat `time = ctx.now = closed_bar.time + tf.seconds`. Eligibility-Filter `o.time <= s1_bar.time` schließt sie aus der laufenden 1s-Bar aus → frühestens nächster Bar.
- **O(N×T)-Pattern bei Status-Filtering in Containern**: wenn Status sich häufig ändert und Code per-call mit `filter()` über das ganze Container-Inhalt sucht, ist das eine Falle — auch wenn jeder Aufruf einzeln "schnell genug" aussieht. Side-Index (`set[int]` / `dict[K, …]`) mit einem zentralen Status-Chokepoint, der sowohl `_orders[oid].status` als auch den Index in einer Operation updatet, ist die Lösung. Konkret in Phase 2 für PENDING-Orders gemacht (`SimulatedBroker._pending_ids` + `_set_status`). Anwendbar auf alles wo `for x in container if x.flag == STATE`: Indikator-Caches (welche Indikator-Werte sind "fresh"?), Live-Subscriptions (welche Symbol-Abos sind "active"?), Optimizer-Trials (welche laufen gerade?). Bei JEDEM neuen Container mit häufiger Status-Änderung diesen Reflex einbauen, bevor's wieder im Stress-Test auftaucht.
- Sekundäre O(N*T)-Falle in derselben Familie: `apply_fill` scannt `_orders.items()` um INACTIVE Bracket-Children zu finden. In V-D nicht sichtbar (keine Brackets), aber latent. Issue #8 trackt den `parent_id → child_ids`-Index als Phase-3-Fix-Kandidat.
- Pre-Merge Validation-Skripte sind kein Ersatz für Unit-Tests — sie testen Plausibilität gegen echte Daten, nicht Korrektheits-Invarianten. Beide Schichten brauchen wir.

---

## 📅 Session-Log (kurz)

| Datum | Phase | Was passiert |
|---|---|---|
| 2026-05-19 | 0 + 1a | Repo gebootstrapt, Settings + Alembic + 5 Migrations + Integration-Tests, PR #1 grün gemergt |
| 2026-05-19 | 1-prep | CLAUDE.md mit Architektur-Invarianten verdichtet (Datentypen, Symbol-Naming, Volumen-Semantik, Tick-Aggregation, Dukascopy-Schema, Testing- + CLI-Konventionen). Disziplin-Regeln gegen Direkt-Push auf main. |
| 2026-05-19 | 1b | Domain-Types + DataSource Protocol + TickAggregator (batch + incremental) + DukascopyParquetSource + CSVSource + Ingestion-Pipeline + CLI. 122 Tests grün, mypy/ruff sauber. |
| 2026-05-19 | 1e | BarRepository (get_bars / latest_bar / tail / gap_check) + shared asyncpg pool helper (NUMERIC→float Codec) + BarBuilder (push_tick + push_bar + warmup) mit pflichtigem Equivalence-Test. `tradeview bars head` CLI. 163 Tests grün. |
| 2026-05-19/20 | 2 | Backtest-Engine vollständig: docs/backtest-semantics.md als Single Source of Truth + Order-Types + Slippage/Commission + Matching mit Hypothesis-Property + EventLog (JSONL+Parquet) + SimulatedBroker mit equity-Disziplin + Metrics + Strategy ABC + BacktestContext + BacktestEngine + 10 Snapshot-Szenarien + Look-ahead-Detektor + Determinismus & Property-Tests. 340 Tests grün. |
| 2026-05-20 | 2-val | End-to-End-Validierung gegen reale NQ_100-Dukascopy-Daten (7.6M 1s-Bars über 6 Monate). 5 Validation-Skripte unter `tests/integration/validation/`. Report: `docs/phase-2-validation.md`. Korrektheit überall belegt (cash↔trade drift = 0.0 exact über 196 Trades, keine Look-Ahead-Lecks). Performance-Bug `pending_orders O(N*T)` entdeckt und gefixt: 90d-Backtest 16min → 28s, ratio 90d/1d 0.069 → 0.805. Follow-up-Issues #6 (ORDER_PLACED) + #7 (fill-time-spread doc) angelegt. |
