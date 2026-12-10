# server/app.py

**What this file does.** It is the server's entry point and wiring. On import it loads every handler module, which registers all packet handlers and chat commands. It configures logging (UTC timestamps, optional packet debugging), opens the TCP listener (optionally with TLS) that creates one `Player` per connection, runs the server until a stop signal or an admin `/shutdown`, and parses the command line (`python -m server --help`).

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | stdlib: `argparse`, `asyncio`, `importlib`, `logging`, `signal`, `ssl`, `sys`, `time`; project: `server/accounts/store.py` (`Accounts`, `DEFAULT_PATH`), `server/game/maps.py` (`Maps`), `server/game/player.py` (`Player`), `server/game/world.py` (`World`), `server/net/tls.py` (`ServerTLS`, `HANDSHAKE_TIMEOUT`, `is_loopback`), `server/shop/catalog.py` (`Catalog`) |
| Imports (to register handlers) | the 14 modules in `HANDLER_MODULES` |
| Imported by | `server/__main__.py` (`main`); tests: `tests/test_server.py`, `test_security.py`, `test_commands.py`, `test_tls.py` (`main`, `start`), `test_logs.py` (`setup_logging`, `start`), `test_login_rules.py` (import only, to register handlers), and the other server tests (`start`) |
| Run by | `python -m server`, the `Dockerfile` `ENTRYPOINT ["python", "-m", "server", "--host", "0.0.0.0", "--db", "/data/accounts.db"]` |

```mermaid
flowchart TB
    CLI["python -m server"] --> M[server/__main__.py] --> Main[app.main]
    Main --> Args[argparse + TLS / plaintext checks]
    Main --> Logs[setup_logging]
    Main --> W["World(Accounts, Catalog, Maps)"]
    Main --> Serve[serve]
    Serve --> Start[start: asyncio.start_server]
    Start -->|each connection| P["Player(world, reader, writer).run()"]
    Import[import server.app] --> HM[HANDLER_MODULES] -->|"@handles / @command"| Reg[(ROUTES / COMMANDS)]
```

## Key ideas

| Term | Meaning |
|---|---|
| asyncio | Python's single-threaded concurrency: many connections are served by one event loop that switches between *coroutines* whenever one is waiting (`await`). |
| asyncio task | A coroutine scheduled to run in the background on the loop. `asyncio.start_server` creates one task per client connection. |
| `asyncio.Event` | A flag coroutines can `await` until someone calls `.set()`. `world.stopped` is the server's "please stop" flag. |
| Async context manager | `async with obj:` calls `await obj.__aenter__()` at the start and `await obj.__aexit__()` at the end. For an asyncio server, exiting closes the listener and waits for it to finish. |
| `importlib.import_module(name)` | `import` with a string name. Used to import a list of modules in a loop. |
| Signal | A message from the operating system: `SIGINT` = Ctrl+C, `SIGTERM` = "please terminate" (sent by `docker stop`, systemd, `kill`). |
| `argparse` | Stdlib command-line parser; builds `--help` automatically and `parser.error()` prints a message and exits with code 2. |
| Logger hierarchy | Loggers are named like modules (`server.game.player`). Setting the level on one name affects only that logger and its children. |

## Walkthrough

### Lines 1–13 — docstring and stdlib imports

```python
"""Local Transformice game server: logging, the TCP listener and the command line (python -m server --help)."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import logging
import signal
import ssl
import sys
import time
from typing import Optional
```

- Docstring: logging, the TCP listener and the command line.
- `argparse` (CLI), `asyncio` (server), `importlib` (handler imports), `logging`, `signal` (stop signals), `ssl` (type of the TLS context), `sys` (stdout), `time` (UTC time for log lines), `Optional` (type hint).

### Lines 15–20 — project imports

```python
from server.accounts.store import DEFAULT_PATH, Accounts
from server.game.maps import Maps
from server.game.player import Player
from server.game.world import World
from server.net.tls import HANDSHAKE_TIMEOUT, ServerTLS, is_loopback
from server.shop.catalog import Catalog
```

- `Accounts` is the SQLite account store; `DEFAULT_PATH` is `server/accounts.db`.
- `Maps` loads extracted maps from the database; `Catalog` loads the shop catalogue from `server/data/`.
- `Player` is one connection; `World` is the server-wide state (rooms, accounts, throttle, ...).
- `ServerTLS`, `HANDSHAKE_TIMEOUT`, `is_loopback` come from `server/net/tls.py`.

### Lines 22–25 — logger and defaults

```python
log = logging.getLogger(__name__)

HOST, PORT = '127.0.0.1', 11801
PACKET_LOGGERS = ('server.game.player', 'server.social.handlers')
```

- `log` = logger `server.app`.
- Default listen address `127.0.0.1:11801` (local only; port 11801 is what the client expects).
- `PACKET_LOGGERS`: the two loggers that log packets at DEBUG level (`Player.handle` for game packets, the social handlers for Tribulle). `--debug-packets` turns only those to DEBUG.

