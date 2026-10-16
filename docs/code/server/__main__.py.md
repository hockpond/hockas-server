# server/__main__.py

**What this file does.** It makes the `server` package runnable with `python -m server`. When Python runs a package with `-m`, it executes the package's `__main__.py`; this one just imports `main` from `server/app.py` and calls it. All real work (argument parsing, logging, the listener) lives in `app.py`.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `server/app.py` (`main`) |
| Run by | `python -m server` (README), the `Dockerfile` (`ENTRYPOINT ["python", "-m", "server", ...]`) |
| Imported by | nobody (it is an entry point; importing it would start the server) |

```mermaid
flowchart LR
    Shell["python -m server --port 11801"] --> Main[server/__main__.py] --> AppMain["server.app.main()"]
```

## Key ideas

| Term | Meaning |
|---|---|
| `python -m package` | Runs a package as a program. Python imports the package (`server/__init__.py`), then executes `server/__main__.py` as the `__main__` module. |
| Entry point | The first code that runs when a program starts. |
| `sys.argv` | The command-line words. `main()` is called with no argument, so `argparse` reads `sys.argv[1:]` (everything after `-m server`). |

## Walkthrough

### Lines 1–3 — import and run

```python
from server.app import main

main()
```

- Line 1: import `main` from `server/app.py`. Importing `server.app` also imports every handler module (`HANDLER_MODULES`), which registers all packet handlers and chat commands.
- Line 3: call it. `main()` parses the command line, sets up logging, builds the `World` and runs the event loop until the server is stopped.
- There is no `if __name__ == '__main__':` guard. That is normal for a `__main__.py` (it only ever runs as the main module), but it means `import server.__main__` would start a server.

## How it behaves at runtime

1. You run `python -m server --tls-cert certs/server.pem --tls-key certs/server.key` from the repository root.
2. Python imports `server` (`server/__init__.py` sets the path constants), then runs this file.
3. Line 1 imports `server.app` (handlers get registered); line 3 calls `main()`.
4. `main()` blocks inside `asyncio.run(...)` until SIGINT/SIGTERM or an admin `/shutdown`; then the process exits.

## Gotchas

- Run it from the repository root (the folder that contains `server/`), or Python will not find the package.
- Never import this module from code or tests; use `server.app.main` / `server.app.start` instead (tests do).
