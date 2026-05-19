# Machine Learning Subsystem

Design für `tradeview.ml`: trainierbare Modelle für Regime-Detection und Strategy-Signale.

## Inhalt

1. [Drei Säulen](#drei-säulen)
2. [Model-Interface](#model-interface)
3. [Feature Pipelines](#feature-pipelines)
4. [Trainer](#trainer)
5. [Model Storage & Versioning](#model-storage--versioning)
6. [Modell-Typen](#modell-typen)
7. [ML in Strategien & Detektoren](#ml-in-strategien--detektoren)
8. [Look-Ahead-Bias-Fallen](#look-ahead-bias-fallen)
9. [GUI Workflow](#gui-workflow)
10. [Online Learning](#online-learning)

---

## Drei Säulen

```
┌──────────────────┐      ┌──────────────────┐      ┌──────────────────┐
│ FeaturePipeline  │  →   │     Trainer      │  →   │      Model       │
│ deterministisch  │      │  offline, einmal │      │ persistiert,     │
│ Bars → Features  │      │  fitten          │      │ versioniert      │
└──────────────────┘      └──────────────────┘      └──────────────────┘
        ↑                                                     │
        └─────────────────── Inference ←──────────────────────┘
                  (gleiche Pipeline, geladenes Modell)
```

**Wichtigste Regel:** dieselbe `FeaturePipeline` läuft in Training und Inference.
Das ist der einzige Weg, **Train/Serve-Skew** zu vermeiden (= eines der zwei häufigsten
Bugs in ML-Trading-Systemen, neben Look-Ahead-Bias).

---

## Model-Interface

```python
class Model(Protocol):
    """Trainiertes Modell, ready for Inference."""

    name: str
    version: str
    model_type: ModelType         # sklearn | hmm | torch | river

    @abstractmethod
    def predict(self, features: np.ndarray) -> np.ndarray:
        """Single oder Batch Inference."""

    @abstractmethod
    def predict_proba(self, features: np.ndarray) -> np.ndarray | None:
        """Klassenwahrscheinlichkeiten falls Klassifikator, sonst None."""

    @abstractmethod
    def save(self, path: Path) -> None: ...

    @classmethod
    @abstractmethod
    def load(cls, path: Path) -> "Model": ...
```

Konkrete Implementierungen wrappen jeweils ihre Lib:

```python
class SklearnModel(Model):
    """Wrapper um beliebigen sklearn-Estimator."""
    def __init__(self, estimator, feature_pipeline_ref: str): ...

class HmmModel(Model):
    """hmmlearn-basiertes HMM für Regime-Detection."""

class TorchModel(Model):
    """PyTorch nn.Module + Inference-Code."""

class RiverModel(Model):
    """river-basiertes Online-Learning-Modell."""
```

Alle vier sind austauschbar über das `Model`-Interface.

---

## Feature Pipelines

Eine `FeaturePipeline` definiert deterministisch, wie aus Bars/Context ein Feature-Vector wird.

```python
class FeaturePipeline(ABC):
    """Bars → Features. Identisch in Training und Inference."""

    name: str
    version: str

    @abstractmethod
    def feature_names(self) -> list[str]:
        """Spaltennamen des resultierenden Vectors."""

    @abstractmethod
    def transform_batch(self, bars: pl.DataFrame) -> pl.DataFrame:
        """Vektorisiert: ganze History → ganze Feature-Matrix.
        Für Training verwendet."""

    @abstractmethod
    def transform_online(self, ctx: StrategyContext) -> np.ndarray:
        """Inkrementell: aktueller Stand → ein Feature-Vector.
        Für Live-Inference verwendet."""

    @abstractmethod
    def warmup_bars(self) -> int:
        """Wie viele Bars History braucht die Pipeline, bis Features
        valide sind? Wichtig fürs Backtest-Warmup."""
```

### Beispiel-Pipeline

```python
class TrendFeatures(FeaturePipeline):
    name = "trend_features"
    version = "1.2.0"

    def __init__(self, ema_periods=(10, 30, 60), atr_period=14):
        self.ema_periods = ema_periods
        self.atr_period = atr_period

    def feature_names(self) -> list[str]:
        return [
            *(f"ema_dist_{p}" for p in self.ema_periods),
            "atr_normalized",
            "rsi_14",
            "volume_zscore_20",
        ]

    def warmup_bars(self) -> int:
        return max(max(self.ema_periods), 50)

    def transform_batch(self, bars: pl.DataFrame) -> pl.DataFrame:
        # Polars-Expressions, vektorisiert
        return bars.with_columns([
            *(((pl.col("close") - pl.col("close").ewm_mean(span=p)) / pl.col("close"))
              .alias(f"ema_dist_{p}") for p in self.ema_periods),
            (atr_polars(self.atr_period) / pl.col("close")).alias("atr_normalized"),
            rsi_polars(14).alias("rsi_14"),
            ((pl.col("volume") - pl.col("volume").rolling_mean(20))
             / pl.col("volume").rolling_std(20)).alias("volume_zscore_20"),
        ]).select(self.feature_names())

    def transform_online(self, ctx: StrategyContext) -> np.ndarray:
        # Inkrementelle Indikatoren via Context
        ema_dists = [
            (ctx.last_bar(timeframe="5m").close - ctx.indicator("ema", period=p).value)
            / ctx.last_bar(timeframe="5m").close
            for p in self.ema_periods
        ]
        return np.array([
            *ema_dists,
            ctx.indicator("atr", period=self.atr_period).value
                / ctx.last_bar(timeframe="5m").close,
            ctx.indicator("rsi", period=14).value,
            # ...
        ])
```

**Test-Strategie:** Unit-Test der die Pipeline einmal `transform_batch` und einmal
über `transform_online` füttert, identische Ergebnisse erwartet. Dieser Test ist
**Pflicht** für jede neue Pipeline.

---

## Trainer

Trainer orchestrieren den gesamten Lebenszyklus offline.

```python
class Trainer(ABC):
    def __init__(
        self,
        feature_pipeline: FeaturePipeline,
        data_source: DataSource,
        symbol: str,
        date_range: tuple[date, date],
        config: TrainingConfig,
    ): ...

    @abstractmethod
    def train(self) -> TrainingResult: ...

    @abstractmethod
    def evaluate(self, model: Model) -> EvaluationResult: ...


@dataclass
class TrainingConfig:
    train_val_split: float = 0.8       # zeitlich, nicht random!
    cv_method: str = "purged_kfold"    # time_series | purged_kfold | walk_forward
    cv_folds: int = 5
    purge_bars: int = 10               # für Label-Leakage-Schutz
    embargo_bars: int = 5
    early_stopping_patience: int | None = None
    n_jobs: int = -1
    random_state: int = 42
```

### Konkrete Trainer

```python
class SklearnTrainer(Trainer):
    """Für sklearn/XGBoost/LightGBM. Klassifikation oder Regression."""
    def __init__(self, ..., estimator, label_fn: Callable, ...): ...

class HmmTrainer(Trainer):
    """Unsupervised: nur Features rein, n Hidden States definiert.
    Regime-Detection ohne Labels."""
    def __init__(self, ..., n_states: int, covariance_type: str = "full"): ...

class TorchTrainer(Trainer):
    """PyTorch-Modelle. Eigene train-loop oder Lightning."""
    def __init__(self, ..., model_factory: Callable, loss_fn, optimizer, ...): ...
```

### Label-Generierung (für supervised)

```python
class LabelStrategy(Protocol):
    def generate(self, bars: pl.DataFrame) -> pl.Series: ...

class TripleBarrierLabels(LabelStrategy):
    """López de Prado's Triple Barrier Method.
    Label = welcher Barrier (TP/SL/Time) zuerst getroffen wird.
    Saubere Trade-Labels ohne Lookahead-Bias."""
    def __init__(self, tp_pct: float, sl_pct: float, max_bars: int): ...

class FixedHorizonLabels(LabelStrategy):
    """Return über die nächsten n Bars, dann klassifiziert.
    Einfach, aber overlapping labels → braucht Purging."""
    def __init__(self, horizon: int, thresholds=(-0.001, 0.001)): ...
```

### Time-Series Cross-Validation

Niemals random shuffle. Drei Optionen:

- **TimeSeriesSplit** (sklearn) — wachsendes Train-Window, festes Test-Window
- **PurgedKFold** — TimeSeriesSplit + Lücke zwischen Train/Test (Purge) für Label-Leakage
- **CombinatorialPurgedKFold** — robuster, aber langsamer

Embargo zusätzlich: kein Test-Sample, das zeitlich überlappt mit Train-Labels.

---

## Model Storage & Versioning

```
models/
├── regime_hmm_v1/
│   ├── model.joblib              # gepicklet
│   ├── feature_pipeline.json    # Config der Pipeline (rekonstruierbar)
│   ├── metadata.json            # train_date, metrics, data_hash, etc.
│   └── README.md                # human-readable Beschreibung
└── trend_signal_xgb_v3/
    ├── ...
```

### DB-Schema

```sql
CREATE TABLE ml_models (
    id              SERIAL PRIMARY KEY,
    name            TEXT NOT NULL,
    version         TEXT NOT NULL,
    model_type      TEXT NOT NULL,       -- sklearn|hmm|torch|river
    storage_path    TEXT NOT NULL,       -- relativ zu models/-Verzeichnis
    feature_pipeline TEXT NOT NULL,      -- name@version
    train_data_hash TEXT NOT NULL,       -- für Reproduzierbarkeit
    train_date_from TIMESTAMPTZ NOT NULL,
    train_date_to   TIMESTAMPTZ NOT NULL,
    symbol_id       INT REFERENCES symbols(id),
    metrics         JSONB,
    config          JSONB,
    created_at      TIMESTAMPTZ DEFAULT now(),
    UNIQUE(name, version)
);

CREATE TABLE ml_training_runs (
    id              SERIAL PRIMARY KEY,
    model_id        INT REFERENCES ml_models(id),
    cv_fold         INT,
    fold_metrics    JSONB,
    duration_s      INT
);
```

### Reproduzierbarkeit

`train_data_hash` = SHA256 über (symbol, date_range, source, db_snapshot_time).
Damit kannst du Monate später noch nachweisen, mit welchen Daten ein Modell
trainiert wurde — wichtig für Audits und Bug-Hunts.

---

## Modell-Typen

### 1. Klassische ML (sklearn / XGBoost / LightGBM)

Wofür: schnelle Klassifikation oder Regression auf Hand-Features.
Stärken: extrem schnelle Inference (µs), gut interpretierbar, robust.
Schwächen: keine sequentielle Modellierung.

Typische Anwendung: "Wird der nächste 5m-Bar bullish?" — Binary Classifier auf 30 Features.

### 2. Hidden Markov Models (hmmlearn)

Wofür: unsupervised Regime-Detection ohne Labels.
Stärken: latente Zustände entdecken (z.B. 3 Regime ohne dass du sie vorher definierst).
Schwächen: lineare Gaussian-Annahmen, schwer zu validieren.

Typische Anwendung: Returns + Volatilität → HMM mit 3 Hidden States → klassifiziert die
Bars in "calm", "trending", "chaotic" — komplett datengetrieben.

```python
trainer = HmmTrainer(
    feature_pipeline=ReturnsAndVolFeatures(),
    n_states=3,
    covariance_type="full",
)
result = trainer.train()
# Modell speichern + als RegimeDetector verwenden:
detector = MLRegimeDetector(model=result.model, pipeline=trainer.feature_pipeline)
```

### 3. Deep Learning (PyTorch)

Wofür: lange Sequenzen, nichtlineare Muster, Order-Flow-Sequenzen.
Stärken: lernt Repräsentationen, kann lange Kontexte (LSTM, Transformer).
Schwächen: Inference ist langsam (vor allem im Backtest), brauchst viel Daten,
overfittet schneller als alles andere.

Architekturen die für Trading typisch sind:
- **LSTM/GRU** für 1D-Sequenzen — Einsteiger-friendly
- **TCN** (Temporal Convolutional Network) — schneller als RNN
- **Transformer** — wenn du wirklich viel Daten hast
- **N-BEATS / N-HiTS** — für reine Prognose

`torch` ist optional-dep — installieren mit `uv sync --extra torch`.

### 4. Online Learning (river)

Wofür: live-adaptierende Modelle, kein periodisches Re-Training.
Stärken: lernt während des Tradings weiter, no batch-retraining.
Schwächen: einzelne sample updates können instabil sein.

Typische Anwendung: rolling Logistic Regression über Live-Bars, passt sich an
Markt-Drift an. Risikofrei nur in Paper-Trading testen.

---

## ML in Strategien & Detektoren

### MLRegimeDetector

```python
class MLRegimeDetector(RegimeDetector):
    """Lädt ein Modell, klassifiziert Marktphasen."""

    def __init__(
        self,
        model_name: str,
        model_version: str = "latest",
    ):
        self.model, self.pipeline = ModelRegistry.load(model_name, model_version)

    def classify(self, ctx: StrategyContext) -> Regime:
        features = self.pipeline.transform_online(ctx)
        pred = self.model.predict(features.reshape(1, -1))[0]
        return Regime(pred)
```

### MLStrategy

```python
class MLStrategy(Strategy):
    """Lädt ein Modell, generiert Signale."""

    # Threshold ist optimierbar trotz ML-Backend
    threshold = FloatParam(default=0.6, low=0.5, high=0.95, step=0.01)

    def __init__(self, model_name: str, model_version: str = "latest"):
        super().__init__()
        self.model, self.pipeline = ModelRegistry.load(model_name, model_version)

    def on_bar(self, ctx):
        features = self.pipeline.transform_online(ctx)
        proba = self.model.predict_proba(features.reshape(1, -1))[0]

        if proba[1] > self.threshold and ctx.position().is_flat:
            ctx.buy(qty=1)
        elif proba[0] > self.threshold and ctx.position().is_long:
            ctx.close_position()
```

Wichtig: das Modell selbst wird *nicht* im Optimizer durchprobiert — du
optimierst nur Hyperparameter *der Strategy* (wie Threshold, Position-Size).
Modell-Tuning passiert getrennt im Training.

---

## Look-Ahead-Bias-Fallen

Die wichtigsten Fehler die ML-Trading-Systeme ruinieren:

### 1. Scaling mit ganzem Datensatz

❌ `StandardScaler().fit(all_data)` — leak Test-Stats ins Training.

✅ Scaler nur auf Train-Daten fitten, Test damit transformieren.

### 2. Rolling Stats mit centered=True

❌ `df.close.rolling(20, center=True).mean()` — verwendet zukünftige Bars.

✅ Default-rolling (Window endet bei aktuellem Bar) oder explizit `closed="left"`.

### 3. Future Labels überlappen mit Features

Wenn Label = `close[t+5] / close[t] - 1` und Feature = `rolling_5_return(t)`,
überlappen sie. Sample t hat Info aus t+5, Sample t+1 hat dieselbe Info.

✅ Purged K-Fold mit Embargo nutzen.

### 4. Train/Serve-Feature-Mismatch

❌ Training-Code rechnet ein Feature mit Pandas, Live-Code rechnet's mit Polars
und subtilen Unterschieden (NaN-Handling, fp-Precision).

✅ Eine FeaturePipeline mit zwei Methoden (`transform_batch` und `transform_online`),
plus ein **Unit-Test der die Equivalenz prüft**.

### 5. Indikator-State zwischen Train und Inference unterschiedlich

❌ Beim Training: EMA aus 1000 Bars berechnet. Bei Inference: EMA aus aktueller
Bar mit Warmup nur 50 Bars → andere Werte.

✅ FeaturePipeline.warmup_bars() ehrlich angeben; Backtest skippt Bars davor.

### 6. Survivorship-Bias bei Symbol-Auswahl

Wenn du Modell auf 5 Symbolen trainierst, die "es noch gibt", aber 10 die delisted
wurden ignorierst, ist das Bias.

✅ Für Futures meist kein Problem; bei Aktien Vorsicht.

---

## GUI Workflow

### "Models" Tab

```
┌─ Models ──────────────────────────────────────────────────────────┐
│ [+ New Model]  [Compare]  [Refresh]                               │
│                                                                   │
│ ┌────────────────┬─────────┬──────────┬──────────┬─────────────┐ │
│ │ Name           │ Version │ Type     │ Symbol   │ Val-F1      │ │
│ │ regime_hmm     │ v3      │ HMM      │ ES       │ —           │ │
│ │ trend_xgb      │ v7      │ sklearn  │ ES       │ 0.62        │ │
│ │ scalp_lstm     │ v2      │ torch    │ NQ       │ 0.58        │ │
│ └────────────────┴─────────┴──────────┴──────────┴─────────────┘ │
└───────────────────────────────────────────────────────────────────┘
```

### "New Model" Wizard

1. **Type:** sklearn / HMM / PyTorch / river
2. **Feature Pipeline:** existierende auswählen oder neu (eigenes Python-File)
3. **Label Strategy:** TripleBarrier / FixedHorizon / Unsupervised
4. **Data Range + Symbol**
5. **Cross-Validation Config:** Folds, Purge-Bars, Embargo
6. **Hyperparameters:** typ-spezifisch
7. **Train** → Live Progress (Loss-Plot, Fold-Metriken)

### "Compare Models"

Side-by-side Validation-Metriken, Confusion-Matrix, Feature-Importance,
Out-of-Sample-Backtest mit identischer Strategy aber verschiedenen Modellen.

---

## Online Learning

Spezialfall: das Modell *lernt während des Live-Tradings weiter*.

```python
class OnlineMLStrategy(Strategy):
    def __init__(self, model_name: str):
        # Lade river-Modell
        self.model = RiverModel.load(...)
        self.pipeline = ...
        self.last_features = None
        self.last_prediction = None

    def on_bar(self, ctx):
        # Vorher: Outcome des letzten Trades labeln, Modell updaten
        if self.last_features is not None:
            actual = compute_label(ctx)  # was ist wirklich passiert?
            self.model.update(self.last_features, actual)

        # Jetzt: neue Prediction
        features = self.pipeline.transform_online(ctx)
        proba = self.model.predict_proba(features)

        self.last_features = features
        # Trading-Logik wie sonst
        ...
```

**Vorsicht:** Online-Modelle sind im Backtest sehr gut, weil sie sich an die
Daten anpassen. Im Live ist das Verhalten unsicherer. Immer mit Paper-Trading
validieren.

---

## Roadmap-Einordnung

Dieses Subsystem ist **Phase 5e** (nach Regime Detection in 5d). Es baut auf:

- Feature-Berechnung benutzt Indicators aus Phase 3 (inkl. inkrementelle Updates)
- ModelRegistry braucht DB-Schema aus Phase 1a (Migration für ml_models)
- Backtest-Integration nutzt Phase 2 (Strategy-Context)
- Training läuft offline, braucht keine GUI initial — CLI reicht für Phase 5e
- GUI-Integration ist Phase 5f

---

## Weitere Ressourcen

- López de Prado: *Advances in Financial Machine Learning* — Pflichtlektüre für
  Time-Series-CV, Triple-Barrier-Labels, Backtest-Statistik
- Aronson: *Evidence-Based Technical Analysis* — statistische Validierung
- [hmmlearn docs](https://hmmlearn.readthedocs.io/)
- [river docs](https://riverml.xyz/)
- [`docs/strategy-guide.md`](./strategy-guide.md) — wie ML-Strategien sich in
  das Strategy-Framework einfügen
