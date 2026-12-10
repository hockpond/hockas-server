# server/game/gameplay.py

**What this file does.** Handles the packets a player sends *during* a round: moving, dying, picking up the cheese, entering the hole (mouse hole = the finish line), the shaman placing objects, chatting, emotes, crouching, Défilante bonuses and asking to change room. Each handler checks that the packet belongs to the current round, updates the server's view of the player and the room, then re-broadcasts the event to the other players so all screens stay in sync. It also exposes `kill()`, reused by chat commands and items that kill a mouse.

## Where it fits

| Who | How |
|---|---|
| `server/app.py` | imports `server.game.gameplay` (listed in `HANDLER_MODULES`); the import runs every `@handles(...)` decorator, which registers the handlers in `net/dispatch.ROUTES` |
| `server/game/player.py` | `Player.handle()` looks up `ROUTES[(category, code)]` and calls `handler(player, PacketReader(payload))`; exceptions are caught and logged there |
| `server/commands/room.py`, `server/consumables/handlers.py` | import `kill()` to kill a mouse from a command or an item |
| Tests | `tests/test_server.py`, `tests/test_racing.py`, `tests/test_mode_stats.py` (cheese, hole, death, Défilante bonus), `tests/test_rotation.py` (death), `tests/test_commands.py`, `tests/test_logs.py` (chat, crouch), `tests/test_communities.py`, `tests/test_room_list.py`, `tests/test_tribes.py` and others (join room) |

Depends on:

| Module | Used for |
|---|---|
| `server/accounts/nicknames.py` | `name_key` (case- and tag-insensitive name, to compare with the room creator) |
| `server/game/communities.py` | `find`, `room_key` for room changes |
| `server/game/messages.py` | `send_translated`, `PINK` for the mute notice |
| `server/net/dispatch.py` | `@handles` |
| `server/net/opcodes.py` | `Incoming` / `Outgoing` codes |
| `server/net/protocol.py` | `Packet`, `PacketReader`, `legacy_packet` |
| `server/progression/handlers.py` | `CHEESE_PER_HOLE` (= 1), `reward_cheese` (stats, XP, titles) |
| `server/tribes/house.py` | `may_enter` (tribe house access) |
| `server/game/room.py` (via `player.room`) | round state: `round_code`, `broadcast`, `hurry`, `respawn_later`, `record_*`, `hole_points`... |

```mermaid
flowchart LR
    client[Client] -->|packet| player[game/player.py handle]
    player -->|ROUTES lookup| G[game/gameplay.py]
    G --> room[game/room.py Room]
    G --> prog[progression/handlers.py]
    G --> house[tribes/house.py may_enter]
    G --> comm[game/communities.py]
    G --> msg[game/messages.py]
    room -->|broadcast| others[Other clients]
    cmds[commands/room.py] -->|kill| G
    items[consumables/handlers.py] -->|kill| G
```

## Key ideas

| Term | Meaning |
|---|---|
| Round | One map being played. Ends when everyone is done or the timer runs out; then a new map loads. |
| Round code | A number 0–127 that the server increases at each new round (`room.round_code`, `ROUND_CODES = 128` in `room.py`). Clients echo it in their in-round packets. `player.room_in_round(code)` returns the room only if the code is the current one, so late packets from the previous map are ignored. |
| Cheese / hole | Each mouse must grab the cheese, then reach the mouse hole. Entering the hole with the cheese "finishes" the round and earns points and a cheese (in-game currency). |
| Shaman | A player chosen each round who can summon objects (planks, balloons...) to help mice. A shaman may enter the hole without cheese. |
| Défilante, racing, bootcamp, survivor | Game modes. Racing/Défilante award race points; Défilante also has bonus pickups; bootcamp and tribe houses respawn mice; survivor rewards shamans for kills. |
| Tribe house | A tribe's private room (key prefix `'*\x03'`). Cheese collected there does not count. |
| `@handles(code)` | Decorator from `net/dispatch.py`: registers the function as the handler of an incoming packet code. Registering the same code twice raises an error. |
| `PacketReader` | Reads fields in order from the payload: `byte()` (signed 8-bit), `bool()`, `short()` (signed 16-bit), `int()` (signed 32-bit), `utf()` (2-byte length + UTF-8), `varint()`, `block()`, `rest()`. All big-endian. |
| Varint (LEB128) | A variable-length integer: 7 bits per byte, the high bit says "more bytes follow". Small numbers take 1 byte. This protocol uses the *signed* variant, so negative numbers work too. |
| `block()` | Reads a short `count`, then `count * 4` bytes, as a new `PacketReader`. It mirrors the client's `writeXxteaBlock`; encryption (XXTEA) is off in this client build, so the bytes are plain. |
| Legacy packet | Old text protocol still used by some client messages: code `(1, 1)` with one string made of the real code as two characters and fields joined by `\x01`. `legacy_packet(code, *fields)` builds it. |
| `except_player` | `room.broadcast(packet, except_player=p)` sends to everyone in the room except `p` (the sender already knows what it did). |
| Centisecond | 1/100 of a second. |

