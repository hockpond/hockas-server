# tfm-server

Local Transformice game server (Python stdlib only), 127.0.0.1:11801.

- `python3 server/server.py` runs it, `python3 server/server.py test` runs the self-checks.
- Accounts, stats, inventory: `server/accounts.db` (SQLite, created on first use, not committed).
- `tools/build_shop_catalog.py` rebuilds `server/shop_catalog.json` from the graphics libraries in
  `../tfm-assets/assets` (override with `TFM_ASSETS`). `server/fur_badges.json`: fur -> badge ids.
