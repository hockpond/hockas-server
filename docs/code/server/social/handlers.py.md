# server/social/handlers.py

**What this file does.** It is the single entry point of the Tribulle social protocol. It registers the handler for packet `(60, 3)`, reads the 2-byte Tribulle code inside it, and forwards the request to the right function in `friends.py`, `chat.py` or `tribes/requests.py`. It also contains the four lifecycle hooks the rest of the server calls: at handshake (announce Tribulle 2), at login (send the friend list, blacklist and tribe info, and tell friends and tribe mates you arrived), when the player changes room (update your location for friends and tribe), and at logout (clean up channels, invitations and proposals, save "last seen", tell friends and tribe you left).

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/app.py` | listed in `HANDLER_MODULES`; importing it registers the `(60,3)` handler. Also in `PACKET_LOGGERS`, so `--debug-packets` turns on its debug log. |
| imported by | `server/accounts/login.py` | `on_handshake` (line 111), `on_login` (line 104) |
| imported by | `server/game/player.py` | `on_room_changed` (in `join_room`), `on_logout` (in `on_disconnected`) |
| depends on | `server/net/dispatch.py` | `@handles` decorator |
| depends on | `server/social/friends.py`, `server/social/chat.py`, `server/tribes/requests.py` | their `REQUESTS` tables and notification helpers |
| depends on | `server/tribes/members.py` | `membership` |
| depends on | `server/social/tribulle.py` | `is_registered`, `names`, `tribulle` |
| depends on | `server/accounts/nicknames.py` | `name_key` |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | codes, `Packet`, `PacketReader` |

```mermaid
flowchart TB
    player[game/player.py<br/>Player.handle] -->|ROUTES 60,3| H[social/handlers.py<br/>on_tribulle]
    H -->|REQUESTS| friends[social/friends.py]
    H -->|REQUESTS| chat[social/chat.py]
    H -->|REQUESTS| treq[tribes/requests.py]
    login[accounts/login.py] -->|on_handshake, on_login| H
    player -->|on_room_changed, on_logout| H
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribulle | The social sub-protocol. All of it goes through one outer packet code, `(60, 3)`; inside, a 2-byte Tribulle code picks the request (see `social/tribulle.py.md`). |
| `@handles(code)` | A decorator from `net/dispatch.py` that stores the function in the global `ROUTES` dict under the packet code. `Player.handle` looks the code up there for every incoming packet. Registering the same code twice raises an error at import time. |
| Decorator | A function that wraps or registers another function; written as `@name` above a `def`. |
| `PacketReader` | Reads fields from an incoming packet body in order: `.short()` (2 bytes, signed), `.int()` (4 bytes), `.byte()` (1 byte, signed), `.utf()` (2-byte length + UTF-8). |
| `**dict` merge | `{**a, **b}` builds a new dict with the keys of `a` then `b`; a later key with the same name would overwrite an earlier one. |
| `tribulle_online` | A `Player` flag meaning "visible on the social network". Only registered players get it, at login; it is cleared at logout. Friend/tribe notices are only sent while it is set. |
| Last seen | A Unix timestamp saved in `accounts.last_seen` at logout; friend and tribe lists show it as "offline for N minutes". |

## Walkthrough

### Line 1 — module docstring

```python
"""Tribulle 2 (60,3): routes every request to friends, chat or tribes, and tells them about login, room and logout."""
```

- Says the file routes every Tribulle request and handles login, room change and logout notices.

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Keeps type hints as strings so `Player` can be imported for type checking only.

### Lines 5–16 — imports

```python
import logging
import time
from typing import TYPE_CHECKING

from server.accounts.nicknames import name_key
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing, Tribulle
from server.net.protocol import Packet, PacketReader
from server.social import chat, friends
from server.social.tribulle import is_registered, names, tribulle
from server.tribes import members as tribe_members
from server.tribes import requests as tribe_requests
```

