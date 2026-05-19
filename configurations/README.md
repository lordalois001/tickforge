# Strategy Configurations

JSON-Files die Multi-Strategy-Setups beschreiben. Jede Configuration enthält:
- einen `RegimeDetector` (mit Parametern)
- eine Zuordnung "Regime → Strategie + Parameter"
- ein Verhalten bei Regime-Wechsel

Configurations werden im GUI per Klick erstellt (`Configurations`-Tab), in der
DB persistiert und als JSON exportiert. Die Files hier sind Built-in-Beispiele
und Templates die beim ersten App-Start importiert werden.

## Format

Siehe `trend_or_range.json` als Referenz. Schema:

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

## Doku

Vollständige Anleitung: [`docs/configurations.md`](../docs/configurations.md)
