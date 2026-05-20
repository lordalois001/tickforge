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

**Phase:** Phase 0 ✅ + 1a ✅ + 1b ✅ + 1e ✅ + 2 ✅ + **3 ✅ (BREAKING)** — Strategy API + 11 Indikatoren + Plugin-Discovery + Engine-Integration komplett. End-to-End-Equivalence vs. V-B-Manual-SMA grün.
**Branch:** `feature/p3-strategy-api-indicators` (PR steht aus — siehe P3-14)
**Open follow-ups:** GitHub Issues #6 (ORDER_PLACED Event), #7 (fill-time-spread Doku) bleiben offen. Strategy-Template (`strategies/_template.py`) hat ein paar Phase-2-Reste (`on_bar(..., timeframe: str)`, `on_fill(ctx, fill)`, `position().is_flat` ohne Klammern) — Fix als Follow-up-Issue empfehlen.

---

## ✅ Heute / diese Session erledigt

### Phase 3 — Strategy API + Indikatoren ✅ (BREAKING gegenüber Phase 2)

**Param-System (`src/tradeview/optimization/params.py`)**
- `Param[T]` als PEP-695-generische Descriptor-Basisklasse; `IntParam`, `FloatParam`, `CategoricalParam`. Storage per `_param_<name>` auf der Instanz (Python `bool ⊆ int`-Gotcha explizit abgewehrt in `IntParam`). `FloatParam` coerciert int → float, lehnt NaN ab, unterstützt `log`-Flag für Optimizer-Sampling.

**Strategy ABC (`src/tradeview/strategy/base.py`)** — komplett neu, alter Phase-2-Stub ersetzt
- ClassVar-Metadaten: `version` (Pflicht, SemVer-Regex), `name` (auto = `__name__`), `description`, `author`, `hidden`, `timeframes`, `warmup_bars`.
- `__init_subclass__` validiert Metadaten; ABCMeta-Reihenfolge-Subtilität via Walk auf `__isabstractmethod__` umgangen (ABCMeta setzt `__abstractmethods__` ERST NACH `__init_subclass__`).
- Lifecycle: `on_start` / `on_bar` / `on_tick` (Backtest-No-Op) / `on_fill(ctx, fill, trade)` / `on_stop`.
- `parameters()` Classmethod walked die MRO und sammelt alle Descriptors aus Basisklassen.

**RegimeDetector Stub (`src/tradeview/strategy/regime.py`)** für Phase-5d; `regime_type` als Enum-Class-Attribute, `regime_colors` Mapping.

**StrategyContext (`src/tradeview/strategy/context.py`)** voll erweitert
- Neue Methoden: `symbol()`, `last_bar(tf, n=0)`, `close_position()`, `cancel_all()`, `open_orders()`, `log()` (structlog-bound an Symbol), `state()` (persistent Dict für Replay-Snapshots), `indicator(name, *, timeframe=None, **params)`.
- Strikte Multi-Timeframe-Validierung: `ctx.indicator(..., timeframe=...)` raises `ValueError` falls TF nicht in `Strategy.timeframes`.
- Lazy-Prewarming: neue Indicator-Instanzen werden mit der bereits gesehenen Historie ihrer TF nachgefüllt, damit ihr Value sofort dem entspricht, was sie hätten, wenn sie seit `on_start` live gewesen wären.

**Indicator-Framework (`src/tradeview/indicators/base.py`)**
- `Indicator` ABC: `value`, `value_at(n)`, `update(bar)`, `batch_compute(df)`.
- `@register_indicator("name")` Decorator → globales `_REGISTRY`. `tradeview/indicators/__init__.py` importiert alle Built-ins, sodass das Import des Context-Pakets die Registry füllt.
- `IndicatorCache` keyed by `(name, frozenset(params.items()), timeframe)` pro Symbol; `update_for_bar(bar)` füttert alle gecacheten Instances einer TF; `prewarm(bars)` für State-Recovery.
- `assert_batch_equals_incremental(factory, bars, rel_tol=1e-9, abs_tol=1e-12)` Pflicht-Helper für jeden Indicator-Test.