- `logging` for the "unhandled code" debug line; `time` for the last-seen timestamp.
- `name_key`: case-insensitive, tag-less name key.
- `handles`: registers the packet handler.
- `Incoming`, `Outgoing`, `Tribulle`: packet codes and Tribulle codes.
- `Packet` builds the handshake reply; `PacketReader` is the type of the incoming body.
- `chat`, `friends`: the two social modules; `is_registered`, `names`, `tribulle`: shared helpers.
- `tribe_members` and `tribe_requests`: the tribe modules, imported under clearer aliases (`requests` alone would look like the HTTP library).

### Lines 18–19 — type-only import

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `Player` only for type hints. `game/player.py` imports this file, so a runtime import would be circular.

### Line 21 — logger

```python
log = logging.getLogger(__name__)
```

- A logger named `server.social.handlers`. `app.py` sets it to DEBUG when `--debug-packets` is given.

### Line 23 — the routing table

```python
REQUESTS = {**friends.REQUESTS, **chat.REQUESTS, **tribe_requests.REQUESTS}
```

- One dictionary `{tribulle_code: function}` built from the three modules. The codes don't overlap (friends use 10–46, chat 48–60 minus 50, tribes 50 and 78–132), so nothing is overwritten. Built once at import time.

### Lines 26–33 — the (60,3) packet handler

```python
@handles(Incoming.TRIBULLE)
def on_tribulle(player: Player, packet: PacketReader) -> None:
    code = packet.short()
    request = REQUESTS.get(code)
    if request:
        request(player, packet)
    else:
        log.debug('   unhandled tribulle code %d', code)
```

- `@handles(Incoming.TRIBULLE)` registers this function for packet `(60, 3)`.
- Line 28: reads the 2-byte Tribulle code; the rest of the body (sequence and arguments) is left for the request function.
- Lines 29–31: calls the request function with the player and the same reader, positioned right after the code.
- Lines 32–33: unknown codes are ignored with a debug log line (the leading spaces indent it under the packet log line). The client gets no answer for them.
- Any exception in a request function is caught and logged by `Player.handle` (capped per connection), so one bad packet doesn't drop the connection.

### Lines 36–37 — handshake hook

```python
def on_handshake(player: Player) -> None:
    player.send(Packet(Outgoing.TRIBULLE_VERSION).bool(True))
```

- Called from `accounts/login.py` right after the handshake reply. Sends `TRIBULLE_VERSION` `(60, 4)` with `True`: "this server speaks Tribulle 2". `tests/test_social.py` (`test_tribulle_2_and_connection_info_at_login`) checks that it is sent.

### Lines 40–48 — login hook

```python
def on_login(player: Player) -> None:
    packet = tribulle(Tribulle.CONNECTION_INFO).byte(player.gender).int(0)
    friends.friend_list(packet, player)
    names(packet, friends.ignored_names(player))
    player.send(tribe_requests.info(packet, tribe_members.membership(player)))
    if is_registered(player):
        player.tribulle_online = True
        friends.tell_friends(player, Tribulle.FRIEND_CONNECTED)
        tribe_requests.on_connected(player)
```

- Called from `accounts/login.py` after the player has joined their first room.
- Line 41: starts `CONNECTION_INFO` (Tribulle 3): gender byte, then a 4-byte `0` that this server never fills (it is probably the avatar id, which is not stored; see `friends.change_avatar`).
- Line 42: appends the friend list (soulmate slot, count, rows).
- Line 43: appends the blacklist names.
- Line 44: appends the tribe part (name, id, greeting, house map, rank name, rank rights; all empty/0 without a tribe) and sends the packet. Guests get this packet too, with empty lists and no tribe.
- Lines 45–48: registered players become `tribulle_online`, their mutual friends get `FRIEND_CONNECTED` (32) plus an updated row, and their tribe gets `TRIBE_MEMBER_CONNECTED` and a refreshed member list (`tribe_requests.on_connected`).
- Order matters: `tribulle_online` is set **before** `tell_friends`, so the row friends receive already shows the player online.

