# CLAUDE.md

Diese Datei wird von Claude Code automatisch gelesen. Sie definiert die Spielregeln für dieses Projekt.

## Projekt-Übersicht

**TickForge** ist eine Python-basierte Backtesting-Plattform mit:
- Desktop-GUI (PySide6 + pyqtgraph)
- Backtest-Engine mit sekundengenauer Simulation
- Daten aus CSV oder Dukascopy-Parquet, gespeichert in TimescaleDB
- Geplant: Live-Trading über ProjectX/TopstepX-API, MT5 als Datenquelle
- Replay-Modus für Backtest-Trades

Aktuelle Phase: **siehe `docs/roadmap.md`**

## Architektur-Prinzipien

### Schichten

```
GUI (PySide6) → Application (Backtest/Replay) → Domain (Strategy/Indicators)
              → Data (Aggregation/Sources)      → Infrastructure (DB/APIs)
```

**Regeln:**
- Schichten dürfen nur nach unten abhängen, nie nach oben oder seitwärts.
- Strategien greifen **niemals direkt** auf DB oder API zu — immer über den `StrategyContext`.
- Live- und Backtest-Strategien teilen sich **denselben Code**. Der Context kapselt den Unterschied.
- Die GUI ist eine reine View-Schicht: sie ruft Application-Services auf, hält keine Business-Logik.

### Daten-Layer

- **Eine `DataSource`-Schnittstelle** für alle Quellen (CSV, MT5, ProjectX). Niemals quellenspezifische Logik in höheren Schichten.
- **TimescaleDB** speichert 1s-OHLC + Volumen-Felder (`volume`, `tick_count`, `buy_volume`, `sell_volume`, `vwap`). Höhere Timeframes (1m/5m/15m) sind Continuous Aggregates auf DB-Ebene — nicht in Python berechnen wenn die DB es kann.
- **Live-formende Bars** (die aktuelle, noch nicht geschlossene Bar) baut der `BarBuilder` in Python aus 1s-Daten. Das ist der einzige Aggregations-Code in Python.
- **Volumen-Aggregation aus Ticks** läuft im `TickAggregator`. Bei Quellen ohne Aggressor-Side-Info bleiben `buy_volume`/`sell_volume` NULL.
- Alle Zeiten in **UTC** in der DB. Zeitzonen-Konversion nur in der GUI-Schicht.

### Performance

- Hot-Paths in **Polars** (nicht Pandas) und **Numba** wo Loops nötig sind.
- Indikatoren als komponierbare, inkrementell aktualisierbare Objekte — nicht jedes Mal von Scratch berechnen.
- Bei >1M Bars: immer Lazy-Polars erst, dann `collect()`.

## Architektur-Invarianten

Diese Regeln gelten **dauerhaft und projektweit**. Sie werden nicht in Phase-Prompts wiederholt. Wenn ein Phase-Prompt ihnen widerspricht: stoppen und fragen.

### Datentypen & Transport

- **Domain-Typen** für High-Frequency-Pfade (Tick, Bar, …): `@dataclass(frozen=True, slots=True)`. Kein pydantic — der Validation-Overhead pro Tick ist tödlich.
- **pydantic `BaseModel`** ausschließlich für Config und API-Boundary-Typen (REST-Payloads, JSON-Konfigurationsfiles).
- **Polars** ist das primäre Transport-Format zwischen Komponenten (DataFrame / LazyFrame).
- **Pandas** nur direkt an External-Lib-Boundaries (z.B. `dukascopy-python` liefert Pandas — sofort in Polars konvertieren, danach nirgends mehr Pandas).
- **async I/O** standardmäßig (`asyncio`). Synchron nur intern, wenn der Pfad nachweislich rein CPU-bound ist.
- **structlog** für jedes Logging. Kein `print()` in Library-Code. Konfiguriert: menschen-lesbar im TTY, JSON-Lines wenn `stdout` kein TTY ist.

### Symbol-Naming

