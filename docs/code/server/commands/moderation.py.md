# server/commands/moderation.py

**What this file does.** It defines the staff commands for moderators and arbitres: sanctions (`/ban`, `/bandef`, `/unban`, `/mute`, `/unmute`, `/kick`), the sanction history window (`/casier`), and lookups (`/chercher`, `/join`, `/ls`, `/lsroom`, `/closeroom`, and `/lsmodo`, `/lsarb`, `/lsmc`, `/lsfc`, `/lslua`, `/lsfs` to list online staff by role). Sanctions are stored in the `sanctions` table of the accounts database, so they survive restarts and are checked at login (bans) and when chatting (mutes).

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `server/accounts/roles.py` (`Role`), `server/accounts/store.py` (`Sanction`, and `Accounts` through `player.world.accounts`), `server/commands/player.py` (`online_names_with_role`), `server/commands/registry.py` (`command`), `server/commands/room.py` (`vote_ban`), `server/game/messages.py` (`PINK`, `send_info_window`, `send_message`, `send_translated`), `server/game/room.py` (`DEFAULT_ROOM`), `server/net/opcodes.py`, `server/net/protocol.py` (`legacy_packet`) |
| Imported by | `server/app.py` (`HANDLER_MODULES`) only |
| Sanctions enforced in | `server/accounts/login.py` (`log_in`: active `ban` refuses login), `server/game/gameplay.py` (active `mute` blocks room chat), `server/social/tribulle.py` (active `mute` blocks whispers/channels) |
| Tests | `tests/test_commands.py`: `test_ban_kicks_blocks_login_and_unban`, `test_ban_is_pink_for_the_room`, `test_casier_opens_the_sanction_window`, `test_permanent_ban`, `test_mute_blocks_chat_until_unmute`, `test_lookups_and_kick`, `test_players_cant_use_staff_commands`, `test_owner_bans_from_strm_room`, `test_vote_ban_needs_eight_votes` |

