# Strategy Configurations

JSON files that describe multi-strategy setups. Each configuration contains:
- a `RegimeDetector` (with parameters)
- a mapping "regime → strategy + parameters"
- a behaviour on regime change

Configurations are created by click in the GUI (`Configurations` tab), persisted in the
DB and exported as JSON. The files here are built-in examples and templates that are
imported on the first app start.

## Format

See `trend_or_range.json` for reference. Schema:

```json
{
  "name": "...",
  "description": "...",
  "detector": {
    "class": "DetectorClassName",
    "params": {...}
  },
  "assignments": {
    "REGIME_NAME": {
      "strategy": "StrategyClassName",
      "params": {...}
    }
  },
  "on_regime_change": "hold" | "close" | "reverse",
  "version": "1.0.0"
}
```

## Docs

Full guide: [`docs/configurations.md`](../docs/configurations.md)