- **Canonical Symbols**: kurz, broker-unabhängig, in UPPER_SNAKE_CASE. Beispiele: `NQ_100`, `EUR_USD`, `ES`. Quelle der Wahrheit ist `symbols.symbol` in der DB.
- **Broker-spezifische Ticker** (z.B. ProjectX `CON.F.US.NQ.M25`, Dukascopy `eurusd`) leben ausschließlich in `symbol_mappings`.
- Im Code **immer mit canonical** arbeiten. Mapping passiert genau einmal — an der Source-Boundary (DataSource-Implementation, Order-Routing) — und sonst nirgends.

### Volumen-Semantik

- `volume` = Total Volume in der Bar (Summe über alle Ticks der Sekunde).
- `tick_count` = Anzahl Ticks in der Sekunde. Immer befüllbar, auch wenn `volume` NULL ist.
- `buy_volume` / `sell_volume` = nur befüllt wenn `aggressor_side` im Tick vorhanden (z.B. ProjectX Level-2). Bei Quellen ohne Aggressor-Information bleiben beide NULL. **Niemals 0 als Ersatz für "unbekannt"**.
- `vwap` = `sum(price * volume) / sum(volume)`. Als `price` gilt `last_price` wenn vorhanden, sonst Mid-Price `(bid + ask) / 2`.

### Tick-Aggregation

- **Eine `TickAggregator`-Implementierung** bedient sowohl historischen Import als auch Live-Streaming. Output-Semantik muss in beiden Modi identisch sein (Property-Test pflichtig).
- **Batch-Modus** (historisch): Polars vectorized via `group_by_dynamic("time", every="1s")`. Keine Python-Loops über Ticks.
- **Inkrementell** (live): pro Tick ein State-Update; gibt fertige 1s-Bars beim Sekunden-Wechsel zurück.
- **1s-Bars sind die kleinste persistierte Einheit.** Rohe Tick-Files (Parquet) bleiben als Backup auf der Platte und werden **nicht** in die DB geschrieben — Volumen wäre untragbar.

### Dukascopy-Parquet-Schema (Referenz für DataSources)

Standard-Shape von `dukascopy-python` nach Konvertierung in unsere Tick-Form:

| Dukascopy-Spalte | Typ                  | unser Tick-Feld | Bemerkung |
|---|---|---|---|
| `timestamp`      | `datetime[ms, UTC]`  | `time`          | UTC, ms-Genauigkeit |
| `bidPrice`       | `float64`            | `bid`           | snake_case |
| `askPrice`       | `float64`            | `ask`           | snake_case |
| `bidVolume`      | `float64`            | `bid_volume`    | Lot-indikativ (~0.0005), **kein echtes Kontrakt-Volumen** |
| `askVolume`      | `float64`            | `ask_volume`    | siehe oben |

Dukascopy hat **keine Aggressor-Side** → `buy_volume`/`sell_volume` bleiben in 1s-Bars NULL.

### Testing-Konventionen

- **Property-Based Tests via `hypothesis`** sind Pflicht für alles was OHLC oder Volume rechnet (TickAggregator, BarBuilder, Indikatoren). Mathematische Eigenschaften müssen bombenfest sein.
- **Snapshot-Tests** für Backtest-Ergebnisse: bekannter Datensatz + bekannte Strategie → identisches Resultat. Off-by-one wird sonst nicht entdeckt.
- **Integration-Tests** laufen gegen echte TimescaleDB (Docker-Compose ist eingerichtet). Skippen automatisch wenn die DB nicht erreichbar ist.
- **Unit-Tests** spiegeln die Source-Struktur: `src/tickforge/foo/bar.py` → `tests/unit/foo/test_bar.py`.

### CLI-Konventionen

- CLI-Kommandos mit **Click**. Keine eigenen argparse-Lösungen.
- Output via **structlog** (menschen-lesbar im TTY, JSON wenn gepiped/redirected).
- **Idempotent wo möglich.** Wenn eine Operation nicht idempotent sein kann, explizit `--force` verlangen.

### Strategy-Lifecycle (Phase 5c+)

Pro 1s-Bar führt die Engine eine feste Reihenfolge aus. Verstößt jemand gegen diese Reihenfolge, sind Look-ahead-Bugs oder Trade-Reordering-Bugs garantiert.