## Walkthrough

### Lines 1–19 — docstring and imports

```python
"""In-round packets: movement, death, cheese, hole, shaman objects, chat, emotes, room changes."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from server.accounts.nicknames import name_key
from server.game import communities
from server.game.messages import PINK, send_translated
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader, legacy_packet
from server.progression.handlers import CHEESE_PER_HOLE, reward_cheese
from server.tribes.house import may_enter

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
```

- Line 1: the docstring lists the in-round events handled here.
- Line 3: lazy annotations (hints only checked by tools).
- Line 5: `time.monotonic()` is used for finish times (a clock that never goes backwards, unlike wall time).
- Line 6: `TYPE_CHECKING` guard for hint-only imports.
- Lines 8–15: real runtime imports (see the "Depends on" table above).
- Lines 17–19: `Player` and `Room` imported only for type checkers, avoiding an import cycle (`player.py` and `room.py` are imported by many modules).

### Lines 21–27 — constants

```python
HOLE_POINTS = {1: 16, 2: 14, 3: 12}
OTHER_PLACE_POINTS = 10
MAX_CHAT_LENGTH = 255
MAX_ROOM_NAME = 30
FLAG_EMOTE = 10
PIXELS_PER_UNIT = 30
MAX_FINISH_CENTISECONDS = 65535
```

- Line 21: points for 1st, 2nd and 3rd into the hole in normal modes.
- Line 22: points for 4th place and later.
- Line 23: chat messages are cut to 255 characters.
- Line 24: requested room names are cut to 30 characters.
- Line 25: emote id 10 is the flag emote; it is the only emote that carries an extra text argument (the country flag).
- Line 26: positions arrive in physics units x100; one unit is 30 pixels. Used to convert to pixels.
- Line 27: largest value an unsigned 16-bit short can hold; the finish time is capped to it (about 655 seconds).

| Place | Normal points (`HOLE_POINTS`) | Racing / Défilante (from `room.py`) |
|---|---|---|
| 1 | 16 | 4 |
| 2 | 14 | 3 |
| 3 | 12 | 2 |
| 4+ | 10 | 1 |

### Lines 30–33 — `leave_round()`

```python
def leave_round(player: Player, room: Room) -> None:
    room.hurry()
    room.respawn_later(player)
    room.end_round_if_everyone_done()
```

- Shared tail for "this mouse is out of the round" (dead or finished).
- Line 31: `room.hurry()` may cut the remaining time to 20 seconds (racing/Défilante with fewer than 3 mice still playing, a Défilante mouse reached the hole, or all survivor shamans are dead).
- Line 32: `room.respawn_later(player)` brings the mouse back after 2 seconds in bootcamp and tribe houses; elsewhere it does nothing.
- Line 33: ends the round if no non-shaman mouse is still playing (never in bootcamp or tribe houses while players remain).

### Lines 36–42 — `kill()`

