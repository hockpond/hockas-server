# server/funcorp/handlers.py

**What this file does.** It defines the FunCorp **chat commands** (`/funcorp`, `/changesize`, `/colormouse`, `/colornick`, `/changenick`, `/linkmice`, `/meep`, `/transformation`) and the two in-game packets those powers unlock: the meep explosion (`8,39`) and a transformation (`27,11`). Every command needs the `funcorp` role (admins pass any role check) and, except `/funcorp` itself, needs FunCorp mode switched on in the room. The state they change lives in `server/funcorp/effects.py`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/app.py` | `'server.funcorp.handlers'` is in the handler list; importing it registers the commands and packet handlers |
| tested by | `tests/test_commands.py` | role and mode checks, sizes/colours/links/meep, reset on `/funcorp` off, meep/transform only when given |
| depends on | `server/funcorp/effects.py` | `Effects`, `effects_key` and the four packet builders |
| depends on | `server/commands/registry.py` | `@command(name, roles=...)` |
| depends on | `server/net/dispatch.py` | `@handles(code)` |
| depends on | `server/accounts/roles.py` | `Role.FUNCORP` |
| depends on | `server/accounts/nicknames.py` | `name_key` |
| depends on | `server/game/messages.py` | `send_message` (raw text), `broadcast_translated` (localized text to the room) |
| depends on (runtime) | `server/game/room.py` | `room.funcorp`, `room.players`, `room.broadcast`, `room.respawn` |

```mermaid
flowchart LR
    chat((/changesize ...)) --> registry[commands/registry.py on_command]
    registry -->|role check| handlers[funcorp/handlers.py]
    meep((8,39 / 27,11 packets)) --> dispatch[net/dispatch.py] --> handlers
    handlers --> effects[funcorp/effects.py]
    handlers --> room[game/room.py broadcast / respawn]
```

## Key ideas

| Term | Meaning |
|---|---|
| `@command(name, roles=...)` | Registers a chat command. `registry.on_command` splits `/name argument`, checks `player.has_role(*roles)` and calls `action(player, argument)`. Admins pass every role check. |
| Role | A staff permission stored on the account (`arbitre`, `moderator`, `admin`, `mapcrew`, `luateam`, `funcorp`, `fashion_squad`). |
| `*` target | Means "every player in the room". |
| Respawn | `room.respawn(player)` removes and re-adds the mouse on every client, so look and name changes appear at once. Only works for a mouse that is currently playing. |
| Client markup | Messages use the game's HTML-like colour tags: `<R>` red (errors), `<J>` yellow, `<V>` green (names), `<BL>` light blue. |
| Translated message | `broadcast_translated(room, key, ...)` looks up `key` in each player's language file (for example `FunCorpActiveAvecMembres`). |
| varint | Variable-length signed integer (LEB128): small values use one byte. The meep packet carries x and y this way. |

## Walkthrough

### Line 1 — Module docstring

```python
"""FunCorp commands and the meep / transformation packets they unlock."""
```

- Commands plus the two powers' packets.

### Line 3 — Postponed annotations

```python
from __future__ import annotations
```

- Hints are strings; `Player` and `Room` can be named without runtime imports.

### Line 5 — Typing imports

```python
from typing import TYPE_CHECKING, List, Optional
```

- `List`, `Optional` for hints.

### Lines 7–14 — Project imports

```python
from server.accounts.nicknames import name_key
from server.accounts.roles import Role
from server.commands.registry import command
from server.funcorp.effects import Effects, effects_key, link_packet, name_color_packet, size_packet, unlink_packet
from server.game.messages import broadcast_translated, send_message
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
```

- Name normalisation, roles, the command and packet decorators, the effects module, message helpers, packet codes and classes.

### Lines 16–18 — Type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
```

- Avoids circular imports with the game package.

### Lines 20–22 — Constants

