# server/net/__init__.py

**What this file does.** This file is empty (0 bytes). Its only job is to exist: a folder that contains an `__init__.py` is a *regular package*, so Python lets other code write `import server.net.<module>` or `from server.net import <module>`. The package groups this feature: Networking: the wire format (`protocol`), packet codes (`opcodes`), packet routing with `@handles` (`dispatch`), TLS (`tls`), and abuse limits plus the audit log (`security`).

## Where it fits

Nobody imports the `__init__.py` by name; Python runs it automatically (doing nothing) the first time any `server.net.*` module is imported. In this server that first import usually happens in `server/app.py`, which imports every handler module listed in `HANDLER_MODULES`, or in a test.

Modules in this package:

| Module |
|---|
| `server/net/dispatch.py` |
| `server/net/opcodes.py` |
| `server/net/protocol.py` |
| `server/net/security.py` |
| `server/net/tls.py` |

```mermaid
flowchart LR
    app[server/app.py and other modules] -->|import server.net.x| init[server/net/__init__.py - empty]
    init --> mods[server/net/*.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Package | A folder of Python modules that can be imported with dotted names (`server.net.<module>`). |
| `__init__.py` | Code that runs when the package is first imported. Often empty, as here. |
| Regular vs namespace package | Without `__init__.py`, Python 3 still imports the folder as a *namespace package*, but the file makes the intent explicit and keeps tools (test discovery, linters, packaging) predictable. |

## Walkthrough

The file has no lines, so there is nothing to walk through. Nothing is re-exported: callers must import the module they need (`from server.net.<module> import name`), never `from server.net import name` for a function or class.

## How it behaves at runtime

1. Some code runs `import server.net.<module>`.
2. Python imports `server` (running `server/__init__.py`, which defines `PACKAGE_DIR` and `DATA_DIR`).
3. Python imports `server.net` by running this empty file once, and caches it in `sys.modules`.
4. Python then imports the requested module.

## Gotchas

- Keep it empty. Importing submodules here would run them (and register their packet handlers or commands) as a side effect of any import from the package, and could create circular imports, because the feature packages import each other.
- Deleting it would turn the folder into a namespace package; imports would probably still work, but some tools behave differently, so leave it in place.
