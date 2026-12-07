# Regime Detectors

This folder contains regime detectors as single Python files. Each file can hold
one or more `RegimeDetector` subclasses.

Detectors classify the current market state into discrete regimes
(e.g. trend up / trend down / range, or low vol / high vol). Strategies can use
them in two ways:

1. **As a class attribute of the strategy:**
   ```python
   class MyStrategy(Strategy):
       detector = MyDetector(threshold=0.5)
   ```

2. **With the StrategySwitcher**: the detector decides which of n sub-strategies
   is currently active.

## Creating a new detector

1. Copy `_template.py` and rename it
2. Define your own regime enum (you choose the labels)
3. Declare parameters
4. Implement the `classify()` method

## Discovery

Works like it does for strategies, see [`docs/plugin-system.md`](../docs/plugin-system.md).