```python
def kill(player: Player, room: Room, death_type: int) -> None:
    if not player.is_playing:
        return
    player.is_dead = True
    room.record_death(player)
    room.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_DIED, player.id, room.alive_count(), player.score, death_type))
    leave_round(player, room)
```

- Line 36: public helper; `death_type` is a small number the client uses to pick the death animation/reason.
- Lines 37–38: a mouse that is already dead or finished cannot die again (`is_playing` is `not is_dead and not has_finished`).
- Line 39: marks the mouse dead.
- Line 40: mode bookkeeping: in survivor, a dead non-shaman mouse gets 1 point and each shaman gets a "kill" stat.
- Line 41: tells everyone (including the dead player) with the legacy packet `LEGACY_PLAYER_DIED (8, 5)`; fields: player id, mice still alive, the player's score, death type.
- Line 42: runs the common "out of the round" logic.

### Lines 45–50 — `track_position()`

```python
def track_position(player: Player, movement: PacketReader) -> None:
    moving_right, moving_left = movement.bool(), movement.bool()
    player.x = movement.varint() * PIXELS_PER_UNIT // 100
    player.y = movement.varint() * PIXELS_PER_UNIT // 100
    if moving_right != moving_left:
        player.facing_right = moving_right
```

- Line 45: reads the start of a movement payload to remember where the mouse is. The server uses `player.x`, `player.y` and `player.facing_right` to place items the player throws or spawns (`consumables/handlers.py`).
- Line 46: two booleans: is the right key held, is the left key held.
- Lines 47–48: positions as varints, converted to pixels (`value * 30 // 100`, integer division).
- Lines 49–50: only update the facing direction when exactly one of the two keys is held; both or none keeps the old direction.

### Lines 53–59 — movement packet `(149, 26)`

```python
@handles(Incoming.MOVEMENT)
def on_movement(player: Player, packet: PacketReader) -> None:
    room = player.room_in_round(packet.varint())
    if room:
        track_position(player, PacketReader(packet.rest()))
        # same fields the client sent (direction, position, speed...), prefixed with who moved
        room.broadcast(Packet(Outgoing.PLAYER_MOVEMENT).varint(player.id).raw(packet.rest()), except_player=player)
```

- Line 53: handles `Incoming.MOVEMENT`. This is the most frequent packet; it is in `Incoming.UNLOGGED`, so it is not written to the debug packet log.
- Line 55: the payload starts with the round code as a varint. Wrong round -> `None`.
- Line 56: ignore packets from an old round or when not in a room.
- Line 57: `packet.rest()` is everything after the round code. A *new* reader is used for `track_position`, so the outer reader's position does not move.
- Line 58: comment: the client's fields are forwarded as-is.
- Line 59: sends `PLAYER_MOVEMENT (144, 48)`: the mover's id as a varint, then the raw client bytes, to everyone except the mover. The server does not validate the positions (see Gotchas).

### Lines 62–66 — death packet `(4, 5)`

```python
@handles(Incoming.DIED)
def on_died(player: Player, packet: PacketReader) -> None:
    room = player.room_in_round(packet.int())
    if room and player.is_playing:
        kill(player, room, packet.byte())
```

- Line 64: the round code here is a 4-byte `int` (unlike movement, which uses a varint).
- Line 65: checks the round and that the mouse is still playing (`kill` checks again; harmless).
- Line 66: the next byte is the death type, passed to `kill`.

### Lines 69–72 — Défilante bonus `(5, 25)`

```python
@handles(Incoming.DEFILANTE_BONUS)
def on_defilante_bonus(player: Player, packet: PacketReader) -> None:
    if player.room:
        player.room.collect_bonus(player, packet.int())
```

- Line 71: needs a room (no round code check here).
- Line 72: `room.collect_bonus(player, bonus_id)` only acts in Défilante, while playing, and once per bonus id per round: +1 score, +1 round points, and a `PLAYER_SCORE` broadcast.

### Lines 75–80 — got the cheese `(5, 19)`