### Lines 26–44 — handler registration

```python
# importing these registers their packet handlers and chat commands
HANDLER_MODULES = (
    'server.accounts.login',
    'server.commands.admin',
    'server.commands.moderation',
    'server.commands.player',
    'server.commands.room',
    'server.consumables.handlers',
    'server.fashion.handlers',
    'server.funcorp.handlers',
    'server.game.gameplay',
    'server.game.room_list',
    'server.progression.handlers',
    'server.shop.handlers',
    'server.social.handlers',
    'server.tribes.house',
)
for module in HANDLER_MODULES:
    importlib.import_module(module)
```

- `HANDLER_MODULES` lists every module that contains `@handles(...)` packet handlers or `@command(...)` chat commands. Sorted alphabetically.
- Lines 43–44: importing them runs their decorators, which fill `ROUTES` (`server/net/dispatch.py`) and `COMMANDS` (`server/commands/registry.py`).
- This happens **at import time of `server.app`**, not in `main()`. That is why `tests/test_login_rules.py` does `import server.app  # noqa: F401` just to get the handlers registered.
- Modules not listed here can still be registered if a listed module imports them (e.g. `server/commands/registry.py` is imported by the command modules and registers the `/command` and tab-completion handlers).

### Lines 47–55 — `setup_logging`

```python
def setup_logging(debug_packets: bool = False) -> None:
    handler = logging.StreamHandler(sys.stdout)
    formatter = logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s', '%Y-%m-%dT%H:%M:%SZ')
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    if debug_packets:
        for name in PACKET_LOGGERS:
            logging.getLogger(name).setLevel(logging.DEBUG)
```

- Line 48: send logs to standard output (Docker collects stdout).
- Line 49: format `time level logger message`; the date format ends with a literal `Z` ("Zulu" = UTC).
- Line 50: make the formatter use `time.gmtime`, so the time really is UTC (without this, `Z` would be a lie on a machine not set to UTC).
- Line 52: `basicConfig` configures the root logger at INFO with this one handler. It does nothing if the root logger already has handlers (e.g. a second call in the same process).
- Lines 53–55: with `--debug-packets`, lower only the packet loggers to DEBUG. Everything else stays at INFO.
- Example line: `2026-10-16T12:00:00Z INFO server.app listening 127.0.0.1:11801 (plaintext)`.

### Lines 58–69 — `start`

```python
async def start(
    world: World, host: str = HOST, port: int = PORT, tls: Optional[ssl.SSLContext] = None
) -> asyncio.AbstractServer:
    server = await asyncio.start_server(
        lambda reader, writer: Player(world, reader, writer).run(),
        host,
        port,
        ssl=tls,
        ssl_handshake_timeout=HANDSHAKE_TIMEOUT if tls else None,
    )
    log.info('listening %s:%d (%s)', host, server.sockets[0].getsockname()[1], 'tls' if tls else 'plaintext')
    return server
```

- Opens the listener and returns the `asyncio.AbstractServer` (tests call `start(world, port=0, ...)` directly).
- Line 62: the per-connection callback. `Player(world, reader, writer)` builds the session; `.run()` returns a coroutine. asyncio sees that the callback returned a coroutine and runs it as a task, one per connection.
- Line 65: `ssl=tls` is an `ssl.SSLContext` or `None` (plaintext).
- Line 66: handshake timeout only with TLS. asyncio raises `ValueError` if a timeout is given without `ssl`, hence the `if tls else None`.
- Line 68: logs the **real** port: with `port=0` the OS picks a free one, so `server.sockets[0].getsockname()[1]` reads it back. Also logs whether TLS is on.

### Lines 72–86 — `serve`

```python
async def serve(world: World, host: str, port: int, tls: Optional[ServerTLS] = None) -> None:
    loop = asyncio.get_running_loop()
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(stop_signal, world.stopped.set)
        except (NotImplementedError, RuntimeError):
            pass  # Windows: Ctrl+C still ends the process
    watcher = asyncio.ensure_future(tls.watch()) if tls else None
    async with await start(world, host, port, tls.context if tls else None):
        await world.stopped.wait()
        if watcher:
            watcher.cancel()
        for player in list(world.players()):
            player.writer.close()
    log.info('stopped')
```

- Line 73: the running event loop.
- Lines 74–78: on SIGTERM or SIGINT, set `world.stopped`. `add_signal_handler` is not available on Windows (`NotImplementedError`), and raises `RuntimeError` in some setups (e.g. no usable main-thread loop); then the default behaviour remains (Ctrl+C raises `KeyboardInterrupt`).
- Line 79: if TLS is on, start the certificate watcher as a background task (`ServerTLS.watch`, reloads renewed files every 30 s).
- Line 80: `async with await start(...)`: first `await start(...)` opens the listener, then `async with` guarantees it is closed when the block ends.
- Line 81: wait until something sets `world.stopped`: a signal, or the admin `/shutdown` command (`server/commands/admin.py` `shut_down` sets it after its countdown).
- Lines 82–83: stop the certificate watcher.
- Lines 84–85: close every player's connection. `list(...)` takes a snapshot because closing changes the rooms while we iterate. Note: `world.players()` only yields players who are **in a room** (i.e. logged in).
- Line 86: after the `async with` exits (listener closed), log `stopped`.

