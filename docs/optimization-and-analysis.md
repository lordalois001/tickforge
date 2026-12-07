# Optimization & Analysis Design

Detail-Design für `tickforge.optimization` und `tickforge.analysis`.

## Parameter-Deklaration

Parameter werden als Class-Level-Attribute auf der Strategy deklariert:

```python
from tickforge.optimization.params import IntParam, FloatParam, CategoricalParam

class MaCrossover(Strategy):
    fast = IntParam(default=10, low=5, high=50, step=1)
    slow = IntParam(default=30, low=20, high=200, step=5)
    rsi_threshold = FloatParam(default=30.0, low=20.0, high=40.0, step=0.5)
    use_atr_stop = CategoricalParam(default=True, choices=[True, False])

    def on_bar(self, ctx: StrategyContext) -> None:
        # Zugriff auf Parameter-Werte: self.fast, self.slow, ...
        if ctx.indicator("sma", period=self.fast).value > ...:
            ...
```

### Param-API

```python
class Param(Protocol):
    name: str
    default: Any

    def values(self) -> Iterable[Any]:
        """Vollständige Werteliste für Grid Search."""
    def sample(self, rng: random.Random) -> Any:
        """Einzelnen Wert für Random Search ziehen."""
    def suggest(self, trial: optuna.Trial) -> Any:
        """Wert via Optuna-Trial für Bayesian."""

@dataclass
class IntParam(Param):
    default: int
    low: int
    high: int
    step: int = 1

@dataclass
class FloatParam(Param):
    default: float
    low: float
    high: float
    step: float | None = None  # None → continuous, sonst diskret
    log: bool = False           # log-uniform sampling

@dataclass
class CategoricalParam(Param):
    default: Any
    choices: list[Any]
```

### Introspektion

```python
class Strategy:
    @classmethod
    def parameters(cls) -> dict[str, Param]:
        """Alle Param-Attribute der Klasse."""
        return {name: attr for name, attr in vars(cls).items()
                if isinstance(attr, Param)}
```

## Optimizer

### Interface

```python
class Optimizer(ABC):
    def __init__(
        self,
        strategy_cls: type[Strategy],
        data: DataView,
        objective: Objective,
        n_trials: int,
        n_workers: int = 1,
    ): ...

    @abstractmethod
    def run(self) -> OptimizationResult: ...


@dataclass
class OptimizationResult:
    best_params: dict[str, Any]
    best_value: float
    all_trials: list[Trial]   # zur Visualisierung
    run_id: int               # DB-Persistenz-ID
```

### Implementierungen

**Grid Search:**
```python
class GridSearchOptimizer(Optimizer):
    def run(self) -> OptimizationResult:
        params = self.strategy_cls.parameters()
        combinations = product(*[p.values() for p in params.values()])
        with ProcessPoolExecutor(max_workers=self.n_workers) as pool:
            futures = [pool.submit(self._run_single, dict(zip(params.keys(), combo)))
                       for combo in combinations]
            results = [f.result() for f in as_completed(futures)]
        return self._aggregate(results)
```

**Random Search:** analog, aber `p.sample(rng)` statt `p.values()`, fixe Anzahl Trials.

**Bayesian (Optuna):**
```python
class BayesianOptimizer(Optimizer):
    def run(self) -> OptimizationResult:
        study = optuna.create_study(
            direction="maximize",
            sampler=optuna.samplers.TPESampler(),
            pruner=optuna.pruners.MedianPruner(),
            storage=f"postgresql://.../optuna",  # für Multi-Worker
        )
        study.optimize(
            self._objective,
            n_trials=self.n_trials,
            n_jobs=self.n_workers,
        )
        return self._build_result(study)

    def _objective(self, trial: optuna.Trial) -> float:
        params = {name: p.suggest(trial) for name, p in self.strategy_cls.parameters().items()}
        result = self._run_backtest(params)
        return self.objective(result)
```

### Objectives

