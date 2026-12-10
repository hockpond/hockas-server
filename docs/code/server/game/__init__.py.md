# server/game/__init__.py

**What this file does.** This file is empty (0 bytes). Its only job is to exist: a folder that contains an `__init__.py` is a *regular package*, so Python lets other code write `import server.game.<module>` or `from server.game import <module>`. The package groups this feature: The game itself: server state (`world`), one connected player (`player`), the round loop (`room`), maps and rotations (`maps`), communities, translated messages, in-round packets (`gameplay`) and the room list (`room_list`).

## Where it fits

Nobody imports the `__init__.py` by name; Python runs it automatically (doing nothing) the first time any `server.game.*` module is imported. In this server that first import usually happens in `server/app.py`, which imports every handler module listed in `HANDLER_MODULES`, or in a test.

Modules in this package:

| Module |
|---|
| `server/game/communities.py` |
| `server/game/gameplay.py` |
| `server/game/maps.py` |
| `server/game/messages.py` |
| `server/game/player.py` |
| `server/game/room.py` |
| `server/game/room_list.py` |
| `server/game/translations.py` |
| `server/game/world.py` |

```mermaid
flowchart LR
    app[server/app.py and other modules] -->|import server.game.x| init[server/game/__init__.py - empty]
    init --> mods[server/game/*.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Package | A folder of Python modules that can be imported with dotted names (`server.game.<module>`). |
| `__init__.py` | Code that runs when the package is first imported. Often empty, as here. |
| Regular vs namespace package | Without `__init__.py`, Python 3 still imports the folder as a *namespace package*, but the file makes the intent explicit and keeps tools (test discovery, linters, packaging) predictable. |

## Walkthrough

The file has no lines, so there is nothing to walk through. Nothing is re-exported: callers must import the module they need (`from server.game.<module> import name`), never `from server.game import name` for a function or class.

## How it behaves at runtime

1. Some code runs `import server.game.<module>`.
2. Python imports `server` (running `server/__init__.py`, which defines `PACKAGE_DIR` and `DATA_DIR`).
3. Python imports `server.game` by running this empty file once, and caches it in `sys.modules`.
4. Python then imports the requested module.

## Gotchas

- Keep it empty. Importing submodules here would run them (and register their packet handlers or commands) as a side effect of any import from the package, and could create circular imports, because the feature packages import each other.
- Deleting it would turn the folder into a namespace package; imports would probably still work, but some tools behave differently, so leave it in place.
