# server/commands/room.py

**What this file does.** It defines the chat commands that act on the room the player is in: kill yourself (`/mort`), change or queue the map (`/np`, `/npp`), pick the next shaman (`/ch`), choose or show the *sync* player (`/sy`, `/sy?`), make it snow (`/neige`), set a room password (`/pw`), show map info (`/info`), the vote-ban logic used by `/ban`, and shortcuts that jump to a game mode (`/vanilla`, `/survivor`, `/racing`, `/bootcamp`, `/defilante`).

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `server/accounts/nicknames.py` (`name_key`), `server/commands/registry.py` (`command`, `STAFF`, `MODERATORS`), `server/game/gameplay.py` (`kill`), `server/game/messages.py` (`send_message`, `send_translated`, `broadcast_translated`), `server/game/room.py` (`BAN_VOTES = 8`, `DEFAULT_ROOM = '1'`), `server/net/opcodes.py`, `server/net/protocol.py`, `server/tribes/house.py` (`has_house_right`), `server/tribes/store.py` (`Right`) |
| Imported by | `server/app.py` (`HANDLER_MODULES`, registers the commands), `server/commands/moderation.py` (`vote_ban`), `server/commands/admin.py` (`player_in_room`) |
| Tests | `tests/test_commands.py`: `test_np_needs_staff`, `test_npp_and_ch_apply_to_the_next_round`, `test_room_password`, `test_no_password_on_official_rooms`, `test_owner_bans_from_strm_room`, `test_vote_ban_needs_eight_votes`, `test_ch_sy_and_neige_need_a_moderator`, `test_sync`, `test_game_mode_rooms` |

```mermaid
flowchart LR
    Reg[registry.on_command] --> Cmds[room.py commands]
    Cmds -->|skip_to_map, queued_map, next_shaman, set_sync, snow, password, ban| Room[game/room.py Room]
    Cmds -->|kill| GP[game/gameplay.py]
    Cmds -->|has_house_right| TH[tribes/house.py]
    Mod[moderation.py /ban] -->|non-moderators| VB[vote_ban]
```

## Key ideas

| Term | Meaning |
|---|---|
| Round / map | A room plays one map per round (usually 2 minutes). Maps are identified by a number shown as `@123`. Numbers below ~211 are *vanilla* maps built into the client. |
| Shaman | The player each round who can summon objects to help others. `/ch` forces who it is next round. |
| Sync player | One client per room is trusted to report physics of shared objects to the others (the "synchroniser"). `/sy` changes it. |
| Tribe house | A tribe's private room. Members whose rank has the "load map" right may change its map. |
| `name_key(name)` | Lower-cased name without the `#0000` tag, used to compare player names. |
| Official room | A room named only with a number or a mode + number (`1`, `vanilla3`, `racing12`, ...); regex `OFFICIAL_ROOM` in `server/game/room.py`. |
| `strm_` room | A "streamer" room `*strm_<name>` owned by that player (`Room.owner_name()`). |
| Translated message | `send_translated(player, 'Key', args)` sends text from the game's language files by key (French names like `ProchaineChamane` = "next shaman"). |
| `asyncio.create_task` | Starts a coroutine in the background and returns immediately. |

## Walkthrough

### Lines 1–20 — docstring and imports

```python
"""Chat commands about the current room: map, shaman, sync, snow, password, ban votes, mode shortcuts."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Callable, Optional

from server.accounts.nicknames import name_key
from server.commands.registry import MODERATORS, STAFF, command
from server.game.gameplay import kill
from server.game.messages import broadcast_translated, send_message, send_translated
from server.game.room import BAN_VOTES, DEFAULT_ROOM
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
from server.tribes.house import has_house_right
from server.tribes.store import Right

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
```

- Docstring lists the topics of this module.
- `asyncio` for the snow task; typing helpers.
- See "Where it fits" for what each import provides. `Player` and `Room` are imported only for type hints.

