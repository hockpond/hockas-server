# server/funcorp/effects.py

**What this file does.** It stores the **FunCorp** effects of one room. FunCorp is a staff role in Transformice whose members run fun events: they can resize mice, recolour fur and names, give fake nicknames, tie two mice together, and give powers like "meep" (an explosion push) or transformations. This file has no commands — it is the per-room state (`FunCorp`, one per `Room`) and the packet builders that show effects to clients. Effects last until they are changed, until `/funcorp` mode is switched off, or until the player leaves the room.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/game/room.py` | creates `self.funcorp = FunCorp(self)`; calls `apply()` at round start, `apply(player)` when someone joins, `forget(player)` when someone leaves; turns `active` off when the room empties |
| imported by | `server/funcorp/handlers.py` | `Effects`, `effects_key`, `size_packet`, `name_color_packet`, `link_packet`, `unlink_packet` |
| imported by | `server/game/player.py` | `Effects` type; `funcorp_effects()` reads `room.funcorp.get(self)` for `display_name` (nickname) and `player_info` (fur and name colour) |
| read by | `server/game/room_list.py` | `room.funcorp.active` is shown in the room list |
| tested by | `tests/test_commands.py` | `test_funcorp_needs_the_role_and_the_mode`, `test_funcorp_effects`, `test_meep_and_transform_only_when_given` |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | `Outgoing` codes, `Packet` |

```mermaid
flowchart LR
    room[game/room.py] -->|owns one| fc[FunCorp in funcorp/effects.py]
    handlers[funcorp/handlers.py] -->|change effects| fc
    player[game/player.py] -->|nickname, colours| fc
    roomlist[game/room_list.py] -->|active flag| fc
    fc -->|size / colour / link / meep packets| clients((Clients in the room))
```

## Key ideas

| Term | Meaning |
|---|---|
| FunCorp mode | A per-room switch (`FunCorp.active`). Effect commands only work while it is on. |
| Effects | One player's set of changes, a dataclass with defaults meaning "no change". |
| Effects key | The player's name in lower case (`effects_key`). Effects are stored by name, not by the `Player` object, so a lookup never keeps a disconnected object alive. |
| Linked mice | Two mice joined by a visible link; each `Effects.link` holds the *key* of the partner. |
| Meep | A power: the mouse can trigger a small explosion that pushes nearby mice. |
| Transformation | A power: the mouse can turn into objects (client feature, unlocked by a packet). |
| Broadcast | Send the same packet to every player in the room (`room.broadcast`). |
| `Optional[int] = None` | `None` means "not set", which is different from colour `0` (black). |

## Walkthrough

### Line 1 — Module docstring

```python
"""Per-room FunCorp effects; they last until changed, /funcorp is turned off or the player leaves."""
```

- States the lifetime rule of every effect.

### Line 3 — Postponed annotations

```python
from __future__ import annotations
```

- Type hints become strings, so `Player` and `Room` can be referenced without importing them at runtime.

### Lines 5–6 — Standard library imports

```python
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, Optional
```

- `dataclass` for `Effects`; typing helpers.

### Lines 8–9 — Project imports

```python
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
```

- Outgoing packet codes and the packet builder.

### Lines 11–13 — Type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
```

- `room.py` imports this module, so importing `Room` for real would be circular.

### Lines 16–24 — `Effects` dataclass

```python
@dataclass
class Effects:
    size: float = 1.0
    fur_color: Optional[int] = None
    name_color: Optional[int] = None
    nickname: str = ''
    meep: bool = False
    transformation: bool = False
    link: Optional[str] = None
```

- `size`: scale factor, 1.0 = normal.
- `fur_color`: replacement fur colour as `0xRRGGBB`, or `None`.
- `name_color`: colour of the name above the mouse, or `None`.
- `nickname`: fake name, empty string = none.
- `meep`, `transformation`: whether the powers are given.
- `link`: effects key of the linked partner, or `None`.

### Lines 27–28 — `effects_key`

```python
def effects_key(player: Player) -> str:
    return player.name.lower()
```

- Lower-cased full name (including the `#tag` if the name has one). Every lookup in this file and in handlers.py goes through it, so keys are consistent.

### Lines 31–35 — `FunCorp.__init__`

```python
class FunCorp:
    def __init__(self, room: Room):
        self.room = room
        self.active = False
        self.effects: Dict[str, Effects] = {}
```

- Remembers the room, starts with the mode off and no effects.

### Lines 37–38 — `of` — get or create

```python
    def of(self, player: Player) -> Effects:
        return self.effects.setdefault(effects_key(player), Effects())
```

- Returns the player's effects, creating a default entry if missing. Used when a command is about to change something.

### Lines 40–41 — `get` — read only

```python
    def get(self, player: Player) -> Optional[Effects]:
        return self.effects.get(effects_key(player))
```

- Returns the effects or `None`, never creates. Used when only checking.

### Lines 43–44 — `clear`

```python
    def clear(self) -> None:
        self.effects.clear()
```

- Drops every effect (used when the mode is turned off, after reset packets are sent).

### Lines 46–51 — `unlink`