```python
@handles(Incoming.GOT_CHEESE)
def on_got_cheese(player: Player, packet: PacketReader) -> None:
    room = player.room_in_round(packet.int())
    if room and not player.has_cheese:
        player.has_cheese = True
        room.broadcast(Packet(Outgoing.PLAYER_GOT_CHEESE).int(player.id).byte(1))
```

- Line 77: round code as `int`.
- Line 78: ignore if wrong round or already carrying cheese.
- Line 79: remember it (needed to enter the hole).
- Line 80: broadcast `PLAYER_GOT_CHEESE (144, 6)`: player id and `1` (has cheese) to everyone, including the player.

### Lines 83–88 — `bank_hole_cheese()`

```python
def bank_hole_cheese(player: Player, room: Room, place: int) -> None:
    player.inventory.cheese += CHEESE_PER_HOLE
    player.save_inventory()
    player.send(Packet(Outgoing.CURRENCY_GAIN).byte(0).byte(CHEESE_PER_HOLE))
    if not player.is_guest:
        reward_cheese(player, first=place == 1 and not room.is_defilante)
```

- Line 84: adds `CHEESE_PER_HOLE` (1) cheese to the player's wallet.
- Line 85: saves the inventory (does nothing for guests, see `Player.save_inventory`).
- Line 86: `CURRENCY_GAIN (8, 2)` shows the "+1 cheese" animation: currency type `0` (cheese) and amount.
- Lines 87–88: registered players also get account stats, XP and any newly unlocked title via `reward_cheese`. `first` is true for 1st place, except in Défilante (where first-place stats are not counted).

### Lines 91–116 — entered the hole `(5, 18)`

```python
@handles(Incoming.ENTERED_HOLE)
def on_entered_hole(player: Player, packet: PacketReader) -> None:
    hole_type = packet.byte()
    room = player.room_in_round(packet.int())
    if not (room and (player.has_cheese or player.is_shaman) and player.is_playing):
        return
    player.has_finished = True
    room.finished_count += 1
    place = room.finished_count
    if player.has_cheese and not room.is_tribe_house:  # official: nothing counts in tribe houses
        bank_hole_cheese(player, room, place)
    points = room.hole_points(place, HOLE_POINTS, OTHER_PLACE_POINTS)
    player.score += points
    if room.is_defilante:
        player.round_points += points
    room.record_finish(player, place)
    centiseconds = int((time.monotonic() - room.round_started_at) * 100)
    room.broadcast(
        Packet(Outgoing.PLAYER_FINISHED)
        .byte(hole_type)
        .int(player.id)
        .short(player.score)
        .byte(place)
        .short(min(centiseconds, MAX_FINISH_CENTISECONDS))
    )
    leave_round(player, room)
```

- Line 93: first field: which hole (maps can have several; the number is echoed back for the animation).
- Line 94: round code as `int`.
- Line 95: accept only in the current round, with cheese or as a shaman, and while still playing (no double finish, no finish after death).
- Line 97: the mouse is done for this round.
- Lines 98–99: the room counts finishers; the new count is this player's place (1 = first).
- Lines 100–101: cheese is banked only if the player really carried one (a shaman without cheese gets none) and not in a tribe house (the comment notes the official game does the same).
- Line 102: points for that place, from `HOLE_POINTS`/`OTHER_PLACE_POINTS` or the racing table, depending on mode.
- Line 103: adds them to the round score (used to pick the next shaman and shown in the player list).
- Lines 104–105: Défilante also tracks points per round for its stats.
- Line 106: mode stats (bootcamp completions, racing firsts/podiums, Défilante points).
- Line 107: time since the round started, in centiseconds. `round_started_at` is set after the 3-2-1 countdown, so a very early value could be negative.
- Lines 108–115: broadcast `PLAYER_FINISHED (8, 6)`: hole type (byte), player id (int), score (short), place (byte), finish time (short, capped to 65535).
- Line 116: the common "out of the round" logic (hurry, respawn, maybe end the round).

### Lines 119–139 — shaman summons an object `(5, 20)`

