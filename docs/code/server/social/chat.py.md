# server/social/chat.py

**What this file does.** It implements private chat over Tribulle: whispers (one-to-one messages), "silence mode" (refusing whispers from everyone or from non-friends) and chat channels (named chat rooms, independent from the game room). Channel membership is kept in memory by the small `Channels` class, one instance per server (`World.channels`). Like `friends.py`, it ends with a `REQUESTS` table that `server/social/handlers.py` merges into the Tribulle router.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/game/world.py` | `Channels` (creates `world.channels`) |
| imported by | `server/social/handlers.py` | `REQUESTS`; at logout it also calls `world.channels.joined_by` / `leave` |
| imported by | `tests/test_social.py` | `SILENCE_FRIENDS` |
| depends on | `server/social/friends.py` | `FRIENDS`, `IGNORES` table names |
| depends on | `server/social/tribulle.py` | `MAX_MESSAGE`, `community`, `is_muted`, `is_registered`, `names`, `result`, `tribulle` |
| depends on | `server/net/opcodes.py` | `Tribulle` codes and outcomes |
| depends on (via `player.world`) | `server/game/world.py`, `server/accounts/store.py` | `find_player`, `channels`, `accounts.has_contact` |

```mermaid
flowchart LR
    handlers[social/handlers.py] -->|REQUESTS| C[social/chat.py]
    world[game/world.py] -->|"Channels()"| C
    C --> T[social/tribulle.py]
    C -->|FRIENDS, IGNORES| F[social/friends.py]
    C --> store[(accounts.db friends / ignores)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Whisper | A private message to one player, wherever they are. Tribulle request 52, delivered as packet 66. |
| Silence mode | A per-player setting: `1` off, `2` only friends may whisper me, `3` nobody may whisper me. An optional reason is shown to refused senders. Kept only in memory (`Player.silence`, default 1). |
| Channel | A named chat room outside the game rooms. Anyone registered can join any valid name; it exists as long as it has a member. |
| Regular expression (`re`) | A text pattern. `fullmatch` means the whole string must match, not just a part. |
| `Dict[str, List[Player]]` | Mapping from a lower-cased channel name to the list of live `Player` objects in it. |
| Sequence / outcome | Each request has a 4-byte sequence number; the result packet repeats it with a 1-byte outcome (see `social/tribulle.py.md`). |
| Staff roles | `Player.roles` is a list of staff roles (moderator, admin, ...). An empty list is falsy in Python. |

## Walkthrough

### Line 1 — module docstring

```python
"""Tribulle 2 (60,3) private chat: whispers, silence mode and chat channels."""
```

- Whispers, silence mode and channels.

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Hints become strings, so `Player` can be imported for type checking only.

### Lines 5–10 — imports

```python
import re
from typing import TYPE_CHECKING, Dict, List

from server.net.opcodes import Tribulle
from server.social.friends import FRIENDS, IGNORES
from server.social.tribulle import MAX_MESSAGE, community, is_muted, is_registered, names, result, tribulle
```

- `re` for the channel name pattern; typing helpers for hints.
- `Tribulle` codes/outcomes.
- `FRIENDS` and `IGNORES` are the contact table names from `friends.py`.
- The shared Tribulle helpers from `tribulle.py`.

### Lines 12–13 — type-only import

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `Player` is imported only for type checkers, avoiding an import cycle with `game/player.py`.

### Lines 15–16 — constants

```python
SILENCE_OFF, SILENCE_FRIENDS, SILENCE_EVERYONE = 1, 2, 3
CHANNEL_NAME = re.compile(r'[A-Za-z0-9_\- ]{1,30}')
```

- The three silence modes, as the client numbers them: `1` off, `2` friends only, `3` everyone silenced.
- `CHANNEL_NAME`: 1 to 30 characters made of letters, digits, `_`, `-` and spaces. Anything else (accents, `#`, empty) is rejected.

### Lines 19–21 — Channels store

```python
class Channels:
    def __init__(self):
        self.members: Dict[str, List[Player]] = {}
```

- A plain class (no persistence). `members` maps a lower-cased channel name to the players inside, in join order.

### Lines 23–24 — members of a channel

```python
    def of(self, name: str) -> List[Player]:
        return self.members.get(name.lower(), [])
```

- Case-insensitive lookup. A missing channel returns a new empty list that is **not** stored, so callers can read it safely without creating the channel.

### Lines 26–29 — join a channel

```python
    def join(self, name: str, player: Player) -> None:
        members = self.members.setdefault(name.lower(), [])
        if player not in members:
            members.append(player)
```

- `setdefault` creates the list if needed and returns it.
- Adds the player only once, so joining twice is harmless.

### Lines 31–38 — leave a channel

```python
    def leave(self, name: str, player: Player) -> bool:
        members = self.members.get(name.lower(), [])
        if player not in members:
            return False
        members.remove(player)
        if not members:
            del self.members[name.lower()]
        return True
```

- Returns `False` if the player was not in that channel.
- Removes the player; when the channel becomes empty its key is deleted, so empty channels don't pile up.
- Returns `True` when something was removed (callers in this repo ignore the value).

### Lines 40–41 — channels joined by a player

```python
    def joined_by(self, player: Player) -> List[str]:
        return [name for name, members in self.members.items() if player in members]
```

- Scans every channel and returns the names the player is in. Used at logout (`handlers.on_logout`) to remove a disconnecting player from all channels. A linear scan over all channels, fine at this scale.

### Lines 44–45 — whisper result

```python
def whisper_result(player: Player, sequence: int, outcome: int = Tribulle.SUCCESS, info: str = '') -> None:
    player.send(tribulle(Tribulle.WHISPER_RESULT).int(sequence).byte(outcome).utf(info))
```

- The whisper result is special: after the usual `code, sequence, outcome` it also carries a text, `info`. It is empty except for the `SILENCED` outcome, where it holds the target's silence reason so the client can display it.

### Lines 48–68 — send a whisper (request 52)

```python
def whisper(player: Player, sequence: int, name: str, message: str) -> None:
    accounts = player.world.accounts
    message = message.strip()
    target = player.world.find_player(name)
    if is_muted(player):
        return whisper_result(player, sequence, Tribulle.MUTED)
    if not target or not message:
        return whisper_result(player, sequence, Tribulle.UNKNOWN_PLAYER)
    if len(message) > MAX_MESSAGE:
        return whisper_result(player, sequence, Tribulle.TOO_LONG)
    if is_registered(player) and accounts.has_contact(IGNORES, player.name, target.name):
        return whisper_result(player, sequence, Tribulle.BLACKLISTED)
    target_has_me = is_registered(target) and accounts.has_contact(FRIENDS, target.name, player.name)
    silenced = target.silence == SILENCE_EVERYONE or (target.silence == SILENCE_FRIENDS and not target_has_me)
    if silenced and not player.roles:
        return whisper_result(player, sequence, Tribulle.SILENCED, target.silence_reason)
    whisper_result(player, sequence)
    packet = tribulle(Tribulle.WHISPER).utf(player.name).int(community(player)).utf(target.name).utf(message)
    player.send(packet)
    if target is not player and not (is_registered(target) and accounts.has_contact(IGNORES, target.name, player.name)):
        target.send(packet)
```

- Line 50: leading/trailing spaces are removed before any check.
- Line 51: the target must be connected and in a room (`find_player`). Guests can be whispered; the target does not need to be on the social network.
- Lines 52–53: a muted sender gets `MUTED`. This is checked first, before revealing whether the target exists.
- Lines 54–55: unknown target or empty message: `UNKNOWN_PLAYER`.
- Lines 56–57: longer than 255 characters: `TOO_LONG`.
- Lines 58–59: if the **sender** blacklisted the target, the sender can't whisper them: `BLACKLISTED`.
- Line 60: does the target list the sender as a friend? (guests have no list).
- Line 61: the target is silenced for this sender when in mode 3, or in mode 2 and the sender is not in the target's friend list.
- Lines 62–63: staff (any role) bypass silence mode; others get `SILENCED` plus the reason.
- Line 64: success result.
- Line 65: the whisper packet (66): sender name, sender community number, target name, text.
- Line 66: the sender also receives it, so the client shows the message in their own conversation.
- Lines 67–68: the target receives it unless it is the sender themself (no double delivery) or the **target** blacklisted the sender. In the blacklisted case the sender still saw `SUCCESS`; the message is silently dropped, which hides the blacklist from them.

### Lines 71–74 — set silence mode (request 60)

```python
def set_silence(player: Player, sequence: int, mode: int, reason: str) -> None:
    player.silence = mode if mode in (SILENCE_FRIENDS, SILENCE_EVERYONE) else SILENCE_OFF
    player.silence_reason = reason.strip()[:MAX_MESSAGE] if player.silence != SILENCE_OFF else ''
    result(player, Tribulle.SILENCE_RESULT, sequence)
```

- Any value other than 2 or 3 turns silence off (1).
- The reason is stripped and cut to 255 characters; it is cleared when silence is off.
- Always answers `SILENCE_RESULT` (61) with `SUCCESS`. Nothing is saved: silence resets at the next login.

### Lines 77–82 — join a channel (request 54)

```python
def join_channel(player: Player, sequence: int, name: str, permanent: int) -> None:
    if not CHANNEL_NAME.fullmatch(name) or not is_registered(player):
        return result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence, Tribulle.INVALID_NAME)
    player.world.channels.join(name, player)
    result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence)
    player.send(tribulle(Tribulle.CHANNEL_JOINED).utf(name))
```

- Invalid name or a guest: `INVALID_NAME`.
- Otherwise joins, answers `JOIN_CHANNEL_RESULT` (55), and sends `CHANNEL_JOINED` (62) with the name so the client opens the chat tab.
- `permanent` is read from the packet (a byte the client sends) but ignored: no channel is remembered across logins.

### Lines 85–88 — leave a channel (request 56)

```python
def leave_channel(player: Player, sequence: int, name: str) -> None:
    player.world.channels.leave(name, player)
    result(player, Tribulle.LEAVE_CHANNEL_RESULT, sequence)
    player.send(tribulle(Tribulle.CHANNEL_LEFT).utf(name))
```

- Leaves (no error if the player wasn't in it), answers `LEAVE_CHANNEL_RESULT` (57), and sends `CHANNEL_LEFT` (63) so the client closes the tab.

### Lines 91–106 — channel message (request 48)

```python
def channel_message(player: Player, sequence: int, name: str, message: str) -> None:
    code = Tribulle.CHANNEL_MESSAGE_RESULT
    members = player.world.channels.of(name)
    if player not in members:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    if is_muted(player):
        return result(player, code, sequence, Tribulle.MUTED)
    message = message.strip()
    if len(message) > MAX_MESSAGE:
        return result(player, code, sequence, Tribulle.TOO_LONG)
    result(player, code, sequence)
    if not message:
        return
    packet = tribulle(Tribulle.CHANNEL_MESSAGE).utf(player.name).int(community(player)).utf(name).utf(message)
    for member in members:
        member.send(packet)
```

- Only members may post: otherwise `IMPOSSIBLE`.
- Muted: `MUTED`. Too long after stripping: `TOO_LONG`.
- Line 101: `SUCCESS` is answered before the empty-message check, so an empty message succeeds but sends nothing (lines 102–103).
- Line 104: `CHANNEL_MESSAGE` (64): sender, sender community, channel name (as typed by the sender), text.
- Lines 105–106: sent to every member, including the sender. Blacklists are **not** applied in channels.

### Lines 109–112 — channel member list (request 58)

```python
def channel_members(player: Player, sequence: int, name: str) -> None:
    members = player.world.channels.of(name)
    packet = tribulle(Tribulle.CHANNEL_MEMBERS_RESULT).int(sequence).byte(Tribulle.SUCCESS)
    player.send(names(packet, [member.name for member in members]))
```

- Answers `CHANNEL_MEMBERS_RESULT` (59) with `SUCCESS` followed by the member names.
- There is no membership check: anyone can list any channel; an unknown channel returns an empty list.

### Lines 115–124 — request table

```python
REQUESTS = {
    Tribulle.SEND_WHISPER: lambda player, packet: whisper(player, packet.int(), packet.utf(), packet.utf()),
    Tribulle.SET_SILENCE: lambda player, packet: set_silence(player, packet.int(), packet.byte(), packet.utf()),
    Tribulle.JOIN_CHANNEL: lambda player, packet: join_channel(player, packet.int(), packet.utf(), packet.byte()),
    Tribulle.LEAVE_CHANNEL: lambda player, packet: leave_channel(player, packet.int(), packet.utf()),
    Tribulle.SEND_CHANNEL_MESSAGE: lambda player, packet: channel_message(
        player, packet.int(), packet.utf(), packet.utf()
    ),
    Tribulle.CHANNEL_MEMBERS: lambda player, packet: channel_members(player, packet.int(), packet.utf()),
}
```

- Maps each Tribulle code to a lambda that reads the fields in wire order (sequence first).

| Code | Request | Fields after the sequence | Handler |
|---|---|---|---|
| 52 | `SEND_WHISPER` | utf target, utf message | `whisper` |
| 60 | `SET_SILENCE` | byte mode, utf reason | `set_silence` |
| 54 | `JOIN_CHANNEL` | utf name, byte permanent | `join_channel` |
| 56 | `LEAVE_CHANNEL` | utf name | `leave_channel` |
| 48 | `SEND_CHANNEL_MESSAGE` | utf channel, utf message | `channel_message` |
| 58 | `CHANNEL_MEMBERS` | utf channel | `channel_members` |

- Lines 120–122 are one entry split over three lines by the code formatter.

## How it behaves at runtime

Example: Bob has silence mode "friends only" and does not list Alice. Alice whispers him.

```mermaid
sequenceDiagram
    participant A as Alice
    participant S as chat.whisper
    participant DB as accounts.db
    participant B as Bob
    A->>S: (60,3) 52, seq 3, "Bob", "hello"
    S->>DB: active mute for Alice? (no)
    S->>DB: Alice ignores Bob? (no)
    S->>DB: Bob lists Alice? (no)
    S-->>A: 53, seq 3, SILENCED (25), "busy"
    Note over B: Bob receives nothing
```

If Alice were a moderator, the silence check would be skipped and both would receive packet 66.

Channel example: Alice sends 54 `"cheese"`; she gets 55 `SUCCESS` and 62 `"cheese"`. Bob does the same. Alice sends 48 `"cheese"`, `"hi"`: she gets 49 `SUCCESS`, then both get 64 `Alice#…, community, "cheese", "hi"`. When Alice disconnects, `handlers.on_logout` removes her; when Bob leaves too, the channel disappears.

## Gotchas

- When the target blacklisted the sender, the sender still gets `SUCCESS` and sees their own message; only the target is spared. This is intentional.
- Channel names are matched case-insensitively for storage, but the packet echoes the name exactly as the sender typed it.
- `Channels.of()` returns a fresh `[]` for unknown names; appending to that list does nothing. Always use `join()`.
- Silence mode and channels are memory-only: a server restart or re-login resets them.
- Whisper targets are found with `find_player`, which only sees players inside a room.
- `is_muted` and `has_contact` hit SQLite on every whisper (up to four queries).
