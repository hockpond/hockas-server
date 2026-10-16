# tfm-server

Local Transformice game server (Python 3.9+, stdlib only), 127.0.0.1:11801.

- `python3 -m server` (from this folder) runs it (`--host`, `--port`, `--db` to override; `--tls-cert`/`--tls-key`, see
  TLS).
- `python3 -m unittest discover -s tests` runs the tests (`-p test_tribes.py` runs one file).
- `uvx ruff format && uvx ruff check` formats and lints (settings in `pyproject.toml`).
- Accounts, stats, inventory: `server/accounts.db` (SQLite, created on first use, not committed).
- `tools/build_shop_catalog.py` rebuilds `server/data/shop_catalog.json` from the graphics libraries in
  `../tfm-assets/assets` (override with `TFM_ASSETS`). `server/data/fur_badges.json`: fur -> badge ids.
- `tools/fetch_shop_prices.py` downloads the official shop prices from the Transformice wiki into
  `server/data/shop_prices.json` (the only tool that goes online); run `build_shop_catalog.py` after it.
- New accounts start with 0 cheese and 0 fraises; guests get 100 of each for their session.
- `tools/set_role.py <account> [role ...]` gives staff roles (arbitre, moderator, admin, mapcrew, luateam, funcorp,
  fashion_squad); no roles removes them. The player must log in again. In game, admins can use `/setrole`.
- Japan Expo items (Japanese headband, Japanese hand fan) are not sold: players get them by typing a single-use
  code in `/code`. Generate codes with `tools/gen_codes.py [count]` (`--list` shows unused ones, `--db` as above) or,
  in game, admin `/gencode [count]`.

## Layout

`server/` is one package, split by feature. Each feature keeps its packet handlers / chat commands in `handlers.py`
(or a module named after the commands) next to its rules and storage. `app.py` imports every handler module, which
registers them with `net/dispatch.py` (`@handles(code)`) or `commands/registry.py` (`@command(name)`).

| Package | Role |
|---|---|
| `app.py`, `__main__.py` | CLI, logging, TCP listener, handler registration |
| `net/` | wire format (`protocol`), packet codes (`opcodes`), routing (`dispatch`), TLS, abuse limits and audit log (`security`) |
| `game/` | server state (`world`), connection (`player`), round loop (`room`), maps and rotations, communities, translated messages; in-round packets (`gameplay`), room list (`room_list`) |
| `accounts/` | SQLite account store (`store`), `Name#0000` tags, staff roles, captcha, login and sign-up (`login`) |
| `progression/` | experience, levels, skills and titles (`rules`), applying them to a player (`rewards`), profile and skill packets |
| `shop/` | catalog, wallet and wardrobe (`inventory`), single-use `/code` gift codes, shop packets |
| `fashion/` | Fashion Squad outfits and sales (shop outfits tab, fraise discounts) |
| `consumables/` | inventory bag (`items`), trades (`trade`), using items |
| `social/` | Tribulle (60,3): shared packet helpers (`tribulle`), friends/marriage/blacklist (`friends`), whispers and channels (`chat`), request routing and login/logout notices (`handlers`) |
| `tribes/` | tribe store, ranks and rights (`store`), membership lookups (`members`), tribe requests (`requests`), tribe house (`house`) |
| `commands/` | chat command registry, room and player commands, moderation, admin |
| `funcorp/` | per-room FunCorp effects and their commands |
| `db.py` | SQLite transaction shared by the stores (all tables live in `accounts.db`) |
| `data/` | shop catalog and prices, fur badges, consumables, default tribe house map |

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
  appear in it. A refused login (locked account, blocked IP) is logged once per connection.
- Log lines start with the UTC time, level and source. Packets are not logged unless `--debug-packets` is given
  (logged-in players only; it includes chat text, so it is meant for local debugging and `tfm-client/run.sh` sets it).
  Client error reports and handler crashes are capped at 4 lines per connection, so a client can't flood the log.
  Compose caps each container's log at 3 files of 10 MB.

## TLS

The game connection uses TLS 1.2+ (1.3 when the client offers it) when the server gets `--tls-cert`/`--tls-key`. The
client (`tfm-client/build.sh`) pins our own root CA: nothing is installed in Windows and no other CA is trusted.

```sh
python tools/certs.py init                     # once: root CA in ~/.tfm/ca (TFM_CA_DIR); key.pem never leaves this PC
python tools/certs.py renew --name localhost   # certs/server.pem + server.key, 7 days, reissued when < 2 days are left
python -m server --tls-cert certs/server.pem --tls-key certs/server.key
```