```python
@handles(Incoming.SHAMAN_SUMMON)
def on_shaman_summon(player: Player, packet: PacketReader) -> None:
    summon = packet.block()
    if not player.room or summon.byte() != player.room.round_code:
        return
    object_id, object_type, x, y = summon.varint(), summon.varint(), summon.varint(), summon.varint()
    angle, speed_x, speed_y, is_ghost = summon.varint(), summon.varint(), summon.varint(), summon.bool()
    player.room.broadcast(
        Packet(Outgoing.SHAMAN_SUMMON)
        .int(object_id)
        .varint(object_type)
        .varint(x)
        .varint(y)
        .varint(angle * 100)
        .varint(speed_x * 100)
        .varint(speed_y * 100)
        .bool(False)
        .byte(int(is_ghost))
        .byte(0),
        except_player=player,
    )
```

- Line 121: the payload is a block (`short count` + `count` 4-byte words); everything is read from that sub-reader.
- Line 122: the first byte is the round code; must be in a room and match. Note this handler does not check that the sender is actually the shaman.
- Line 124: object id, object type (plank, box...), x and y, all varints.
- Line 125: angle, horizontal and vertical speed (varints) and a ghost flag (ghost objects do not collide).
- Lines 126–139: re-broadcast as `SHAMAN_SUMMON (5, 20)` to everyone except the shaman: id as `int`, then type, x, y as varints, angle and speeds multiplied by 100 (the outgoing format uses hundredths), a `False` boolean, the ghost flag as a byte, and a trailing `0` byte. The meaning of the fixed `False` and `0` fields is not documented in this repo; they are what the client expects.

### Lines 142–149 — chat `(6, 6)`

```python
@handles(Incoming.CHAT)
def on_chat(player: Player, packet: PacketReader) -> None:
    message = packet.utf().strip()[:MAX_CHAT_LENGTH]
    if not player.is_guest and player.world.accounts.active_sanction(player.name, 'mute'):
        send_translated(player, 'chat.message.erreurMute', color=PINK)
        return
    if message and player.room:
        player.room.broadcast(Packet(Outgoing.CHAT_MESSAGE).utf(player.display_name).utf(message).bool(False))
```

- Line 144: reads the text, trims spaces, cuts to 255 characters.
- Line 145: registered players may be muted: `active_sanction(name, 'mute')` queries the SQLite `sanctions` table for an unrevoked, unexpired mute. Guests are never checked (they cannot be sanctioned by name).
- Line 146: muted -> pink "You have been muted." in the player's language.
- Line 147: and nothing is sent to the room.
- Lines 148–149: non-empty message and in a room -> `CHAT_MESSAGE (6, 6)` to everyone (sender included): the display name (may be a FunCorp nickname), the text, and `False`. Chat commands (`/...`) arrive on a different code (`Incoming.COMMAND`) and are not handled here.

### Lines 152–167 — join a room `(5, 38)`

```python
@handles(Incoming.JOIN_ROOM)
def on_join_room(player: Player, packet: PacketReader) -> None:
    language = communities.find(packet.utf())
    room_name, password = packet.utf().strip()[:MAX_ROOM_NAME], packet.utf()
    if not room_name:
        return
    room_name = communities.room_key(room_name, language.community if language else player.community)
    if not may_enter(player, room_name):
        return
    room = player.world.rooms.get(room_name)
    if room and room.is_banned(player.name):
        return
    if room and room.password and password != room.password and room.creator != name_key(player.name):
        player.send(Packet(Outgoing.ROOM_PASSWORD).utf(room_name))
        return
    player.join_room(room_name)
```

- Line 154: first field: a language/community the player typed (may be empty). `find` returns `None` for empty or unknown.
- Line 155: then the room name (trimmed, max 30 characters) and a password.
- Lines 156–157: empty name -> ignore.
- Line 158: build the room key in the typed community, or the player's own (`'1'` -> `'br-1'`; `'*x'` stays `'*x'`).
- Lines 159–160: tribe houses are only for members or invited players.
- Line 161: the room may not exist yet (`world.rooms` is a dict of live rooms); it is created later by `join_room`.
- Lines 162–163: players banned from that room (by vote or command, temporary) are silently refused.
- Lines 164–166: a password-protected room needs the right password, unless the player created it (compared with `name_key`, case- and tag-insensitive). Otherwise the client is sent `ROOM_PASSWORD (5, 39)` with the room key, which makes it ask for the password.
- Line 167: `Player.join_room` leaves the old room, creates or finds the new one, adds the player and tells friends/tribe (social) about the move.

