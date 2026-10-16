# server/game/world.py

## What this file does

`World` is the single object that holds everything the server shares between connections: the account store, the shop catalog, the map library, the connection throttle, the per-feature stores (fashion, gift codes, tribes), every open `Room`, the chat channels, and a handful of short-lived "pending request" tables (marriage proposals, tribe and tribe-house invites, trade requests). It also hands out player ids and offers lookups such as "is this name online?". One `World` is created at start-up and every `Player` keeps a reference to it (`player.world`).

## Where it fits

| Direction | Files |
|---|---|
| Creates it | `server/app.py` (`World(Accounts(args.db), Catalog.load(), Maps.load(args.db))`), and many tests: `tests/test_racing.py`, `tests/test_security.py`, `tests/test_inventory.py`, `tests/test_communities.py`, `tests/test_room_list.py`, ... (usually through `tests/support.py`) |
| Type-imports it | `server/game/player.py`, `server/game/room.py`, `server/commands/admin.py`, `server/fashion/handlers.py`, `server/social/friends.py`, `server/tribes/house.py`, `server/tribes/members.py`, `server/tribes/requests.py` |
| Uses its fields | `server/accounts/login.py` (`password_checks`, `online_names`, `is_online`), `server/social/friends.py` and `server/social/handlers.py` (`proposals`, `house_invites`, `channels`), `server/tribes/requests.py` (`tribe_invites`), `server/tribes/house.py` (`house_invites`, `find_player`), `server/consumables/trade.py` (`trade_requests`), `server/commands/admin.py` (`stopped`, `shutdown_task`), `server/app.py` (`stopped`) |
| Depends on | `server/accounts/nicknames.py`, `server/accounts/store.py`, `server/fashion/store.py`, `server/game/maps.py`, `server/game/room.py`, `server/net/security.py`, `server/shop/catalog.py`, `server/shop/gift_codes.py`, `server/social/chat.py`, `server/tribes/store.py` |

```mermaid
flowchart LR
    app[server/app.py] -->|creates| W[World]
    W --> A[Accounts]
    W --> C[Catalog]
    W --> M[Maps]
    W --> T[Throttle]
    W --> F[Fashion / GiftCodes / Tribes]
    W --> CH[Channels]
    W -->|rooms dict| R[Room]
    R -->|players list| P[Player]
    P -->|player.world| W
```

## Key ideas

| Term | Meaning |
|---|---|
| asyncio | Python's built-in library for running many network connections in one thread. Code `await`s instead of blocking. |
| asyncio.Semaphore | A counter that lets at most N coroutines into an `async with` block at once; the others wait their turn. |
| asyncio.Event | A flag coroutines can `await` until someone calls `.set()`. |
| asyncio.Task | A coroutine scheduled to run in the background on the event loop. |
| `itertools.count(1)` | An endless iterator 1, 2, 3, ...; `next()` gives the next number. |
| Generator (`yield from`) | A function that produces values lazily, one at a time, instead of building a list. |
| `TYPE_CHECKING` | A constant that is `True` only for type checkers (mypy), never at runtime. Imports under it avoid circular-import errors. |
| `name_key` | Turns a player name into its lookup key: removes the `#0000` tag and lower-cases it, so `Kay#0095` and `kay` match. |
| Room | One game room (a map, a round timer, a list of mice). See `server/game/room.py`. |
| Tribe | The game's guild/clan. A tribe has a "tribe house", a private room. |
| Tribulle | The game's social sub-protocol (friends, tribes, whispers), packet (60,3). |

## Walkthrough

### Lines 1–1 — module docstring

```python
"""Server-wide state: rooms, player ids, the accounts, tribes and the shop catalog."""
```

- One-sentence description of the module: this file holds server-wide state.

### Lines 3–3 — postponed annotations

```python
from __future__ import annotations
```

- `from __future__ import annotations` makes Python store type hints as strings instead of evaluating them. That lets the file write `Player` in hints even though `Player` is only imported for type checkers (line 21).

### Lines 5–7 — standard library imports

```python
import asyncio
import itertools
from typing import TYPE_CHECKING, Dict, Iterator, Optional, Set
```

- `asyncio` gives the `Semaphore`, `Event` and `Task` types used below.
- `itertools` gives `count`, the player-id generator.
- `typing` names are used only in hints: `Dict`, `Iterator`, `Optional`, `Set`, plus `TYPE_CHECKING`.

### Lines 9–18 — project imports

