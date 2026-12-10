# tfm-server code walkthrough

Temporary, line-by-line documentation of every file in the repo, written for an engineer new to the codebase. Each page has: what the file does, where it fits (who calls it, what it calls), key ideas, a walkthrough of every line with its code, a runtime example and gotchas. Line numbers match the source at the commit that added these docs.

**Start here:** [`server/app.py`](server/app.py.md) (startup) → [`server/game/player.py`](server/game/player.py.md) (one connection) → [`server/net/dispatch.py`](server/net/dispatch.py.md) (packet routing) → [`server/game/room.py`](server/game/room.py.md) (the round loop).

```mermaid
flowchart LR
    Client((game client)) -->|TCP / TLS frames| Player[game/player.py]
    Player -->|"ROUTES[code]"| Handlers[feature handlers / commands]
    Handlers --> Room[game/room.py]
    Handlers --> Stores[(accounts.db stores)]
    Room -->|packets| Client
```

## `server`

| File | What it does |
|---|---|
| [`__init__.py`](server/__init__.py.md) | It marks `server/` as a Python package and defines two path constants that the rest of the code uses to find files next to the source: `PACKAGE_DIR` (the absolute path of the `server/` folder) and `DATA_DIR` (`server/data/`, where the shop catalogue, prices, fur badges, consumables and the default tribe house map live). |
| [`__main__.py`](server/__main__.py.md) | It makes the `server` package runnable with `python -m server`. |
| [`app.py`](server/app.py.md) | It is the server's entry point and wiring. |
| [`db.py`](server/db.py.md) | It provides one helper, `transaction(path)`, used by every store that keeps data in SQLite. |

## `server/accounts`

| File | What it does |
|---|---|
| [`__init__.py`](server/accounts/__init__.py.md) | This file is empty (0 bytes). |
| [`captcha.py`](server/accounts/captcha.py.md) | Produces the captcha shown on the sign-up screen: it picks four random letters and draws them as a small black-and-white picture, with each letter shifted up or down a little, using a tiny 5x7 pixel font built into the file. |
| [`login.py`](server/accounts/login.py.md) | It handles everything a client does before it is "in the game": the first handshake, picking a language, sending client crash reports, logging in (as a guest or with an account), asking for a captcha image and creating a new account. |
| [`nicknames.py`](server/accounts/nicknames.py.md) | Handles the `Name#0000` format of Transformice nicknames. |
| [`roles.py`](server/accounts/roles.py.md) | Defines the staff roles an account can have (admin, moderator, arbitre, map crew, Lua team, FunCorp, Fashion Squad) as numbered constants, plus two helpers: `profile_role` picks the one role whose colour the client uses for the name on a player's profile, and `parse_role` turns a typed role name (`'fashion-squad'`) into the constant. |
| [`store.py`](server/accounts/store.py.md) | It is the account database layer. |

## `server/commands`

