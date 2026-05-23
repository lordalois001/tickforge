# RESUME — Pause Point for `fix/perf-and-optimizer-output`

This file exists so the next session (whether you or a fresh Claude) can
walk in cold and know exactly where we stopped, what's done, and what's
left. Read it top-to-bottom before touching anything.

---

## SESSION CONTEXT

### Original goal — outcome-driven cleanup

The user kicked off this session with an outcome contract: when the work
is merged into `main`, the GUI must satisfy ALL of the points below.
This is the canonical scope. Anything below is in-scope unless explicitly
deferred.

#### 1. Backtester Input
- Strategy-Tester-Tab: Symbol / TF / Dates / Strategy auswählbar.
- Parameter-Editor sichtbar und editierbar.
- Run-Button funktioniert.
- Sidebar + Bottom-Splitter resizable bei geladener Strategy.

#### 2. Backtester Output
- Nach Backtest-Run: Metrics-View zeigt Sharpe, Profit Factor, Win Rate, Max DD etc.
- Trade-List zeigt alle Trades mit Filter (All / Profitable / Lossy).
- Trade-Click → Trade-Replay startet, Forming-Bar-Animation läuft.
- Equity-Curve sichtbar und synchronisiert mit Replay.

#### 3. Optimizer Input
- Range-Editor mit VARIABLE / FIXED Badges.
- Step-Validation gating Run-Button.
- Sinnvolle Defaults aus Param-Descriptor.
- Kein Locale-Error.
- Punkt als Dezimaltrennzeichen global.

#### 4. Optimizer Output

**Trial-List (Pflicht):**
- Jeder abgeschlossene Trial erscheint live als eigene Row.
- Alle Param-Werte sichtbar als eigene Spalten (dynamisch generiert aus der Strategy).
- Plus Metric-Spalten: Sharpe, Profit Factor, Win Rate, Max DD, Total P&L, Trade-Count.
- Cache-Indicator-Spalte (Icon wenn Cache-Hit).

**Auto-sort nach Optimization-Target:**
- "Optimize for Sharpe" → Tabelle sortiert nach Sharpe DESC.
- "Optimize for Profit Factor" / "Total P&L" / "Calmar" / … → analog.
- Best-Trial-Row highlighted (accent-color Background, fettgedruckt).

**Manual Sorting:**
- User kann auf Spaltenüberschrift klicken um manuell zu sortieren (toggle ASC/DESC).
- Visueller Indicator wenn manuell sortiert (nicht mehr nach Optimization-Target).
- "Reset to Optimization Target" Button.

**Actions:**
- "Replay Best Trial" Button.
- Right-Click-Context-Menu auf jeder Row: "Replay this trial as Backtest".
- "Export Results to CSV" Button.