**11 Built-in-Indikatoren** (alle Equivalence-getestet)
- Moving Averages: SMA (Deque-Sliding-Sum), EMA (SMA-Seed bei #period, dann α-Rekursion), WMA (lineare Weights).
- Oscillators: RSI (Wilder-Smoothing, 100/0 in degenerate cases), MACD (Histogram only — Multi-Output-Convention für Phase 3).
- Volatility: BollingerBands (`middle = SMA`, `upper_at(n)` / `lower_at(n)`), ATR (Wilder TR-Smoothing).
- Trend: Stochastic (%K + `d_at(n)`, flat-range = 50), ADX (zwei-stufige Wilder-Pipeline: TR/+DM/-DM → +DI/-DI → DX → ADX; plus_di_at / minus_di_at).
- Volume: VWAP (cumulative, "tainted None forever" bei fehlendem Volume), OBV (directional cumulative, gleiche None-Taint-Konvention).

**Plugin-Discovery (`src/tradeview/discovery/registry.py`)**
- `Registry.scan(strategies_dir, detectors_dir)` → `DiscoveryResult(strategies, detectors, errors)`.
- Skippt `_*.py` und `__init__.py`, ignoriert `hidden=True` und still-abstrakte Intermediates.
- Synthetische Module-Names (`_tradeview_discovery_<n>_<stem>`), aus `sys.modules` sofort wieder gepoppt — Re-Scans liefern frischen Code.
- Error-tolerant: kaputte Files landen in `result.errors`, der Rest läuft durch.

**Engine-Integration (`src/tradeview/backtest/engine.py`)**
- `BacktestContext(broker=..., allowed_timeframes=tuple(strategy.timeframes))`.
- `ctx.indicator_cache.update_for_bar(closed)` für jede geschlossene höhere-TF-Bar VOR `on_bar`, immer (auch während Warmup).
- `warmup_bars`: erste N Callbacks der primären TF konsumieren still; `on_start` feuert wenn Countdown 0 erreicht. Wenn Warmup nie endet (Bar-Sequenz zu kurz), feuern weder `on_start` noch `on_stop`.
- `Strategy.on_fill(ctx, fill, trade)` nach jedem `broker.apply_fill`. Position-Reversal (Sign-Flip in einem Fill) wird in 2 Callbacks gesplittet: (closing-fill, trade) dann (opening-fill, None).

**End-to-End-Validation (P3-13)**
- `strategies/_test_sma_crossover.py`: indicator-based SMA-Crossover via `ctx.indicator("sma", period=N)`, `hidden=True`.
- `tests/unit/strategy/test_sma_crossover_equivalence.py`: läuft Manual-Rolling-Sum-Strategie und Indicator-basierte Strategie über dieselbe synthetische 600-min-Sinus-1s-Bar-Sequenz, prüft byte-identische Fills (time, side, qty, price), identische Trade-Sequenz (entry.time, exit.time, gross_pnl) und identischen final_cash. **Grün → Indicator-Framework ist drop-in-replacement der V-B-Logik.**

**Bestand**
- 453 Tests grün, mypy --strict clean, ruff clean. Coverage in `data/` + `backtest/` weiterhin >80%.
- BREAKING: alte Phase-2-Strategy-Tests + Validation-Skripte (V-B etc.) mussten Pflicht-`version = "0.1.0"` setzen; `engine.on_end` → `on_stop` umbenannt.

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

Phase 3 inhaltlich fertig, **PR-Eröffnung als nächster Schritt** (P3-14). Branch `feature/p3-strategy-api-indicators` ist gepusht und grün.

## 🔜 Direkt als Nächstes

1. PR für Phase 3 öffnen — Titel `feat(strategy)!: Phase 3 — Strategy API + indicators (BREAKING)`. BREAKING-Note im Body: Strategien brauchen jetzt `version` (SemVer) als ClassVar, `on_end` ist `on_stop`, `on_fill` hat neue Signatur `(ctx, fill, trade)`.
2. Strategy-Template (`strategies/_template.py`) als Follow-up reparieren: `timeframes = (Timeframe.M5,)` statt `("5m",)`, `on_bar(ctx, bar)` ohne `timeframe`-Parameter, `on_fill(ctx, fill, trade)` mit Trade-Argument, `position().is_flat()` als Methode.
3. Numba-Hot-Paths sind **bewusst nicht** Teil von Phase 3 (YAGNI-Entscheidung). Kommt wenn Profiling es rechtfertigt — nicht prophylaktisch.
4. Nach Merge: Phase 4 (GUI-Chart-Panel) gemäß `docs/roadmap.md`.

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
- `ABCMeta` setzt `cls.__abstractmethods__` ERST NACH `__init_subclass__`. Wer in `__init_subclass__` "ist diese Subklasse abstrakt?" entscheiden will, muss per Attribut-Walk nach `__isabstractmethod__`-Flags suchen statt `__abstractmethods__` zu lesen — sonst kassiert die Validierung jede Intermediate-ABC.
- `frozenset(params.items())` als Cache-Key funktioniert nur für hashable Values. Sobald ein Param-Wert ein dict/list ist (selten in Trading, aber denkbar bei Filter-Listen), bricht das. Dann ist `tuple(sorted(params.items(), key=str))` ein Fallback — aber lieber explizit `__post_init__`-validieren, dass alle Param-Werte hashable sind.
- `tradeview/indicators/__init__.py` MUSS alle Built-in-Submodule importieren, sonst sind die `@register_indicator`-Decorators nie gelaufen wenn nur via `from tradeview.indicators.base import IndicatorCache` reingegangen wird. Python triggert beim `pkg.submodule`-Import zwar das `pkg/__init__.py`, aber nur einmal — wer den `__init__` leer lässt, hat eine leere Registry.
- IndicatorCache "lazy-prewarm beim ersten Request" füttert Bars NUR in die neue Instanz, nicht über `update_for_bar(...)`-Schleife (sonst werden andere bestehende Indicators doppelt gefüttert). In Context-`indicator()` direkt `inst.update(past_bar)` aus dem History-Buffer.
- on_fill-Reversal-Split: Engine misst `prev_qty = position.qty` vor `apply_fill`, `new_qty` danach. Wenn `prev_qty != 0 and new_qty != 0 and sign(prev_qty) != sign(new_qty)`: künstliche close_fill + open_fill (commission nur im close_fill, nicht doppelt) und zweimal on_fill — close mit Trade, open mit None.
- **Indikator-Definitions-Wahlen sind nicht universell. Wir folgen TA-Lib wo Konflikte bestehen.** Bei Indikator-Bug-Reports zuerst prüfen: Implementations-Wahl oder echter Bug? Konkrete Phase-3-Fälle dokumentiert in `docs/phase-3-validation.md` §1: (a) BollingerBands stdev `N-1` (TA-Lib) vs. `N` (Bollingers Original), (b) ATR seed inkl. bar-0 `TR=high-low` vs. Wilders Skip-Bar-0. Beide Diskrepanzen sind nicht-Bugs — Vergleichswerte aus Drittlib-Implementationen ≠ unsere Werte ist erwartetes Verhalten, solange unsere Equivalence-Snapshot-Tests grün bleiben.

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
| 2026-05-19 | 3 | Phase 3 komplett (BREAKING): Param-System + Strategy-ABC-Rebuild + RegimeDetector-Stub + StrategyContext-Vollausbau + Indicator-Framework mit 11 Built-ins (SMA/EMA/WMA/RSI/MACD/BB/ATR/Stochastic/ADX/VWAP/OBV) inkl. Equivalence-Tests, Plugin-Registry, Engine-Integration (warmup_bars, on_fill-mit-Reversal-Split, indicator-cache-update-pro-Bar), Phase-2→3-Test-Migration (`version="0.1.0"`-Pflicht, `on_end`→`on_stop`), End-to-End-Equivalence-Test indicator-based vs. manual SMA-Crossover. 453 Tests grün, mypy --strict + ruff clean. Branch `feature/p3-strategy-api-indicators` gepusht, PR steht an. |