### Lines 170–177 — emote `(8, 1)`

```python
@handles(Incoming.EMOTE)
def on_emote(player: Player, packet: PacketReader) -> None:
    emote, _, argument = packet.byte(), packet.int(), packet.utf()
    if player.room:
        reply = Packet(Outgoing.PLAYER_EMOTE).int(player.id).byte(emote)
        if emote == FLAG_EMOTE:
            reply.utf(argument)
        player.room.broadcast(reply.bool(False), except_player=player)
```

- Line 172: emote id (byte), an `int` that is read and ignored (`_`), and a text argument.
- Line 173: needs a room.
- Line 174: `PLAYER_EMOTE (8, 1)`: player id and emote id.
- Lines 175–176: only the flag emote carries the argument (the flag code).
- Line 177: a trailing `False`, sent to everyone except the player (the client already animated its own mouse).

### Lines 180–185 — crouch `(4, 9)`

```python
@handles(Incoming.CROUCH)
def on_crouch(player: Player, packet: PacketReader) -> None:
    if player.room:
        player.room.broadcast(
            Packet(Outgoing.PLAYER_CROUCH).int(player.id).byte(packet.byte()).byte(0), except_player=player
        )
```

- Reads one byte (crouch state from the client) and forwards it in `PLAYER_CROUCH (4, 9)` with the player id and a trailing `0` byte, to everyone but the sender.

## How it behaves at runtime

A mouse in a normal room grabs the cheese and finishes first:

```mermaid
sequenceDiagram
    participant A as Client A (mouse)
    participant S as Server (gameplay.py)
    participant R as Room
    participant B as Client B
    A->>S: MOVEMENT (149,26) roundCode, right, left, x, y, ...
    S->>R: room_in_round? yes, track_position
    S-->>B: PLAYER_MOVEMENT id + same bytes
    A->>S: GOT_CHEESE (5,19) roundCode
    S-->>A: PLAYER_GOT_CHEESE id, 1
    S-->>B: PLAYER_GOT_CHEESE id, 1
    A->>S: ENTERED_HOLE (5,18) hole, roundCode
    S->>S: place = 1, +1 cheese, save, reward_cheese
    S-->>A: CURRENCY_GAIN 0, 1
    S->>R: hole_points(1) = 16, record_finish
    S-->>A: PLAYER_FINISHED hole, id, score, 1, time
    S-->>B: PLAYER_FINISHED hole, id, score, 1, time
    S->>R: hurry, respawn_later, end_round_if_everyone_done
```

When B also finishes or dies, `end_round_if_everyone_done` sets the room's `round_over` event and the room loop (`Room.run_rounds`) loads the next map with a new round code; any packet still carrying the old code is then ignored.

## Gotchas

- Round codes have different encodings per packet: varint in movement, `int` in death/cheese/hole, the first byte of a block in shaman summons. Reading the wrong type desynchronises the reader.
- The server trusts the client a lot: positions are forwarded unchecked, cheese is accepted without checking distance, and shaman summons are not restricted to the shaman. Anti-cheat would go here.
- `on_defilante_bonus` and the chat/emote/crouch handlers do not check the round code.
- Finish time is measured on the server from `round_started_at`, so network latency is included.
- Points and cheese differ by mode: tribe houses give points but no cheese; Défilante first places do not count as "firsts".
- Joining a room with a wrong password replies `ROOM_PASSWORD` instead of an error message; ban refusals are silent.
- Handler exceptions are swallowed and logged by `Player.handle()`; a bug here never disconnects the player, but can leave the room state half-updated.
