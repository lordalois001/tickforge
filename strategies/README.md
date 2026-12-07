# Strategies

This folder contains strategies as single Python files. Each file can hold one or
more `Strategy` subclasses. The GUI scans this folder on startup (in dev mode also
on file changes) and makes every class it finds selectable in the strategy dropdown.

## Creating a new strategy

1. Copy `_template.py` and rename it (e.g. `my_strategy.py`)
2. Adjust class name and metadata
3. Declare parameters (`IntParam`, `FloatParam`, `CategoricalParam`)
4. Write the logic in `on_bar` / `on_tick`
5. Open the GUI → the strategy is in the dropdown

Convention: one file per strategy, filename = snake_case of the class.

## Ignored files

- Files starting with `_` (`_template.py`, `_helpers.py`, ...)
- Files in subdirectories (discovery is not recursive)
- Files with import errors are reported in the GUI, the other files still load

## Private strategies

If you have strategies that should not end up in the repo:
- Use the user directory: `~/.tickforge/strategies/`
- It is scanned alongside this folder
- Configurable via settings or the `TICKFORGE_USER_DIR` env variable

## Docs

Full guide in [`docs/strategy-guide.md`](../docs/strategy-guide.md).