```
für jeden 1s-Bar:
  1. match_orders(1s_bar, pending) → fills
  2. für jeden fill: broker.apply_fill(fill); event_log.order_filled(...)
  3. BarBuilder.push_bar(1s_bar)         # updates forming higher-TF-bars
  4. für jede TF deren higher-TF-Bar in diesem 1s-Tick schloss (sortiert TF asc):
       record_bar + indicator_cache.update_for_bar + event_log.bar_close
       if strategy.uses_bar_updates: on_bar_update(closed_bar, is_closed=True)
       on_bar(closed_bar)                # immer, klassischer Pfad
  5. für jede TF in strategy.timeframes (sortiert TF asc):
       if strategy.uses_bar_updates: on_bar_update(forming_bar, is_closed=False)
       # forming_bar = builder.current() — nach push_bar das NEUE Bucket bei
       # roll-over, sonst dasselbe Bucket. Skipped wenn current() None ist.
  6. equity-Snapshot bei 1s_bar.close
```

**Reihenfolge bei TF-Boundary erklärt:** wenn eine M5-Bar in der aktuellen 1s schließt, sieht eine `uses_bar_updates=True` Strategy nacheinander `on_bar_update(M5_closed, is_closed=True)` → `on_bar(M5_closed)` → `on_bar_update(M5_new_forming, is_closed=False)`. Das ist die richtige Reihenfolge für Trailing-SL: "Bar X final → Reaktion → Bar X+1 startet". Würden wir `is_closed=False` vor `is_closed=True` feuern, würde die Strategy ein neues Bucket sehen bevor sie das alte abschließen kann.

**Default-Verhalten ist close-based.** `Strategy.uses_bar_updates: ClassVar[bool] = False` ist Standard — bestehende Strategien aus Phase 2/3/5 funktionieren unverändert, `on_bar_update` wird nie aufgerufen.

**Intra-bar Reaktionen sind opt-in.** Eine Strategy mit `uses_bar_updates = True` bekommt pro 1s-Bar ein `on_bar_update(forming_bar, is_closed=False)`-Callback. Beim Schließen der höheren TF-Bar feuert zusätzlich `on_bar_update(closed_bar, is_closed=True)` *vor* `on_bar(closed_bar)`. Use-cases: Breakout-Confirmation während der Bar, Trailing-SL-Adjustments, Volume-Threshold-Reaktionen.

**Look-ahead-Schutz für forming bars.** `forming_bar.close` ist immer der letzte abgeschlossene 1s-Tick, **niemals die Zukunft**. Property-Test pflichtig: für jede Test-Sequence darf `forming_bar.close` zur Callback-Zeit nicht über `1s_bar.close` der aktuellen Iteration hinausgehen. Wer den Vertrag verletzt, hat die Reihenfolge oben kaputt gemacht.

**`on_tick` bleibt der niedrigste-Latenz-Hook.** Wer Sub-1s-Reaktion braucht, überschreibt `on_tick` direkt. `on_bar_update` ist der Mittelweg zwischen `on_tick` (laut, 60×/s+) und `on_bar` (leise, einmal pro TF-Bar).

### Strategy-Konventionen

- **Construction-Vertrag (Phase 5b)**: `__init__` darf keine required positional args haben — oder die Subklasse muss `from_params(cls, params: dict) -> Strategy` überschreiben. Wird in `Strategy.__init_subclass__` at class-definition time gegen `StrategyContractError` geprüft. Sonst kann der Optimizer die Strategy nicht via `cls.from_params({...})` instanziieren.
- **`uses_bar_updates: ClassVar[bool]` (Phase 5c)**: Standard `False`. Auf `True` setzen wenn die Strategy intra-bar reagieren muss. Verlangt eine `on_bar_update`-Implementierung; sonst wird der Default-no-op aufgerufen und der Aufwand pro 1s-Bar verschwendet (Logging-Warning beim Lauf-Start).
- **`version: ClassVar[str]` Pflicht (Phase 3)**: SemVer-Format. Wird in den Cache-Key des Optimizers eingebacken (Phase 5b) — Bump invalidiert alle vorherigen Trial-Cache-Einträge intentional.
- **`timeframes: ClassVar[tuple[Timeframe, ...]]` Pflicht ab Phase 3**: Engine validiert Indicator-Requests gegen diese Liste. S1 ist verboten (das Matching-Atom, kein Callback-Timeframe).
- **ML-Strategien und ML-Detektoren** laufen ihre `FeaturePipeline.transform_online` pro 1s-Tick. Inkrementelle Feature-Berechnung ist Pflicht; "rebuild DataFrame from scratch"-Patterns sind in `transform_online` verboten. `transform_batch` ist davon ausgenommen — Training kann den ganzen DataFrame anfassen.