### Lines 23–24 — `player_in_room`

```python
def player_in_room(room: Room, name: str) -> Optional[Player]:
    return next((member for member in room.players if name_key(member.name) == name_key(name)), None)
```

- Finds a player in `room` by name, ignoring case and the `#tag` (`name_key`). Returns `None` if not there.
- `next(generator, None)` returns the first match or the default.
- Reused by `server/commands/admin.py` (`/respawn`).

### Lines 27–30 — `/mort`, `/kill`, `/die`

```python
@command('mort', 'kill', 'die')
def die(player: Player, argument: str) -> None:
    if player.room:
        kill(player, player.room, death_type=0)
```

- Public (no roles). Kills your own mouse with `death_type=0`.
- `kill` in `server/game/gameplay.py` does nothing if you are already dead or finished; otherwise it marks you dead, broadcasts the death to the room and handles the round end.
- `argument` is ignored.

### Lines 33–34 — `loads_house_maps`

```python
def loads_house_maps(player: Player) -> bool:
    return has_house_right(player, Right.LOAD_MAP)
```

- The `allowed` callback used by several commands below: `True` when the player is in **their own** tribe's house and their rank has `Right.LOAD_MAP` (right number 9 in `server/tribes/store.py`).

### Lines 37–47 — `/np` (next map now)

```python
@command('np', roles=STAFF, allowed=loads_house_maps)
def next_map(player: Player, argument: str) -> None:
    map_code = argument.lstrip('@')
    if not player.room:
        return
    if not map_code and player.room.is_tribe_house:
        map_code = str(player.room.house_map())
    if not map_code.isdigit():
        return send_message(player, '<R>/np @code')
    player.room.skip_to_map(int(map_code))
    send_message(player, f'<J>Map changed to <BL>@{map_code}</BL>.')
```

- Allowed for `STAFF` (mapcrew, moderators, and admins) **or** tribe members with the load-map right in their house.
- Line 39: accepts `@123` or `123`.
- Lines 42–43: in a tribe house, `/np` with no argument reloads the tribe's own house map.
- Lines 44–45: anything not made of digits gets a red usage line `/np @code`.
- Line 46: `skip_to_map` forces the next map and ends the current round right away (sets `round_over`).
- Line 47: confirmation in the player's chat.

### Lines 50–59 — `/npp` (queue the next map)

```python
@command('npp', roles=STAFF, allowed=loads_house_maps)
def queue_map(player: Player, argument: str) -> None:
    if not player.room:
        return
    map_code = argument.lstrip('@')
    player.room.queued_map = int(map_code) if map_code.isdigit() else None
    if player.room.queued_map is None:
        broadcast_translated(player.room, 'ProchaineCarteAleatoire')
    else:
        broadcast_translated(player.room, 'ProchaineCarteAvecInfo', f'@{map_code}')
```

- Same permissions as `/np`.
- Sets `room.queued_map`, which is used at the **next** natural round change instead of the rotation. A missing or invalid code clears it (`None`).
- Tells the whole room in its language: `ProchaineCarteAleatoire` ("next map: random") or `ProchaineCarteAvecInfo` with `@code`.

### Lines 62–75 — `/ch` (choose the next shaman)

```python
@command('ch', roles=MODERATORS, allowed=loads_house_maps)
def choose_shaman(player: Player, argument: str) -> None:
    room = player.room
    if not (room and argument):
        return
    target = player_in_room(room, argument)
    if not target:
        return send_message(player, f'<R>{argument} is not in this room.')
    if room.next_shaman == target.name:
        room.next_shaman = None
        broadcast_translated(room, 'PasProchaineChamane', target.name)
    else:
        room.next_shaman = target.name
        broadcast_translated(room, 'ProchaineChamane', target.name)
```

