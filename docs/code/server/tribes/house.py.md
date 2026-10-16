# server/tribes/house.py

**What this file does.** It handles the *tribe house*: a private game room that belongs to a tribe (room name `*\x03<tribe name>`). It decides who may enter a tribe house, handles the two client buttons/packets that take you there ("enter my tribe house", "accept an invitation to someone's tribe house"), and registers three chat commands: `/inv <name>` (invite a non-member into the house), `/invkick <name>` (cancel that invitation and send them out) and `/music <url>` (play music for everyone in the house). It also exposes `has_house_right`, used by `commands/room.py` to let tribe members with the right use map commands such as `/np` inside their own house.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/app.py` | listed in `HANDLER_MODULES`; importing it registers two packet handlers and three commands |
| imported by | `server/game/gameplay.py` | `may_enter` (in `on_join_room`, blocks typing a tribe house name) |
| imported by | `server/accounts/login.py` | `may_enter` (at login, falls back to the default room) |
| imported by | `server/commands/room.py` | `has_house_right` (`loads_house_maps` lets `/np`, `/npp`, `/ch`, `/sy`, `/sy?`, `/neige` run for members with `LOAD_MAP` in their house) |
| imported by | `server/tribes/requests.py` | `house_name`, `is_house_map` |
| depends on | `server/tribes/members.py` | `membership`, `find_member` |
| depends on | `server/tribes/store.py` | `Right`, `Tribe` |
| depends on | `server/game/room.py` | `DEFAULT_ROOM` (`'1'`), `TRIBE_HOUSE_PREFIX` (`'*\x03'`), `VANILLA_MAPS` (`range(0, 211)`) |
| depends on | `server/game/messages.py` | `send_translated` (chat messages in the player's language) |
| depends on | `server/commands/registry.py`, `server/net/dispatch.py` | `@command`, `@handles` |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | codes, `Packet`, `PacketReader`, `legacy_packet` |

State used: `world.house_invites`, a dict `{guest name key: set of tribe ids}` created in `server/game/world.py` and cleared per player in `social/handlers.on_logout`.

```mermaid
flowchart LR
    client((client)) -->|"(16,1) enter house"| H[tribes/house.py]
    client -->|"(16,2) accept invite"| H
    client -->|"/inv /invkick /music"| reg[commands/registry.py] --> H
    gameplay[game/gameplay.py] -->|may_enter| H
    login[accounts/login.py] -->|may_enter| H
    roomcmd[commands/room.py] -->|has_house_right| H
    requests[tribes/requests.py] -->|house_name, is_house_map| H
    H --> members[tribes/members.py]
    H --> world[(world.house_invites, world.rooms)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribe house | A room whose name is `TRIBE_HOUSE_PREFIX + tribe name`, i.e. `'*\x03Cheesers'`. The `*` marks a room that is shared across communities (`communities.room_key` keeps it unchanged); `\x03` is the byte the client puts in front of tribe house names (`test_tribe_house` expects `'*\x03Cheesers'` in the joined-room packet). It plays the tribe's chosen map (`Tribe.house_map`) in "tribehouse" mode. |
| Room name vs short name | `Room.name` is the full key (e.g. `en-1`); `Room.short_name` is the part after the community. For tribe houses both are `'*\x03<name>'`. |
| House invitation | Lets a non-member enter another tribe's house. Stored in memory only, per guest, as a set of tribe ids. |
| `@handles(code)` | Registers a function for an incoming packet code (see `net/dispatch.py`). |
| `@command(*names)` | Registers a chat command (`/name argument`) in `commands/registry.py`; the function receives the player and the text after the command name. No `roles=` means anybody may type it; the function itself checks permissions. |
| Legacy packet | The game's older text protocol: one packet `(1, 1)` holding a string of fields separated by `\x01` (`legacy_packet` in `net/protocol.py`). Music still uses it. |
| `send_translated` | Sends a chat message whose text comes from the translation files by key (`'InvTribu_MaisonVide'` = "the tribe house is empty"), optionally coloured (`'R'` = red). |
| Vanilla maps | The built-in maps numbered 0–210, available without any map data. |
| Slice `s[len(prefix):]` | Everything in `s` after the prefix, used to get the tribe name back from a room name. |

## Walkthrough

### Line 1 — module docstring

```python
"""Tribe house: access rules, entering it, house invitations (/inv, /invkick) and /music."""
```

- Tribe house: access rules, entering it, invitations (`/inv`, `/invkick`) and `/music`.

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Type hints stay strings, so `Player`, `Room` and `World` can be imported for type checking only.

### Lines 5–15 — imports

```python
from typing import TYPE_CHECKING, Optional, Tuple

from server.accounts.nicknames import name_key
from server.commands.registry import command
from server.game.messages import send_translated
from server.game.room import DEFAULT_ROOM, TRIBE_HOUSE_PREFIX, VANILLA_MAPS
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader, legacy_packet
from server.tribes.members import find_member, membership
from server.tribes.store import Right, Tribe
```

- `name_key` for case-insensitive name keys.
- `command` and `handles` register chat commands and packet handlers.
- `send_translated` sends translated chat lines.
- Room constants: the default room, the tribe house prefix, the vanilla map range.
- Packet codes, the packet builder/reader and the legacy text packet helper.
- Membership helpers and the store types.

### Lines 17–20 — type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
    from server.game.world import World
```

- Only for type hints. `Player` and `World` are imported this way to avoid import cycles (`game/player.py` and `game/world.py` sit above this module); `Room` only appears in hints, while the module-level constants from `game/room.py` are imported for real on line 10.

### Lines 23–25 — which maps can be a tribe house?

```python
def is_house_map(world: World, code: int) -> bool:
    # official: only maps exported as tribe houses (P22); we have none, so any map the server can play
    return code in VANILLA_MAPS or world.maps.get(code) is not None
```

- The comment explains the shortcut: the official game only accepts maps of category P22 (tribe house maps), but this server has none, so it accepts any vanilla map (0–210) or any map stored in the `maps` table.
- Used by `requests.change_house_map`.

### Lines 28–29 — room name of a tribe's house

```python
def house_name(tribe: Tribe) -> str:
    return TRIBE_HOUSE_PREFIX + tribe.name
```

- `'*\x03' + tribe.name`, e.g. `'*\x03Cheesers'`.

### Lines 32–33 — tribe owning a room

```python
def house_tribe(room: Room) -> Optional[Tribe]:
    return room.world.tribes.find(room.short_name[len(TRIBE_HOUSE_PREFIX) :]) if room.is_tribe_house else None
```

- If the room is a tribe house, strips the prefix from its short name and looks the tribe up by name (case-insensitive); otherwise `None`.
- Returns `None` too for a house whose tribe was dissolved or renamed.

### Lines 36–40 — does the player have a right in their own house?

```python
def has_house_right(player: Player, right: int) -> bool:
    """Tribe members whose rank has `right`, in their own tribe house."""
    found = membership(player)
    tribe = house_tribe(player.room) if player.room else None
    return bool(found and tribe and found.tribe.id == tribe.id and found.rank.has(right))
```

- The docstring sums it up: true only for a member of the tribe that owns the room the player is standing in, whose rank has `right` (chiefs have every right).
- `bool(...)` turns the chain of `and` (which might return `None` or a `Membership`) into a plain boolean.
- A member visiting another tribe's house, or standing in a normal room, gets `False`.

### Lines 43–50 — may this player enter that room?

```python
def may_enter(player: Player, room_key: str) -> bool:
    if not room_key.startswith(TRIBE_HOUSE_PREFIX):
        return True
    found = membership(player)
    if found and house_name(found.tribe).lower() == room_key.lower():
        return True
    tribe = player.world.tribes.find(room_key[len(TRIBE_HOUSE_PREFIX) :])
    return bool(tribe and tribe.id in player.world.house_invites.get(name_key(player.name), set()))
```

- Called with the full room key before joining (from `gameplay.on_join_room` and `login`).
- Lines 44–45: rooms that are not tribe houses are always allowed here (other checks, like passwords and bans, live elsewhere).
- Lines 46–48: members may enter their own tribe's house; names are compared case-insensitively.
- Lines 49–50: anyone else needs a pending house invitation for that tribe. A house of a tribe that doesn't exist (`tribe` is `None`) is refused.

### Lines 53–57 — enter my tribe house (packet 16,1)

```python
@handles(Incoming.ENTER_TRIBE_HOUSE)
def on_enter_tribe_house(player: Player, packet: PacketReader) -> None:
    found = membership(player)
    if found:
        player.join_room(house_name(found.tribe))
```

- The client's "tribe house" button. If the player is in a tribe, they join its house room (it is created on first join). Players without a tribe are ignored silently.

### Lines 60–69 — accept a house invitation (packet 16,2)

```python
@handles(Incoming.JOIN_TRIBE_HOUSE_INVITE)
def on_join_tribe_house_invite(player: Player, packet: PacketReader) -> None:
    inviter = player.world.find_player(packet.utf())
    found = membership(inviter) if inviter else None
    if not found or found.tribe.id not in player.world.house_invites.get(name_key(player.name), set()):
        return
    house = player.world.rooms.get(house_name(found.tribe))
    if not house or not house.players:
        return send_translated(player, 'InvTribu_MaisonVide')
    player.join_room(house.name)
```

- Line 62: the packet holds the inviter's name; the inviter must be connected.
- Lines 63–65: the inviter's current tribe must be one of the tribes that invited this player. Otherwise nothing happens.
- Lines 66–68: if the house room doesn't exist or is empty, the player gets "the tribe house is empty" (`InvTribu_MaisonVide`) and stays put.
- Line 69: otherwise the player joins the house.
- The invitation is **not** consumed: the guest may come back while it is pending.

### Lines 72–81 — shared check for /inv and /invkick

```python
def house_guest(player: Player, argument: str) -> Optional[Tuple[Tribe, Player]]:
    """The caller's tribe and the online non-member named in `argument`, for /inv and /invkick."""
    found = membership(player)
    if not found or not found.rank.has(Right.LOAD_MAP):
        return None
    target = player.world.find_player(argument)
    if not target or find_member(player.world, found.tribe, target.name):
        send_translated(player, 'Joueur_Existe_Pas', color='R')
        return None
    return found.tribe, target
```

- Returns `(caller's tribe, target player)` or `None`.
- Lines 74–76: the caller must be in a tribe and have the `LOAD_MAP` right (the "can manage the house" right, not `INVITE`), else nothing happens and no message is sent.
- Lines 77–80: the target must be connected and must **not** be a member of the caller's tribe (members don't need invitations). Otherwise the caller gets the red "player doesn't exist" message (`Joueur_Existe_Pas`).

### Lines 84–95 — /inv <name>

```python
@command('inv')
def invite_to_house(player: Player, argument: str) -> None:
    guest = house_guest(player, argument)
    if not guest:
        return
    tribe, target = guest
    house = player.world.rooms.get(house_name(tribe))
    if not house or not house.players:
        return send_translated(player, 'InvTribu_MaisonVide', color='R')
    player.world.house_invites.setdefault(name_key(target.name), set()).add(tribe.id)
    target.send(Packet(Outgoing.TRIBE_HOUSE_INVITE).utf(player.name).utf(tribe.name))
    send_translated(player, 'InvTribu_InvitationEnvoyee', target.name)
```

- Line 86–88: validation via `house_guest`.
- Lines 90–92: invitations only make sense while someone is in the house; an empty or missing house gives the red "tribe house is empty" message.
- Line 93: records the invitation (creating the guest's set on first use).
- Line 94: sends the guest `TRIBE_HOUSE_INVITE` `(16, 2)` with the inviter's name and the tribe name, which shows an invitation popup.
- Line 95: confirms to the inviter ("invitation sent to <name>").

### Lines 98–108 — /invkick <name>

```python
@command('invkick')
def kick_from_house(player: Player, argument: str) -> None:
    guest = house_guest(player, argument)
    if not guest:
        return
    tribe, target = guest
    player.world.house_invites.get(name_key(target.name), set()).discard(tribe.id)
    send_translated(player, 'InvTribu_AnnulationEnvoyee', target.name)
    send_translated(target, 'InvTribu_AnnulationRecue', player.name)
    if target.room and target.room.name == house_name(tribe):
        target.join_room(DEFAULT_ROOM)
```

- Same validation as `/inv`.
- Line 104: removes the invitation; `discard` doesn't fail if it wasn't there, and `.get(..., set())` handles a guest with no invitations at all.
- Lines 105–106: tells both sides that the invitation was cancelled.
- Lines 107–108: if the guest is currently in the house, sends them back to the default room `'1'`.

### Lines 111–114 — /music <url> (also /musique)

```python
@command('music', 'musique')
def play_music(player: Player, argument: str) -> None:
    if player.room and has_house_right(player, Right.MUSIC):
        player.room.broadcast(legacy_packet(Outgoing.LEGACY_MUSIC, *([argument] if argument else [])))
```

- Only works for a player standing in their own tribe house with the `MUSIC` right; otherwise it is silently ignored.
- Broadcasts the legacy music packet `(26, 12)` to everyone in the room. With an argument the packet carries it (a music URL); with no argument it carries no field, which presumably stops the music (the client side is not in this repo).
- `*([argument] if argument else [])` passes either one extra field or none.

## How it behaves at runtime

Chief invites a stranger to the Cheesers house (this is the flow tested by `test_tribe_house` in `tests/test_tribes.py`):

```mermaid
sequenceDiagram
    participant C as Chief (in the house)
    participant S as server (house.py)
    participant G as Stranger
    G->>S: join room "*\x03Cheesers"
    S-->>G: refused by may_enter (no invitation)
    C->>S: /inv Stranger
    S->>S: house_invites["stranger"] = {tribe id}
    S-->>G: (16,2) "Chief#1234", "Cheesers"
    S-->>C: "invitation sent to Stranger#1234"
    G->>S: (16,2) "Chief#1234"
    S-->>G: joins "*\x03Cheesers"
    C->>S: /invkick Stranger
    S-->>G: "invitation cancelled", moved to room "1"
```

## Gotchas

- `/inv` and `/invkick` need the `LOAD_MAP` right, not `INVITE`. A Recruiter (invite only) can recruit members but cannot invite house guests.
- House invitations are memory-only and last until the guest logs out or is `/invkick`ed; accepting one does not consume it.
- `has_house_right` only works inside the player's **own** tribe house; staff permissions for map commands come from `roles=` in `commands/room.py`, not from here.
- Tribe house names contain a control character (`\x03`); when testing by hand you must send that exact byte.
- `is_house_map` accepts any playable map, which is looser than the official server.
- Failed checks in `/inv` (no right) and `/music` are silent: the player gets no feedback.
