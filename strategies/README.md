# Strategies

Dieser Ordner enthält Strategien als einzelne Python-Files. Jede Datei kann
eine oder mehrere `Strategy`-Subklassen enthalten — die GUI scannt diesen
Ordner beim Start (und im Dev-Mode auch bei Datei-Änderungen) und macht alle
gefundenen Klassen im Strategy-Dropdown auswählbar.

## Neue Strategie anlegen

1. `_template.py` kopieren und umbenennen (z.B. `my_strategy.py`)
2. Klassen-Namen und Metadaten anpassen
3. Parameter deklarieren (`IntParam`, `FloatParam`, `CategoricalParam`)
4. Logik in `on_bar` / `on_tick` schreiben
5. GUI öffnen → die Strategie steht im Dropdown

Konvention: ein File pro Strategie, Filename = snake_case der Klasse.

## Files die ignoriert werden

- Files die mit `_` beginnen (`_template.py`, `_helpers.py`, ...)
- Files in Unterverzeichnissen (Discovery ist nicht rekursiv)
- Files mit Import-Fehlern werden in der GUI gemeldet, aber andere
  Files laden normal weiter

## Privatere Strategien

Wenn du Strategien hast die nicht im Repo landen sollen:
- User-Verzeichnis verwenden: `~/.tradeview/strategies/`
- Wird parallel zu diesem Ordner gescannt
- Konfigurierbar via Settings oder `TRADEVIEW_USER_DIR` Env-Variable

## Doku

Vollständige Anleitung in [`docs/strategy-guide.md`](../docs/strategy-guide.md).