```python
class Objective(Protocol):
    direction: Literal["maximize", "minimize"]
    def __call__(self, result: BacktestResult) -> float: ...

# Built-ins
class SharpeRatio(Objective): direction = "maximize"
class CalmarRatio(Objective): direction = "maximize"
class TotalReturn(Objective): direction = "maximize"
class MaxDrawdown(Objective): direction = "minimize"

# Multi-Objective via Optuna's NSGA-II
class MultiObjective:
    def __init__(self, objectives: list[Objective]): ...
```

### Caching

Backtest-Resultate cachen mit Hash-Key:
```
hash(strategy_cls.__qualname__ + strategy_version + params_json + data_hash + commission_config_hash)
```

`strategy_version` ist ein `__version__` Attribut auf der Strategy, manuell zu inkrementieren bei Logik-Änderungen.

## Walk-Forward Analyse

### Konfiguration

```python
@dataclass
class WalkForwardConfig:
    in_sample: timedelta        # z.B. 6 Monate
    out_of_sample: timedelta    # z.B. 1 Monat
    anchored: bool = False      # True: IS wächst; False: IS rollt
    step: timedelta | None = None  # Default = out_of_sample
    optimizer: type[Optimizer] = BayesianOptimizer
    n_trials: int = 100
```

### Ablauf

```
IS₁:  [================]                              OOS₁: [====]
IS₂ (anchored):  [====================]               OOS₂: [====]
IS₂ (rolling):       [================]               OOS₂: [====]
IS₃ (anchored):  [========================]           OOS₃: [====]
...
```

Für jedes Fenster:
1. Optimizer auf IS-Daten → best_params
2. Backtest mit best_params auf OOS-Daten
3. OOS-Result speichern

Konkatenierte OOS-Trades → Gesamt-OOS-Equity-Curve.

### Walk-Forward Efficiency

```
WFE = mean(OOS_returns) / mean(IS_returns)
```

Werte:
- ≥ 0.5 → robust
- 0.3 – 0.5 → grenzwertig
- < 0.3 → wahrscheinlich Overfit

## Monte Carlo Simulationen

### Trade Shuffle

```python
def trade_shuffle(trades: list[Trade], n_runs: int, rng: Random) -> list[EquityCurve]:
    """Reihenfolge der Trades zufällig, gleiche Trade-Population."""
    curves = []
    for _ in range(n_runs):
        shuffled = trades.copy()
        rng.shuffle(shuffled)
        curves.append(build_equity_curve(shuffled))
    return curves
```

Output: Verteilung von MaxDD, finalem Return, längster Verluststrähne.

### Bootstrap Resampling

```python
def bootstrap(trades: list[Trade], n_runs: int, rng: Random) -> list[EquityCurve]:
    """Trades mit Zurücklegen ziehen, gleiche Anzahl."""
    curves = []
    n = len(trades)
    for _ in range(n_runs):
        sampled = [rng.choice(trades) for _ in range(n)]
        curves.append(build_equity_curve(sampled))
    return curves
```

### Noise Injection

```python
def noise_injection(
    bars: pl.DataFrame,
    noise_std_ticks: float,
    n_runs: int,
    strategy_cls: type[Strategy],
    params: dict,
) -> list[BacktestResult]:
    """Preise leicht stören, Strategy neu laufen lassen."""
    results = []
    for _ in range(n_runs):
        noise = np.random.normal(0, noise_std_ticks * tick_size, len(bars))
        perturbed = bars.with_columns([
            (pl.col("close") + noise).alias("close"),
            # high/low/open analog perturbieren mit weniger Noise
        ])
        results.append(run_backtest(strategy_cls, params, perturbed))
    return results
```

### Synthetic Path Generation (Block Bootstrap)

```python
def block_bootstrap_paths(
    returns: pl.Series,
    n_paths: int,
    block_size: int = 100,
    path_length: int | None = None,
) -> list[pl.Series]:
    """Generiert neue Return-Pfade durch Block-Bootstrap.
    Erhält Autokorrelation in Returns, im Gegensatz zu naivem Bootstrap.
    """
    ...
```

Anschließend Strategy auf den synthetischen Pfaden testen.

