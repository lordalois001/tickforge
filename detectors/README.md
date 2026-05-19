# Regime Detectors

Dieser Ordner enthält Regime-Detektoren als einzelne Python-Files. Jede Datei
kann eine oder mehrere `RegimeDetector`-Subklassen enthalten.

Detektoren klassifizieren den aktuellen Markt-Zustand in diskrete Regimes
(z.B. Trend Up / Trend Down / Range, oder Low-Vol / High-Vol). Strategien
können sie auf zwei Arten nutzen:

1. **Als Class-Attribute der Strategie:**
   ```python
   class MyStrategy(Strategy):
       detector = MyDetector(threshold=0.5)
   ```

2. **Mit dem StrategySwitcher** — der Detector entscheidet, welche von n
   Sub-Strategien aktuell aktiv ist.

## Neuen Detector anlegen

1. `_template.py` kopieren und umbenennen
2. Eigene Regime-Enum definieren (du wählst die Labels)
3. Parameter deklarieren
4. `classify()` Methode implementieren

## Discovery

Funktioniert analog zu Strategien — siehe [`docs/plugin-system.md`](../docs/plugin-system.md).
