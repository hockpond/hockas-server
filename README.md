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
| `maps.py` | Extracted maps (`maps/@code.xml`) loaded at startup; racing rotation |
| `fashion.py` | Fashion Squad outfits and sales (shop outfits tab, fraise discounts) |
| `inventory.py`, `catalog.py`, `progress.py`, `captcha.py` | domain logic, no I/O |

## Extracting maps

`tools/extract_maps.py` pulls map XML out of a network capture of your own official-game connection: every new-map packet (`5,2`) carries the map's zlib-compressed XML, author and category.

1. Open PowerShell **as administrator** in this folder and run `powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1` (uses Windows' built-in `pktmon`, nothing to install).
2. Play the official game and load the maps you want (in your tribe house: `/np @code`). Vanilla maps carry no XML.
3. Press Enter in PowerShell. Maps are saved as `maps/@<code>.xml`, with authors and categories in `maps/index.json`.

The server loads `maps/` when it starts (restart it after extracting; `--maps` picks another folder). Racing rooms (`/racing`) play the racing maps (P17, P27, P37) with no shaman, 1-minute rounds, 4/3/2/1 points and a winner every 10 rounds; any extracted map loads anywhere with `/np @code`.

To collect many maps without waiting for rounds: in the game type `/sala racing` once, then run `python tools/auto_rejoin.py` (default every 3.5 s for 30 min; `--every`, `--minutes`). It presses Enter, Up, Up, Enter in the game window so you hop to a new room each time; switch windows to pause, Esc to stop.

Any pcap/pcapng works too (e.g. from Wireshark): `python tools/extract_maps.py capture.pcapng`.