### Sekunden-Granularität als Pflicht

TickForge's gesamte Backtest-, Live- und ML-Architektur basiert auf 1s-Atomen. Höhere Timeframes (M1/M5/M15) sind Aggregationen, nicht Atome.

Die 1-Sekunden-Bar (`Timeframe.S1`) ist die einzige persistierte Bar-Granularität in `bars_1s` und das Atom für jede Strategy-Iteration. Höhere Timeframes existieren ausschließlich als On-the-fly-Aggregation aus 1s-Bars — niemals als separat-persistierte Tabellen, niemals als Datenquelle in `BarRepository.get_bars` für sich genommen.

Begründung: Backtest-Genauigkeit erfordert dass die Engine auf 1s iteriert und höhere TFs live via `BarBuilder` aufbaut. Bei volatilen Spikes (NFP, FOMC) können SL und TP in derselben M5-Bar liegen — nur auf 1s sieht man welcher zuerst getroffen wurde. Live-Treue: was im Backtest passiert muss sich auf 1s reproduzieren lassen wenn live. Wenn Chart-Code andere Aggregations-Logik benutzt als die Engine, sehen User und Engine unterschiedliche Bars → vertrauenslos.

Folgerungen:

- **DB-Schema**: keine `bars_1m` / `bars_5m` / `bars_15m` Tabellen. Continuous-Aggregates dürfen optional als Read-Cache existieren, sind aber niemals der Source-of-Truth.
- **`BarRepository.get_bars`**: für `tf > S1` immer `time_bucket` über `bars_1s`. CAGGs werden vom Read-Path nicht referenziert (siehe PR #28).
- **`BarBuilder.push_bar` / `push_tick`**: einziger Aggregations-Pfad in Python für Live + Backtest. SQL-`time_bucket` und Python-`BarBuilder` MÜSSEN byte-identische Resultate liefern (Property-Test pflichtig).
- **Engine-Iterations-Atom**: `BacktestEngine.run_with_bars` konsumiert ausschließlich `Bar(timeframe=Timeframe.S1)`. Strategy-Callbacks `on_bar` / `on_bar_update` fire auf höhere TFs nur via in-Memory `BarBuilder`-Aggregation pro Iteration.
- **Strategy `on_bar_update(forming_bar, is_closed=False)`** feuert pro 1s wenn `uses_bar_updates=True` (siehe Phase 5c).
- **RegimeDetector** MUSS jede 1s neu klassifizieren — nicht "einmal pro M5-Bar". `classify()` bekommt 1s-Bar-Updates und re-computed das Regime sekundengenau. Regime-Wechsel können intra-bar passieren — ein Detector der nur M5-end-of-bar checkt verpasst das.
- **ML-FeaturePipeline `transform_online`** MUSS pro 1s-Tick laufen. Features die auf rolling-Windows basieren brauchen inkrementelle Implementation, keine "DataFrame komplett neu berechnen"-Patterns in `transform_online` (`transform_batch` ist davon ausgenommen für Training).
- **Chart-Layer ist davon explizit AUSGENOMMEN.** Charting zeigt M1/M5/M15 weil 1s visuell unbrauchbar wäre. Der Chart ist View, nicht Computation.

### Backtest / Broker

- **Netting only.** Long und Short auf demselben Symbol netten sich aus. Es gibt keine parallelen Long- und Short-Buchungen pro Symbol. Hedging-Accounts sind ein eigenes Konzept, nicht für Phase 2.
- **Equity-Buchung in genau einem Weg**: realized P&L wandert beim Trade-Close in `cash`, danach gilt `equity = cash + unrealized`. **Niemals** zusätzlich `sum(realized)` aufaddieren — das ist die häufigste Backtest-Bug-Quelle (Doppelzählung). Property-Test guard erforderlich.
- **Phase-2-Vereinfachung: infinite Leverage.** Keine Margin-Checks. Eine echte `RiskEngine` mit Margin / Reg-T / Daily-Loss-Limits landet in **Phase 7** vor jedem Live-Trading.
- Vollständige Backtest-Semantik (Order-Matching, Bracket-OCO, Gap-Through, Konflikte): siehe `docs/backtest-semantics.md`. Diese Datei ist Single Source of Truth — Code-Änderungen, die Semantik berühren, müssen sie aktualisieren.

### Visuelle Features = visuelles Verifikat

Wenn der User-Use-Case ein **sichtbares Resultat** verlangt (UI, Chart, Visualisierung), gilt: das Feature ist erst fertig wenn der bestellte Zustand auf einem Screenshot oder im laufenden System nachweisbar gerendert wird. Unit-Tests die nur API-Calls oder interne State-Mutation verifizieren reichen **nicht** — sie können "no-op rendering" verstecken (Linie wird gesetzt aber außerhalb des sichtbaren View-Range; Candles werden gezeichnet aber mit zero-body weil OHLC degeneriert ist; Markers werden hinzugefügt aber 1px-groß auf einem 1000px-Chart).

Faustregeln:

- Bei jedem Chart-Rendering-Feature: **Screenshot generieren und visuell prüfen** dass die erwarteten Pixel-Spuren da sind (Candles haben sichtbare Bodies oder Wicks, Linien sind in der Y-Range, Markers sind groß genug zu erkennen).
- **"Tests grün" ohne visuelle Verifikation ist bei UI-Features kein Done-Kriterium.** Nicht melden bis pixel-checks bestanden sind.
- Wenn der Test-Fixture-Datensatz das Feature pixel-mäßig nicht stresst (z.B. `open=close=base` Test-Bars bei einem Candle-Feature), wird die Bug-Klasse strukturell verfehlt → mit realistischeren Daten neu rendern. Validation-Scripts brauchen realistische OHLC-Bewegung — keine doji-only Sequenzen.
- **Real-Data-Validierung vor Synthetic**: synthetic Test-Daten sind okay für invariant-Property-Tests; aber für visuelle Feature-Verifikation IMMER auch gegen reale Bars laufen lassen wenn die DB welche hat. Synthetic kann zufällig "klein aber sichtbar" sein während real "über mehrere Größenordnungen" ist — verschiedene Bug-Klassen.
- **Pixel-Sanity-Check pro neuem Chart-Item**: ist die Bounding-Box des gerenderten Items mindestens 4×4 px? View-Range enthält den Item-Position? Z-Order hat es nicht hinter einem opaken Layer versteckt? Drei Antworten **vor** dem PR-Body schreiben.

Diese Regel existiert weil "der Test ist grün und das Feature funktioniert technisch" ein bekannter Selbstbetrug ist — der User braucht **gerenderte Pixels**, nicht passing assertions. Beim Phase-5c-Part-2-Polish wurde das genau einmal verfehlt (degenerierte synthetic OHLC + zu kleine Chart-Pane in headless render → vier Screenshots die wie "kein Feature" aussahen, obwohl die Tests grün waren). Diese Regel verhindert Wiederholung.

### CI-Status

GitHub Actions CI ist auf dem Free-Tier-Limit. Solange wir nicht zahlen, schlägt die CI mit Billing-Hard-Stop fehl (Job rejected, leere Steps-Liste, 2 s duration). Das ist nicht code-related.

**Lokales CI als Ersatz (Pflicht vor jedem Push):**

- Pre-commit-Hooks (automatisch bei `git commit`) decken ruff + mypy.
- `uv run pytest -m "not slow"` muss manuell vor `git push` grün sein.

**PR-Merge-Regel angepasst:** rote GitHub-CI ist akzeptabel WENN die Annotation eindeutig auf Billing zurückgeht. Echte Code-Failures (Steps liefen aber rote Asserts) sind weiterhin blocking.

**Billing-Indicator:**

- Duration < 5 s + leere Steps-Liste + `runner_id = 0` → Billing-Stop, NICHT Code-Bug.
- Annotation: `"The job was not started because recent account payments have failed..."`.

**Reaktivierung:** Spending-Limit erhöhen (~$5 / Monat reicht) oder bis 1. des nächsten Monats warten (Cycle-Reset).

## Code-Conventions

### Python

- Python 3.12+ Features nutzen (PEP 695 Type Aliases, `type` Statement, etc.)
- **Vollständige Type Hints** überall. `mypy --strict` muss durchgehen.
- Public APIs: Docstrings im Google-Style.
- Keine `print()` in Library-Code — `structlog` verwenden (siehe Architektur-Invarianten → Datentypen & Transport).
- Async-First wo I/O involviert ist (siehe Architektur-Invarianten → Datentypen & Transport).

### Dateinamen / Struktur

- `snake_case.py` für Module, `PascalCase` für Klassen.
- Ein Konzept pro Modul. Lieber 5 kleine Dateien als eine `utils.py` mit 800 Zeilen.
- Tests parallel zu Source: `src/tickforge/foo/bar.py` → `tests/unit/foo/test_bar.py`.

### Imports

- Absolute Imports: `from tickforge.data.sources import DataSource`.
- Keine zirkulären Imports (mypy fängt's, aber bitte vermeiden).

### Fehlerbehandlung

- Eigene Exceptions in `tickforge.exceptions`. Keine generischen `Exception`-Raises.
- An Schichtgrenzen Fehler übersetzen (DB-Fehler nicht in GUI durchreichen).

## Git-Workflow

### Branches

- `main` ist immer lauffähig. Direkter Push verboten.
- Feature-Branches: `feature/<phase>-<kurzbeschreibung>`, z.B. `feature/p2-backtest-engine`.
- Fixes: `fix/<kurzbeschreibung>`.
- Refactors: `refactor/<kurzbeschreibung>`.

### Commits

**Conventional Commits sind Pflicht.** Format:
```
<type>(<scope>): <kurze beschreibung>

[optional body]
[optional footer]
```

Types: `feat`, `fix`, `refactor`, `test`, `docs`, `chore`, `perf`, `style`, `build`, `ci`.

Beispiele:
- `feat(aggregator): add tick-to-1s bar builder`
- `fix(backtest): correct off-by-one in bar iteration`
- `test(indicators): add RSI edge cases`
- `refactor(gui): extract chart panel into separate widget`

**Commit nach jedem logisch abgeschlossenen Schritt.** Nicht erst am Ende eines großen Tasks. Lieber 10 kleine als 1 großer.

### Pull Requests

- Jede Phase / jedes Feature → ein PR.
- PR-Titel folgt Conventional-Commit-Format.
- Beschreibung enthält: Was, Warum, How-to-Test, Screenshots bei GUI-Änderungen.
- CI muss grün sein bevor gemergt wird.
- Squash-Merge bevorzugt für saubere Historie.

### Verboten

- **Direkter Commit auf `main` — absolutes Verbot.** Auch bei Mini-Fixes. Immer Feature-Branch + PR, ohne Ausnahme.
- **Direkter `git push` auf `main` — absolutes Verbot.** Repository ist GitHub-Free + privat, also gibt es keine technische Branch-Protection — die Regel ist disziplin-basiert. Ein lokaler `pre-push`-Hook (in `.git/hooks/pre-push`, nicht versioniert) blockt direkt-pushes; nicht umgehen.
- **Nach jedem PR-Merge auf GitHub: `git checkout main && git pull` bevor ein neuer Branch geöffnet wird.** Sonst arbeitest du auf einem veralteten `main`-Stand und mergst alte Commits zurück.
- `git push --force` auf `main`.
- `git commit --no-verify` (Pre-commit Hooks umgehen).
- API-Keys/Secrets committen. `.env` ist in `.gitignore`.

## Testing

- **Unit-Tests** für jede public function der Domain- und Data-Layer.
- **Integration-Tests** für DB-Operationen (gegen echte TimescaleDB im Docker).
- **Property-Based Tests** mit `hypothesis` für Aggregator und Indikatoren — die müssen mathematisch bombenfest sein.
- **Snapshot-Tests** für Backtest-Ergebnisse: ein bekannter Datensatz + bekannte Strategie sollten immer dasselbe Ergebnis liefern. Off-by-one-Fehler werden sonst nicht entdeckt.
- Coverage-Ziel: 80%+ in `data/` und `backtest/`, GUI ausgenommen.

## Tooling

- **`uv`** als Package Manager. Nie `pip install` direkt.
- **`ruff`** für Linting + Formatting (ersetzt black, isort, flake8).
- **`mypy --strict`** für Type-Checking.
- **`pytest`** für Tests, mit `pytest-asyncio` für async.
- **`pre-commit`** für lokale Hooks.
- **`alembic`** für DB-Migrations.

## Wenn du als Claude Code an diesem Projekt arbeitest

### Am Anfang jeder Session (Pflicht-Reihenfolge)

1. **Lies `progress.md`** zuerst. Dort steht wo wir aufgehört haben, was offen ist, was als nächstes ansteht. Wenn `progress.md` und Repository-Stand widersprechen (z.B. progress sagt "Branch X aktiv", aber wir sind auf main): nachfragen statt raten.
2. **Lies `docs/roadmap.md`** für den großen Kontext.
3. **Lies das aktuelle GitHub-Issue** (via `gh issue view <num>`) falls eines existiert.
4. **`git status` + `git log --oneline -10`** für den aktuellen Code-Stand.

### Während der Arbeit

5. **Bei Strategy-Code immer den Strategy-Guide befolgen**: `docs/strategy-guide.md`. Strategien deklarieren Parameter als Class-Attribute, kennen kein I/O außerhalb des Context, und sind in Backtest/Live-Modus identisch.
6. **Bei ML-Code immer das ML-Subsystem-Design befolgen**: `docs/ml-subsystem.md`. FeaturePipeline mit `transform_batch` + `transform_online`, Equivalence-Test ist Pflicht. Niemals random Cross-Validation auf Zeitreihen.
7. **Bei neuen Strategien/Detektoren**: jede gehört in EIN eigenes File im jeweiligen Ordner (`strategies/` oder `detectors/`), niemals in den Core. Siehe `docs/plugin-system.md`. Templates verwenden (`_template.py`).
8. **Bei GUI-Code immer das Design-System befolgen**: `docs/design-system.md`. Niemals hex-Codes direkt — Theme-Tokens via `tickforge.gui.theme` importieren. Schwarz mit hellblauen Akzenten ist die Identität.
9. **Plane vor dem Coden:** bei größeren Tasks erst einen kurzen Plan vorschlagen, dann erst implementieren.
10. **Schreibe Tests zuerst** bei Backtest-, Aggregator- und ML-Pipeline-Code. Das ist nicht-verhandelbar — subtile Fehler hier sind katastrophal.
11. **Frag nach** bevor du Architektur-Entscheidungen änderst, die in dieser Datei stehen.
12. **Commit oft.** Nach jedem grünen Test, nach jedem abgeschlossenen Refactor-Schritt. Conventional Commits.
13. **Push regelmäßig.** Jeder commit der grün ist, sollte gepusht werden — das ist der Backup-Mechanismus falls die Session unerwartet endet.
14. **Nutze `gh` CLI** für PRs, Issues, Reviews — ist installiert.

### Am Ende jeder Session (Pflicht)

15. **Update `progress.md`**:
    - Erledigtes in "Heute / diese Session erledigt" eintragen
    - "Mitten drin" aktualisieren (oder leeren wenn alles fertig)
    - "Direkt als Nächstes" so spezifisch wie möglich für den nächsten Start
    - Eine Zeile im Session-Log
16. **Commit & push `progress.md`** auf den aktuellen Branch. `chore(progress): update session log` o.ä.
17. **Falls Branch grün und an natürlicher Pause**: optional PR öffnen mit `gh pr create`.

### Sicherheits-Regeln

- **Keine Daten committen.** Test-Fixtures: nur winzige, synthetische Beispiele.
- **Keine Models committen.** `models/`-Verzeichnis ist in `.gitignore`. Modell-Artefakte werden separat geteilt.
- **Niemals `git push --force` auf `main`** oder `git commit --no-verify`.
- **Bei Unsicherheit über Architektur-Entscheidungen oder Scope**: stoppen und fragen, nicht raten.

## Domain-Wissen (für schnelleren Kontext)

- **Bar / Candle / OHLC**: Open-High-Low-Close-Volume für ein Zeitintervall.
- **Tick**: einzelner Trade mit Preis, Volumen und ggf. Aggressor-Side (Buy/Sell).
- **Timeframe**: 1s, 1m, 5m, 15m sind unsere Standard-Timeframes.
- **Backtest**: Strategie gegen historische Daten laufen lassen.
- **Live**: Strategie gegen Echtzeit-Daten laufen lassen.
- **Replay**: einen vergangenen Backtest als "Video" mit Slider durchspielen.
- **VWAP**: Volume-Weighted Average Price — sum(price × vol) / sum(vol).
- **Optimizer**: Tool das viele Parameter-Kombinationen einer Strategie durchprobiert.
- **Grid Search**: alle Parameter-Kombinationen durchprobieren. Vollständig aber explosiv.
- **Random Search**: zufällige Stichproben aus dem Parameter-Raum.
- **Bayesian Optimization**: lernt aus History welche Parameter-Regionen vielversprechend sind (Optuna).
- **Walk-Forward Analyse (WFA)**: Daten in IS/OOS-Fenster splitten, optimieren+testen, rollen.
- **WFE (Walk-Forward Efficiency)**: OOS-Performance / IS-Performance. <1 = möglicher Overfit.
- **Monte Carlo Simulation (MCS)**: viele zufällige Varianten generieren, Verteilung der Ergebnisse anschauen.
- **Overfitting**: Strategie funktioniert auf den optimierten Daten, scheitert auf neuen.
- **Switcher**: Meta-Strategy die einen Detector + n Sub-Strategien hält, wechselt Sub-Strats basierend auf Regime.
- **Configuration**: persistiertes GUI-Konstrukt das einen Detector + Regime→Strategy-Mapping definiert. Wird per Klick zusammengebaut, in DB gespeichert, in Backtest/Replay/Live verwendbar. Intern automatisch zu einem `StrategySwitcher` deserialisiert. Siehe `docs/configurations.md`.
- **Regime-Vokabular**: jeder Detector definiert SEINEN EIGENEN Enum an möglichen Regimes (TREND_UP/RANGE oder BREAKOUT/REVERSAL oder LOW_VOL/HIGH_VOL etc.). Keine globale Regime-Liste — die GUI generiert Assignment-Tabellen dynamisch aus `Detector.regime_type`.
- **HMM**: Hidden Markov Model — unsupervised Regime-Discovery via `hmmlearn`.
- **Triple-Barrier-Labels**: López de Prado's Labeling-Methode für ML — TP/SL/Time-Barrier.
- **Purged K-Fold**: Time-Series-CV mit Lücke zwischen Train/Test gegen Label-Leakage.
- **Train/Serve-Skew**: Feature-Berechnung im Training ≠ im Live → Modell versagt live. Mitigation: eine FeaturePipeline mit `transform_batch` + `transform_online`, plus Equivalence-Test.
- **ProjectX / TopstepX**: Futures-Broker-API. SDK: `project-x-py`.
- **MT5 / MetaTrader 5**: Forex/CFD-Plattform. Python-SDK nur unter Windows.