```python
FUNCORP = (Role.FUNCORP,)
MIN_SIZE, MAX_SIZE = 0.1, 5.0
MEEP_POWER, SHAMAN_MEEP_POWER = 5, 10
```

- `FUNCORP`: the roles tuple passed to every `@command` here.
- Size is clamped between 0.1 and 5.0.
- Meep power: 5 for a normal mouse, 10 for the shaman.

### Lines 23–27 — Help text

```python
HELP = (
    '<J>FunCorp commands:</J> <BL>/funcorp</BL>, /changesize <names|*> <size|off>, '
    '/colormouse <names|*> <hex|off>, /colornick <names|*> <hex|off>, /changenick <name> <nick|off>, '
    '/linkmice <name> <name>|off, /meep <names|*> [off], /transformation <names|*> [off]'
)
```

- Shown by `/funcorp help`. Adjacent string literals are joined by Python into one string.

### Lines 30–38 — `targets` — resolve names

```python
def targets(player: Player, names: List[str]) -> List[Player]:
    if '*' in names:
        return list(player.room.players)
    wanted = {name_key(name) for name in names}
    found = [member for member in player.room.players if name_key(member.name) in wanted]
    missing = wanted - {name_key(member.name) for member in found}
    if missing:
        send_message(player, '<R>Not in this room: ' + ', '.join(sorted(missing)))
    return found
```

- `*` → every player in the room.
- Otherwise compare base names case-insensitively. Names that match nobody are reported to the caller in red (as lower-case keys).
- Returns the matched players, possibly empty.

### Lines 41–47 — `ready` — mode check

```python
def ready(player: Player) -> bool:
    if not player.room:
        return False
    if not player.room.funcorp.active:
        send_message(player, '<R>Turn on the FunCorp mode first with /funcorp.')
        return False
    return True
```

- No room → `False` silently. Mode off → tells the caller to turn it on first.

### Lines 50–55 — `ready_with_arguments`

```python
def ready_with_arguments(player: Player, arguments_ok: bool, usage: str) -> bool:
    if ready(player) and arguments_ok:
        return True
    if player.room:
        send_message(player, f'<R>{usage}')
    return False
```

- Combines the mode check with an argument check. On a bad argument it prints the usage line. Note: when the mode is off it prints both the "turn on" message and the usage line.

### Lines 58–59 — `changes_look`

```python
def changes_look(effects: Optional[Effects]) -> bool:
    return effects is not None and (bool(effects.nickname) or effects.fur_color is not None)
```

- True if the effects alter what the mouse looks like or is called (nickname or fur colour); those players need a respawn when effects are reset.

### Lines 62–63 — `names_of`

```python
def names_of(players: List[Player]) -> str:
    return ', '.join(f'<V>{player.name}</V>' for player in players)
```

- Formats names in green, comma-separated, for confirmation messages.

### Lines 66–71 — `parse_color`

```python
def parse_color(text: str) -> Optional[int]:
    try:
        color = int(text.lstrip('#'), 16)
    except ValueError:
        return None
    return color if 0 <= color <= 0xFFFFFF else None
```

- Accepts hex with or without `#` (`ff0000`, `#00FF00`). Rejects non-hex text and values above `0xFFFFFF`. Returns `None` on failure.

### Lines 74–77 — `reset_effects` — setup

```python
def reset_effects(room: Room) -> None:
    funcorp = room.funcorp
    to_respawn = [member for member in room.players if changes_look(funcorp.get(member))]
    players_by_key = {effects_key(member): member for member in room.players}
```

- Remembers who needs a respawn *before* clearing, then maps keys to current members.

### Lines 78–91 — `reset_effects` — undo each visible effect

```python
    for key, effects in funcorp.effects.items():
        target = players_by_key.get(key)
        if not target:
            continue
        if effects.size != 1:
            room.broadcast(size_packet(target, 1))
        if effects.link:
            room.broadcast(unlink_packet(target))
        if effects.meep:
            target.send(Packet(Outgoing.MEEP).bool(False))
        if effects.transformation:
            target.send(Packet(Outgoing.TRANSFORMATIONS).bool(False))
        if effects.name_color is not None:
            room.broadcast(name_color_packet(target, 0))
```

