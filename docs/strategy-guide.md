# Strategy Authoring Guide

Komplette Anleitung wie du Trading-Strategien für TradeView schreibst.

## Inhalt

1. [Quickstart](#quickstart)
2. [Strategy-Klasse](#strategy-klasse)
3. [StrategyContext API](#strategycontext-api)
4. [Parameter](#parameter)
5. [Indikatoren](#indikatoren)
6. [Order-Typen](#order-typen)
7. [Position-Management](#position-management)
8. [State & Persistenz](#state--persistenz)
9. [Custom Indikatoren](#custom-indikatoren)
10. [Regime Detectors](#regime-detectors)
11. [Strategy Switcher](#strategy-switcher)
12. [Testen](#testen)
13. [Backtest, Live, Replay](#backtest-live-replay)
14. [Optimierung](#optimierung)
15. [Häufige Fehler](#häufige-fehler)

---

## Quickstart

Strategien leben in `src/tradeview/strategies/` (eigenes Verzeichnis,
nicht im Core-Package `tradeview.strategy`).

Minimalbeispiel — eine SMA-Crossover-Strategie:

```python
# src/tradeview/strategies/sma_crossover.py
from tradeview.strategy import Strategy, StrategyContext
from tradeview.optimization.params import IntParam


class SmaCrossover(Strategy):
    """Buy wenn fast SMA über slow SMA, sell umgekehrt."""

    # Parameter (optimizable)
    fast = IntParam(default=10, low=5, high=50, step=1)
    slow = IntParam(default=30, low=20, high=200, step=5)

    # Pflicht: welche Timeframes brauche ich?
    timeframes = ("5m",)

    def on_bar(self, ctx: StrategyContext) -> None:
        sma_fast = ctx.indicator("sma", period=self.fast).value
        sma_slow = ctx.indicator("sma", period=self.slow).value

        if sma_fast > sma_slow and ctx.position().qty == 0:
            ctx.buy(qty=1)
        elif sma_fast < sma_slow and ctx.position().qty > 0:
            ctx.close_position()
```

Das war's. Diese Strategie läuft im Backtest und live ohne Änderung.

---

## Strategy-Klasse

### Pflicht-Attribute

```python
class MyStrategy(Strategy):
    timeframes = ("1m", "5m")    # welche Bars du beim on_bar bekommst
    name = "MyStrategy"          # default = Class-Name
    version = "1.0.0"            # bei Logik-Änderungen hochzählen
```

`version` ist **wichtig** für das Result-Caching im Optimizer. Wenn du deine
Logik änderst, aber die Version vergisst hochzuzählen, kriegst du gecachte
alte Resultate. Convention: SemVer.

### Lifecycle-Methoden

```python
class MyStrategy(Strategy):
    # Class-level metadata
    version = "0.1.0"
    timeframes = (Timeframe.M5,)
    uses_bar_updates: bool = False   # opt-in (Phase 5c)

    def on_start(self, ctx: StrategyContext) -> None:
        """Einmal vor dem ersten Bar/Tick. Initial State setzen."""
        self.entry_price: float | None = None

    def on_bar(self, ctx: StrategyContext, bar: Bar, timeframe: str) -> None:
        """Bei jedem abgeschlossenen Bar eines abonnierten Timeframes."""

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        """Bei jedem 1s-Update der aktuellen Bar (nur wenn uses_bar_updates=True).

        forming_bar.open ist fix, forming_bar.high/low/close entwickeln sich live.
        is_closed=True signalisiert: das ist der letzte Aufruf für diese Bar,
        gleich kommt on_bar(closed_bar). Default: no-op.
        """

    def on_tick(self, ctx: StrategyContext, tick: Tick) -> None:
        """Optional. Bei jedem 1s-Tick. Nur überschreiben wenn du's brauchst."""

    def on_fill(self, ctx: StrategyContext, fill: Fill) -> None:
        """Optional. Wenn eine deiner Orders gefüllt wurde."""

    def on_stop(self, ctx: StrategyContext) -> None:
        """Einmal am Ende. Cleanup, finale Logs."""
```

`on_bar` und `on_tick` sind die Hauptarbeit. `on_bar` wird **nur für
abgeschlossene Bars** aufgerufen — die laufende, sich noch aufbauende Bar
gibt's via `ctx.current_bar()`. `on_bar_update` ist der dritte Hook
zwischen den beiden (Phase 5c, opt-in via `uses_bar_updates = True`).

### Wann on_bar vs on_bar_update vs on_tick?

| Anwendungsfall | Verwende |
|---|---|
| Klassische Bar-basierte Strategie | `on_bar` |
| Breakout-Confirmation während der Bar | `on_bar_update` |
| Trailing-SL-Adjustments mitten in der Bar | `on_bar_update` |
| Order bei Stop-Level innerhalb der Bar | `on_tick` (oder Limit/Stop-Order, siehe unten) |
| Scalping mit Tick-Daten | `on_tick` |
| Reaktion auf Volumen-Spikes | `on_tick` |

**Performance-Hinweis:** `on_tick` wird ~60× häufiger aufgerufen als `on_bar(1m)`.
`on_bar_update` läuft 60× häufiger als `on_bar(1m)` aber 1× pro 1s-Bar — nicht
60× pro Tick wenn die Quelle Sub-Sekunden-Ticks liefert. Nicht überschreiben
wenn nicht nötig.

### Intra-Bar vs Close-Based Strategies

Phase 5c führt `on_bar_update` als optionalen intra-bar Hook ein. Wer ihn
braucht, opt-in via `uses_bar_updates: ClassVar[bool] = True`. Default
bleibt close-based — bestehende Strategien aus Phase 2/3/5 sind unverändert.

**Wann close-based (`on_bar` allein) ausreicht:**

* Klassische Signal-Generierung aus geschlossener Bar (SMA-Crossover,
  RSI-Threshold, Breakout-Confirmation am Bar-Close).
* Wenn die Strategie nicht reagiert auf Bewegungen INNERHALB der Bar,
  sondern auf das fertige OHLC-Bild.
* Wenn du Optimierung mit hohen Trial-Zahlen planst und jede 1s-Iteration
  Latenz sparen willst.

```python
# Close-based: signaler nur am Bar-Close
class SmaCrossoverClose(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)
    fast = IntParam(default=10, low=2, high=50, step=1)
    slow = IntParam(default=30, low=5, high=200, step=1)
    # uses_bar_updates bleibt Default False -- on_bar_update wird nie aufgerufen

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        fast = ctx.indicator("sma", period=self.fast).value
        slow = ctx.indicator("sma", period=self.slow).value
        if fast is None or slow is None:
            return
        pos = ctx.position()
        if fast > slow and pos.qty <= 0:
            ctx.buy(1)
        elif fast < slow and pos.qty >= 0:
            ctx.sell(1)
```

**Wann intra-bar (`on_bar_update`) sinnvoll ist:**

* Breakout-Confirmation muss FRÜH triggern — sobald ein Range-High
  innerhalb der Bar gebrochen wird, nicht erst beim Close.
* Trailing-SL muss sich live mit dem Höhepunkt der Bar bewegen, nicht
  erst nach Close (Live-Trading-Realismus).
* Volume-/Volatility-Spike-Reaktionen mitten in der Bar.

```python
# Intra-bar: triggert sobald Range-High live gebrochen wird
class BreakoutIntraBar(Strategy):
    version = "0.1.0"
    timeframes = (Timeframe.M5,)
    uses_bar_updates: bool = True   # OPT-IN
    lookback = IntParam(default=20, low=5, high=100, step=1)

    def on_bar(self, ctx: StrategyContext, bar: Bar) -> None:
        # Beim Close: berechne das neue Range-High für die naechste Bar.
        # State wird unten von on_bar_update gelesen.
        highs = ctx.history(Timeframe.M5).tail(self.lookback)["high"]
        self.range_high = float(highs.max())

    def on_bar_update(self, ctx: StrategyContext, forming_bar: Bar, is_closed: bool) -> None:
        if not hasattr(self, "range_high"):
            return
        pos = ctx.position()
        # Breakout-Confirmation MITTEN in der Bar -- klassisch waere das
        # erst beim Close erkennbar, hier triggert es in der Sekunde
        # in der der High zum ersten Mal ueberschritten wird.
        if forming_bar.high > self.range_high and pos.qty <= 0:
            ctx.buy(1)
            self.range_high = forming_bar.high  # avoid re-trigger
```

**Look-ahead-Schutz (engine-enforced):** `forming_bar.close` ist der letzte
abgeschlossene 1s-Tick zur Callback-Zeit, niemals die Zukunft. Du kannst
also nicht "ein bisschen zu früh" auf einen zukünftigen Wert reagieren —
die Engine garantiert die Reihenfolge per Property-Test.

**Wann NICHT auf intra-bar umstellen, obwohl es reizvoll klingt:**

* Wenn dein Signal stabil sein soll. `on_bar_update` feuert 60× während
  einer M1-Bar; ein flüchtiger Spike triggert die Strategie genauso wie
  ein stabiler Move. Das macht dein Backtest empfindlich auf Tick-Rauschen
  in einer Weise, die du in der Live-Realität nicht reproduzieren kannst.
* Bei Optimizer-Sweeps mit 500+ Trials: `on_bar_update` verdoppelt die
  pro-Bar-Latenz im worst case. Profile vor dem opt-in.

---

## StrategyContext API

Der Context kapselt alles was deine Strategie über die Außenwelt weiß. Im
Backtest und Live gleiches Interface.

```python
class StrategyContext:
    # ── Zeit ────────────────────────────────────────────────
    def now(self) -> datetime: ...           # aktueller Zeitstempel (UTC)

    # ── Bars / History ──────────────────────────────────────
    def current_bar(self, timeframe: str) -> Bar:
        """Aktuelle, sich noch aufbauende Bar."""

    def last_bar(self, timeframe: str, n: int = 0) -> Bar:
        """Letzte abgeschlossene Bar. n=0 = letzte, n=1 = vorletzte, ..."""

    def history(self, timeframe: str, n: int) -> pl.DataFrame:
        """Die letzten n abgeschlossenen Bars als Polars DataFrame."""

    # ── Indikatoren ─────────────────────────────────────────
    def indicator(self, name: str, **params) -> Indicator:
        """Eingebauten Indikator (sma, ema, rsi, ...) holen.
        Wird gecacht — gleiche Params = gleiches Objekt."""

    # ── Orders ──────────────────────────────────────────────
    def buy(
        self,
        qty: int,
        order_type: OrderType = OrderType.MARKET,
        price: float | None = None,    # für Limit/Stop
        stop_loss: float | None = None,
        take_profit: float | None = None,
        tag: str | None = None,         # zur Wiedererkennung
    ) -> Order: ...

    def sell(self, qty: int, ...) -> Order: ...

    def close_position(self) -> Order | None:
        """Flacht die aktuelle Position via Market-Order."""

    def cancel(self, order: Order) -> None: ...
    def cancel_all(self) -> None: ...

    # ── Position & Account ──────────────────────────────────
    def position(self) -> Position:
        """Aktuelle Position. qty > 0 long, qty < 0 short, qty = 0 flat."""

    def open_orders(self) -> list[Order]: ...

    def equity(self) -> float:
        """Account-Equity (Cash + Open-PnL)."""

    def cash(self) -> float: ...

    # ── Symbol-Info ─────────────────────────────────────────
    def symbol(self) -> SymbolInfo:
        """Tick-Size, Multiplier, etc."""

    # ── Logging ─────────────────────────────────────────────
    def log(self, message: str, **fields) -> None:
        """Strukturiertes Log, taucht im Backtest-Replay auf."""

    # ── State ───────────────────────────────────────────────
    def state(self) -> dict:
        """Persistenter State (überlebt Restart, siehe unten)."""
```

### Wichtige Regeln

- **`ctx` ist die einzige Außenwelt.** Deine Strategie redet nie direkt mit
  DB, Broker oder API. Wenn dir was fehlt was du brauchst → in `ctx` ergänzen,
  nicht außen rum.
- **Keine I/O in `on_bar`/`on_tick`.** Kein `requests.get()`, kein
  `open("file")`, kein `print()`. Verwende `ctx.log()`.
- **Kein `time.sleep()`.** Im Backtest ist das katastrophal.
- **Kein Threading.** Strategien sind single-threaded by design.

---

## Parameter

Parameter werden als Class-Level-Attribute deklariert. Sie sind:

- Default-Werte für normalen Backtest-Run
- Optimizer-Suchräume (low/high/step)
- Persistiert mit jedem Backtest-Result

```python
from tradeview.optimization.params import IntParam, FloatParam, CategoricalParam

class MyStrategy(Strategy):
    # Integer in Range
    period = IntParam(default=14, low=2, high=100, step=1)

    # Float, optional log-skaliert
    threshold = FloatParam(default=0.5, low=0.0, high=1.0, step=0.01)
    learning_rate = FloatParam(default=0.001, low=1e-5, high=1.0, log=True)

    # Diskrete Optionen
    side = CategoricalParam(default="long_only", choices=["long_only", "short_only", "both"])
    use_atr_stop = CategoricalParam(default=True, choices=[True, False])
```

Zugriff im Code: ganz normal `self.period`, `self.threshold`, etc.

### Berechnete / abgeleitete Werte

```python
class MyStrategy(Strategy):
    base_period = IntParam(default=14, low=5, high=30)

    def on_start(self, ctx):
        # Abgeleitete Werte hier berechnen, nicht in jedem on_bar
        self.long_period = self.base_period * 3
```

---

## Indikatoren

### Eingebaute Indikatoren

Built-ins (Phase 3): `sma`, `ema`, `wma`, `rsi`, `macd`, `bollinger`, `atr`,
`stochastic`, `adx`, `cci`, `vwap`, `obv`.

```python
def on_bar(self, ctx):
    # Single-value Indikatoren
    rsi = ctx.indicator("rsi", period=14).value

    # Multi-value Indikatoren
    macd = ctx.indicator("macd", fast=12, slow=26, signal=9)
    if macd.line > macd.signal_line:
        ...

    # Historische Werte
    rsi_5_ago = ctx.indicator("rsi", period=14).value_at(-5)
```

Indikatoren sind **inkrementell**: sie speichern intern den Zustand und
aktualisieren sich nur mit dem neuesten Datenpunkt. Du musst nicht jedes Mal
die ganze History neu rechnen.

### Indikatoren auf anderen Timeframes

```python
def on_bar(self, ctx):
    # SMA auf 5m, auch wenn Strategie auf 1m läuft
    sma_5m = ctx.indicator("sma", period=20, timeframe="5m").value
```

---

## Order-Typen

```python
from tradeview.broker import OrderType

# Market — sofortige Ausführung zum nächsten Preis
ctx.buy(qty=1, order_type=OrderType.MARKET)

# Limit — nur ausführen wenn Preis erreicht oder besser
ctx.buy(qty=1, order_type=OrderType.LIMIT, price=99.50)

# Stop — wird Market-Order wenn Stop-Preis getriggert
ctx.buy(qty=1, order_type=OrderType.STOP, price=101.00)

# Stop-Limit — wird Limit-Order wenn Stop-Preis getriggert
ctx.buy(qty=1, order_type=OrderType.STOP_LIMIT, price=101.00, limit_price=101.05)
```

### Bracket-Orders (SL + TP gleichzeitig)

```python
ctx.buy(
    qty=1,
    stop_loss=99.00,      # absoluter Preis
    take_profit=102.00,
)

# Oder via Distance:
ctx.buy(
    qty=1,
    stop_loss_ticks=20,    # 20 Ticks unter Entry
    take_profit_ticks=40,
)
```

Im Backtest werden Stop/Limit-Orders **gegen die 1s-OHLC-Daten** geprüft —
nicht gegen die Bar deiner Strategie. Das ist exakter als die meisten
Backtester. Wenn Stop und Target in derselben Bar liegen, gewinnt der, der
zeitlich zuerst erreicht wird.

---

## Position-Management

```python
pos = ctx.position()

pos.qty          # int, signed. +5 = long 5, -3 = short 3, 0 = flat
pos.avg_price    # durchschnittlicher Entry-Preis
pos.unrealized_pnl
pos.realized_pnl

# Komfort-Properties
pos.is_long
pos.is_short
pos.is_flat
```

### Position vergrößern / verkleinern

```python
# Pyramiding (Position vergrößern)
if pos.is_long and signal_stronger():
    ctx.buy(qty=1)   # erhöht die Position

# Teil-Schließen
if pos.qty > 1 and partial_exit_signal():
    ctx.sell(qty=1)  # reduziert long Position um 1
```

### Position umdrehen

```python
def reverse_to_short(ctx):
    pos = ctx.position()
    if pos.is_long:
        # qty schließen + zusätzlich short gehen
        ctx.sell(qty=pos.qty + 1)
```

---

## State & Persistenz

Für Werte die zwischen Bars überleben müssen, aber **kein** Param sind:

```python
class MyStrategy(Strategy):
    def on_start(self, ctx):
        # State auf der Instanz initialisieren (im Backtest okay)
        self.bars_since_entry = 0
        self.peak_pnl = 0.0

    def on_bar(self, ctx):
        if ctx.position().is_flat:
            self.bars_since_entry = 0
        else:
            self.bars_since_entry += 1
```

### Persistenter State (überlebt Restart, nur live relevant)

```python
def on_bar(self, ctx):
    state = ctx.state()           # dict, persistiert in DB
    last_signal_time = state.get("last_signal_time")
    if some_condition:
        state["last_signal_time"] = ctx.now()
```

Nur primitive JSON-serialisierbare Werte. Wird nach jedem `on_bar` committed.

---

## Custom Indikatoren

Eigene Indikatoren in `src/tradeview/strategies/indicators/`:

```python
# src/tradeview/strategies/indicators/my_oscillator.py
from tradeview.indicators import Indicator
import numpy as np

class MyOscillator(Indicator):
    """Eigener Oszillator: normalisierte Z-Score-Distanz zum SMA."""

    def __init__(self, period: int = 20):
        super().__init__()
        self.period = period
        self._buffer: list[float] = []

    def update(self, bar) -> None:
        """Wird bei jedem neuen Bar aufgerufen."""
        self._buffer.append(bar.close)
        if len(self._buffer) > self.period:
            self._buffer.pop(0)

        if len(self._buffer) < self.period:
            self._value = None
            return

        mean = np.mean(self._buffer)
        std = np.std(self._buffer)
        self._value = (bar.close - mean) / std if std > 0 else 0.0
```

Nutzung:

```python
from tradeview.strategies.indicators.my_oscillator import MyOscillator

class MyStrategy(Strategy):
    def on_start(self, ctx):
        self.osc = MyOscillator(period=20)

    def on_bar(self, ctx):
        self.osc.update(ctx.last_bar("5m"))
        if self.osc.value > 2.0:
            ctx.sell(qty=1)
```

### Performance-Hinweis

Numba-jit für inner loops bei selbstgeschriebenen Indikatoren:

```python
from numba import njit

@njit(cache=True)
def _rolling_zscore(values: np.ndarray, period: int) -> float:
    window = values[-period:]
    return (window[-1] - window.mean()) / window.std()
```

---

## Regime Detectors

Regime-Detection ist ein **eigenes Konzept**, kein Bestandteil einer
Strategie. Detektoren leben in `src/tradeview/strategies/regimes/`.

**Wichtig: jeder Detector definiert sein eigenes Regime-Vokabular.** Es gibt
keine globalen Regime-Labels. Was Sinn macht hängt davon ab, was der Detector
misst:

| Detector | Vokabular | Misst |
|---|---|---|
| `AdxRegimeDetector` | TREND_UP, TREND_DOWN, RANGE | Trendstärke + Richtung |
| `VolatilityRegimeDetector` | LOW_VOL, MID_VOL, HIGH_VOL | Volatilitäts-Niveau |
| `BreakoutRegimeDetector` | BREAKOUT_UP, BREAKOUT_DOWN, REVERSAL, CONSOLIDATION | Bewegungs-Charakter |
| `SessionRegimeDetector` | ASIA, LONDON, NY, OVERNIGHT | Tageszeit |
| `BullBearRegimeDetector` | BULL, BEAR | grobe Marktrichtung |

Das gibt dir Freiheit beim Design — wenn dein Detector etwas Neues misst,
gibst du den Regimes Namen die zu deinem Modell passen, nicht zu irgendeinem
generischen Schema. Die GUI nutzt das Vokabular eines Detectors um die
Assignment-Tabelle in Configurations dynamisch zu bauen — siehe
[`configurations.md`](./configurations.md).

### Interface

```python
from enum import Enum
from tradeview.strategy import RegimeDetector

class TrendRegime(Enum):
    TREND_UP = "trend_up"
    TREND_DOWN = "trend_down"
    RANGE = "range"


class AdxRegimeDetector(RegimeDetector):
    """ADX-basierte Trend/Range-Erkennung."""

    threshold = FloatParam(default=25.0, low=15.0, high=40.0)
    period = IntParam(default=14, low=7, high=30)

    timeframes = ("15m",)

    def classify(self, ctx: StrategyContext) -> TrendRegime:
        adx = ctx.indicator("adx", period=self.period).value
        plus_di = ctx.indicator("adx", period=self.period).plus_di
        minus_di = ctx.indicator("adx", period=self.period).minus_di

        if adx < self.threshold:
            return TrendRegime.RANGE
        return TrendRegime.TREND_UP if plus_di > minus_di else TrendRegime.TREND_DOWN
```

### Warum als separates Konzept?

- Du kannst den Detector isoliert backtesten: "wie oft erkennt er korrekt
  Trends?" via Vergleich mit manueller Annotation
- Mehrere Strategien können denselben Detector nutzen
- Du kannst Detector und Strategien **separat optimieren** — viel kleinere
  Suchräume als wenn alles zusammen ein einziger Optimization-Run wäre

### Verfügbare Detector-Typen (geplant)

**Hardcoded (Phase 5d):**
- `AdxRegimeDetector` — Trend vs. Range
- `VolatilityRegimeDetector` — ATR-Quantile (low/mid/high vol)
- `HurstRegimeDetector` — Hurst-Exponent für Trend vs. Mean-Reverting
- `SessionRegimeDetector` — basiert auf Tageszeit (Asia/London/NY)

**ML-basiert (Phase 5e, siehe `ml-subsystem.md`):**
- `MLRegimeDetector` mit HMM — unsupervised Regime-Discovery
- `MLRegimeDetector` mit sklearn/XGBoost — supervised Klassifikation auf gelabelten Regimes
- `MLRegimeDetector` mit PyTorch — Sequence-Modelle (LSTM, Transformer)
- `MLRegimeDetector` mit river — Online-Learning, adaptiert sich live

Alle ML-Detektoren implementieren dasselbe `RegimeDetector`-Interface — der
StrategySwitcher sieht keinen Unterschied zu hardcoded Detektoren.

---

## Strategy Switcher

Der `StrategySwitcher` ist eine **Meta-Strategie** die ein `RegimeDetector` +
n Sub-Strategien hält. Selbst implementiert er das `Strategy`-Interface —
nach außen ist's also eine ganz normale Strategie.

```python
from tradeview.strategy import StrategySwitcher

# Sub-Strategien individuell konfigurieren
trend_strat = TrendFollowing(fast=10, slow=30)
range_strat = MeanReversion(rsi_period=14)

# Detector
detector = AdxRegimeDetector(threshold=25.0, period=14)

# Switcher zusammenbauen
switcher = StrategySwitcher(
    detector=detector,
    strategies={
        TrendRegime.TREND_UP: trend_strat,
        TrendRegime.TREND_DOWN: trend_strat,    # gleiche Strat, beide Richtungen
        TrendRegime.RANGE: range_strat,
    },
    on_regime_change="close_position",   # "close_position" | "hold" | "reverse"
)
```

### Regime-Change-Verhalten

Wenn das Regime wechselt während eine Position offen ist:

- `"close_position"` — flach machen, dann neue Strat übernimmt
- `"hold"` — alte Position halten (neue Trades nur von neuer Strat)
- `"reverse"` — falls neue Strat gegenteiliges Signal hat, sofort umdrehen

### Hierarchische Optimierung

Empfohlener Workflow:

1. **Erst Sub-Strategien einzeln optimieren** — auf passenden Daten-Slices
   (Trend-Strat auf Trend-Phasen, etc.)
2. **Dann den Detector tunen** — getrennt validieren ob er die Regimes
   korrekt klassifiziert
3. **Zuletzt den Switcher** — meist nur das `on_regime_change`-Verhalten
   ist zu optimieren

Das spart Größenordnungen an Optimizer-Aufwand vs. "alles in einem
20-dimensionalen Suchraum".

---

## Testen

### Unit-Tests für Strategy-Logik

```python
# tests/strategies/test_sma_crossover.py
from tradeview.testing import StrategyHarness
from tradeview.strategies.sma_crossover import SmaCrossover
import polars as pl

def test_buys_on_cross_up():
    # Synthetic data: SMA fast crosses above slow
    bars = pl.DataFrame({...})
    harness = StrategyHarness(SmaCrossover(fast=3, slow=10), bars)
    result = harness.run()

    assert result.n_trades == 1
    assert result.trades[0].side == "buy"
```

`StrategyHarness` ist ein leichtgewichtiger Backtest-Wrapper für Tests —
keine DB, kein Broker, nur Bars rein → Trades raus.

### Snapshot-Tests

Für komplexere Strategien: ein bekannter Datensatz + bekannte Params soll
immer dasselbe Resultat liefern. Wenn sich was ändert, weißt du dass dein
letzter Refactor das Verhalten verändert hat.

```python
def test_snapshot(snapshot):
    result = run_backtest(MyStrategy, params={...}, data=fixed_data)
    assert result.to_dict() == snapshot
```

---

## Backtest, Live, Replay

Deine Strategie kennt diese Modi nicht, der Context kapselt sie.

| Modus | Context | Daten | Orders |
|---|---|---|---|
| Backtest | `BacktestContext` | DB-historisch | Simuliert |
| Replay | (kein neuer Run, nur Event-Log abspielen) | — | — |
| Paper | `LiveContext` | Live-Stream | Simuliert (`SimulatedBroker`) |
| Live | `LiveContext` | Live-Stream | Real (`ProjectXBroker`) |

Wechsel zwischen Backtest und Live: einfach den Modus in der GUI/CLI ändern.
Strategie-Code ändert sich nicht.

---

## Optimierung

Sobald deine Strategy `IntParam`/`FloatParam`/`CategoricalParam` deklariert
hat, ist sie auto-optimierbar:

```python
# Via Python
from tradeview.optimization import BayesianOptimizer, SharpeRatio

optimizer = BayesianOptimizer(
    strategy_cls=MyStrategy,
    data=data_view,
    objective=SharpeRatio(),
    n_trials=200,
    n_workers=4,
)
result = optimizer.run()
print(result.best_params, result.best_value)
```

Oder im GUI: Optimizer-Fenster → Strategy auswählen → Run.

Für Robustness-Validierung danach Walk-Forward oder Monte Carlo Simulationen
laufen lassen — siehe `optimization-and-analysis.md`.

---

## Häufige Fehler

### Look-Ahead-Bias

❌ `ctx.current_bar(...).close` als Entscheidungsgrundlage benutzen.
Die aktuelle Bar ist noch nicht abgeschlossen — du würdest in echtzeit den
finalen Close-Wert nicht kennen.

✅ Verwende `ctx.last_bar(...)` für abgeschlossene Bars.

### Indikator-Reset vergessen

❌ Indikator-Instance manuell ohne `ctx.indicator()` erzeugen und über
Backtest-Runs hinweg wiederverwenden — der State bleibt verschmutzt.

✅ Immer `ctx.indicator(...)` verwenden, der Context managt den Lifecycle.

### Float-Vergleiche

❌ `if price == support_level:`

✅ `if abs(price - support_level) < tick_size:`

### qty als Float

❌ `ctx.buy(qty=0.5)` — Futures handelt man in ganzen Kontrakten.

✅ `qty` ist immer `int`. Für Forex/CFD: in `SymbolInfo.qty_step` definieren
und dort Float erlauben.

### Order-Spam

❌ In jedem `on_bar` einen neuen Order-Cancel + neuen Order platzieren.
Im Backtest okay, live wirst du gerate-limited.

✅ Prüfen ob die Order noch existiert / aktuell ist, bevor du sie ersetzt.

### State auf Class-Level

❌ `class MyStrategy: counter = 0` und dann `MyStrategy.counter += 1` —
Class-Variable wird zwischen Instanzen geteilt.

✅ Instance-State in `on_start` initialisieren: `self.counter = 0`.

### Logging vs. Print

❌ `print("hello")` — taucht im GUI-Log nicht auf, ruiniert Performance.

✅ `ctx.log("hello", level=...)` — strukturiert, im Replay sichtbar.

---

## Vollständiges Beispiel: ATR-basierter Trend-Follower mit Bracket

```python
# src/tradeview/strategies/atr_trend.py
from tradeview.strategy import Strategy, StrategyContext
from tradeview.optimization.params import IntParam, FloatParam, CategoricalParam
from tradeview.broker import OrderType


class AtrTrend(Strategy):
    """
    Long bei Breakout über N-Bar-High mit ATR-Filter und Bracket-Exit.
    """
    name = "AtrTrend"
    version = "1.0.0"
    timeframes = ("5m",)

    # Parameter
    breakout_period = IntParam(default=20, low=10, high=50, step=2)
    atr_period = IntParam(default=14, low=7, high=30)
    atr_filter = FloatParam(default=1.0, low=0.5, high=3.0, step=0.1)
    stop_atr_mult = FloatParam(default=2.0, low=1.0, high=4.0, step=0.25)
    target_atr_mult = FloatParam(default=3.0, low=1.5, high=6.0, step=0.25)
    direction = CategoricalParam(default="both", choices=["long_only", "both"])

    def on_start(self, ctx: StrategyContext) -> None:
        self.last_atr: float | None = None

    def on_bar(self, ctx: StrategyContext, bar, timeframe: str) -> None:
        if timeframe != "5m":
            return
        if not ctx.position().is_flat:
            return  # Bracket macht den Exit

        hist = ctx.history("5m", n=self.breakout_period + 1)
        if len(hist) < self.breakout_period + 1:
            return

        atr = ctx.indicator("atr", period=self.atr_period).value
        if atr is None:
            return

        # Volatility-Filter: nur wenn ATR groß genug
        avg_atr = ctx.indicator("sma", period=50, on=f"atr_{self.atr_period}").value
        if avg_atr is None or atr < avg_atr * self.atr_filter:
            return

        recent_high = hist["high"][:-1].max()
        recent_low = hist["low"][:-1].min()
        last_close = ctx.last_bar("5m").close

        tick = ctx.symbol().tick_size

        if last_close > recent_high:
            ctx.buy(
                qty=1,
                stop_loss=last_close - atr * self.stop_atr_mult,
                take_profit=last_close + atr * self.target_atr_mult,
                tag="breakout_long",
            )
            ctx.log("entry_long", close=last_close, atr=atr)
        elif last_close < recent_low and self.direction == "both":
            ctx.sell(
                qty=1,
                stop_loss=last_close + atr * self.stop_atr_mult,
                take_profit=last_close - atr * self.target_atr_mult,
                tag="breakout_short",
            )
            ctx.log("entry_short", close=last_close, atr=atr)
```

---

## Weitere Ressourcen

- [`docs/architecture.md`](./architecture.md) — Gesamt-Architektur
- [`docs/optimization-and-analysis.md`](./optimization-and-analysis.md) — Optimizer + Robustness-Analyse
- [`docs/ml-subsystem.md`](./ml-subsystem.md) — ML-Modelle für Regime/Strategy (HMM, sklearn, PyTorch, river)
- [`docs/roadmap.md`](./roadmap.md) — was wann gebaut wird
- `src/tradeview/strategies/` — Beispiel-Strategien zum Lernen
