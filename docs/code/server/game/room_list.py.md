# server/game/room_list.py

**What this file does.** Builds the room list window the player opens from the chat bar. The window has one tab per game mode (normal, vanilla, survivor, racing, bootcamp, Défilante); for the selected tab it lists the public rooms of that mode in the player's community, busiest first, and always shows the mode's first official room (`1`, `racing1`...) even when nobody is in it, so the player can start one. It registers one packet handler: the client's request for a tab.

## Where it fits

| Who | How |
|---|---|
| `server/app.py` | imports `server.game.room_list` (in `HANDLER_MODULES`), which registers `on_room_list` through `@handles` |
| `server/game/player.py` | `Player.handle()` routes packet `(26, 35)` to `on_room_list` |
| `tests/test_room_list.py` | tab order, selected tab fallback, sorting, hidden `*strm_` rooms, the empty default room |
| `tests/test_communities.py` | the list only shows rooms of the player's community |

Depends on: `server/game/communities.py` (`flag`), `server/net/dispatch.py` (`handles`), `server/net/opcodes.py` (`Incoming.ROOM_LIST`, `Outgoing.ROOM_LIST`, both `(26, 35)`), `server/net/protocol.py` (`Packet`, `PacketReader`). At runtime it reads `player.world.rooms`, `player.community`, `player.room` and these `Room` members: `mode`, `players`, `password`, `owner_name()`, `community`, `short_name`, `funcorp.active`.

```mermaid
flowchart LR
    client[Client: room list button / tab] -->|ROOM_LIST 26,35 mode id| P[player.handle]
    P --> RL[game/room_list.py]
    RL --> W[(world.rooms)]
    RL --> C[communities.flag]
    RL -->|ROOM_LIST 26,35 tabs + rooms| client
```

## Key ideas

| Term | Meaning |
|---|---|
| Mode id | The client's number for a game mode; it shows the tab name from its translation key `ModeJeuNom_<id>`. The server maps the ids it supports to its own mode names (`room.mode`). |
| Room mode | `Room.mode` is derived from the room name: a name containing `racing` is a racing room, etc.; otherwise `normal` (tribe houses are `tribehouse`). |
| Listed room | A room shown in the window: right mode, not empty, no password, not a private `*strm_<name>` room, and in the player's community. |
| `Packet()` with no code | Used as a plain byte builder: `bytes(Packet()...)` gives the encoded fields without a packet code, to append to another packet with `raw()`. |
| `short` | 2-byte big-endian integer. |
| FunCorp | Staff team that runs fun events; a room with active FunCorp effects is flagged in the list. |

## Walkthrough

### Lines 1–14 — docstring and imports

```python
"""Room list window (chat bar button): game mode tabs and the rooms open in each mode."""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict

from server.game import communities
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
```

- Line 1: what the module is about: the window opened from the chat bar.
- Line 3: lazy annotations.
- Line 5: `Dict` for the `MODE_IDS` hint; `TYPE_CHECKING` for hint-only imports.
- Line 7: `communities.flag()` gives the flag shown next to each room.
- Lines 8–10: handler registration, packet codes, packet reader/builder.
- Lines 12–14: `Player` and `Room` for hints only (avoids import cycles).

### Lines 16–19 — constants

```python
# client game mode ids (ModeJeuNom_<id>) for the modes the server plays, in the official tab order
MODE_IDS: Dict[int, str] = {1: 'normal', 3: 'vanilla', 8: 'survivor', 9: 'racing', 2: 'bootcamp', 10: 'defilante'}
DEFAULT_MODE = 1
ROOM_ENTRY = 0
```

- Line 16: comment: these are the client's ids, in the order the official game shows its tabs.
- Line 17: `MODE_IDS` maps client id -> server mode name. Python dicts keep insertion order, so iterating gives the tab order 1, 3, 8, 9, 2, 10.

| Id | Mode | First room |
|---|---|---|
| 1 | normal | `1` |
| 3 | vanilla | `vanilla1` |
| 8 | survivor | `survivor1` |
| 9 | racing | `racing1` |
| 2 | bootcamp | `bootcamp1` |
| 10 | defilante | `defilante1` |

- Line 18: fallback tab when nothing better is known: normal.
- Line 19: every list entry starts with a type byte; `0` means "a room" (the client format also allows other entry kinds, which this server does not send).

### Lines 22–23 — `first_room()`

```python
def first_room(mode: str) -> str:
    return '1' if mode == 'normal' else f'{mode}1'
```

- The name of the mode's first official room: `'1'` for normal, otherwise the mode name followed by `1`.

### Lines 26–33 — `listed()`

```python
def listed(room: Room, mode: str, community: str) -> bool:
    return bool(
        room.mode == mode
        and room.players
        and not room.password
        and room.owner_name() is None
        and room.community == community
    )
```

