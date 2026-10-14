# tfm-server

Local Transformice game server (Python 3.9+, stdlib only), 127.0.0.1:11801.

- `python3 server/server.py` runs it (`--host`, `--port`, `--db` to override).
- `python3 -m unittest discover -s tests` runs the tests.
- Accounts, stats, inventory: `server/accounts.db` (SQLite, created on first use, not committed).
- `tools/build_shop_catalog.py` rebuilds `server/shop_catalog.json` from the graphics libraries in
  `../tfm-assets/assets` (override with `TFM_ASSETS`). `server/fur_badges.json`: fur -> badge ids.
- `tools/fetch_shop_prices.py` downloads the official shop prices from the Transformice wiki into
  `server/shop_prices.json` (the only tool that goes online); run `build_shop_catalog.py` after it.
- New accounts start with 0 cheese and 0 fraises; guests get 100 of each for their session.
- `tools/set_role.py <account> [role ...]` gives staff roles (arbitre, moderator, admin, mapcrew, luateam, funcorp,
  fashion_squad); no roles removes them. The player must log in again. In game, admins can use `/setrole`.

## Layout

| Module | Role |
|---|---|
| `server.py` | entry point, CLI |
| `protocol.py`, `opcodes.py` | wire format, packet codes |
| `dispatch.py` | `@handles(code)` routing table |
| `handlers/` | packet handlers: `login`, `gameplay`, `shop`, `progression`, `commands`, `moderation`, `funcorp`, `admin`, `fashion`, `tribulle` |
| `world.py`, `room.py`, `player.py` | server state, round loop, connection |
| `accounts.py` | SQLite account repository |
| `social.py` | Tribulle: friends, blacklist, whispers, chat channels |
| `fashion.py` | Fashion Squad outfits and sales (shop outfits tab, fraise discounts) |
| `inventory.py`, `catalog.py`, `progress.py`, `captcha.py` | domain logic, no I/O |