### Lines 89–109 — `main`

```python
def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description='Local Transformice game server.')
    parser.add_argument('--host', default=HOST)
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--db', default=DEFAULT_PATH, help='SQLite file for accounts and maps (created on first use)')
    parser.add_argument('--tls-cert', help='PEM certificate chain (tools/certs.py renew); reloaded when it changes')
    parser.add_argument('--tls-key', help='PEM private key of --tls-cert')
    parser.add_argument('--plaintext', action='store_true', help='allow plaintext on a non-loopback --host')
    parser.add_argument(
        '--debug-packets',
        action='store_true',
        help='log every packet of logged-in players (includes chat text: local debugging only)',
    )
    args = parser.parse_args(argv)
    if bool(args.tls_cert) != bool(args.tls_key):
        parser.error('--tls-cert and --tls-key go together')
    if not args.tls_cert and not is_loopback(args.host) and not args.plaintext:
        parser.error(f'refusing plaintext on {args.host}: pass --tls-cert/--tls-key (or --plaintext)')
    setup_logging(args.debug_packets)
    tls = ServerTLS(args.tls_cert, args.tls_key) if args.tls_cert else None
    asyncio.run(serve(World(Accounts(args.db), Catalog.load(), Maps.load(args.db)), args.host, args.port, tls))
```

- Line 89: `argv=None` means "use `sys.argv`"; tests pass a list instead.
- Lines 91–101: the options.

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on (`0.0.0.0` = all interfaces, used in Docker). |
| `--port` | `11801` | TCP port. |
| `--db` | `server/accounts.db` | SQLite file for accounts, maps and everything else; created on first use. |
| `--tls-cert` / `--tls-key` | none | PEM certificate chain and its private key (from `tools/certs.py renew`). |
| `--plaintext` | off | Allow no-TLS on a non-loopback host (when a proxy in front does TLS). |
| `--debug-packets` | off | Log every packet of logged-in players (includes chat text: local debugging only). |

- Line 102: parse.
- Lines 103–104: `bool(a) != bool(b)` is an XOR: exactly one of the two TLS options was given → error.
- Lines 105–106: plaintext on a non-loopback host is refused unless `--plaintext` (tested by `test_plaintext_refused_off_loopback`). This prevents accidentally exposing password hashes and chat unencrypted on a network.
- Line 107: configure logging.
- Line 108: load the TLS files (raises and stops startup if they are missing or mismatched).
- Line 109: build the `World` with the account store, the shop catalogue and the maps from the same database file, then run `serve` until it returns. `asyncio.run` creates the event loop and closes it at the end.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant OS as Shell / Docker
    participant M as main
    participant S as serve
    participant L as listener
    participant P as Player.run (per client)
    OS->>M: python -m server --host 0.0.0.0 --tls-cert ... --tls-key ...
    M->>M: parse args, check TLS policy, setup_logging, ServerTLS
    M->>S: asyncio.run(serve(World(...)))
    S->>L: start() -> "listening 0.0.0.0:11801 (tls)"
    L->>P: new connection -> Player(world, r, w).run()
    OS->>S: SIGTERM (docker stop)
    S->>S: world.stopped.set() -> cancel watcher, close players
    S->>L: async with exit -> close listener
    S-->>OS: "stopped", process exits
```

## Gotchas

- **Handlers register on import, not on `main()`.** Anything that imports `server.app` gets them; a new handler module must be added to `HANDLER_MODULES`.
- **Shutdown can wait for unlogged connections on newer Python.** `serve` only closes players returned by `world.players()` (players in a room). On Python 3.12+, leaving `async with` waits for *all* connections to end. Verified with a probe: on Python 3.9.6 `serve` returned at once with an idle, not-logged-in client connected; on Python 3.14.7 it was still waiting 5 s later. Such a connection ends when the client leaves or at the 10-minute login deadline. A possible fix (not applied) is to track all `Player` objects or call `server.close_clients()` (3.13+) before leaving the block.
- **`basicConfig` is one-shot.** Calling `setup_logging` twice in a process (e.g. in tests) does not add a second handler and does not change the format.
- **Signals on Windows** are not hooked; Ctrl+C still ends the process, but without the clean shutdown path.
- **`--debug-packets` logs chat text** and other personal data; never use it in production. Login and sign-up packets are still never logged (`Incoming.UNLOGGED`).
- **Port `0`** is allowed and picks a free port; the log line shows which one.
