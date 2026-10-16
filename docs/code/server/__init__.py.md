# server/__init__.py

**What this file does.** It marks `server/` as a Python package and defines two path constants that the rest of the code uses to find files next to the source: `PACKAGE_DIR` (the absolute path of the `server/` folder) and `DATA_DIR` (`server/data/`, where the shop catalogue, prices, fur badges, consumables and the default tribe house map live). Using these instead of relative paths means the server finds its files no matter which folder you start it from.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `os` (stdlib) |
| `PACKAGE_DIR` used by | `server/accounts/store.py` (`DEFAULT_PATH = server/accounts.db`), `server/game/translations.py` (default `../tfm-assets/assets` location, overridable with `TFM_ASSETS`) |
| `DATA_DIR` used by | `server/shop/catalog.py` (`Catalog.load`), `server/game/maps.py` (`tribe_house.xml`), `server/consumables/items.py` (`consumables.json`) |
| Runs automatically | whenever anything imports `server` or `server.<anything>` (Python runs a package's `__init__.py` first) |

```mermaid
flowchart LR
    Init[server/__init__.py] -->|PACKAGE_DIR| Store[accounts/store.py: accounts.db]
    Init -->|PACKAGE_DIR| Tr[game/translations.py: tfm-assets]
    Init -->|DATA_DIR| Cat[shop/catalog.py]
    Init -->|DATA_DIR| Maps[game/maps.py]
    Init -->|DATA_DIR| Items[consumables/items.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Package | A folder of Python modules with an `__init__.py`. `import server.app` first runs `server/__init__.py`. |
| `__file__` | The path of the current module file (here `.../server/__init__.py`). |
| `os.path.abspath` | Turns a possibly relative path into an absolute one, based on the current working directory at the time it runs. |
| `os.path.dirname` | The folder part of a path. |

## Walkthrough

### Line 1 — import

```python
import os
```

- Only `os` is needed, for path functions.

### Lines 3–4 — path constants

```python
PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(PACKAGE_DIR, 'data')
```

- Line 3: `PACKAGE_DIR` = absolute folder of this file, i.e. the `server/` directory. `abspath` is applied first so the result is absolute even if Python was given a relative path.
- Line 4: `DATA_DIR` = `server/data`. It holds `shop_catalog.json`, `shop_prices.json`, `fur_badges.json`, `consumables.json` and `tribe_house.xml` (see README).
- These are computed once, when the package is first imported.

## How it behaves at runtime

1. `python -m server` imports the `server` package; this file runs and sets the two constants.
2. When `server/accounts/store.py` is imported, it builds `DEFAULT_PATH = os.path.join(PACKAGE_DIR, 'accounts.db')`, which becomes the default of the `--db` option in `server/app.py`.
3. `Catalog.load()` (default `data_dir=DATA_DIR`) reads the shop files from `server/data/`.

## Gotchas

- The default database lives **inside the package folder** (`server/accounts.db`). In Docker the source tree is read-only, which is why the `Dockerfile` passes `--db /data/accounts.db`.
- Keep this file free of imports from the rest of the package: every submodule triggers it, so importing a submodule from here would create circular imports.