### Lines 51–54 — room change hook

```python
def on_room_changed(player: Player) -> None:
    if player.tribulle_online:
        friends.tell_friends(player)
        tribe_requests.on_room_changed(player)
```

- Called by `Player.join_room` after every room change.
- Only for players on the social network. Friends get an updated row (new room name, no notice) and tribe mates with the tribe window open get an updated member row.
- During login the first `join_room` happens before `on_login`, while `tribulle_online` is still `False`, so this hook does nothing then.

### Lines 57–70 — logout hook

```python
def on_logout(player: Player) -> None:
    player.world.house_invites.pop(name_key(player.name), None)
    for name in player.world.channels.joined_by(player):
        player.world.channels.leave(name, player)
    if not player.tribulle_online:
        return
    player.tribulle_online = False
    me = name_key(player.name)
    proposals = player.world.proposals
    for proposer in [proposer for proposer, target in proposals.items() if me in (proposer, target)]:
        del proposals[proposer]
    player.world.accounts.set_last_seen(player.name, int(time.time()))
    friends.tell_friends(player, Tribulle.FRIEND_DISCONNECTED)
    tribe_requests.on_disconnected(player)
```

- Called from `Player.on_disconnected` for **every** closed connection, including guests and connections that never logged in (their name is empty; every step below is then harmless).
- Line 58: forgets every tribe house invitation this player had received (`/inv`).
- Lines 59–60: leaves every chat channel. Done for everyone, before the `tribulle_online` check.
- Lines 61–63: the rest only applies to players who were on the social network; the flag is cleared first, so rows sent to friends below show the player offline.
- Lines 64–67: deletes any pending marriage proposal the player made or received. The list is copied first because you can't delete from a dict while looping over it.
- Line 68: saves "last seen" (seconds since 1970) for friend and tribe lists.
- Line 69: mutual friends get `FRIEND_DISCONNECTED` (33) and an updated row.
- Line 70: tribe invitations to/from this player are dropped, the tribe gets `TRIBE_MEMBER_DISCONNECTED`, and open tribe windows refresh (`tribe_requests.on_disconnected`).

## How it behaves at runtime

A registered player logs in, moves to another room, then disconnects:

```mermaid
sequenceDiagram
    participant C as Client
    participant L as accounts/login.py
    participant H as social/handlers.py
    participant F as friends / tribes
    C->>L: handshake
    L->>H: on_handshake
    H-->>C: (60,4) true
    C->>L: login
    L->>L: join_room("1") (on_room_changed: not online yet, no-op)
    L->>H: on_login
    H-->>C: (60,3) 3 CONNECTION_INFO (friends, blacklist, tribe)
    H->>F: tell_friends(CONNECTED), tribe on_connected
    C->>H: (60,3) 52 ... (whisper)
    H->>F: REQUESTS[52] -> chat.whisper
    Note over C,H: player joins another room
    H->>F: on_room_changed: friend rows + tribe member row
    Note over C,H: socket closes
    H->>F: on_logout: leave channels, drop proposals, last_seen, DISCONNECTED notices
```

## Gotchas

- `REQUESTS` is merged with `{**a, **b, **c}`: if two modules ever used the same Tribulle code, the later one would silently win. There is no duplicate check (unlike `@handles`).
- Unknown Tribulle codes get no reply. A client waiting on a sequence number for such a code will wait forever; check the debug log (`--debug-packets`) for `unhandled tribulle code`.
- `on_logout` runs for every connection, so anything added before the `tribulle_online` check must cope with an empty name and a guest.
- The order of `tribulle_online = True/False` relative to `tell_friends` decides whether friends see the player online or offline in the update; swapping lines breaks friend status.
- Login sends `CONNECTION_INFO` only once; later changes reach the client through the specific update packets (35, 36, 37, 89, 130, ...).