- For each player still in the room: size back to 1, remove link, take away meep and transformations (on their own client), and send name colour 0.

### Lines 92–94 — `reset_effects` — clear and respawn

```python
    funcorp.clear()
    for target in to_respawn:
        room.respawn(target)
```

- Clears all effects, then respawns the players whose look changed so the plain look and real name come back.

### Lines 97–103 — `/funcorp` — help

```python
@command('funcorp', roles=FUNCORP)
def toggle_funcorp_mode(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    if argument == 'help':
        return send_message(player, HELP)
```

- Needs a room. `/funcorp help` only shows the help, without toggling.

### Lines 104–108 — `/funcorp` — turn on

```python
    room.funcorp.active = not room.funcorp.active
    if room.funcorp.active:
        organizers = ', '.join(member.name for member in room.players if member.has_role(*FUNCORP))
        broadcast_translated(room, 'FunCorpActiveAvecMembres', organizers)
        return
```

- Flips the mode. When turning on, lists every room member that passes the FunCorp role check (admins included) in the translated "FunCorp active with members" message.

### Lines 109–110 — `/funcorp` — turn off

```python
    reset_effects(room)
    broadcast_translated(room, 'FunCorpDesactive')
```

- Resets all effects and announces it.

### Lines 113–118 — `/changesize` — arguments

```python
@command('changesize', roles=FUNCORP)
def change_size(player: Player, argument: str) -> None:
    usage = '/changesize <names|*> <size|off>'
    words = argument.split()
    if not ready_with_arguments(player, len(words) >= 2, usage):
        return
```

- Needs at least a name and a size: `/changesize mouse 2.5`, `/changesize * off`.

### Lines 119–125 — `/changesize` — parse size

```python
    if words[-1] == 'off':
        size = 1.0
    else:
        try:
            size = min(MAX_SIZE, max(MIN_SIZE, float(words[-1])))
        except ValueError:
            return send_message(player, f'<R>{usage}')
```

- `off` → 1.0. Otherwise a float clamped to 0.1–5.0. Not a number → usage line.

### Lines 126–131 — `/changesize` — apply

```python
    chosen = targets(player, words[:-1])
    for target in chosen:
        player.room.funcorp.of(target).size = size
        player.room.broadcast(size_packet(target, size))
    if chosen:
        send_message(player, f'<J>Size of {names_of(chosen)} set to <BL>{size:g}</BL>.')
```

- Every word except the last is a target name. Stores the size and broadcasts the size packet; confirms with `{size:g}` (`2.5`, `1`, without trailing zeros).

### Lines 134–140 — `set_color_effect` — shared by the two colour commands

```python
def set_color_effect(player: Player, argument: str, usage: str, field: str) -> Optional[List[Player]]:
    if not ready(player):
        return None
    words = argument.split()
    if len(words) < 2:
        send_message(player, f'<R>{usage}')
        return None
```

- Mode check, then at least two words.

### Lines 141–148 — `set_color_effect` — parse and store

```python
    color = None if words[-1] == 'off' else parse_color(words[-1])
    if color is None and words[-1] != 'off':
        send_message(player, f'<R>{usage}')
        return None
    chosen = targets(player, words[:-1])
    for target in chosen:
        setattr(player.room.funcorp.of(target), field, color)
    return chosen
```

- `off` → `None` (no colour). An invalid colour that is not `off` → usage line.
- `setattr(..., field, color)` writes `fur_color` or `name_color` depending on the caller. Returns the targets (or `None` on error).

### Lines 151–158 — `/colormouse`