```python
from server.accounts.nicknames import name_key
from server.accounts.store import Accounts
from server.fashion.store import Fashion
from server.game.maps import Maps
from server.game.room import Room
from server.net.security import Throttle
from server.shop.catalog import Catalog
from server.shop.gift_codes import GiftCodes
from server.social.chat import Channels
from server.tribes.store import Tribes
```

- `name_key` (`server/accounts/nicknames.py`): case-insensitive, tag-less name comparison.
- `Accounts` (`server/accounts/store.py`): the SQLite account store; its `.path` is reused below for the other stores.
- `Fashion` (`server/fashion/store.py`), `GiftCodes` (`server/shop/gift_codes.py`), `Tribes` (`server/tribes/store.py`): SQLite-backed stores that all live in the same database file.
- `Maps` (`server/game/maps.py`): the in-memory map library.
- `Room` (`server/game/room.py`): created on demand by `room()`.
- `Throttle` (`server/net/security.py`): per-IP connection / login limits.
- `Catalog` (`server/shop/catalog.py`): the shop item list.
- `Channels` (`server/social/chat.py`): named chat channels players can join.

### Lines 20–21 — type-only import of Player

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `Player` imports `World` (indirectly through `room.py`) and `World` mentions `Player`; importing it for real would create an import cycle. Inside `if TYPE_CHECKING:` the import only exists for the type checker.

### Lines 23–23 — password-check limit

```python
CONCURRENT_PASSWORD_CHECKS = 2
```

- At most 2 password hashes run at the same time. Hashing (PBKDF2, about 0.25 s each according to `server/accounts/login.py`) runs in worker threads; this cap stops a burst of logins from using every CPU core.

### Lines 26–29 — class and constructor signature

```python
class World:
    def __init__(
        self, accounts: Accounts, catalog: Catalog, maps: Optional[Maps] = None, throttle: Optional[Throttle] = None
    ):
```

- `World` takes the two things it cannot build itself (`accounts`, `catalog`) and two optional ones.
- `maps` defaults to an empty `Maps()` (tests that do not care about maps skip it).
- `throttle` defaults to a fresh `Throttle()`; `tests/test_security.py` passes one with a fake clock.

### Lines 30–33 — core services

```python
        self.accounts, self.catalog = accounts, catalog
        self.throttle = throttle or Throttle()
        self.password_checks = asyncio.Semaphore(CONCURRENT_PASSWORD_CHECKS)
        self.maps = maps or Maps()
```

- Line 30 stores the account store and catalog in one tuple assignment.
- Line 31: `throttle or Throttle()` uses the given throttle or creates a default one.
- Line 32 creates the semaphore described on line 23. Creating an asyncio primitive here is fine because `World` is always built inside, or just before, the running event loop.
- Line 33: same "given or empty" pattern for the map library.

### Lines 34–36 — stores that share the database file

```python
        self.fashion = Fashion(accounts.path)
        self.gift_codes = GiftCodes(accounts.path)
        self.tribes = Tribes(accounts.path)
```

- `Fashion`, `GiftCodes` and `Tribes` all open the same SQLite file as the accounts (`accounts.path`, normally `server/accounts.db`). One file, several tables.

### Lines 37–40 — rooms, id counter, stop flag, channels

```python
        self.rooms: Dict[str, Room] = {}
        self._player_ids = itertools.count(1)
        self.stopped = asyncio.Event()
        self.channels = Channels()
```

- `rooms` maps the full room key (for example `en-1`, `br-racing2`, or `*\x03MyTribe` for a tribe house) to its `Room`.
- `_player_ids` starts at 1; each connection takes the next number (line 48). Ids are never reused while the server runs.
- `stopped` is set when the server must shut down (signal handler in `server/app.py`, or `/shutdown` in `server/commands/admin.py`); `app.py` awaits it.
- `channels` keeps the custom chat channels.

### Lines 41–44 — pending request tables

```python
        self.proposals: Dict[str, str] = {}
        self.tribe_invites: Dict[str, Dict[str, int]] = {}  # invitee -> inviter -> tribe id
        self.house_invites: Dict[str, Set[int]] = {}  # guest -> tribe ids
        self.trade_requests: Dict[int, int] = {}
```

- `proposals`: proposer name key -> target name key, for marriage requests (`server/social/friends.py`). One pending proposal per proposer.
- `tribe_invites`: invitee -> {inviter -> tribe id} (`server/tribes/requests.py`). Nested so one player can hold invitations from several people.
- `house_invites`: guest -> set of tribe ids whose house they may enter (`server/tribes/house.py`).
- `trade_requests`: requesting player id -> target player id (`server/consumables/trade.py`). Keyed by numeric id, not name.
- All of these live only in memory: a restart forgets them.