## DB-Schema

```sql
CREATE TABLE optimizer_runs (
    id            SERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ DEFAULT now(),
    strategy      TEXT NOT NULL,
    strategy_ver  TEXT NOT NULL,
    method        TEXT NOT NULL,    -- grid|random|bayesian
    objective     TEXT NOT NULL,
    data_start    TIMESTAMPTZ NOT NULL,
    data_end      TIMESTAMPTZ NOT NULL,
    symbol_id     INT REFERENCES symbols(id),
    n_trials      INT NOT NULL,
    best_value    DOUBLE PRECISION,
    best_params   JSONB,
    metadata      JSONB              -- commissions, slippage, etc.
);

CREATE TABLE optimizer_trials (
    id            SERIAL PRIMARY KEY,
    run_id        INT REFERENCES optimizer_runs(id) ON DELETE CASCADE,
    trial_number  INT NOT NULL,
    params        JSONB NOT NULL,
    value         DOUBLE PRECISION,
    metrics       JSONB,             -- Sharpe, MaxDD, Trades, etc.
    duration_ms   INT
);

CREATE INDEX ON optimizer_trials(run_id);

CREATE TABLE wfa_runs (
    id            SERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ DEFAULT now(),
    strategy      TEXT NOT NULL,
    config        JSONB NOT NULL,
    wfe           DOUBLE PRECISION,
    summary       JSONB              -- pro Fenster: IS/OOS Sharpe, etc.
);

CREATE TABLE mc_runs (
    id            SERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ DEFAULT now(),
    backtest_id   INT,
    method        TEXT NOT NULL,     -- shuffle|bootstrap|noise|synthetic
    n_runs        INT NOT NULL,
    summary       JSONB              -- Perzentile, Mittelwerte, etc.
);
```

## GUI-Skizze

### Optimizer-Fenster

```
┌─ Optimizer ────────────────────────────────────────────────────┐
│ Strategy: [MaCrossover ▾]   Method: [Bayesian ▾]              │
│ Symbol:   [ES ▾]            Trials: [200]   Workers: [4]      │
│ Range:    [2024-01-01] - [2024-12-31]                         │
│ Objective: [Sharpe ▾]                                          │
│                                                                │
│ Parameter Ranges:                                              │
│ ┌──────────────┬───────┬───────┬───────┐                       │
│ │ Name         │ Low   │ High  │ Step  │                       │
│ │ fast         │ 5     │ 50    │ 1     │                       │
│ │ slow         │ 20    │ 200   │ 5     │                       │
│ │ rsi_thresh   │ 20.0  │ 40.0  │ 0.5   │                       │
│ └──────────────┴───────┴───────┴───────┘                       │
│                                                                │
│ [▶ Run]   Progress: ████████░░ 156/200                         │
│                                                                │
│ Results: ┌────┬──────┬──────┬──────────┬────────┬─────────┐    │
│         │ #  │ fast │ slow │ rsi_thresh│ Sharpe │ MaxDD   │    │
│         │ 47 │ 12   │ 35   │ 28.5      │ 2.31   │ -8.4%   │    │
│         │ ...│      │      │           │        │         │    │
│         └────┴──────┴──────┴──────────┴────────┴─────────┘    │
│                                                                │
│ [Heatmap] [Parallel Coords] [Open Optuna Dashboard]            │
└────────────────────────────────────────────────────────────────┘
```

### Robustness-Fenster (WFA + MCS)

Drei Tabs: Walk-Forward / Monte Carlo / Combined Score.

- **Walk-Forward Tab:** Equity-Curve mit IS/OOS Segmenten farblich getrennt; WFE-Wert prominent; Tabelle pro Fenster mit Sharpe IS vs OOS.
- **Monte Carlo Tab:** Fan-Chart aller Equity-Curves; Histogramme für Sharpe, MaxDD, finaler Return; Perzentile (5%/50%/95%) ausgewiesen.
- **Combined Score:** aggregierter "Robustness Score" aus WFE, MCS-Streuung, etc.