```python
@command('colormouse', roles=FUNCORP)
def color_mouse(player: Player, argument: str) -> None:
    chosen = set_color_effect(player, argument, '/colormouse <names|*> <hex|off>', 'fur_color')
    if chosen:
        for target in chosen:
            player.room.respawn(target)
        player.room.funcorp.apply()
        send_message(player, f'<J>Fur colour of {names_of(chosen)} changed.')
```

- Sets fur colour, respawns the targets (fur colour is part of the player info sent on spawn), then re-applies all effects to the room because the respawn re-created those mice.

### Lines 161–168 — `/colornick`

```python
@command('colornick', roles=FUNCORP)
def color_nick(player: Player, argument: str) -> None:
    chosen = set_color_effect(player, argument, '/colornick <names|*> <hex|off>', 'name_color')
    if chosen:
        for target in chosen:
            color = player.room.funcorp.of(target).name_color
            player.room.broadcast(name_color_packet(target, 0 if color is None else color))
        send_message(player, f'<J>Name colour of {names_of(chosen)} changed.')
```

- Sets name colour and broadcasts it right away; `off` sends colour 0.

### Lines 171–176 — `/changenick` — arguments

```python
@command('changenick', roles=FUNCORP)
def change_nick(player: Player, argument: str) -> None:
    name, _, nickname = argument.partition(' ')
    nickname = nickname.strip()
    if not ready_with_arguments(player, bool(nickname), '/changenick <name> <nick|off>'):
        return
```

- `partition(' ')` splits the first word (name) from the rest (nickname, may contain spaces).

### Lines 177–183 — `/changenick` — apply

```python
    chosen = targets(player, [name])
    if chosen:
        nickname = '' if nickname == 'off' else nickname
        player.room.funcorp.of(chosen[0]).nickname = nickname
        player.room.respawn(chosen[0])
        player.room.funcorp.apply()
        send_message(player, f'<J>{names_of(chosen)} is now <BL>{nickname or chosen[0].name}</BL>.')
```

- One target only. `off` clears the nickname. The mouse is respawned (the name is in the player info) and effects re-applied. The confirmation shows the new nickname, or the real name if cleared.

### Lines 186–190 — `/linkmice` — arguments

```python
@command('linkmice', roles=FUNCORP)
def link_mice(player: Player, argument: str) -> None:
    words = argument.split()
    if not ready_with_arguments(player, len(words) == 2, '/linkmice <name> <name> or /linkmice <name> off'):
        return
```

- Exactly two words: two names, or a name and `off`.

### Lines 191–199 — `/linkmice` — break the first mouse's link

```python
    room = player.room
    first = targets(player, words[:1])
    if not first:
        return
    first_mouse = first[0]
    room.funcorp.unlink(first_mouse)
    room.broadcast(unlink_packet(first_mouse))
    if words[1] == 'off':
        return send_message(player, f'<J>{names_of(first)} unlinked.')
```

- The first mouse's existing link is always removed (state and an unlink broadcast). With `off`, that is all.

### Lines 200–202 — `/linkmice` — second mouse

```python
    second = targets(player, words[1:])
    if not second or second[0] is first_mouse:
        return
```

- Stops if the second name is not found or is the same mouse.

### Lines 203–209 — `/linkmice` — link

```python
    second_mouse = second[0]
    room.funcorp.unlink(second_mouse)
    room.funcorp.of(first_mouse).link = effects_key(second_mouse)
    room.funcorp.of(second_mouse).link = effects_key(first_mouse)
    room.broadcast(unlink_packet(second_mouse))
    room.broadcast(link_packet(first_mouse, second_mouse))
    send_message(player, f'<J>{names_of(first + second)} linked.')
```

- Unlinks the second mouse from any old partner, stores the link on both sides, broadcasts an unlink for the second mouse and then the new link.

### Lines 212–216 — `toggle_power` — shared by `/meep` and `/transformation`

```python
def toggle_power(player: Player, argument: str, usage: str, field: str, opcode: tuple, label: str) -> None:
    words = argument.split()
    if not ready_with_arguments(player, bool(words), usage):
        return
    enabled = words[-1] != 'off'
```