### Lines 45–45 — shutdown task

```python
        self.shutdown_task: Optional[asyncio.Task] = None
```

- Holds the countdown task started by `/shutdown`; `/shutdown` can cancel it (`server/commands/admin.py`). `None` when no shutdown is scheduled.

### Lines 47–48 — next_player_id

```python
    def next_player_id(self) -> int:
        return next(self._player_ids)
```

- Returns 1, 2, 3, ... on each call. Called once per connection in `Player.__init__`.

### Lines 50–52 — players()

```python
    def players(self) -> Iterator[Player]:
        for room in self.rooms.values():
            yield from room.players
```

- A generator over every player that is inside a room. It walks each room and yields its players.
- A connection that has not joined a room yet (still on the login screen) is *not* listed.

### Lines 54–55 — online_names()

```python
    def online_names(self) -> Set[str]:
        return {player.name for player in self.players()}
```

- A set of the exact names of everyone in a room. Used by `server/accounts/login.py` to pick a free guest name.

### Lines 57–58 — is_online()

```python
    def is_online(self, name: str) -> bool:
        return self.find_player(name) is not None
```

- `True` when `find_player` finds someone. Used at login to refuse a second session of the same account.

### Lines 60–62 — find_player()

```python
    def find_player(self, name: str) -> Optional[Player]:
        key = name_key(name)
        return next((player for player in self.players() if name_key(player.name) == key), None)
```

- Line 61 normalises the searched name once.
- Line 62 scans every player and returns the first whose normalised name matches, or `None` (`next(..., None)` supplies the default). This is a linear scan: fine for a small server.

### Lines 64–67 — room() — get or create

```python
    def room(self, name: str) -> Room:
        if name not in self.rooms:
            self.rooms[name] = Room(self, name)
        return self.rooms[name]
```

- Returns the room with that exact key, creating it if needed. Creating a `Room` immediately starts its round loop task (see `room.py`), so this must run inside the event loop.
- Callers (mainly `Player.join_room`) pass a key already combined with the community, e.g. `en-1`.
- Rooms remove themselves from `self.rooms` when their round loop ends because they are empty (`Room.run_rounds`).

## How it behaves at runtime

A player logs in and joins room `1`:

1. `server/app.py` accepted the TCP connection and built `Player(world, reader, writer)`; the constructor called `world.next_player_id()` and got, say, `7`.
2. After login, `server/accounts/login.py` checks `world.is_online(name)` (scans all rooms) and then calls `player.join_room('1')`.
3. `Player.join_room` turns `'1'` into `'en-1'` and calls `world.room('en-1')`.
4. If no one is in `en-1`, `world.room` creates `Room(world, 'en-1')`, stores it in `world.rooms` and returns it; the room's round loop starts.
5. Later, when the last player leaves, the room's loop ends and runs `world.rooms.pop('en-1', None)`.

```mermaid
sequenceDiagram
    participant L as login.py
    participant P as Player
    participant W as World
    participant R as Room
    L->>W: is_online(name)?
    W-->>L: False
    L->>P: join_room('1')
    P->>W: room('en-1')
    W->>R: Room(world, 'en-1') (new)
    W-->>P: room
    P->>R: add_player(player)
```

## Gotchas

- **Only players in rooms count as online.** `players()`, `online_names()`, `is_online()` and `find_player()` look through rooms. Between connecting and joining the first room, a player is invisible to them.
- **Linear scans.** `find_player` and `is_online` walk every player on every call. Fine for a hobby server; a name -> player dict would be needed for thousands of players.
- **`room()` starts a task.** Calling it outside a running event loop raises `RuntimeError: no running event loop` (from `asyncio.create_task` in `Room.__init__`). Tests that create rooms cancel `room.round_task` in their cleanup.
- **Pending tables are in memory only** and are cleaned up by their feature modules (for example `social.handlers.on_logout`, `trade.forget`). If you add a new one, also clean it on logout.
- **Keys differ per table.** `proposals`, `tribe_invites` and `house_invites` use `name_key` strings; `trade_requests` uses numeric player ids.
- **Ids grow forever.** They are sent to the client as 32-bit signed integers, so in theory they overflow after about 2.1 billion connections without a restart.
