# server/tribes/__init__.py

**What this file does.** This file is empty (0 bytes). Its only job is to exist: a folder that contains an `__init__.py` is a *regular package*, so Python lets other code write `import server.tribes.<module>` or `from server.tribes import <module>`. The package groups this feature: Tribes (guilds): tribe store, ranks and rights (`store`), membership lookups (`members`), tribe requests (`requests`), and the tribe house room (`house`).

## Where it fits

Nobody imports the `__init__.py` by name; Python runs it automatically (doing nothing) the first time any `server.tribes.*` module is imported. In this server that first import usually happens in `server/app.py`, which imports every handler module listed in `HANDLER_MODULES`, or in a test.

Modules in this package:

| Module |
|---|
| `server/tribes/house.py` |
| `server/tribes/members.py` |
| `server/tribes/requests.py` |
| `server/tribes/store.py` |

```mermaid
flowchart LR
    app[server/app.py and other modules] -->|import server.tribes.x| init[server/tribes/__init__.py - empty]
    init --> mods[server/tribes/*.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Package | A folder of Python modules that can be imported with dotted names (`server.tribes.<module>`). |
| `__init__.py` | Code that runs when the package is first imported. Often empty, as here. |
| Regular vs namespace package | Without `__init__.py`, Python 3 still imports the folder as a *namespace package*, but the file makes the intent explicit and keeps tools (test discovery, linters, packaging) predictable. |

## Walkthrough

The file has no lines, so there is nothing to walk through. Nothing is re-exported: callers must import the module they need (`from server.tribes.<module> import name`), never `from server.tribes import name` for a function or class.

## How it behaves at runtime

1. Some code runs `import server.tribes.<module>`.
2. Python imports `server` (running `server/__init__.py`, which defines `PACKAGE_DIR` and `DATA_DIR`).
3. Python imports `server.tribes` by running this empty file once, and caches it in `sys.modules`.
4. Python then imports the requested module.

## Gotchas

- Keep it empty. Importing submodules here would run them (and register their packet handlers or commands) as a side effect of any import from the package, and could create circular imports, because the feature packages import each other.
- Deleting it would turn the folder into a namespace package; imports would probably still work, but some tools behave differently, so leave it in place.