- Needs at least one word. A last word `off` means "take away"; otherwise every word is a target name.

### Lines 217–222 — `toggle_power` — apply

```python
    chosen = targets(player, words if enabled else words[:-1])
    for target in chosen:
        setattr(player.room.funcorp.of(target), field, enabled)
        target.send(Packet(opcode).bool(enabled))
    if chosen:
        send_message(player, f'<J>{label} {"given to" if enabled else "taken from"} {names_of(chosen)}.')
```

- Stores the flag and sends the unlock/lock packet to the target's own client only; confirms with "given to" / "taken from".
- `opcode` is annotated `tuple` because opcodes are `(category, code)` tuples.

### Lines 225–227 — `/meep`

```python
@command('meep', roles=FUNCORP)
def meep(player: Player, argument: str) -> None:
    toggle_power(player, argument, '/meep <names|*> [off]', 'meep', Outgoing.MEEP, 'Meep')
```

- `/meep mouse` or `/meep * off`.

### Lines 230–239 — `/transformation`

```python
@command('transformation', roles=FUNCORP)
def transformation(player: Player, argument: str) -> None:
    toggle_power(
        player,
        argument,
        '/transformation <names|*> [off]',
        'transformation',
        Outgoing.TRANSFORMATIONS,
        'Transformations',
    )
```

- Same helper with the transformation field and packet.

### Lines 242–248 — Packet: meep explosion (8,39)

```python
@handles(Incoming.MEEP)
def on_meep(player: Player, packet: PacketReader) -> None:
    effects = player.room and player.room.funcorp.get(player)
    if effects and effects.meep and player.is_playing:
        x, y = packet.varint(), packet.varint()
        power = SHAMAN_MEEP_POWER if player.is_shaman else MEEP_POWER
        player.room.broadcast(Packet(Outgoing.MEEP_EXPLOSION).int(player.id).short(x).short(y).int(power))
```

- `player.room and ...` yields `None` when there is no room. Only a playing mouse that was given meep can use it.
- Reads x and y as varints from the client, then broadcasts `MEEP_EXPLOSION` (8,38) with player id, x and y as **shorts**, and power (10 for shaman, else 5).

### Lines 251–255 — Packet: transform (27,11)

```python
@handles(Incoming.TRANSFORM)
def on_transform(player: Player, packet: PacketReader) -> None:
    effects = player.room and player.room.funcorp.get(player)
    if effects and effects.transformation and player.is_playing:
        player.room.broadcast(Packet(Outgoing.TRANSFORM).int(player.id).short(packet.short()))
```

- Same checks for transformations; broadcasts the player id and the shape number (short) the client asked for.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant F as FunCorp member
    participant S as Server
    participant M as Mouse
    participant R as Room
    F->>S: /funcorp
    S->>R: translated "FunCorp active, members: Fc"
    F->>S: /meep mouse
    S->>M: 8,39 MEEP true
    S->>F: "Meep given to Mouse."
    M->>S: 8,39 x,y (varints)
    S->>R: 8,38 MEEP_EXPLOSION id, x, y, 5
    F->>S: /funcorp
    S->>M: 8,39 MEEP false
    S->>R: translated "FunCorp disabled"
```

## Gotchas

- Everything except `/funcorp` refuses to work until the mode is on; tests check the exact red message.
- `/meep off` with no names does nothing (no targets). Use `/meep * off`.
- `reset_effects` and `/colornick off` send name colour `0`, while `server/game/player.py` uses `NO_NAME_COLOR = -1` for "no colour" and notes that 0 would paint the name black. Worth checking in game.
- Respawn only affects playing mice (`room.respawn` checks `is_playing`); a dead mouse shows the new look at the next round.
- Meep coordinates arrive as varints but leave as shorts; values outside -32768..65535 would make `struct.pack` raise.
- Effects are per room and keyed by name: a player who leaves and comes back starts fresh.