| File | What it does |
|---|---|
| [`__init__.py`](server/commands/__init__.py.md) | This file is empty (0 bytes). |
| [`admin.py`](server/commands/admin.py.md) | It defines the commands only administrators can use: schedule or cancel a server shutdown with countdown warnings (`/shutdown`), change the current round's time (`/setroundtime`), respawn a mouse (`/respawn`), set an account's staff roles (`/setrole`), give or take cheese and fraises (`/givecheese`, `/givefraises`), generate single-use gift codes (`/gencode`), and give consumable items (`/giveitem`). |
| [`moderation.py`](server/commands/moderation.py.md) | It defines the staff commands for moderators and arbitres: sanctions (`/ban`, `/bandef`, `/unban`, `/mute`, `/unmute`, `/kick`), the sanction history window (`/casier`), and lookups (`/chercher`, `/join`, `/ls`, `/lsroom`, `/closeroom`, and `/lsmodo`, `/lsarb`, `/lsmc`, `/lsfc`, `/lslua`, `/lsfs` to list online staff by role). |
| [`player.py`](server/commands/player.py.md) | It defines the public chat commands about players: show a profile (`/profil`), pick a title (`/titre`), redeem a single-use gift code (`/codecadeau`), measure latency (`/ping`, plus the packet handler that receives the client's ping echo), show total play time (`/temps`), and list online moderators or map crew (`/mod`, `/mapcrew`). |
| [`registry.py`](server/commands/registry.py.md) | It is the chat-command system. |
| [`room.py`](server/commands/room.py.md) | It defines the chat commands that act on the room the player is in: kill yourself (`/mort`), change or queue the map (`/np`, `/npp`), pick the next shaman (`/ch`), choose or show the *sync* player (`/sy`, `/sy?`), make it snow (`/neige`), set a room password (`/pw`), show map info (`/info`), the vote-ban logic used by `/ban`, and shortcuts that jump to a game mode (`/vanilla`, `/survivor`, `/racing`, `/bootcamp`, `/defilante`). |

## `server/consumables`

| File | What it does |
|---|---|
| [`__init__.py`](server/consumables/__init__.py.md) | This file is empty (0 bytes). |
| [`handlers.py`](server/consumables/handlers.py.md) | It is the packet-facing side of the consumables feature. |
| [`items.py`](server/consumables/items.py.md) | This is the data layer of the *inventory bag* — the in-game bag of **consumables** (single-use items such as fireworks, throwable pufferfish, costumes, pets, chests and coins). |
| [`trade.py`](server/consumables/trade.py.md) | It implements player-to-player **trades** of consumables (packets `31,5` to `31,10`). |

## `server/data`

| File | What it does |
|---|---|
| [`consumables.json`](server/data/consumables.json.md) | It is the catalog of every **consumable** (inventory-bag item) the server knows: 185 items such as fireworks, throwable pufferfish, costumes, pets, coins, chests and letters. |
| [`fur_badges.json`](server/data/fur_badges.json.md) | It maps a **fur** id to the **badge** id a player earns for owning that fur. |
| [`shop_catalog.json`](server/data/shop_catalog.json.md) | It is the **shop catalog**: every clothing item, fur and shaman-object skin the server offers, with how many colour slots it has and its price in cheese and fraises, plus the list of banner ids. |
| [`shop_prices.json`](server/data/shop_prices.json.md) | It holds the **official shop prices** (in cheese and fraises) of clothing, furs and shaman-object skins, downloaded from the Transformice fan wiki by `tools/fetch_shop_prices.py` — the only tool in the repo that goes online. |
| [`tribe_house.xml`](server/data/tribe_house.xml.md) | It is the **default tribe house map**: the XML level a tribe gets in its private room (the *tribe house*) until the tribe chooses another map. |

## `server/fashion`

| File | What it does |
|---|---|
| [`__init__.py`](server/fashion/__init__.py.md) | This file is empty (0 bytes). |
| [`handlers.py`](server/fashion/handlers.py.md) | This module handles the Fashion Squad packets. |
| [`store.py`](server/fashion/store.py.md) | This module is the storage and time logic for the Fashion Squad, the staff role that curates the shop. |

## `server/funcorp`

| File | What it does |
|---|---|
| [`__init__.py`](server/funcorp/__init__.py.md) | This file is empty (0 bytes). |
| [`effects.py`](server/funcorp/effects.py.md) | It stores the **FunCorp** effects of one room. |
| [`handlers.py`](server/funcorp/handlers.py.md) | It defines the FunCorp **chat commands** (`/funcorp`, `/changesize`, `/colormouse`, `/colornick`, `/changenick`, `/linkmice`, `/meep`, `/transformation`) and the two in-game packets those powers unlock: the meep explosion (`8,39`) and a transformation (`27,11`). |

## `server/game`

| File | What it does |
|---|---|
| [`__init__.py`](server/game/__init__.py.md) | This file is empty (0 bytes). |
| [`communities.py`](server/game/communities.py.md) | Transformice splits its players into *communities*: one logical server per language (English players, Brazilian players, French players...). |
| [`gameplay.py`](server/game/gameplay.py.md) | Handles the packets a player sends *during* a round: moving, dying, picking up the cheese, entering the hole (mouse hole = the finish line), the shaman placing objects, chatting, emotes, crouching, Défilante bonuses and asking to change room. |
| [`maps.py`](server/game/maps.py.md) | ## What this file does |
| [`messages.py`](server/game/messages.py.md) | Small helpers to show text to players in the chat box or in a pop-up window. |
| [`player.py`](server/game/player.py.md) | ## What this file does |
| [`room.py`](server/game/room.py.md) | ## What this file does |
| [`room_list.py`](server/game/room_list.py.md) | Builds the room list window the player opens from the chat bar. |
| [`translations.py`](server/game/translations.py.md) | Loads the game's official texts so the server can speak the player's language. |
| [`world.py`](server/game/world.py.md) | ## What this file does |

## `server/net`

| File | What it does |
|---|---|
| [`__init__.py`](server/net/__init__.py.md) | This file is empty (0 bytes). |
| [`dispatch.py`](server/net/dispatch.py.md) | It is the packet router. |
| [`opcodes.py`](server/net/opcodes.py.md) | It is the server's dictionary of packet codes ("opcodes"). |
| [`protocol.py`](server/net/protocol.py.md) | This is the "wire format" of the server: the exact way bytes travel between the Transformice client and the server. |
| [`security.py`](server/net/security.py.md) | It protects the server at the network edge against brute force and flooding, and it writes the security audit log. |
| [`tls.py`](server/net/tls.py.md) | It sets up TLS (the encryption layer behind HTTPS) for the game connection and keeps the certificate fresh without restarting the server. |

## `server/progression`

| File | What it does |
|---|---|
| [`__init__.py`](server/progression/__init__.py.md) | This file is empty (0 bytes). |
| [`handlers.py`](server/progression/handlers.py.md) | It holds the progression code that talks to the client: the shaman skill list packet, the two |
| [`rewards.py`](server/progression/rewards.py.md) | It applies the progression rules from `rules.py` to a live connected player. |
| [`rules.py`](server/progression/rules.py.md) | This is the pure "rule book" for player progression. |

## `server/shop`

| File | What it does |
|---|---|
| [`__init__.py`](server/shop/__init__.py.md) | This file is empty (0 bytes). |
| [`catalog.py`](server/shop/catalog.py.md) | This module describes *what the shop sells*. |
| [`gift_codes.py`](server/shop/gift_codes.py.md) | This module stores single-use gift codes in SQLite. |
| [`handlers.py`](server/shop/handlers.py.md) | This module is the network side of the shop. |
| [`inventory.py`](server/shop/inventory.py.md) | This module is one player's wallet and wardrobe. |

## `server/social`

| File | What it does |
|---|---|
| [`__init__.py`](server/social/__init__.py.md) | This file is empty (0 bytes). |
| [`chat.py`](server/social/chat.py.md) | It implements private chat over Tribulle: whispers (one-to-one messages), "silence mode" (refusing whispers from everyone or from non-friends) and chat channels (named chat rooms, independent from the game room). |
| [`friends.py`](server/social/friends.py.md) | It implements the "contacts" half of the Tribulle social protocol: changing your gender and avatar, the friend list (with online status and current room), adding and removing friends, marriage (proposal, answer, divorce) and the blacklist ("ignore list"). |
| [`handlers.py`](server/social/handlers.py.md) | It is the single entry point of the Tribulle social protocol. |
| [`tribulle.py`](server/social/tribulle.py.md) | This is the small toolbox shared by every "Tribulle" feature (friends, private chat, tribes). |

## `server/tribes`

| File | What it does |
|---|---|
| [`__init__.py`](server/tribes/__init__.py.md) | This file is empty (0 bytes). |
| [`house.py`](server/tribes/house.py.md) | It handles the *tribe house*: a private game room that belongs to a tribe (room name `*\x03<tribe name>`). |
| [`members.py`](server/tribes/members.py.md) | Five small lookup helpers that answer membership questions for the tribe code: "which tribe and rank does this player have?", "is this person online on the social network?", "which members of this tribe are online right now?", "find this member by name", and "does this tribe have more than one chief?". |
| [`requests.py`](server/tribes/requests.py.md) | It contains every tribe request of the Tribulle social protocol: creating a tribe, inviting and answering invitations, leaving, kicking, the tribe window (member list), ranks (assign, add, rename, delete, reorder, change rights), passing the chief role, dissolving, the greeting message, the tribe house map, the history log and tribe chat. |
| [`store.py`](server/tribes/store.py.md) | It is the persistence layer for tribes (the game's guilds/clans). |

## `(repo root)`

| File | What it does |
|---|---|
| [`.dockerignore`](.dockerignore.md) | It lists files and folders Docker must **not** send to the builder when building the image from this repo (`docker build .` or `compose.yaml`). |
| [`.gitignore`](.gitignore.md) | It tells Git which local files must never be committed: the live SQLite database and its copies, Python bytecode caches, macOS Finder files, and the TLS certificates folder (which contains a private key). |
| [`Dockerfile`](Dockerfile.md) | It describes how to build the container images of the game server. |
| [`compose.yaml`](compose.yaml.md) | It is the Docker Compose file for **local** container runs. |
| [`pyproject.toml`](pyproject.toml.md) | It only configures **Ruff**, the Python formatter and linter the project uses (`uvx ruff format && uvx ruff check`, see `README.md`). |

## `.github`

| File | What it does |
|---|---|
| [`dependabot.yml`](.github/dependabot.yml.md) | It tells GitHub's Dependabot bot to check, once a week, whether the two kinds of pinned dependencies in this repo have newer versions. |

## `.github/workflows`

| File | What it does |
|---|---|
| [`build.yml`](.github/workflows/build.yml.md) | It is a **reusable** GitHub Actions workflow: other workflows call it rather than GitHub triggering it directly. |
| [`ci.yml`](.github/workflows/ci.yml.md) | It is the **pull-request check**. |
| [`deploy.yml`](.github/workflows/deploy.yml.md) | It is the **manual deploy** to the cloud server. |

## `tools`

| File | What it does |
|---|---|
| [`auto_rejoin.py`](tools/auto_rejoin.py.md) | What this file does: a small Windows-only helper for collecting maps. |
| [`build_shop_catalog.py`](tools/build_shop_catalog.py.md) | What this file does: builds `server/data/shop_catalog.json`, the list of everything the private server's shop sells. |
| [`capture_maps.ps1`](tools/capture_maps.ps1.md) | What this file does: a Windows PowerShell script that records your own network traffic while you play the official Transformice, then hands the recording to `tools/extract_maps.py`, which pulls every map's XML out of it and saves it in the server database. |
| [`certs.py`](tools/certs.py.md) | What this file does: manages a small private certificate authority (CA) and short-lived TLS certificates for the game server, by driving the `openssl` command-line program (version 3.4 or newer). |
| [`extract_maps.py`](tools/extract_maps.py.md) | What this file does: reads a network capture file (`.pcap` or `.pcapng`) of your own connection to the official Transformice server, rebuilds the TCP byte streams from the captured packets, searches them for "new map" game packets `(5, 2)`, decompresses the map XML inside, and saves every map found into the `maps` table of the server's SQLite database. |
| [`fetch_consumables.py`](tools/fetch_consumables.py.md) | What this file does: downloads the list of released consumables (the items in a player's inventory bag: coins, chests, throwables, fireworks, costumes, pets, ...) from two pages of the Transformice fandom wiki, `Inventory` and `Chest`, and writes them to `server/data/consumables.json`. |
| [`fetch_shop_prices.py`](tools/fetch_shop_prices.py.md) | What this file does: downloads the official shop prices from the Transformice fandom wiki and writes them to `server/data/shop_prices.json`. |
| [`gen_codes.py`](tools/gen_codes.py.md) | What this file does: a command-line script that creates single-use gift codes (the ones players type with `/code XXXX-XXXX-XXXX` in game to get a reward), or lists the codes that nobody has used yet. |
| [`maps_sync.py`](tools/maps_sync.py.md) | What this file does: copies custom maps from one server database to another without touching player accounts. |
| [`set_role.py`](tools/set_role.py.md) | What this file does: a tiny command-line script that gives staff roles (moderator, admin, map crew, ...) to an account, or removes all of them, by writing straight into the server's SQLite database (`server/accounts.db`). |

## `tests`

| File | What it does |
|---|---|
| [`support.py`](tests/support.py.md) | ## What this file does |
| [`test_accounts.py`](tests/test_accounts.py.md) | ## What this file does |
| [`test_auto_rejoin.py`](tests/test_auto_rejoin.py.md) | ## What this file does |
| [`test_build_shop_catalog.py`](tests/test_build_shop_catalog.py.md) | ## What this file does |
| [`test_commands.py`](tests/test_commands.py.md) | ## What this file does |
| [`test_communities.py`](tests/test_communities.py.md) | ## What this file does |
| [`test_extract_maps.py`](tests/test_extract_maps.py.md) | ## What this file does |
| [`test_fashion.py`](tests/test_fashion.py.md) | ## What this file does |
| [`test_gift_codes.py`](tests/test_gift_codes.py.md) | ## What this file does |
| [`test_inventory.py`](tests/test_inventory.py.md) | ## What this file does |
| [`test_login_rules.py`](tests/test_login_rules.py.md) | ## What this file does |
| [`test_logs.py`](tests/test_logs.py.md) | ## What this file does |
| [`test_maps_sync.py`](tests/test_maps_sync.py.md) | ## What this file does |
| [`test_mode_stats.py`](tests/test_mode_stats.py.md) | What this file does: end-to-end tests for the per-game-mode statistics (racing, survivor, défilante, bootcamp). |
| [`test_nicknames.py`](tests/test_nicknames.py.md) | What this file does: a small, pure unit test (no server, no network, no database) for `server/accounts/nicknames.py`, the module that turns a player name into the `Name#0000` form the game shows. |
| [`test_progress.py`](tests/test_progress.py.md) | What this file does: pure unit tests (no server, no database) for the progression rules in `server/progression/rules.py`: the shaman experience curve, how total XP turns into a level, which shaman skills a player may upgrade, which titles a player has unlocked (from cheese, firsts, bootcamp completions and admin role), and which mode-stat badges they earned. |
| [`test_protocol.py`](tests/test_protocol.py.md) | What this file does: pure unit tests for the wire format in `server/net/protocol.py` — how numbers and strings are turned into bytes and back, how the old "legacy" text packets look, and how each packet is framed (length-prefixed) on the TCP stream. |
| [`test_racing.py`](tests/test_racing.py.md) | What this file does: tests racing rooms and custom (extracted) maps. |
| [`test_room_list.py`](tests/test_room_list.py.md) | What this file does: one end-to-end test for the room list window (the list of open rooms per game mode that the player opens from the chat bar). |
| [`test_rotation.py`](tests/test_rotation.py.md) | What this file does: tests the map rotation rules — which map categories each room type plays, in what order, how many shamans each category has, and how long each round lasts. |
| [`test_security.py`](tests/test_security.py.md) | What this file does: tests the server's abuse protections and password storage. |
| [`test_server.py`](tests/test_server.py.md) | What this file does: end-to-end tests that start the real game server on a random local port and talk to it through real TCP sockets using the scripted fake client from `tests/support.py`. |
| [`test_shop_model.py`](tests/test_shop_model.py.md) | What this file does: pure unit tests (no server, no network) for the shop's data model: how clothing and shaman-item ids are encoded, that the shipped catalog file loads with the expected entries, which furs give a badge or must be downloaded by the client, and how a player's `Inventory` behaves — starting money and look, the look string with colours, paying with cheese or strawberries, wearing/removing clothes and furs, one skin per shaman object, banners, fur badges, and saving/loading the inventory through JSON. |
| [`test_social.py`](tests/test_social.py.md) | What this file does: end-to-end tests for the social features carried by the Tribulle sub-protocol: the connection info sent at login, friends (add, mutual friendship, online status and room, remove), connect/disconnect notices, the blacklist (ignore list), whispers (private messages) with silence mode, blacklist and mute rules, chat channels, the "not in a tribe" case, and marriage (propose, accept, refuse, expire, divorce, soulmate on the profile). |
| [`test_tls.py`](tests/test_tls.py.md) | What this file does: tests encrypted connections (TLS) end to end. |
| [`test_tribes.py`](tests/test_tribes.py.md) | What this file does: end-to-end tests for tribes (the game's guilds/clans), all driven through the Tribulle social protocol plus a few chat commands. |
| [`test_tribulle_ids.py`](tests/test_tribulle_ids.py.md) | What this file does: a cross-check between this server and the decompiled game client. |