- Returns `True` only if all of these hold:
  - Line 28: the room plays the requested mode.
  - Line 29: it has at least one player (an empty list counts as false).
  - Line 30: it has no password (`''` is false).
  - Line 31: it is not a private room named `strm_<owner>` / `*strm_<owner>` (`owner_name()` returns the owner's name key for those, `None` otherwise).
  - Line 32: it belongs to the player's community. `*` rooms have `community = None`, so they never match and are never listed.
- Line 27: `bool(...)` because `a and b and ...` returns the last evaluated value (for example the players list), not a strict boolean.

### Lines 36–47 — `room_entry()`

```python
def room_entry(community: str, name: str, players: int, funcorp: bool) -> bytes:
    return bytes(
        Packet()
        .byte(ROOM_ENTRY)
        .utf(community)
        .utf(communities.flag(community))
        .utf(name)
        .short(players)
        .byte(0)
        .bool(funcorp)
        .bool(False)
    )
```

- Builds the bytes for one row; `Packet()` with no code is just a byte buffer.
- Line 39: entry type `0` (room).
- Line 40: community, e.g. `'en'`.
- Line 41: its flag, e.g. `'GB'`.
- Line 42: the room's short name (without the `en-` prefix).
- Line 43: number of players (short).
- Line 44: a `0` byte. `tests/test_room_list.py` reads it as a byte but does not assert a meaning; probably a max-players or similar field the client tolerates as 0 (not verified).
- Line 45: whether FunCorp effects are active in that room.
- Line 46: a trailing `False` flag (meaning not documented in this repo).
- Line 37: `bytes(...)` turns the builder into immutable bytes.

### Lines 50–66 — `send_room_list()`

```python
def send_room_list(player: Player, mode_id: int) -> None:
    mode = MODE_IDS[mode_id]
    rooms = sorted(
        (room for room in player.world.rooms.values() if listed(room, mode, player.community)),
        key=lambda room: len(room.players),
        reverse=True,
    )
    packet = Packet(Outgoing.ROOM_LIST).byte(len(MODE_IDS))
    for tab_mode_id in MODE_IDS:
        packet.byte(tab_mode_id)
    packet.byte(mode_id)
    for room in rooms:
        packet.raw(room_entry(player.community, room.short_name, len(room.players), room.funcorp.active))
    default_room = first_room(mode)
    if not any(room.short_name == default_room for room in rooms):
        packet.raw(room_entry(player.community, default_room, 0, False))
    player.send(packet)
```

- Line 51: mode name for the requested id (the caller guarantees the id is valid).
- Lines 52–56: all live rooms that pass `listed()`, sorted by player count, most players first. `sorted` is stable, so rooms with equal counts keep the dictionary order (creation order).
- Line 57: packet `ROOM_LIST (26, 35)` starting with the number of tabs.
- Lines 58–59: each tab's mode id, in order.
- Line 60: which tab is selected.
- Lines 61–62: one entry per listed room.
- Lines 63–65: if the first official room of the mode is not already listed (nobody there, or it is not public), add it with 0 players and no FunCorp, so there is always somewhere to click.
- Line 66: send it.

### Lines 69–75 — handler for `(26, 35)`

```python
@handles(Incoming.ROOM_LIST)
def on_room_list(player: Player, packet: PacketReader) -> None:
    mode_id = packet.byte()
    if mode_id not in MODE_IDS:
        current_mode = player.room.mode if player.room else 'normal'
        mode_id = next((known_id for known_id, mode in MODE_IDS.items() if mode == current_mode), DEFAULT_MODE)
    send_room_list(player, mode_id)
```

- Line 71: the requested tab id (one signed byte).
- Line 72: unknown id (for example `0`, which `tests/test_room_list.py` sends; which id the real client sends on first open is not documented here).
- Line 73: use the mode of the room the player is in (or normal when not in a room).
- Line 74: find the client id of that mode; tribe houses (`'tribehouse'`) are not a tab, so they fall back to `DEFAULT_MODE` (1).
- Line 75: build and send the list.

## How it behaves at runtime

Taken from `tests/test_room_list.py`: players `Racer` and `Other` are in `racing2`, `Mouse` is in `5`, `Hidden` is in `*strm_hidden`, all English.

1. Racer asks for the list with mode `0` (`ROOM_LIST` packet).
2. `0` is unknown, Racer's room mode is `racing`, so the selected tab becomes `9`.
3. Listed racing rooms: `racing2` (2 players). `racing1` does not exist, so it is appended with 0 players.
4. Reply: tabs `[1, 3, 8, 9, 2, 10]`, selected `9`, rows `('racing2', 2)`, `('racing1', 0)`.
5. Racer clicks the normal tab (`1`): rows `('5', 1)`, `('1', 0)`. `*strm_hidden` is never shown (no community and a private name).
6. Clicking a row makes the client send `JOIN_ROOM`, handled by `gameplay.on_join_room`.

## Gotchas

- Only the player's own community is listed; there is no "all communities" view and `*` shared rooms never appear.
- Password-protected and private `strm_` rooms are hidden on purpose.
- The packet carries no total size: the client reads entries until the packet ends, so nothing may be appended after the entries.
- Adding a new mode tab needs both a client id in `MODE_IDS` and a matching `Room.mode` name, and the tab order is the dict order.
- `send_room_list` raises `KeyError` if called directly with an unknown id; only `on_room_list` validates it.
