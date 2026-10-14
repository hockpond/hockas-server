# tfm-server

Local Transformice game server (Python 3.9+, stdlib only), 127.0.0.1:11801.

- `python3 server/server.py` runs it (`--host`, `--port`, `--db` to override).
- `python3 -m unittest discover -s tests` runs the tests.
- Accounts, stats, inventory: `server/accounts.db` (SQLite, created on first use, not committed).
- `tools/build_shop_catalog.py` rebuilds `server/shop_catalog.json` from the graphics libraries in
  `../tfm-assets/assets` (override with `TFM_ASSETS`). `server/fur_badges.json`: fur -> badge ids.

## Layout

| Module | Role |
|---|---|
| `server.py` | entry point, CLI |
| `protocol.py`, `opcodes.py` | wire format, packet codes |
| `dispatch.py` | `@handles(code)` routing table |
| `handlers/` | packet handlers: `login`, `gameplay`, `shop`, `progression`, `commands` |
| `world.py`, `room.py`, `player.py` | server state, round loop, connection |
| `accounts.py` | SQLite account repository |
| `inventory.py`, `catalog.py`, `progress.py`, `captcha.py` | domain logic, no I/O |