- Moderators (and admins), or tribe members with the load-map right in their house. Map crew alone is **not** enough (`test_ch_sy_and_neige_need_a_moderator`).
- Needs a room and a name; the target must be in the same room, otherwise a red error.
- Toggle: if the target is already chosen, the choice is cleared (`PasProchaineChamane`); otherwise it is set (`ProchaineChamane`). The room is told either way.
- The room uses `next_shaman` when picking shamans at the next round (`take_next_shaman` in `server/game/room.py`).

### Lines 78–85 — `/sy` (set the sync player)

```python
@command('sy', roles=MODERATORS, allowed=loads_house_maps)
def choose_sync(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    room.set_sync(player_in_room(room, argument) or room.players[0])
    send_translated(player, 'NouveauSync')
    send_message(player, '<BV>' + room.sync_player.name)
```

- Same permissions as `/ch`.
- If the named player is in the room, they become sync; otherwise (no or unknown name) the **first player of the room** does. `set_sync` broadcasts a legacy `LEGACY_SYNC` packet.
- The caller gets `NouveauSync` ("new sync") and the sync player's name.

### Lines 88–92 — `/sy?` (show the sync player)

```python
@command('sy?', roles=MODERATORS, allowed=loads_house_maps)
def show_sync(player: Player, argument: str) -> None:
    if player.room and player.room.sync_player:
        send_translated(player, 'SyncEnCours')
        send_message(player, '<BV>' + player.room.sync_player.name)
```

- Same permissions. Shows `SyncEnCours` ("current sync") and the name, if there is one.

### Lines 95–99 — `/neige` (snow)

```python
@command('neige', roles=MODERATORS, allowed=loads_house_maps)
def snow(player: Player, argument: str) -> None:
    if player.room:
        asyncio.create_task(player.room.snow())
        send_message(player, '<J>Snow for 1 minute.')
```

- Same permissions. Starts `room.snow()` in the background: it broadcasts "snow on", sleeps 60 s (`SNOW_SECONDS`), then "snow off". The command returns immediately with a confirmation.

### Lines 102–110 — `/pw` (room password)

```python
@command('pw')
def room_password(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    if room.is_official or not (room.creator == name_key(player.name) or player.has_role(*STAFF)):
        return send_message(player, "<R>You can't set a password on this room.")
    room.password = argument
    send_message(player, '<J>Room password set.' if argument else '<J>Room password removed.')
```

- Public, but checked inside: refused in official rooms, and only the room's **creator** (the first player who joined it) or staff may set it. Admins pass via `has_role`.
- `room.password = argument`; an empty argument removes the password. Other players joining must then give it: the `JOIN_ROOM` handler in `server/game/gameplay.py` answers a wrong password with `Outgoing.ROOM_PASSWORD` (the creator gets in without it), and `server/game/room_list.py` hides password rooms from the list.
- The password is stored in memory only and in plain text; it is a casual lock, not a secret.

### Lines 113–116 — `/info`

```python
@command('info')
def map_info(player: Player, argument: str) -> None:
    if player.room:
        send_message(player, f'<V>Tigrounette<N> - <BL>{player.room.map_code}<N> - <V>Vanilla')
```

- Public. Prints `Tigrounette - <map code> - Vanilla`. The author `Tigrounette` and category `Vanilla` are **hard-coded**, even for extracted custom maps (where the real author and category are known in `room.custom_map`).

### Lines 119–136 — `vote_ban`

```python
def vote_ban(player: Player, argument: str) -> None:
    room = player.room
    target = room and player_in_room(room, argument)
    if not target or target is player or player.is_guest:
        return
    votes_needed = 1 if room.owner_name() == name_key(player.name) else BAN_VOTES
    voters = room.ban_votes.setdefault(name_key(target.name), set())
    voters.add(player.name.lower())
    if len(voters) < votes_needed:
        send_message(player, f'<J>Vote to ban <V>{target.name}</V>: {len(voters)}/{votes_needed}.')
    else:
        room.ban(target.name)
        room.broadcast(
            Packet(Outgoing.MESSAGE).utf(
                f'<font color="#009D9D">[•]</font> <font color="#6C77C1">{target.name} o/</font>'
            )
        )
        target.join_room(DEFAULT_ROOM)
```