- `tfm-client/run.sh` runs `renew` before every start, so local certificates renew by themselves.
- The server re-reads the files when they change (checked every 30 s): renewing needs no restart and no client rebuild,
  only the root CA is pinned. A half-written pair is skipped and retried.
- The client connects by host name, which must be in the certificate (`--name`, repeatable). AIR refuses IP addresses.
- Plaintext is only allowed on a loopback `--host` (tests, local tools). Any other host needs TLS, or `--plaintext`
  when something else terminates TLS in front of it.
- A server on another machine must not get the root key. `certs.py issuer DIR --name tfm.example.com` makes a signing CA
  valid 90 days that can only sign that name; copy `DIR` to the server and renew from it daily (cron or a systemd
  timer): `TFM_ISSUER=DIR TFM_HOSTNAME=tfm.example.com docker compose --profile certs run --rm certs`. If the server
  is compromised, the stolen issuer stops working when it expires; the root (and the client) stay valid.
- The asset server stays HTTP: AIR's `URLLoader` only trusts the Windows certificate store (with our CA it shows a
  click-through "Security Alert"), so HTTPS assets need a public certificate. See `docs/deployment.md`.

## Docker

`compose.yaml` runs this server and the asset server (`../tfm-assets`) as containers, on 127.0.0.1 only:

```sh
docker compose up -d --build --wait   # or from tfm-client: ./run.sh --docker
docker compose logs -f game
docker compose down
```

The game container uses `server/accounts.db` (bind-mounted on `/data`), so accounts and maps are the same as without
Docker. It needs `certs/` (`tools/certs.py renew --name localhost`), mounted read-only on `/certs`; the `certs`
service (profile `certs`) renews them as the container user. On Linux, `certs/` and the issuer directory must belong
to uid 10001 (`sudo chown -R 10001:10001 certs DIR`). Images run as a non-root user on a read-only filesystem with a healthcheck; `docker build --target test
--build-context assets=../tfm-assets/assets .` runs the tests inside the image. `TFM_ASSETS` points compose at another
tfm-assets checkout.

## Extracting maps

`tools/extract_maps.py` pulls map XML out of a network capture of your own official-game connection: every new-map packet (`5,2`) carries the map's zlib-compressed XML, author and category.

1. Open PowerShell **as administrator** in this folder and run `powershell -ExecutionPolicy Bypass -File tools\capture_maps.ps1` (uses Windows' built-in `pktmon`, nothing to install).
2. Play the official game and load the maps you want (in your tribe house: `/np @code`). Vanilla maps carry no XML.
3. Press Enter in PowerShell. Maps are saved in the `maps` table of `server/accounts.db` (XML, category) with `Hockpond#0001` as author, also when a map is captured again (`--owner` picks another name).

The server loads the `maps` table when it starts (restart it after extracting; `--db` picks another database). Each mode plays its official rotation (from the Transformice wiki), using extracted maps and falling back to vanilla when a category has none: normal rooms go P0/P1 → vanilla → P4 → P9 → P5 → P0/P1 → vanilla → P8 → P6 → P7 → P66; `vanilla` vanilla only; `racing` P17 (plus P27/P37/P38); `bootcamp` P3/P13; `survivor` P10/P11/P24; `defilante` P18. The map's category sets the shamans (none for P3/P7/P11/P13/P17/P18, two for P8/P24) and round time (racing 1 min, survivor 1:30, bootcamp 6 min with respawn after 2 s, others 2 min). Racing also has 4/3/2/1 points and a winner every 10 rounds. Any extracted map loads anywhere with `/np @code`.

To copy maps to another server's database without touching accounts: `python tools/maps_sync.py export maps.json.gz`, then `python tools/maps_sync.py import maps.json.gz --db <other db>`. Import only adds and updates maps (XML, author, category; nothing is removed). For the cloud VM, `tfm-infra/scripts/push-maps.sh` does both.

To collect many maps without waiting for rounds: in the game type `/sala racing` once, then run `python tools/auto_rejoin.py` (default every 2 s for 30 min; `--every`, `--minutes`). It presses Enter, Up, Up, Enter in the game window so you hop to a new room each time; switch windows to pause, Esc to stop.

Any pcap/pcapng works too (e.g. from Wireshark): `python tools/extract_maps.py capture.pcapng`.