```python
    def unlink(self, player: Player) -> None:
        effects = self.of(player)
        partner = self.effects.get(effects.link or '')
        if partner:
            partner.link = None
        effects.link = None
```

- Breaks the player's link on both sides: the partner's `link` is cleared too if the partner still has effects. `effects.link or ''` avoids looking up `None`. Note it uses `of`, so it creates an empty entry if the player had none.

### Lines 53–58 — `forget`

```python
    def forget(self, player: Player) -> None:
        key = effects_key(player)
        self.effects.pop(key, None)
        for other in self.effects.values():
            if other.link == key:
                other.link = None
```

- Called by `Room.remove_player`. Deletes the leaving player's effects and clears the `link` of anyone who was linked to them.

### Lines 60–62 — `apply` — setup

```python
    def apply(self, target: Optional[Player] = None) -> None:
        send = target.send if target else self.room.broadcast
        players_by_key = {effects_key(member): member for member in self.room.players}
```

- With a `target`, packets go only to that player (a newcomer catching up); without one, they go to the whole room.
- `players_by_key` maps keys back to current room members.

### Lines 63–66 — `apply` — skip absent players

```python
        for key, effects in self.effects.items():
            player = players_by_key.get(key)
            if not player:
                continue
```

- Effects may exist for names no longer in the room; they are skipped.

### Lines 67–70 — `apply` — size and name colour

```python
            if effects.size != 1:
                send(size_packet(player, effects.size))
            if effects.name_color is not None:
                send(name_color_packet(player, effects.name_color))
```

- Only non-default values are sent.

### Lines 71–73 — `apply` — links

```python
            partner = players_by_key.get(effects.link or '')
            if partner and key < effects_key(partner):
                send(link_packet(player, partner))
```

- Sends the link once per pair: only from the side whose key sorts first (`key < effects_key(partner)`), so the pair is not drawn twice.

### Lines 74–78 — `apply` — personal powers

```python
            if target is None or target is player:
                if effects.meep:
                    player.send(Packet(Outgoing.MEEP).bool(True))
                if effects.transformation:
                    player.send(Packet(Outgoing.TRANSFORMATIONS).bool(True))
```

- Meep and transformation are unlocked only on the owner's own client. When `apply` targets one newcomer, only the newcomer's own powers are re-sent; on a full `apply()` every owner gets theirs.
- Fur colour and nickname are not sent here: they are part of the player info that `room.respawn` / join packets already carry (`player.py`).

### Lines 81–82 — `size_packet`

```python
def size_packet(player: Player, size: float) -> Packet:
    return Packet(Outgoing.PLAYER_SIZE).int(player.id).short(round(size * 100)).bool(False)
```

- `PLAYER_SIZE` (5,31): player id, size × 100 as a short (2.5 → 250), and `False` (a flag whose meaning is not documented here).

### Lines 85–86 — `name_color_packet`

```python
def name_color_packet(player: Player, color: int) -> Packet:
    return Packet(Outgoing.NAME_COLOR).int(player.id).int(color)
```

- `NAME_COLOR` (29,4): player id and colour as an int.

### Lines 89–90 — `link_packet`

```python
def link_packet(player: Player, partner: Player) -> Packet:
    return Packet(Outgoing.LINK_MICE).bool(True).int(player.id).int(partner.id)
```

- `LINK_MICE` (5,48): `True` = link, then both player ids.

### Lines 93–94 — `unlink_packet`

```python
def unlink_packet(player: Player) -> Packet:
    return Packet(Outgoing.LINK_MICE).bool(False).int(player.id)
```

- Same code with `False` and one id: remove that mouse's link.

## How it behaves at runtime

A FunCorp member has made `Mouse` twice as big; then `Newbie` joins the room:

1. `Room.add_player(newbie)` sends the usual join packets, then calls `self.funcorp.apply(newbie)`.
2. `apply` uses `newbie.send` as `send`. It finds `Mouse`'s effects (`size = 2.0`) and sends `PLAYER_SIZE` (Mouse id, 200) only to Newbie.
3. Because `target` is Newbie and not Mouse, Mouse's meep/transformation packets are not re-sent.
4. At the next round start `Room` calls `apply()` with no target: everything is broadcast again (a new map re-creates every mouse, so the effects must be re-sent).

```mermaid
sequenceDiagram
    participant R as Room
    participant F as FunCorp
    participant N as Newbie client
    R->>F: apply(newbie)
    F->>N: 5,31 PLAYER_SIZE Mouse 200
    F->>N: 29,4 NAME_COLOR (if set)
    F->>N: 5,48 LINK_MICE (once per pair)
```

## Gotchas

- Keys are full lower-cased names. Handlers look up targets with `name_key` (base name without tag) but store effects with `effects_key`; both start from `member.name`, so they stay consistent as long as nobody builds keys another way.
- `unlink` calls `of`, which creates an empty `Effects` entry as a side effect.
- `apply` does not send fur colour or nickname; callers must `respawn` the mouse for those to show.
- Effects survive round changes but not leaving the room; and when the last player leaves, `Room.remove_player` sets `active = False`.