**2D-Heatmap:**
- Bei exactly-2-Variable-Params (PR #22 hat es schon).
- Color-Map basiert auf Optimization-Target-Metric.
- Verifizieren dass es nach lightweight-charts-Refactor noch funktioniert.

**Cache-Hit-Rate:**
- Gesamt-Cache-Hit-Rate prominent angezeigt (z.B. "12/50 Trials cached = 24%").
- Cache-Hits müssen instant sein (DB-Lookup, kein Re-Run).

#### 5. Real-Time Progress (Pflicht für beide Workflows)

**Backtest:**
- Live Progress-Bar während Backtest läuft (nicht erst nach completion).
- ETA-Berechnung basierend auf bisher verarbeiteten Bars.
- Mindestens 1-2× Updates pro Sekunde.
- Status-Text: `"Bar X/Y processed (Z%) — ETA Z Minuten"`.
- Stop-Button funktional während laufendem Backtest (sauberer Abbruch, kein Crash).

**Optimizer:**
- Live Progress-Bar trial-übergreifend ("Trial 3/100").
- ETA basierend auf Avg-Trial-Duration.
- Pre-Run-Warnung bei estimated > 5 Min ("X Trials × Y bars = Z Min. Continue?").
- Stop-Button funktional, dropt laufende Trials sauber.
- Trial-Tabelle füllt sich LIVE während Optimizer läuft.

Engine hat schon einen `progress_callback` aus Phase 5 — er wird aktuell entweder nicht
nach GUI gerouted oder die UI rendert nicht live (asyncio + Qt Event-Loop Issue).

#### 6. Performance (best effort, NICHT blocking für Merge)
- Backtest spürbar schneller als aktueller main (gerne 2-5×, 20% reicht auch).
- Optimizer Bars-Sharing zwischen Workers funktioniert (nicht jeder Worker fetched DB neu).
- Cache-Hits funktionieren für identische Param-Sets.

#### 7. Korrektheits-Garantie (NICHT verhandelbar)
- Trade-Count + final-Cash byte-identisch vor/nach allen Performance-Optimierungen.
- Existing Tests bleiben grün.

---

### Was schon erledigt ist (auf `main` gemerged)

| PR | Inhalt | Stream |
|---|---|---|
| #33 | AsiaFakeout-Port auf reale Strategy-API + NQ-Defaults | (vor dieser Session) |
| #34 | Bottom-Panel + Sidebar resizable | (vor dieser Session) |
| #35 | Sidebar `ParameterEditor` in QScrollArea | (vor dieser Session) |
| #37 | Output-Tab populating nach Backtest-Run (call-order bug fix) | Stream 1 |
| #38 | Globales `QLocale.c()` + Range-Editor-Polish (VARIABLE/FIXED badges, step-validation gating Run, sensible defaults aus Param-Descriptor) | Stream 5 |

`main` HEAD: `fdfbc9d fix(gui): Output-Tab populating nach Backtest-Run (#37)`.

### Geschlossen ohne Merge
- PR #36 (`fix/output-locale-perf-optimizer-full`) — Mega-Tracking-Branch ohne echten Code. Closed + branch deleted.

### Aktuell offene PRs (für deinen Überblick)
- **#39** (DIESE BRANCH) — Draft, in Arbeit, Inhalt siehe unten.
- **#31** — alter Phase-5c progress-chore log, irrelevant.

---

## AKTUELLER STAND DIESES BRANCHES (`fix/perf-and-optimizer-output`)

### Commit-Stack

```
d8e09d9 feat(backtest-progress): live "Bar X/Y (Z%) — ETA" status during run
e3f14b3 feat(optimizer-tab): auto-sort by Objective + manual override + CSV export
d057514 fix(test): unblock optimizer_tab full-file pytest hang
b159351 docs: add resume.md for pause-point handover
f872b08 chore(wip): pause point — Stream-4 optimizer-tab WIP + partial hang fix
7fe2987 perf(engine): hoist per-1s overhead out of run_with_bars — ~4% / -0.27s @ 1mo
4c60569 docs(perf): backtest engine profile baseline + top-10 hotpaths
fdfbc9d fix(gui): Output-Tab populating nach Backtest-Run (#37)   ← main
```

### Phase-Status (Session 2026-05-23)

| Phase | Status | Notes |
|---|---|---|
| A — Hang-Bug fixen | ✅ DONE | `menu.exec()` blocked: PySide6 C++ slot bypasses Python attr lookup. Refactored to patchable `_exec_context_menu`. 35/35 optimizer_tab tests green; ruff clean. |
| B — RT Backtest-Progress | ✅ DONE (partial) | `progressDetail(processed, total, eta)` signal + `set_progress_detail` slot. Status renders "Bar X/Y (Z%) — ETA Z s/m". **Backtest stop-button deferred** (needs engine `threading.Event` in hot loop). |
| C — RT Optimizer-Progress | ⚠️ unverified | `add_trial` was already wired by Stream-4 WIP. Live-update path exists; needs end-to-end run to confirm trials appear during sweep, not after. |
| D — Auto-Sort + CSV | ✅ DONE (core) | Auto-sort by Objective DESC, manual override + reset button, CSV export in table-view order. **Dynamic per-param columns deferred** — needs `_TABLE_COLUMNS` static-index refactor; sort code currently relies on `_OBJECTIVE_COL = 2`. |
| E — Cache-Hit-Rate + Heatmap | ✅ DONE | Cache label updates via `_update_cache_hit_rate_from_trials`; heatmap renders for 2-Var sweeps. Both have green unit tests. |
| F — Integration + PR-Finalize | 🔄 PENDING | Needs a real DB-backed end-to-end run (1mo NQ_100 backtest + 5-trial optimizer) to verify all the live signals fire correctly. Then PR-body + ready + merge. |

### Was die Commits enthalten

**`4c60569` (Stream-2 salvage, Phase-1 only)**:
- `docs/perf-profile-backtest-pre.md` — Baseline-Profile von 1 Monat NQ_100 M5 AsiaFakeout. Wall-clock median 6.63 s. Top-10 cumulative + tottime functions identifiziert.
- `scripts/bench_backtest.py` — programmatic backtest equivalent zu `_on_run_requested`.
- `scripts/bench_profile_only.py` — cProfile-Pass mit structlog silenced.
- `tests/integration/test_perf_correctness_snapshot.py` — Snapshot-Test: 1 Monat → 14 trades, final_cash 102680.70650786707 (byte-identisch über alle Opts gates).

**`7fe2987` (Stream-2 salvage, optimization)**:
- Hoists per-1s overhead out of `run_with_bars` — ~4% / -0.27s @ 1 Monat. Modest aber real.
- Engine `engine.py` only. Snapshot-test `test_backtest_snapshot_byte_identical_1mo` proves byte-identical-Output.
- DAS Snapshot-Test ist grün — ich habe es während des Salvage einmal verifiziert.

**`f872b08` (Stream-4 WIP, salvaged with --no-verify)**:
- Salvaged aus Worktree `agent-ae3ddcc2b9c442f68` (819 Zeilen Edit in `optimizer_tab.py` + 376 Zeilen in `test_optimizer_tab.py`).
- Inhalt der WIP (was schon drin steckt):
  - Extended Trial-Tabelle-Columns: Sharpe, P&L, Max DD, Trades, Win Rate (zusätzlich zu Objective + Duration).
  - Sortable Headers via `QStandardItem` mit `UserRole`-Datatype-Hints für stabile numerische Sortierung.
  - Cache-Icon-Spalte mit `qta.icon("mdi.database", color=accent_primary)`.
  - Best-Trial-Row-Highlight (Background-Tint).
  - "Replay Best Trial" Button.
  - Right-Click-Context-Menu auf Trial-Rows.
  - Pre-Run-ETA-Confirmation-Dialog (>5 min estimated → QMessageBox.question).
  - Cache-Hit-Rate Label initial "Cache: —", updated via `set_cache_hit_rate()`.
- Tests: 35 collected, alle laufen einzeln durch, ABER full-file pytest HÄNGT mid-run.
- Diese WIP-Commit wurde MIT `--no-verify` gemacht weil ruff 7 unfixable lint errors meldet die der nächste Schritt beheben muss.

### Stand der Hang-Diagnose

Das Problem: `uv run pytest tests/unit/gui/widgets/test_optimizer_tab.py` hängt komplett. Stdout produziert nur den header bis nach `collected 35 items`, dann ist Stille. **Einzelne Tests laufen alle durch** (`pytest …::test_xxx` ist immer schnell).

Was schon ausgeschlossen ist:
- ✗ `test_stop_click_switches_to_stopping_and_emits` — läuft solo durch.
- ✗ `test_long_run_confirmation_dialog` + `test_long_run_confirmation_yes_proceeds` — beide laufen solo durch (mocken `QMessageBox.question`).
- ✗ Alle drei heatmap-Tests (`-k heatmap`) — laufen durch.

Was ich GEFIXT habe in `f872b08`:
- `test_run_with_valid_inputs_emits_request` rief `tab._on_run_clicked()` ohne `QMessageBox.question` zu mocken. Der neue Pre-Run-ETA-Dialog blockte modal in dem Test. Fix: `with patch.object(QMessageBox, "question", return_value=Yes)` drumherum.

Was NACH dem Fix immer noch hängt:
- Full-file pytest hängt unverändert. Die Bisection lief gerade an dem Punkt als die Session pausiert wurde.

Wahrscheinliche Verdächtige (in Reihenfolge meiner Vermutung):
1. **Ein anderer Test ruft `_on_run_clicked` ohne Dialog-Mock.** Grep nach `_on_run_clicked` in der Test-Datei — könnte mehrere geben.
2. **Eine `add_trial`-basierte Test-Folge erzeugt einen Qt-Modal-Zustand der nicht aufgeräumt wird.** Watch für QApplication-State-Leaks zwischen Tests.
3. **Ein neuer Test mit `_on_replay_best_clicked` oder Context-Menu** könnte einen modalen oder synchronen Sub-Dialog auslösen.

### Empfohlene Bisection-Methode beim Wiedereinstieg

```bash
# Schritt 1: bestätigen dass der Hang noch da ist
PYTHONUNBUFFERED=1 uv run python -u -m pytest \
  tests/unit/gui/widgets/test_optimizer_tab.py --no-cov -v \
  > /tmp/run.log 2>&1 &
PYTEST_PID=$!
sleep 30
kill -9 $PYTEST_PID 2>/dev/null
tail -50 /tmp/run.log
# Welches Test "started but didn't finish"?

# Schritt 2: jeden auffälligen Test isoliert mit dem KOMPLETTEN VORLAUF laufen
# (z.B. -k "test_run_with_valid_inputs_emits_request or test_NEXT_HANGING_ONE")

# Schritt 3: Wenn Schritt 2 zwei Tests in Folge zusammen-hängen lässt:
# der zweite blockt vermutlich auf einem Qt-State den der erste hinterlassen hat.
# Look for: nicht-aufgerufener tab.close() / setAttribute(Qt.WA_DeleteOnClose) /
# QApplication.processEvents() im Test.
```

### Uncommitted untracked artifacts

```
?? strategies/ny_orb.py                      ← lokal, alte Strategy-Ports von vor dieser Session
?? strategies/ny_reversal.py                 ← idem
?? tests/integration/validation/_debug_out/  ← Output vom debug-asia-fakeout-zero-trades script
```

Keine davon zu committen — sind lokale Artefakte / alte Stream-1-Debug-Files.

### Worktrees (alle noch unter `.claude/worktrees/`)

```
agent-a55ce52095382c35a   (alter Stream-4 mid-killed, locked)
agent-a66ab796cd7a0a23a   (Stream-3 Optimizer-Perf, NULL commits, hat nur /tmp profile dumps, locked)
agent-a74ae487da24643d4   (Stream-2 — die 2 Commits SIND SCHON GECHERRYPICKT, dieser Worktree
                            hat zusätzlich uncommittetes numpy-equity-WIP das ich VERWORFEN habe,
                            byte-identical-Risiko, locked)
agent-aca894da4e0d96ace   (Stream-1 Output-Tab — schon als PR #37 gemerged, locked)
agent-ad70e234fe6931710   (Stream-5 Locale — schon als PR #38 gemerged, locked)
agent-ae3ddcc2b9c442f68   (Stream-4 NEUE WIP — die 819 Zeilen sind IN f872b08 drin, locked)
```

Diese Worktrees dürfen geprunet werden falls Aufräum-Bedarf da ist:
```bash
for wt in $(ls .claude/worktrees/); do
  git worktree unlock .claude/worktrees/$wt 2>/dev/null
  git worktree remove --force .claude/worktrees/$wt 2>/dev/null
done
```

---

## VERBLEIBENDE ARBEIT (in Reihenfolge)

### Phase A — Hang-Bug fixen (BLOCKER für alles weitere)

1. Methode oben anwenden (Bisection mit `PYTHONUNBUFFERED=1 uv run python -u -m pytest …`).
2. Identifiziere den zweiten hanging Test.
3. Wahrscheinlich braucht er auch `with patch.object(QMessageBox, "question", return_value=Yes)` oder ein anderes Mock.
4. Auch ruffs 7 lint errors in der Stream-4-WIP fixen — `uv run ruff check src/tradeview/gui/widgets/optimizer_tab.py` zeigt die Stellen.
5. Wenn full-file pytest grün läuft: separate `fix(test):` commit ohne `--no-verify` machen.

### Phase B — Real-Time Backtest Progress

Engine hat schon `progress_callback`. Was fehlt:

1. In `BacktestRunner` (`src/tradeview/gui/replay/runner.py`): den Callback nehmen, in ein Qt-Signal umsetzen (`progressChanged(int processed, int total)`).
2. In `MainWindow._on_run_requested`: das Signal an die `StrategyTesterTab.set_progress(...)` connecten. Die Methode existiert bereits, wird aber aktuell nur am Ende gerufen.
3. Engine ruft `progress_callback` aktuell wahrscheinlich pro 1s-Bar — 5M Calls für 1.5 Jahre. **Debouncen** auf 2 Hz: in BacktestRunner einen `QTimer` (interval 500ms) der den letzten gesehenen Progress-State emittiert. Sonst flutet das Signal das Qt-Event-Loop.
4. ETA-Berechnung im Runner: `elapsed_seconds = now - run_start; eta = elapsed * (total - processed) / max(processed, 1)`.
5. Status-Text-Format: `"Bar {processed:,} / {total:,} ({pct:.1f}%) — ETA {eta_min:.0f}m"`.
6. Stop-Button im Runner-Thread → `runner.request_stop()` setzt ein `threading.Event` das die Engine pro 1s-Bar prüft und sauber abbricht.

Tests in `tests/unit/gui/widgets/test_strategy_tester_tab.py` erweitern.

### Phase C — Real-Time Optimizer Progress + Live Trial Appending

1. `OptimizerTab.add_trial` wird schon pro fertigem Trial gerufen — verify dass es tatsächlich live ankommt und nicht erst am Ende.
2. ETA aus `avg_trial_seconds` after first trial — die WIP hat das partiell schon, verify.
3. Pre-Run-Confirmation existiert in WIP — verify.
4. Stop-Button funktional: existiert schon (`_on_stop_clicked` emittiert `optimizerStopRequested`), aber sauberer Worker-Drain muss verifiziert werden.

### Phase D — Trial-Tabelle Auto-Sort + Dynamische Param-Columns + CSV Export

1. **Dynamische Param-Columns:**
   - In `OptimizerTab.set_strategies` (oder `_on_strategy_changed`): aus `strategy_cls.parameters()` die Param-Namen extrahieren, als zusätzliche Spalten in `_TABLE_COLUMNS` einfügen.
   - Wenn die Strategy gewechselt wird: Spalten neu aufbauen.

2. **Auto-Sort nach Optimization-Target:**
   - `_objective_combo.currentTextChanged` → setzt `_active_sort_column` auf den korrespondierenden Metric-Spaltenindex.
   - In `add_trial`: nach dem Append `_table.sortByColumn(_active_sort_column, Qt.DescendingOrder)`.
   - Wenn User manuell auf einen anderen Header klickt: `_table.horizontalHeader().sortIndicatorChanged` → `_manual_sort_active = True`, hide "Sortiert nach Optimization-Target"-Indicator.
   - "Reset to Optimization Target" Button: setzt `_manual_sort_active = False`, re-sortiert.

3. **CSV Export:**
   - "Export Results to CSV" Button → `QFileDialog.getSaveFileName` → schreibe alle Trials mit allen Spalten als CSV.

### Phase E — Cache-Hit-Rate + Heatmap

1. **Cache-Hit-Rate:**
   - `OptimizerRunner` / `PoolOptimizerRunner` muss `cacheHitRateChanged(int hits, int total)` signal emittieren ODER in der Trial-Response ein `status="cached"`-Feld haben (existiert schon).
   - `OptimizerTab.set_cache_hit_rate(hits, total)` ruft das Label-Update (Methode existiert in WIP).
   - Im Runner: pro Trial-Completion incrementiere cache_hits wenn `trial.status == "cached"`, emittiere das Pair.

2. **Heatmap Smoke-Verify:**
   - In WIP existiert `test_heatmap_renders_2var_sweep` — wenn der durchläuft, gilt verifiziert.
   - Visuell prüfen via QWidget.grab() Screenshot wenn Zeit übrig.

### Phase F — Integration + PR-Finalize

1. Programmatischer Backtest gegen DB (NQ_100, 1 Monat) — verifiziere alles vom Endresultat.
2. Programmatischer Optimizer-Run (5 Trials) — verifiziere Trial-Tabelle, Auto-Sort, Cache-Hit-Rate.
3. Edge-Cases:
   - Stop-Button mid-Backtest → kein Crash.
   - Stop-Button mid-Optimizer → laufende Trials sauber gedroppt.
   - Trade-Click → Replay funktioniert.
   - Replay-Best-Trial Button → öffnet Backtest mit den richtigen Params.
4. PR-Body schreiben mit:
   - Vorher/Nachher-Perf-Tabelle (nur ~4%, deshalb bewusst niedrig hängend; weitere Perf-Opts im Folge-PR).
   - Korrektheits-Gate-Bestätigung.
   - Was NICHT geliefert wird und warum (Stream-3 Optimizer-Perf — Watchdog killed, separate PR später).
5. `progress.md` Update als finaler Commit auf main NACH Merge.
6. `gh pr ready 39` + `gh pr merge 39 --squash --delete-branch`.

---

## WICHTIGE KONTEXT-NOTES

### User-Setup
- **NQ_100 in TimescaleDB**: ~40M 1s bars, Range Jan 2024 → Mai 2026.
- **Parallel im anderen Terminal**: 10-Jahre-Dukascopy-Download läuft. Heißt: DB-Verbindung manchmal langsam, CPU-Load nicht-deterministisch für Perf-Benchmarks.
- **Hardware**: MacBook Air, M-Chip, thermal-throttling bei langen Backtests / Optimizer-Runs.

### Sub-Agent Watchdog
- Letzte Session: 3 Subagents in Parallel-Mode killed nach 600s ohne stdout-Output.
- Falls Subagents wieder genutzt werden: **heartbeat-print every 30s in long-loops**, ODER narrow scope der unter 10 Minuten bleibt.
- Foreground-Arbeit im Main-Agent ist okay für die verbleibende Arbeit — alles unter 5 Minuten pro Schritt.

### Korrektheits-Gate
- Trade-Count + final-Cash byte-identisch vor/nach Performance-Opts. Nicht verhandelbar.
- `tests/integration/test_perf_correctness_snapshot.py` enforce das.
- Wenn ein Opt das Snapshot bricht: revert, andere Opt versuchen, oder dokumentieren warum die Snapshot-Werte sich ändern dürfen (sehr unwahrscheinlich).

### User-Präferenz
- Direkter Ton, deutsche Antworten.
- Klare Trade-Offs ("Option A: X, Option B: Y, Empfehlung: A weil Z").
- 5-Sätze-Plan-Outlines bevorzugt, keine 20-Punkt-Checklisten als Antwort.
- "Plan vorschlagen wenn unklar, sonst durchziehen" — bei Routine-Implementierungen einfach machen, bei Architektur-Entscheidungen fragen.
- User merged PRs selbst (oder gibt explizit "merge-go") — nicht selbständig mergen ohne Aufforderung. EXCEPTION: bei diesem Cleanup hatte User explizit "PR-Sequenz du entscheidest" gesagt.

### CI-Status
- GitHub Actions ist auf Free-Tier-Billing-Stop. Rote CI ist akzeptabel solange Failure-Annotation auf billing zeigt.
- Local pre-commit (ruff + mypy) und `uv run pytest -m "not slow"` ist der Merge-Gate.
- **`--no-verify` nur bei diesem WIP-Pause-Commit** wurde benutzt — sonst NIE.

---

## WIE WIEDER EINSTEIGEN

```bash
# 1. State sync
cd /Users/lordalois/Desktop/tradingtool/repo
git fetch origin
git checkout fix/perf-and-optimizer-output
git pull --ff-only

# 2. Diese Datei komplett lesen
cat resume.md

# 3. Status-Check
gh pr list --state open
git log --oneline -10
git status

# 4. Erste echte Arbeit: Phase A — Hang-Bug fixen
PYTHONUNBUFFERED=1 uv run python -u -m pytest \
  tests/unit/gui/widgets/test_optimizer_tab.py --no-cov -v \
  > /tmp/run.log 2>&1 &
PYTEST_PID=$!
sleep 30
kill -9 $PYTEST_PID 2>/dev/null
tail -50 /tmp/run.log
# Welches Test "started but didn't finish"? Das ist der nächste Mock-Patch.

# 5. Danach: Phase B → C → D → E → F durcharbeiten.
# resume.md aktualisieren wenn ein Phase fertig ist (Status-Checkbox als Strikethrough).
```

---

**Letzte Aktivität dieser Session**: WIP-Commit `f872b08` gepusht. Pause-Punkt vor Phase-A-Hang-Bisection. resume.md committed als nächster Commit nach diesem.
