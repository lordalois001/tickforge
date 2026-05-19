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

**Phase:** Phase 0 ✅ + Phase 1a ✅ — fertig. Bereit für **Phase 1b** (DataSource Interface + CSV + TickAggregator).
**Branch:** `feature/p1-prep` (Prep-Branch, nicht gemergt — hält die Architektur-Invarianten in CLAUDE.md bis Phase 1b startet)
**Issue:** —

---

## ✅ Heute / diese Session erledigt

### Phase 0 — Setup ✅ (bis auf Branch-Protection, siehe offene Fragen)
- `git init`, Initial-Scaffold-Commit auf `main`, gepusht zu `lordalois001/tradeview`
- `uv sync --all-extras` — alle Deps installiert, `uv.lock` committed (1.4k Zeilen)
- `pre-commit install --hook-type pre-commit --hook-type commit-msg` — beide Hooks aktiv
- TimescaleDB läuft via `docker compose up -d timescaledb` (Mac: Port 5433 in `.env`, weil 5432 lokal belegt war; `.env.example` bleibt auf 5432 für andere Clones)
- Pre-commit ruff von v0.6.4 → v0.15.13 (Drift mit lokal installiertem ruff)
- Pre-commit mypy: `pydantic-settings` und `sqlalchemy` zu `additional_dependencies` ergänzt
- CI grün auf PR #1 (Lint + Tests via TimescaleDB-Service in GitHub Actions)

### Phase 1a — DB-Schema ✅
- `src/tradeview/config.py` — pydantic-settings `Settings` mit Sub-Settings für DB / ProjectX / MT5; computed URLs (asyncpg, psycopg, raw DSN), SecretStr-Passwörter ohne repr-Leak; `get_settings()` cached
- Alembic gewired: `alembic.ini` + `migrations/env.py` (liest URL aus `tradeview.config`)
- 5 Migrationen committed und round-trip-getestet:
  - `0001` symbols + symbol_mappings + `CREATE EXTENSION timescaledb`
  - `0002` `bars_1s` Hypertable (OHLC, volume, tick_count, buy_volume, sell_volume, vwap; 1d-Chunks; OHLC-CHECKs)
  - `0003` Continuous Aggregates `bars_1m` / `5m` / `15m` (volumen-summiert, VWAP-gewichtet, NULL-Propagation)
  - `0004` `backtest_runs` + `optimizer_runs` + `optimizer_trials` (JSONB params/metrics, status CHECK, FK ON DELETE CASCADE)
  - `0005` Compression-Policy auf `bars_1s` nach 7d (zuletzt, damit Tests nicht gestört werden)
- 13 Integration-Tests in `tests/integration/test_migrations.py` decken Tabellen-Existenz, Hypertable-Registry, CAGG-Aggregation, NULL-Propagation, FK-Cascades, Unique-Constraints, OHLC-CHECKs, JSONB-Round-trip, Status-CHECKs ab
- Skip-Mechanismus: Integration-Tests werden automatisch geskippt wenn keine DB erreichbar ist → `uv run pytest` läuft auch ohne Docker
- Coverage src/ = 100% (76 Statements, 23 Tests grün)
- PR #1 squash-merged (1d7e01c auf main)

## 🚧 Mitten drin

— nichts. Phase 1a ist sauber abgeschlossen.

## 🔜 Direkt als Nächstes

**Phase 1b — DataSource Interface + CSV** (siehe `docs/roadmap.md` Zeile 30–35)

1. Domain-Datentypen: `Tick` (mit Aggressor-Side), `Bar`, `SymbolInfo` als pydantic-Modelle oder frozen dataclasses
2. `DataSource` Protocol in `tradeview.data.sources` (async iterator über Ticks bzw. Bars)
3. `TickAggregator` — Ticks → 1s-Bar inkl. Volume-Splits, VWAP, Tick-Count
4. `CSVSource` mit Format-Auto-Detection (Header-Sniffing für gängige Spalten-Namen)
5. `Ingestion`-Pipeline: Dedup, Gap-Detection, OHLC-Sanity gegen die DB-Constraints
6. Unit-Tests für TickAggregator (property-based mit `hypothesis` — Aggregator muss mathematisch bombenfest sein)

Vorschlag für Branch: `feature/p1b-datasource-csv-tickagg`

## ❓ Offene Fragen / Entscheidungen

- **Branch-Protection auf main**: GitHub Free erlaubt Branch-Protection und Rulesets nicht auf privaten Repos. Optionen:
  1. Repo public machen (free + alle Features)
  2. GitHub Pro (~$4/Monat) für private Branch-Protection
  3. Erstmal ohne — pre-commit Hooks + Konvention reichen für Solo-Entwicklung
  → entscheiden, bevor das Team wächst.
- **Sekundärer DB-Port (5433) lokal** — meine `.env` benutzt 5433 weil 5432 auf meinem System belegt ist. Für jeden anderen Clone funktioniert weiterhin 5432 aus `.env.example`. Keine Aktion nötig, aber notiert.

## 🐛 Bekannte Probleme

- **Branch-Protection nicht aktiv (GitHub Free, privates Repo). Disziplin-basiert.** Direkter Commit/Push auf `main` ist per CLAUDE.md verboten, aber technisch nicht gesperrt. Ein lokaler `pre-push`-Hook (`.git/hooks/pre-push`, nicht versioniert) blockt versehentliche Direkt-Pushes. Beim nächsten Session-Start als Reminder lesen.

## 📝 Notizen für mich selbst

- Pre-commit-Hooks pinnen — Versions-Drift zwischen pre-commit-Pin und `uv sync`-Version führt zu CI-Roten lokal grün. Lieber gemeinsam bumpen.
- CAGGs unter Alembic brauchen `COMMIT`/`BEGIN` um das transactional-DDL-Wrapping. Siehe `migrations/versions/0003_continuous_aggregates.py`.
- TimescaleDB CAGG-Materialisierung überlebt `TRUNCATE bars_1s` — Integration-Tests müssen daher per-Test ein eindeutiges Time-Window benutzen.

---

## 📅 Session-Log (kurz)

| Datum | Phase | Was passiert |
|---|---|---|
| 2026-05-19 | 0 + 1a | Repo gebootstrapt, Settings + Alembic + 5 Migrations + Integration-Tests, PR #1 grün gemergt |
| 2026-05-19 | 1-prep | CLAUDE.md mit Architektur-Invarianten verdichtet (Datentypen, Symbol-Naming, Volumen-Semantik, Tick-Aggregation, Dukascopy-Schema, Testing- + CLI-Konventionen). Disziplin-Regeln gegen Direkt-Push auf main. |