```mermaid
flowchart LR
    Reg[registry.on_command] --> Mod[moderation.py]
    Mod -->|add_sanction / revoke_sanction / sanctions| Store[(accounts.db: sanctions)]
    Mod -->|"/ban by a non-moderator"| VB[room.vote_ban]
    Store -->|active ban| Login[accounts/login.py]
    Store -->|active mute| Chat[game/gameplay.py, social/tribulle.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Arbitre | French for "referee": a staff role (`Role.ARBITRE = 3`) that handles sanctions, like moderators. |
| Sanction | A row in `sanctions`: `kind` (`ban` or `mute`), `until` (Unix time, or `NULL` = permanent), `reason`, `author`, `created`, `revoked` / `revoked_by` / `revoked_at`, `offline` (the target was not connected). Read back as the frozen dataclass `Sanction`. |
| Running sanction | Not revoked and not expired. `Sanction.seconds_left()` returns `None` for permanent, else seconds left (0 when expired). |
| Casier | French for "record": the sanction history window. |
| Legacy packet | Old text protocol message inside packet `(1, 1)` (see `server/net/protocol.py`). The ban notices use it. |
| Pink | `PINK = 'ROSE'`: the colour tag used for sanction announcements. |
| Info window | A pop-up with HTML (`send_info_window`), used by `/casier`. |
| Room key | Rooms are stored as `<community>-<name>` (e.g. `en-1`), or `*name` for international rooms. |

## Walkthrough

### Lines 1–20 — docstring and imports

```python
"""Staff commands: sanctions, player and room lookups."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Callable, Optional, Tuple

from server.accounts.roles import Role
from server.accounts.store import Sanction
from server.commands.player import online_names_with_role
from server.commands.registry import command
from server.commands.room import vote_ban
from server.game.messages import PINK, send_info_window, send_message, send_translated
from server.game.room import DEFAULT_ROOM
from server.net.opcodes import Outgoing
from server.net.protocol import legacy_packet

if TYPE_CHECKING:
    from server.game.player import Player
```

- Docstring: sanctions, player and room lookups.
- `re` for `strip_tags`; `time` for date formatting; typing helpers.
- The rest is listed in "Where it fits". `Player` only for type hints.

### Lines 22–24 — constants

```python
MODERATION = (Role.MODERATOR, Role.ARBITRE)
SECONDS_PER_HOUR = 3600
DATE_FORMAT = '%d/%m/%Y %H:%M:%S'
```

- `MODERATION`: roles allowed to use these commands (admins pass too, via `Player.has_role`).
- `SECONDS_PER_HOUR`: sanctions are typed in hours.
- `DATE_FORMAT`: day/month/year in `/casier`.

### Lines 27–34 — `parse_sanction`

```python
def parse_sanction(argument: str, with_hours: bool = True) -> Optional[Tuple[str, Optional[int], str]]:
    if not with_hours:
        name, _, reason = argument.partition(' ')
        return (name, None, reason) if name else None
    words = argument.split(' ', 2)
    if len(words) < 2 or not words[1].isdigit():
        return None
    return words[0], int(words[1]), words[2] if len(words) > 2 else ''
```

- Parses the command argument into `(name, hours, reason)` or returns `None` if invalid.
- Lines 28–30: without hours (`/bandef Name reason`): split at the first space; hours is `None` (permanent). Empty name → `None`.
- Lines 31–34: with hours (`/ban Name 24 reason with spaces`): split into at most 3 parts; the second must be digits. Reason is optional (`''`).
- `'0'` is accepted as hours (see Gotchas).

### Lines 37–39 — `account_name`

```python
def account_name(player: Player, name: str) -> Optional[str]:
    account = player.world.accounts.get(name)
    return account.name if account else None
```

- Looks up the account in the database and returns its exact stored name (with the right case and `#tag`), or `None` if it does not exist. Every sanction uses this, so sanctions on unknown names are ignored silently, and typing `mouse` sanctions `Mouse#1234`.

### Lines 42–48 — `announce`

```python
def announce(player: Player, target: Optional[Player], key: str, *args: object) -> None:
    """Pink sanction message for the target's room, and the moderator wherever they are."""
    listeners = [member for member in target.room.players if member is not target] if target and target.room else []
    if player not in listeners:
        listeners.append(player)
    for listener in listeners:
        send_translated(listener, key, *args, color=PINK)
```

- Sends the pink translated message to everyone in the **target's room except the target**, plus the moderator (wherever they are, and only once if they are in that room).
- If the target is offline or roomless, only the moderator is told.

### Lines 51–65 — `ban`

```python
def ban(player: Player, name: str, hours: Optional[int], reason: str) -> None:
    name = account_name(player, name)
    if not name:
        return
    target = player.world.find_player(name)
    player.world.accounts.add_sanction(name, 'ban', hours, reason, player.name, offline=target is None)
    if hours is None:
        announce(player, target, 'MessageBanDefSalon', name, reason)
        notice = legacy_packet(Outgoing.LEGACY_BANNED_AT_LOGIN, reason)
    else:
        announce(player, target, 'Message_Ban', name, hours, reason)
        notice = legacy_packet(Outgoing.LEGACY_BANNED, hours * SECONDS_PER_HOUR * 1000, reason)
    if target:
        target.send(notice)
        target.writer.close()
```

- Line 52–54: resolve the exact account name or stop.
- Line 55: is the target online?
- Line 56: store the sanction. `add_sanction` first **revokes any running ban** of that account (the new one replaces it), then inserts the new row with `until = now + hours*3600` or `NULL`. `offline=True` when the target was not connected.
- Lines 57–59: permanent ban → room message `MessageBanDefSalon`, and the notice `LEGACY_BANNED_AT_LOGIN` with the reason.
- Lines 60–62: timed ban → `Message_Ban` with hours, and `LEGACY_BANNED` with the duration in **milliseconds** (`hours * 3600 * 1000`) and the reason.
- Lines 63–65: if online, send the notice (the client shows the ban screen) and close the connection.
- Later logins are refused by `log_in` in `server/accounts/login.py`, which checks `active_sanction(name, 'ban')`.

### Lines 68–74 — `/ban`

```python
@command('ban')
def ban_command(player: Player, argument: str) -> None:
    if not player.has_role(*MODERATION):
        return vote_ban(player, argument)
    sanction = parse_sanction(argument)
    if sanction:
        ban(player, *sanction)
