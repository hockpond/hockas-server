# server/game/player.py

## What this file does

`Player` represents one connected game client. It owns the TCP stream, runs the read loop that turns incoming frames into handler calls, and holds all session state: name, room, scores, round flags (dead / finished / has cheese / shaman), wallet and wardrobe, consumables, social flags, staff roles and login bookkeeping. It also knows how to describe itself to other clients (`player_info`, the entry in the room's player list), how to move between rooms, and how to clean up when the connection drops.

## Where it fits

| Direction | Files |
|---|---|
| Creates it | `server/app.py` (`asyncio.start_server(lambda reader, writer: Player(world, reader, writer).run(), ...)`) |
| Fills it after login | `server/accounts/login.py` (name, roles, xp, inventory, `logged_in = True`, then `join_room`) |
| Reads/changes its fields | almost every handler module: `server/game/gameplay.py`, `server/game/room.py`, `server/game/messages.py`, `server/game/room_list.py`, `server/commands/*.py`, `server/consumables/*.py`, `server/funcorp/*.py`, `server/progression/*.py`, `server/shop/handlers.py`, `server/fashion/handlers.py`, `server/social/*.py`, `server/tribes/*.py`; tests such as `tests/test_logs.py`, `tests/test_inventory.py` |
| Depends on | `server/accounts/roles.py`, `server/consumables/items.py`, `server/consumables/trade.py`, `server/game/communities.py`, `server/net/dispatch.py`, `server/net/opcodes.py`, `server/net/protocol.py`, `server/net/security.py`, `server/shop/inventory.py`, `server/social/handlers.py` |

```mermaid
flowchart LR
    app[server/app.py] -->|new connection| P[Player.run]
    P -->|read_frame| proto[net/protocol.py]
    P -->|ROUTES lookup| disp[net/dispatch.py]
    disp -->|handler player, packet| H[feature handlers]
    P -->|join_room| W[World.room] --> R[Room.add_player]
    P -->|on_disconnected| S[social.on_logout / trade.forget / Room.remove_player]
```

## Key ideas

| Term | Meaning |
|---|---|
| Frame | One length-prefixed message on the TCP stream. Client to server: varint length, one sequence byte (ignored), then the packet. |
| Varint / LEB128 | A variable-length integer: 7 bits per byte, the top bit means "more bytes follow". Small numbers take one byte. |
| Packet code | The first two bytes of a packet, a `(category, code)` pair such as `(4, 4)` for movement. |
| `ROUTES` | Dict from packet code to a `Route(handler, saves_inventory)`, filled by `@handles(code)` in the handler modules. |
| `PacketReader` / `Packet` | Read fields from incoming bytes / build an outgoing packet by chaining `.utf()`, `.int()`, `.short()`, `.byte()`, `.bool()`, `.raw()`. `utf` is a 2-byte length plus UTF-8 bytes; `short` is 2 bytes; `int` is 4 bytes, big-endian. |
| `asyncio.StreamReader` / `StreamWriter` | asyncio's read and write halves of a TCP connection. `writer.write` buffers bytes; `await writer.drain()` waits until the buffer has room. |
| `call_later` | Schedules a plain function to run after N seconds on the event loop; returns a handle you can `.cancel()`. |
| `time.monotonic()` | A clock that never jumps backwards (unlike wall-clock time); good for measuring durations. |
| `@property` | Makes a method readable like an attribute (`player.is_guest`, no parentheses). |
| IntEnum | An enum whose members are also ints (`Role.ADMIN == 10`). `player.roles` stores plain ints, and `Role.ADMIN in roles` works because of that. |
| Guest | A player without an account. Guest names start with `*` (default `*Souris`, "mouse" in French); guest data is never saved. |
| Shaman / cheese | The helper mouse with building powers / the item mice carry to the hole. |
| FunCorp | Staff who apply fun effects (nickname, fur colour, name colour, size) to players in a room; see `server/funcorp/effects.py`. |
| Tribulle | The social sub-protocol (friends, tribe, whispers). `tribulle_online` is True once the client has opened it. |
| Audit log | Security event log written by `server/net/security.audit`. |

## Walkthrough

### Lines 1–1 — module docstring

```python
"""One connected client: connection loop, session state and what the room needs to know about it."""
```

- One connected client: its connection loop, session state, and what the room needs to know.

### Lines 3–3 — postponed annotations

```python
from __future__ import annotations
```

- Type hints become strings, so `Room`, `World` and `Effects` can be named even though they are only imported for type checkers.

### Lines 5–8 — standard library imports

```python
import asyncio
import logging
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Set
```

- `asyncio`: stream types, the event loop, tasks and exceptions.
- `logging`: error and debug lines.
- `time`: `monotonic()` for session length.
- `typing`: hint helpers.

### Lines 10–19 — project imports

```python
from server.accounts.roles import Role
from server.consumables.items import active
from server.consumables.trade import Trade, forget
from server.game import communities
from server.net.dispatch import ROUTES
from server.net.opcodes import Incoming
from server.net.protocol import Packet, PacketReader, frame, read_frame
from server.net.security import audit
from server.shop.inventory import DEFAULT_FUR_COLOR, GUEST_CHEESE, GUEST_FRAISE, STARTING_CONSUMABLES, Inventory
from server.social import handlers as social
```

- `Role` (`server/accounts/roles.py`): staff roles (`ADMIN = 10`, `MODERATOR = 5`, ...).
- `active` (`server/consumables/items.py`): returns a timed effect's value (`costume`, `pet`) if it has not expired.
- `Trade`, `forget` (`server/consumables/trade.py`): the item-trade object, and the function that cancels a player's trade and pending trade requests.
- `communities` (`server/game/communities.py`): turns `1` into `en-1` and similar.
- `ROUTES` (`server/net/dispatch.py`): the packet-handler table.
- `Incoming` (`server/net/opcodes.py`): incoming packet codes; `Incoming.UNLOGGED` lists codes never debug-logged.
- `Packet`, `PacketReader`, `frame`, `read_frame` (`server/net/protocol.py`): wire format.
- `audit` (`server/net/security.py`): security event log.
- From `server/shop/inventory.py`: `DEFAULT_FUR_COLOR` (`0x78583A`, brown), `GUEST_CHEESE`/`GUEST_FRAISE` (100 each), `STARTING_CONSUMABLES` (`{0: 10}`, ten fireworks), and `Inventory` (wallet, wardrobe, look).
- `social` (`server/social/handlers.py`): friend/tribe notifications on room change and logout.

### Lines 21–24 — type-only imports

```python
if TYPE_CHECKING:
    from server.funcorp.effects import Effects
    from server.game.room import Room
    from server.game.world import World
```

- Imported only for the type checker to avoid circular imports (`room.py` and `world.py` import things that import `player.py`).

### Lines 26–26 — logger

```python
log = logging.getLogger(__name__)
```

- A logger named `server.game.player`.

### Lines 28–33 — constants

```python
GUEST_PREFIX = '*'
GUEST_NAME = GUEST_PREFIX + 'Souris'
SHAMAN_COLOR = 0x95D9D6
NO_NAME_COLOR = -1  # 0 would paint the name black
LOG_BUDGET = 5  # error lines one connection may cause, so a client can't flood the log
DEBUG_PAYLOAD_BYTES = 48
```

- `GUEST_PREFIX = '*'`: any name starting with it is a guest.
- `GUEST_NAME = '*Souris'`: the name before login.
- `SHAMAN_COLOR = 0x95D9D6`: light teal shaman feather colour sent in `player_info`.
- `NO_NAME_COLOR = -1`: "no custom name colour". The comment explains why not 0: 0 is a real colour (black).
- `LOG_BUDGET = 5`: how many error log lines one connection may cause (see `may_log`).
- `DEBUG_PAYLOAD_BYTES = 48`: debug logging prints at most the first 48 payload bytes.

### Lines 36–40 — constructor: connection, id, name

```python
class Player:
    def __init__(self, world: World, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.world, self.reader, self.writer = world, reader, writer
        self.id = world.next_player_id()
        self.name = GUEST_NAME
```

- Stores the world and the two stream halves.
- `self.id` is a new unique number from `World.next_player_id()`; it identifies the mouse on the wire for the whole session.
- `self.name` starts as `*Souris` until login replaces it.

### Lines 41–47 — room, score, title, ping, round points

```python
        self.room: Optional[Room] = None
        self.score = 0
        self.title = 0
        self.title_stars = 1
        self.ping_sequence = 0
        self.ping_sent_at: Optional[float] = None
        self.round_points = 0
```

- `room`: the current `Room` or `None` before the first join.
- `score`: points shown in the player list (holes, survivor, racing...).
- `title`, `title_stars`: chosen title id and its star count (set at login and by `server/progression/handlers.py`).
- `ping_sequence`, `ping_sent_at`: used by the `/ping` command (`server/commands/player.py`) to measure latency.
- `round_points`: points earned this round only (défilante).

### Lines 48–52 — bonuses, gender, social

```python
        self.collected_bonuses: Set[int] = set()
        self.gender = 0
        self.tribulle_online = False
        self.tribe_window: Optional[bool] = None  # open: True lists offline members too
        self.soulmate = ''
```

- `collected_bonuses`: ids of défilante bonuses taken this round, so each counts once.
- `gender`: 0, 1 (female, used by translations in `server/game/messages.py`) or 2.
- `tribulle_online`: the client has opened the social protocol; friends and tribe mates see this player as online only when True.
- `tribe_window`: `None` when the tribe window is closed; `True`/`False` when open (True also lists offline members).
- `soulmate`: the married partner's name, or empty.

### Lines 53–55 — consumables and trade

```python
        self.consumables: Dict[int, int] = dict(STARTING_CONSUMABLES)
        self.quickbar: List[int] = []
        self.trade: Optional[Trade] = None
```

- `consumables`: item id -> amount. `dict(...)` copies the starting dict so players do not share it.
- `quickbar`: item ids pinned to the consumable bar.
- `trade`: the active trade with another player, if any.

### Lines 56–61 — position, timed effects, paint, silence

```python
        self.x = self.y = 0
        self.facing_right = True
        self.timed: Dict[str, List[int]] = {}
        self.paint_color: Optional[int] = None
        self.silence = 1
        self.silence_reason = ''
```

- `x`, `y`, `facing_right`: last known position and direction, updated from movement packets in `server/game/gameplay.py`; used e.g. to place thrown items.
- `timed`: key -> `[value, expiry_unix_time]` for timed effects such as `costume` and `pet` (read with `active()`).
- `paint_color`: colour of the active paint item, or `None`.
- `silence`, `silence_reason`: whisper privacy mode and message (`server/social/chat.py`); `1` is the "off" value there.

### Lines 62–66 — language, community, roles, playtime

```python
        self.language = 'en'
        self.community = 'en'
        self.roles: List[int] = []
        self.playtime = 0
        self.connected_at = time.monotonic()
```

- `language`: language for translated server messages. `community`: which room group the player belongs to (`en`, `br`, ...). Both are set from the client's language packet in `server/accounts/login.py`.
- `roles`: staff role numbers loaded from the account.
- `playtime`: total seconds played before this session (from the account).
- `connected_at`: start of this session, on the monotonic clock.

### Lines 67–68 — client IP

```python
        peer = writer.get_extra_info('peername')
        self.ip: str = peer[0] if peer else ''
```

- `get_extra_info('peername')` returns `(ip, port)` for TCP (or `None` in some cases, e.g. fake test writers). The IP feeds the throttle and the audit log.

### Lines 69–73 — login bookkeeping

```python
        self.logged_in = False
        self.log_budget = LOG_BUDGET
        self.refusal_logged = False
        self.checking_password = False
        self.password_task: Optional[asyncio.Task] = None
```

- `logged_in`: set True by `finish_login` in `server/accounts/login.py`.
- `log_budget`: remaining allowed error log lines.
- `refusal_logged`: lets `login.py` log a refused login only once per connection.
- `checking_password`, `password_task`: a password check runs in the background (`run_password_check` in `login.py`); while it runs, a second login attempt is ignored.

### Lines 74–78 — progression, wallet, captcha, round flags

```python
        self.xp = 0
        self.skills: Dict[int, int] = {}
        self.inventory = Inventory(cheese=GUEST_CHEESE, strawberries=GUEST_FRAISE)
        self.captcha: Optional[str] = None
        self.is_dead = self.has_finished = self.has_cheese = self.is_shaman = False
```

- `xp`, `skills` (skill id -> level): loaded at login.
- `inventory`: guests start with 100 cheese and 100 strawberries (fraise is the premium currency).
- `captcha`: the expected text of the current sign-up captcha image; cleared after one guess.
- Line 78 sets four round flags at once: dead, reached the hole, carrying cheese, is shaman.

### Lines 80–82 — is_guest

```python
    @property
    def is_guest(self) -> bool:
        return self.name.startswith(GUEST_PREFIX)
```

- A guest is anyone whose name starts with `*`. Guests are never saved to the database.

### Lines 84–85 — has_role(*roles)

```python
    def has_role(self, *roles: Role) -> bool:
        return Role.ADMIN in self.roles or any(role in self.roles for role in roles)
```

- True if the player is an admin (admins pass every role check) or has any of the requested roles.
- `*roles` lets callers pass several, e.g. `has_role(Role.MODERATOR, Role.ARBITRE)`.

### Lines 87–88 — session_seconds()

```python
    def session_seconds(self) -> int:
        return int(time.monotonic() - self.connected_at)
```

- Seconds since connecting, rounded down. Added to `playtime` on disconnect and in `/playtime`-style displays.

### Lines 90–92 — is_playing

```python
    @property
    def is_playing(self) -> bool:
        return not self.is_dead and not self.has_finished
```

- A mouse is "playing" while it is neither dead nor finished. Rooms use this to decide when a round can end.

### Lines 94–95 — funcorp_effects()

```python
    def funcorp_effects(self) -> Optional[Effects]:
        return self.room.funcorp.get(self) if self.room else None
```

- The FunCorp effects applied to this player in their current room, or `None` (no room or no effects).

### Lines 97–100 — display_name

```python
    @property
    def display_name(self) -> str:
        effects = self.funcorp_effects()
        return effects.nickname if effects and effects.nickname else self.name
```

- The FunCorp nickname if one is set, otherwise the real name. Used in chat and in the player list.

### Lines 102–105 — reset_round_state()

```python
    def reset_round_state(self) -> None:
        self.is_dead = self.has_finished = self.has_cheese = self.is_shaman = False
        self.round_points = 0
        self.collected_bonuses = set()
```

- Clears the four round flags, the round points and the collected bonuses. Called for every player at the start of each round and on joining a room.
- A *new* set is assigned (not `.clear()`), which is equivalent here.

### Lines 107–109 — room_in_round(round_code)

```python
    def room_in_round(self, round_code: int) -> Optional[Room]:
        """The player's room if `round_code` is its current round (packets from a previous map are ignored)."""
        return self.room if self.room is not None and round_code == self.room.round_code else None
```

- Many in-round packets carry the round code the client believes is current. If it does not match the room's, the packet belongs to a previous map (a late packet) and is ignored by returning `None`.
- Used by movement, death, cheese and hole handlers in `server/game/gameplay.py`.

### Lines 111–112 — send(packet)

```python
    def send(self, packet: Packet) -> None:
        self.writer.write(frame(packet))
```

- Frames the packet (varint length + bytes) and puts it in the write buffer. It does not wait; the read loop calls `drain()` after each handled packet.

### Lines 114–119 — join_room(name)

```python
    def join_room(self, name: str) -> None:
        forget(self)
        if self.room:
            self.room.remove_player(self)
        self.world.room(communities.room_key(name, self.community)).add_player(self)
        social.on_room_changed(self)
```

- Line 115: cancel any trade (a trade cannot continue across rooms).
- Lines 116–117: leave the current room, if any.
- Line 118: turn the typed name into the full key with the player's community (`1` -> `en-1`; names starting with `*` stay global), get or create that room, and join it.
- Line 119: tell friends and tribe mates where the player is now.
- Called by `server/accounts/login.py`, `server/tribes/house.py`, room commands and the room-join packet handler.

### Lines 121–128 — save_inventory()

```python
    def save_inventory(self) -> None:
        if not self.is_guest:
            self.world.accounts.save_inventory(
                self.name,
                self.inventory.cheese,
                self.inventory.strawberries,
                self.inventory.to_dict(self.world.catalog.fur_badges),
            )
```

- Persists cheese, strawberries and the wardrobe (as a dict) for account holders; guests are skipped.
- `to_dict(self.world.catalog.fur_badges)` needs the fur-badge list from the catalog to serialise the inventory.
- Called automatically after handlers registered with `saves_inventory=True` (line 205) and directly by a few modules.

### Lines 130–133 — look_string()

```python
    def look_string(self) -> str:
        costume = active(self, 'costume')
        look = self.inventory.look_string()
        return look if costume is None else f'{costume};' + look.split(';', 1)[1]
```

- The look string is `fur;item,item,...` (fur id first, then worn items).
- If an active costume is present, it replaces the fur part: `split(';', 1)[1]` keeps everything after the first `;`.

### Lines 135–139 — player_info() — prepare effects

```python
    def player_info(self) -> bytes:
        """One entry of the player list (client: PlayerInfo); field order must match it exactly."""
        effects = self.funcorp_effects()
        fur_color = DEFAULT_FUR_COLOR if not effects or effects.fur_color is None else effects.fur_color
        name_color = NO_NAME_COLOR if not effects or effects.name_color is None else effects.name_color
```

- Builds one entry of the room's player list. The docstring warns: the field order must match the client's `PlayerInfo` reader exactly, or the client misreads everything after the mismatch.
- Lines 138–139 pick the fur and name colours: FunCorp overrides if set, otherwise defaults.

### Lines 140–159 — player_info() — the fields

```python
        return bytes(
            Packet()
            .utf(self.display_name)
            .int(self.id)
            .bool(self.is_shaman)
            .byte(int(not self.is_playing))
            .short(self.score)
            .byte(int(self.has_cheese))
            .short(self.title)
            .byte(self.title_stars)
            .byte(self.gender)
            .utf('')  # avatar
            .utf(self.look_string())
            .bool(False)
            .int(fur_color)
            .int(SHAMAN_COLOR)
            .int(0)
            .int(name_color)
            .raw(b'\x00')
        )
```

| Line | Field | Value |
|---|---|---|
| 142 | name (utf) | display name |
| 143 | id (int) | player id |
| 144 | is shaman (bool) | |
| 145 | dead (byte) | 1 if not playing (dead or finished) |
| 146 | score (short) | |
| 147 | has cheese (byte) | |
| 148 | title id (short) | |
| 149 | title stars (byte) | |
| 150 | gender (byte) | |
| 151 | avatar (utf) | always empty |
| 152 | look (utf) | `look_string()` |
| 153 | bool | always False (meaning not documented in the code) |
| 154 | fur colour (int) | |
| 155 | shaman colour (int) | `SHAMAN_COLOR` |
| 156 | int | always 0 (meaning not documented in the code) |
| 157 | name colour (int) | -1 for none |
| 158 | raw byte | `0x00` terminator/flag expected by the client |

- `bytes(Packet()...)`: a `Packet` with no code, used just as a byte builder; the result is spliced into other packets with `.raw()`.

### Lines 161–166 — run() — connection limit

```python
    async def run(self) -> None:
        throttle = self.world.throttle
        if not throttle.connect(self.ip):
            audit('connection_refused', ip=self.ip)
            self.writer.close()
            return
```

- Entry point of the connection, run as an asyncio task by `server/app.py`.
- Lines 163–166: `throttle.connect(ip)` refuses public IPs that already have too many open connections (10 by default). A refusal is audited, the socket closed, and the method returns. Local/private IPs are never limited.

### Lines 167–169 — run() — login deadline

```python
        login_deadline = asyncio.get_running_loop().call_later(
            throttle.limits.login_deadline, self.close_if_not_logged_in
        )
```

- Schedules `close_if_not_logged_in` after `login_deadline` seconds (10 minutes by default), so idle unauthenticated connections do not stay open forever.

### Lines 170–175 — run() — the read loop

```python
        try:
            while True:
                self.handle(await read_frame(self.reader))
                await self.writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
```

- Line 172 waits for the next frame and handles it synchronously.
- Line 173 waits until the outgoing buffer drains (back-pressure: a slow client slows only itself).
- Lines 174–175: a closed connection (`IncompleteReadError`) or a socket error / oversized frame (`ConnectionError`, raised by `read_frame` for frames over 1 MiB) ends the loop quietly.

### Lines 176–179 — run() — always clean up

```python
        finally:
            login_deadline.cancel()
            throttle.disconnect(self.ip)
            self.on_disconnected()
```

- `finally` runs however the loop ends: cancel the login timer, release the throttle slot, then `on_disconnected()`.

### Lines 181–190 — on_disconnected()

```python
    def on_disconnected(self) -> None:
        if self.room:
            log.info('%s disconnected', self.name)
        self.writer.close()
        if not self.is_guest:
            self.world.accounts.add_playtime(self.name, self.session_seconds())
        social.on_logout(self)
        forget(self)
        if self.room:
            self.room.remove_player(self)
```

- Line 182–183: log only players who reached a room (skips port scanners and failed logins).
- Line 184: close the socket (harmless if already closed).
- Lines 185–186: add this session's seconds to the account's play time.
- Line 187: social cleanup: house invites, chat channels, and "went offline" notices to friends/tribe.
- Line 188: cancel trades and trade requests.
- Lines 189–190: leave the room last, so the notices above can still see the room.

### Lines 192–194 — close_if_not_logged_in()

```python
    def close_if_not_logged_in(self) -> None:
        if not self.logged_in:
            self.writer.close()
```

- Timer callback from line 167: drop the connection if login never completed. Closing makes the pending read fail, which runs the normal cleanup.

### Lines 196–199 — handle() — split and debug log

```python
    def handle(self, data: bytes) -> None:
        code, payload = (data[0], data[1]), data[2:]
        if self.logged_in and code not in Incoming.UNLOGGED and log.isEnabledFor(logging.DEBUG):
            log.debug('<- %s %d,%d %s', self.name, code[0], code[1], payload[:DEBUG_PAYLOAD_BYTES].hex())
```

- Line 197: the first two bytes are the packet code, the rest is the payload.
- Lines 198–199: after login, log incoming packets at DEBUG level, except the codes in `Incoming.UNLOGGED` (movement and other high-frequency packets, plus `LOGIN` and `CREATE_ACCOUNT`, which carry passwords). `isEnabledFor` avoids building the hex string when DEBUG is off.

### Lines 200–202 — handle() — route lookup

```python
        route = ROUTES.get(code)
        if not route:
            return
```

- Unknown codes are silently ignored. That is normal: the client sends many packets this server does not implement.

### Lines 203–209 — handle() — call the handler

```python
        try:
            route.handler(self, PacketReader(payload))
            if route.saves_inventory:
                self.save_inventory()
        except Exception:
            if self.may_log():
                log.exception('   %s failed for %s', route.handler.__name__, self.name)
```

- Line 204 calls the handler with the player and a `PacketReader` over the payload.
- Lines 205–206: handlers registered with `saves_inventory=True` get the inventory saved right after they succeed.
- Lines 207–209: any exception in a handler is caught so one bad packet does not kill the connection; it is logged with a traceback while the budget lasts.

### Lines 211–215 — may_log()

```python
    def may_log(self) -> bool:
        self.log_budget -= 1
        if self.log_budget == 0:
            log.warning('   %s (%s): further errors from this connection are not logged', self.name, self.ip)
        return self.log_budget > 0
```

- Each call spends one unit of budget. The first 4 calls return True (log the error). The 5th logs a single warning that further errors are muted and returns False; later calls return False silently (the budget just keeps going negative).
- This stops a malicious client from filling the log with tracebacks.

## How it behaves at runtime

A logged-in player sends a movement packet:

1. `read_frame` reads the varint length, skips the sequence byte and returns the packet bytes, e.g. `04 04 ...`.
2. `handle` splits code `(4, 4)` and the payload. Movement is in `Incoming.UNLOGGED`, so it is not debug-logged.
3. `ROUTES[(4, 4)]` is `on_movement` from `server/game/gameplay.py`. It calls `player.room_in_round(...)`; if the round code matches, it updates `x`, `y`, `facing_right` and broadcasts the movement to the room with `player.send` on each other player.
4. Back in `run`, `await writer.drain()` waits for the socket buffer, then the next frame is read.

When the client closes the tab:

```mermaid
sequenceDiagram
    participant C as Client
    participant P as Player.run
    participant T as Throttle
    participant S as social / trade
    participant R as Room
    C--xP: connection closed
    P->>P: IncompleteReadError caught
    P->>T: disconnect(ip)
    P->>P: on_disconnected()
    P->>P: accounts.add_playtime (not guests)
    P->>S: social.on_logout, trade.forget
    P->>R: remove_player(player)
    R->>R: broadcast LEGACY_PLAYER_LEFT, maybe end round
```

## Gotchas

- **`player_info` field order is a wire contract.** Adding, removing or reordering a field breaks every client's player list. The same bytes are used in `PLAYER_LIST` and `PLAYER_JOINED` (`server/game/room.py`).
- **Frames shorter than 2 bytes are not guarded.** `handle` reads `data[0]` and `data[1]` before the `try`; an empty or 1-byte frame raises `IndexError`, which is not caught by `run` (only `IncompleteReadError`/`ConnectionError` are). The `finally` block still cleans up, but the exception escapes `run()` and is reported by asyncio rather than through `may_log`.
- **`send` does not wait.** Many sends in one handler just fill the buffer; `drain()` happens only after the handler returns.
- **Guests are never persisted:** `save_inventory` and play time skip names starting with `*`. Changing `GUEST_PREFIX` changes who is a guest everywhere.
- **Admins pass every `has_role` check**, whatever roles are asked for.
- **Order in `on_disconnected` matters:** social notices run before `remove_player`, and the room is left last.
- **Handlers run synchronously** inside `handle`. A slow handler blocks the whole server; CPU-heavy work (password hashing) is pushed to a thread in `server/accounts/login.py`.
- **Errors are rate-limited per connection**: after 4 tracebacks, a connection's further handler failures are invisible in the log.
- **`room_in_round` drops late packets**: if a test sends a death or hole packet with an old round code, nothing happens.
