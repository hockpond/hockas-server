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
| `maps.py` | Extracted maps (`maps` table in the database) loaded at startup; rotations |
| `fashion.py` | Fashion Squad outfits and sales (shop outfits tab, fraise discounts) |
| `inventory.py`, `catalog.py`, `progress.py`, `captcha.py` | domain logic, no I/O |

## Security

- Passwords: the client sends a salted SHA-256; the server stores PBKDF2-HMAC-SHA256 (600k rounds, per-account salt)
  of it. Older 200k hashes are upgraded at their next login. Checks run in a worker thread (2 at a time) so they never
  stall the game.
- Failed logins: 5 per account in 15 min lock it for 1 min, doubling up to 1 h; 20 per public IP block that IP for
  15 min. The client only ever sees "invalid login or password". Sign-ups: 3 per public IP per hour.
- Connections: 10 per public IP, 1 MiB max frame, closed after 10 min without logging in.
- Per-IP limits only count public addresses: behind Docker Desktop or NAT every client arrives from the same private
  gateway address, and blocking it would lock everyone out. Per-account limits always apply.
- Audit log: one JSON line per security event (`login_failed`, `account_locked`, `ip_blocked`, `login_succeeded`,
  `signup`, `roles_changed`, ...) on the `security` logger, mixed into the server log. Passwords and hashes never
  appear in it.

## Docker

`compose.yaml` runs this server and the asset server (`../tfm-assets`) as containers, on 127.0.0.1 only:

```sh
docker compose up -d --build --wait   # or from tfm-client: ./run.sh --docker
docker compose logs -f game
docker compose down
```

The game container uses `server/accounts.db` (bind-mounted on `/data`), so accounts and maps are the same as without
Docker. Images run as a non-root user on a read-only filesystem with a healthcheck; `docker build --target test
--build-context assets=../tfm-assets/assets .` runs the tests inside the image. `TFM_ASSETS` points compose at another
tfm-assets checkout.

## Extracting maps

`tools/extract_maps.py` pulls map XML out of a network capture of your own official-game connection: every new-map packet (`5,2`) carries the map's zlib-compressed XML, author and category.

1. Open PowerShell **as administrator** in this folder and run `powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1` (uses Windows' built-in `pktmon`, nothing to install).
2. Play the official game and load the maps you want (in your tribe house: `/np @code`). Vanilla maps carry no XML.
3. Press Enter in PowerShell. Maps are saved in the `maps` table of `server/accounts.db` (XML, author, category). A map captured again keeps the author it already has.

The server loads the `maps` table when it starts (restart it after extracting; `--db` picks another database). Each mode plays its official rotation (from the Transformice wiki), using extracted maps and falling back to vanilla when a category has none: normal rooms go P0/P1 → vanilla → P4 → P9 → P5 → P0/P1 → vanilla → P8 → P6 → P7 → P66; `vanilla` vanilla only; `racing` P17 (plus P27/P37/P38); `bootcamp` P3/P13; `survivor` P10/P11/P24; `defilante` P18. The map's category sets the shamans (none for P3/P7/P11/P13/P17/P18, two for P8/P24) and round time (racing 1 min, survivor 1:30, bootcamp 6 min with respawn after 2 s, others 2 min). Racing also has 4/3/2/1 points and a winner every 10 rounds. Any extracted map loads anywhere with `/np @code`.

To collect many maps without waiting for rounds: in the game type `/sala racing` once, then run `python tools/auto_rejoin.py` (default every 2 s for 30 min; `--every`, `--minutes`). It presses Enter, Up, Up, Enter in the game window so you hop to a new room each time; switch windows to pause, Esc to stop.

Any pcap/pcapng works too (e.g. from Wireshark): `python tools/extract_maps.py capture.pcapng`.