```

- Registered **without** roles, because everyone may use `/ban`:
  - non-staff → `vote_ban` (room vote, see `server/commands/room.py`);
  - moderators/arbitres → real ban: `/ban Name hours [reason]`. A bad format does nothing.

### Lines 77–81 — `/bandef`

```python
@command('bandef', roles=MODERATION)
def permanent_ban(player: Player, argument: str) -> None:
    sanction = parse_sanction(argument, with_hours=False)
    if sanction:
        ban(player, *sanction)
```

- "Ban définitif" (permanent ban): `/bandef Name [reason]`.

### Lines 84–88 — `/unban`

```python
@command('unban', roles=MODERATION)
def unban(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if name and player.world.accounts.revoke_sanction(name, 'ban', player.name):
        send_message(player, f'<V>{name}</V> unbanned.')
```

- Revokes the running ban (records who revoked it and when). Confirms only if something was actually revoked.

### Lines 91–102 — `/mute`

```python
@command('mute', roles=MODERATION)
def mute(player: Player, argument: str) -> None:
    sanction = parse_sanction(argument)
    name = sanction and account_name(player, sanction[0])
    if not name:
        return
    _, hours, reason = sanction
    target = player.world.find_player(name)
    player.world.accounts.add_sanction(name, 'mute', hours, reason, player.name, offline=target is None)
    if target:
        send_translated(target, 'MuteInfo1', hours, reason, color=PINK)
    announce(player, target, 'MuteInfo2', name, hours, reason)
```

- `/mute Name hours [reason]`; hours are required here.
- Line 94: `sanction and account_name(...)`: stops early if the format is wrong.
- Line 99: store the mute (replacing any running one).
- Lines 100–101: tell the target (`MuteInfo1`, with hours and reason) if online.
- Line 102: tell the room and the moderator (`MuteInfo2`).
- The mute is enforced where messages are sent: room chat in `server/game/gameplay.py` and Tribulle chat/whispers in `server/social/tribulle.py` check `active_sanction(name, 'mute')`.

### Lines 105–112 — `/unmute`

```python
@command('unmute', roles=MODERATION)
def unmute(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if name and player.world.accounts.revoke_sanction(name, 'mute', player.name):
        target = player.world.find_player(name)
        if target:
            send_translated(target, 'MuteFini', color=PINK)
        send_message(player, f'<V>{name}</V> unmuted.')
```

- Revokes the running mute; the target (if online) gets `MuteFini` ("mute over"), the moderator a confirmation.

### Lines 115–120 — `/kick`

```python
@command('kick', roles=MODERATION)
def kick(player: Player, argument: str) -> None:
    target = player.world.find_player(argument)
    if target:
        target.writer.close()
        send_message(player, f'<V>{target.name}</V> kicked.')
```

- Closes the target's connection. No sanction is stored; they can reconnect immediately.

### Lines 123–136 — `/casier`

```python
@command('casier', roles=MODERATION)
def sanction_history(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if not name:
        return
    history = player.world.accounts.sanctions(name)
    running = [sanction for sanction in history if is_running(sanction)]
    lines = [f"<p align='center'><N>Sanction logs for <V>{name}</V></N></p>"]
    if running:
        lines += ['<N>Currently running sanctions:</N>', *map(sanction_line, running), '<br>']
    lines += [sanction_line(sanction) for sanction in history if not is_running(sanction)]
    if not history:
        lines.append('<N>No sanction.</N>')
    send_info_window(player, 'casier', "<p align='left'>" + '<br>'.join(lines) + '</p>')
```

- Line 128: all sanctions of the account, newest first (`ORDER BY id DESC`).
- Line 129: the ones still running.
- Lines 130–135: build HTML lines: a centred title, then "Currently running sanctions" (if any) and a blank line, then all the other (expired or revoked) sanctions, or "No sanction."
- Line 136: open an info window keyed `casier`, joining the lines with `<br>`.

### Lines 139–140 — `is_running`

```python
def is_running(sanction: Sanction) -> bool:
    return not sanction.revoked and sanction.seconds_left() != 0
```

- Running = not revoked and `seconds_left()` is not 0. Permanent sanctions return `None`, and `None != 0` is `True`, so they count as running.

### Lines 143–144 — `format_time`

```python
def format_time(timestamp: int) -> str:
    return time.strftime(DATE_FORMAT, time.localtime(timestamp))
```

- Unix time → `dd/mm/yyyy hh:mm:ss` in the **server's local time zone**.

### Lines 147–160 — `sanction_line`

```python
def sanction_line(sanction: Sanction) -> str:
    duration = 'DEF' if sanction.until is None else f'{(sanction.until - sanction.created) // SECONDS_PER_HOUR}h'
    origin = ' (offline)' if sanction.offline else ''
    dates = format_time(sanction.created) + ('' if sanction.until is None else f' → {format_time(sanction.until)}')
    if sanction.revoked and sanction.revoked_at:
        dates += f'  |  {format_time(sanction.revoked_at)}'
    line = (
        f'- <b><V>{sanction.kind.upper()} {duration}</V></b>{origin} by <N>{sanction.author}</N> : '
        f'<BL>{sanction.reason}</BL>'
    )
    if sanction.revoked:
        cancelled = f'<br>    Cancelled by {sanction.revoked_by}' if sanction.revoked_by else ''
        return f"<G>{strip_tags(line)}{cancelled}<br>    <font size='10'>{dates}</font></G>"
    return f"{line}<br>    <font size='10'><N>{dates}</N></font>"
```

- Line 148: duration `DEF` (permanent) or whole hours, e.g. `24h`.
- Line 149: `(offline)` if it was given while the target was not connected.
- Line 150: start date, plus `→ end date` for timed sanctions.
- Lines 151–152: add the revoke date for revoked ones.
- Lines 153–156: the main line, e.g. `- BAN 24h by Admin#0001 : spam` with colour tags.
- Lines 157–159: revoked sanctions are greyed (`<G>`), with the inner colour tags removed and "Cancelled by ..." added.
- Line 160: active or expired sanctions keep their colours; dates in small font.

### Lines 163–164 — `strip_tags`

```python
def strip_tags(text: str) -> str:
    return re.sub(r'</?(?:V|N|BL)>', '', text)
```

- Removes only the colour tags `<V>`, `<N>`, `<BL>` and their closing forms, so the grey colour of a revoked line is not overridden. `<b>` stays.

### Lines 167–171 — `/chercher`, `/find`

```python
@command('chercher', 'find', roles=MODERATION)
def find(player: Player, argument: str) -> None:
    target = player.world.find_player(argument)
    if target and target.room:
        send_message(player, f'<V>{target.name}</V> : <J>{target.room.name}')
```

- Shows which room an online player is in. No answer if offline.

### Lines 174–178 — `/join`

```python
@command('join', roles=MODERATION)
def join(player: Player, argument: str) -> None:
    target = player.world.find_player(argument)
    if target and target.room and target.room is not player.room:
        player.join_room(target.room.name)
```

- Moves the moderator into the target's room. It calls `join_room` directly, so it skips the checks done by the normal room-join packet (room password, room ban, tribe house access).

### Lines 181–186 — `/ls`

```python
@command('ls', roles=MODERATION)
def list_rooms(player: Player, argument: str) -> None:
    rooms = sorted(player.world.rooms.values(), key=lambda room: -len(room.players))
    send_message(player, f'<J>{len(rooms)}</J> rooms, <J>{sum(len(room.players) for room in rooms)}</J> players')
    for room in rooms:
        send_message(player, f'<BL>{room.name}</BL> : {len(room.players)}')
```

- Number of rooms and players, then one line per room, the fullest first.

### Lines 189–193 — `/lsroom`

```python
@command('lsroom', roles=MODERATION)
def list_room_players(player: Player, argument: str) -> None:
    room = player.world.rooms.get(argument) if argument else player.room
    if room:
        send_message(player, f'<BL>{room.name}</BL> : ' + ', '.join(member.name for member in room.players))
```

- Players in a room. The argument must be the full room key as stored (`en-1`, `*strm_x`); without an argument, the moderator's own room.

### Lines 196–201 — `/closeroom`

```python
@command('closeroom', roles=MODERATION)
def close_room(player: Player, argument: str) -> None:
    room = player.world.rooms.get(argument) if argument else player.room
    if room:
        for target in list(room.players):
            target.join_room(DEFAULT_ROOM)
```

- Moves everyone in the room (including the moderator if they are in it) to room `1` of their community. `list(...)` copies the player list because moving players changes it. The empty room then stops and is removed by its round loop.

### Lines 204–209 — `list_role`

```python
def list_role(role: Role) -> Callable[[Player, str], None]:
    def list_online_members(player: Player, argument: str) -> None:
        names = online_names_with_role(player, role)
        send_message(player, f'<BL>{role.name.lower()}</BL> : ' + (', '.join(names) or '-'))

    return list_online_members
```

- A factory returning a command that prints `<role> : name1, name2` (or `-` if nobody), using `online_names_with_role` from `server/commands/player.py` (exact role membership, admins are not added automatically).

### Lines 212–220 — register the `/ls<role>` commands

```python
for list_name, listed_role in (
    ('lsmodo', Role.MODERATOR),
    ('lsarb', Role.ARBITRE),
    ('lsmc', Role.MAPCREW),
    ('lsfc', Role.FUNCORP),
    ('lslua', Role.LUATEAM),
    ('lsfs', Role.FASHION_SQUAD),
):
    command(list_name, roles=MODERATION)(list_role(listed_role))
```

- Registers six commands, all limited to `MODERATION`: `/lsmodo` (moderators), `/lsarb` (arbitres), `/lsmc` (map crew), `/lsfc` (FunCorp), `/lslua` (Lua team), `/lsfs` (Fashion Squad).

## How it behaves at runtime

A moderator bans an online player for 2 hours:

```mermaid
sequenceDiagram
    participant M as Moderator
    participant B as ban_command
    participant DB as accounts.db
    participant T as Target client
    participant Room as Target's room
    M->>B: /ban mouse 2 spam
    B->>B: parse_sanction -> ("mouse", 2, "spam")
    B->>DB: accounts.get("mouse") -> "Mouse#1234"
    B->>DB: add_sanction(ban, 2h) (revokes older running ban)
    B->>Room: pink Message_Ban (everyone but the target)
    B->>M: pink Message_Ban
    B->>T: legacy LEGACY_BANNED (7 200 000 ms, "spam")
    B->>T: close connection
    T->>T: reconnect + login -> refused by active ban (login.py)
```

## Gotchas

- **`/ban` is public on purpose**; the moderator check is inside. Do not add `roles=MODERATION` to it or vote bans stop working.
- **Hours `0` are accepted**: the sanction expires immediately (`until = now`). The target is still kicked and the room still sees the message, but nothing blocks the next login or chat.
- **A new ban/mute replaces the running one** (it is revoked by the same moderator first). `/casier` will show the old one as cancelled.
- **Silent failures**: unknown account names, bad formats and "nothing to revoke" give no feedback, except `/unban`/`/unmute` confirmations when they did something.
- **`/join` bypasses room passwords, room bans and tribe-house access**, because it calls `join_room` directly.
- **`/lsroom` and `/closeroom` need the internal room key** (`en-1`), not the short name players see.
- **Dates in `/casier` use the server's local time zone**, while the security audit log uses UTC.
- `/kick` leaves no trace in the sanction history.