- Not a registered command: `/ban` in `server/commands/moderation.py` calls it for players who are not moderators/arbitres.
- Line 121: `room and player_in_room(...)` gives `None`/falsy when there is no room or no such player.
- Line 122: ignore voting for nobody, for yourself, or as a guest.
- Line 124: in a `*strm_<owner>` room the owner's single vote is enough; otherwise `BAN_VOTES = 8` distinct voters are needed.
- Lines 125–126: votes are a set of voter names per target, kept on the room (`room.ban_votes`), so the same player cannot vote twice.
- Lines 127–128: not enough yet → tell the voter the count (`3/8`).
- Lines 129–136: enough → `room.ban` bans the target from this room for 1 hour (`BAN_SECONDS = 3600`, in memory) and clears the votes; the room sees `<name> o/` ("bye" emoticon) in the game's ban colours; the target is moved to room `1`.

### Lines 139–144 — `go_to_mode`

```python
def go_to_mode(mode: str) -> Callable[[Player, str], None]:
    def go(player: Player, argument: str) -> None:
        player.join_room(f'{mode}1')

    go.__name__ = f'go_to_{mode}'
    return go
```

- A factory that builds one command function per game mode. `go` sends the player to room `<mode>1` (e.g. `racing1`); `join_room` prefixes the community (e.g. `en-racing1`).
- Line 143: renames the generated function (`go_to_racing`, ...) so it reads well in logs and debuggers instead of every one being called `go`.

### Lines 147–148 — register the mode shortcuts

```python
for mode in ('vanilla', 'survivor', 'racing', 'bootcamp', 'defilante'):
    command(mode)(go_to_mode(mode))
```

- Calls the decorator by hand for each mode: `/vanilla`, `/survivor`, `/racing`, `/bootcamp`, `/defilante`, all public.
- Passing `mode` as an argument to `go_to_mode` gives each function its own copy. (A plain `lambda` in the loop would capture the loop variable and all five would go to `defilante`.)

## How it behaves at runtime

Eight players vote to ban a griefer in room `en-room`:

```mermaid
sequenceDiagram
    participant V as Voter 1..7
    participant V8 as Voter 8
    participant M as moderation./ban
    participant VB as vote_ban
    participant R as Room
    V->>M: /ban griefer
    M->>VB: not a moderator -> vote_ban
    VB->>R: ban_votes["griefer"] += voter
    VB-->>V: "Vote to ban griefer: n/8"
    V8->>M: /ban griefer
    M->>VB: vote_ban
    VB->>R: 8 votes -> room.ban("Griefer#1234")
    R-->>R: broadcast "Griefer#1234 o/"
    VB->>R: griefer.join_room("1")
```

## Gotchas

- **Permission is checked twice for some commands**: once by the registry (roles / `allowed`) and once inside (e.g. `/pw` checks creator/staff; `vote_ban` ignores guests).
- **Map crew cannot use `/ch`, `/sy`, `/neige`** (only `MODERATORS`), but can use `/np` and `/npp` (`STAFF`).
- **`/sy` with a wrong name silently picks the first player** instead of reporting an error.
- **Room bans and votes live in memory** on the `Room` object: they disappear when the room empties (its round loop ends and removes it from `world.rooms`) or on restart. They are not account sanctions.
- **Vote keys differ**: voters are stored as `player.name.lower()` (keeps the tag), targets as `name_key` (tag removed). Harmless, but do not mix them.
- **`/info` is a placeholder** with a hard-coded author and category.
- **`/neige` can be stacked**: two quick calls start two tasks; the first one's "snow off" ends the snow early for the second.
