# server/social/tribulle.py

**What this file does.** This is the small toolbox shared by every "Tribulle" feature (friends, private chat, tribes). It knows how to start a Tribulle packet, how to send the standard "your request number N finished with outcome X" reply, how to write a list of names, and how to answer a few recurring questions about a player: which community number they belong to, which room they are in, whether they have a real account, and whether they are muted. It holds no state and sends nothing on its own; the other modules call it.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/social/friends.py` | `OFFLINE`, `TRANSFORMICE`, `is_registered`, `location`, `names`, `result`, `tribulle` |
| imported by | `server/social/chat.py` | `MAX_MESSAGE`, `community`, `is_muted`, `is_registered`, `names`, `result`, `tribulle` |
| imported by | `server/social/handlers.py` | `is_registered`, `names`, `tribulle` |
| imported by | `server/tribes/members.py` | `is_registered` |
| imported by | `server/tribes/requests.py` | `MAX_MESSAGE`, `OFFLINE`, `TRANSFORMICE`, `is_muted`, `is_registered`, `location`, `result`, `tribulle` |
| depends on | `server/net/opcodes.py` | `Outgoing.TRIBULLE` (the `(60, 3)` packet code) and the `Tribulle` constants (`SUCCESS`, ...) |
| depends on | `server/net/protocol.py` | `Packet`, the outgoing packet builder |
| type hints only | `server/game/player.py` | `Player` |

No test imports it directly; `tests/test_social.py` and `tests/test_tribes.py` exercise it through real packets.

```mermaid
flowchart LR
    opcodes[net/opcodes.py] --> T[social/tribulle.py]
    protocol[net/protocol.py] --> T
    T --> friends[social/friends.py]
    T --> chat[social/chat.py]
    T --> handlers[social/handlers.py]
    T --> members[tribes/members.py]
    T --> requests[tribes/requests.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribulle | The game's name for its social sub-protocol (friends, whispers, chat channels, tribes). Every Tribulle message travels inside one ordinary packet whose code is `(60, 3)`; the first 2 bytes of its body are a second, Tribulle-specific code (for example `52` = "send a whisper"). "Tribulle 2" is the version the client asks for. |
| Packet code `(category, code)` | Every packet starts with two bytes identifying its type. `Outgoing.TRIBULLE` is `(60, 3)`. |
| `Packet` builder | `Packet(code)` starts a byte buffer; `.byte()`, `.short()` (2 bytes), `.int()` (4 bytes), `.utf()` (2-byte length + UTF-8 text) append big-endian fields and return the same object, so calls chain in wire order. |
| Request / sequence / result | Each client request carries a 4-byte *sequence number* chosen by the client. The server answers with a "result" packet (its own Tribulle code, usually request code + 1) repeating that sequence plus a one-byte *outcome* (`SUCCESS = 1`, `IMPOSSIBLE = 4`, `MUTED = 23`, ...), so the client knows which pending request finished and how. |
| Community | The language/region a player plays in (`en`, `fr`, `br`, ...). The Tribulle protocol identifies it by a number. |
| Guest | A player who is not logged into an account. Guests have names starting with a special prefix (`Player.is_guest`). |
| Mute | A moderation sanction stored in the accounts database that forbids chatting. |
| `TYPE_CHECKING` | A constant that is `False` at runtime and `True` only for type checkers. Imports inside `if TYPE_CHECKING:` exist only for type hints and avoid circular imports. |

## Walkthrough

### Line 1 — module docstring

```python
"""Tribulle 2 (60,3) building blocks shared by friends, chat and tribes: packets, results and player checks."""
```

- One-line summary: Tribulle 2 runs over packet `(60,3)`, and this file holds the shared pieces (packets, results, player checks).

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Makes Python store all type hints as strings instead of evaluating them. This is what lets the file write `player: Player` even though `Player` is only imported for type checkers (lines 10–11).

### Lines 5–8 — imports

```python
from typing import TYPE_CHECKING, List

from server.net.opcodes import Outgoing, Tribulle
from server.net.protocol import Packet
```

- `TYPE_CHECKING` and `List` come from the standard `typing` module, used for hints only.
- `Outgoing` holds outgoing packet codes; `Tribulle` holds the inner Tribulle codes and outcome values (`Tribulle.SUCCESS == 1`).
- `Packet` is the byte-buffer builder used to make every reply.

### Lines 10–11 — type-only import of Player

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `server.game.player` imports `server.social.handlers`, which imports this file. Importing `Player` for real here would create an import cycle, so it is only imported when a type checker runs.

### Lines 13–44 — community numbers

```python
COMMUNITIES = {
    'en': 1,
    'fr': 2,
    'ru': 3,
    'br': 4,
    'es': 5,
    'cn': 6,
    'tr': 7,
    'vk': 8,
    'pl': 9,
    'hu': 10,
    'nl': 11,
    'ro': 12,
    'id': 13,
    'de': 14,
    'ar': 16,
    'ph': 17,
    'lt': 18,
    'jp': 19,
    'ch': 20,
    'fi': 21,
    'cz': 22,
    'hr': 23,
    'sk': 24,
    'bg': 25,
    'lv': 26,
    'he': 27,
    'it': 28,
    'ee': 29,
    'az': 30,
    'pt': 31,
}
```

- A dictionary from the short community code a `Player` stores (`player.community`, e.g. `'br'`) to the number the client expects inside Tribulle packets.
- The values follow the client's own table: `en` is 1, `fr` 2, `br` 4, `pt` 31, etc.
- Number 15 is missing on purpose (the jump from `de: 14` to `ar: 16`); it is not used by this table. Why the client skips 15 is not visible in this repository.
- Only `community()` (line 64) reads this table.

### Lines 45–46 — status values and message limit

```python
OFFLINE, TRANSFORMICE = 1, 4
MAX_MESSAGE = 255
```

- `OFFLINE = 1` and `TRANSFORMICE = 4` are "which game is this friend playing" values written in friend and tribe-member rows. The client shows a friend as offline when it reads `1`, and as playing Transformice when it reads `4`. The field is a "service/game" identifier (the tests name it `service`); this server only ever sends these two values.
- Both are assigned in one line using tuple unpacking.
- `MAX_MESSAGE = 255` is the maximum length (in characters, after `strip()`) of a whisper, channel message or tribe message; longer ones get the `TOO_LONG` outcome. Silence reasons are instead cut to this length (`chat.set_silence`).

### Lines 49–50 — start a Tribulle packet

```python
def tribulle(code: int) -> Packet:
    return Packet(Outgoing.TRIBULLE).short(code)
```

- Returns a new `Packet` whose first bytes are `60, 3` followed by the 2-byte inner Tribulle `code`.
- Callers keep chaining fields onto it, e.g. `tribulle(Tribulle.WHISPER).utf(name)...`.

### Lines 53–54 — send a request result

```python
def result(player: Player, code: int, sequence: int, outcome: int = Tribulle.SUCCESS) -> None:
    player.send(tribulle(code).int(sequence).byte(outcome))
```

- Builds and sends the standard reply to a request: Tribulle `code` (the "…_RESULT" code), the client's `sequence` as a 4-byte int, then the 1-byte `outcome`.
- `outcome` defaults to `Tribulle.SUCCESS`, so the common case is `result(player, CODE, sequence)`.
- Returns `None`, which is why callers can write `return result(...)` to answer and stop in one line.

### Lines 57–61 — write a list of names

```python
def names(packet: Packet, values: List[str]) -> Packet:
    packet.short(len(values))
    for value in values:
        packet.utf(value)
    return packet
```

- Appends a 2-byte count, then each string as a UTF field. This is the client's generic "list of strings" layout (used for the blacklist and channel member lists).
- Returns the packet so it can be passed straight to `player.send(...)`.
- The count is a 2-byte unsigned value, so more than 65 535 names would not fit; the friend/blacklist limit of 500 keeps it far from that.

### Lines 64–65 — community number of a player

```python
def community(player: Player) -> int:
    return COMMUNITIES.get(player.community, COMMUNITIES['en'])
```

- Looks up the player's community code; unknown codes fall back to English (`1`) instead of raising.

### Lines 68–69 — room name for a status row

```python
def location(player: Player) -> str:
    return player.room.name if player.room else ''
```

- The room the player is currently in, or an empty string if the player is between rooms (`player.room` is `None`).
- Used for the "location" column of friend and tribe-member rows.

### Lines 72–73 — has a real account?

```python
def is_registered(player: Player) -> bool:
    return bool(player.name) and not player.is_guest
```

- `True` only when the player has a name (they finished logging in) and is not a guest.
- Most social features (friends, blacklist, channels, tribes, marriage) are reserved for registered players; guests get `IMPOSSIBLE` or empty lists.

### Lines 76–77 — is the player muted?

```python
def is_muted(player: Player) -> bool:
    return is_registered(player) and player.world.accounts.active_sanction(player.name, 'mute') is not None
```

- Guests are never considered muted (the `and` short-circuits before touching the database).
- For registered players it asks the accounts store for an active sanction of kind `'mute'`; anything other than `None` means muted.
- This is one database query per call; it runs for every whisper, channel message and tribe message.

## How it behaves at runtime

Example: a player sends a whisper (Tribulle code 52) and it succeeds. `chat.whisper` uses this file like this:

1. `is_muted(player)` checks the sanctions table; it returns `False`.
2. The whisper result is built on top of `tribulle(Tribulle.WHISPER_RESULT)` (`60, 3, 0x0035`), then `.int(sequence).byte(SUCCESS)`.
3. The whisper itself is `tribulle(Tribulle.WHISPER)` followed by the sender name, `community(player)` (e.g. `4` for a `br` player), the target name and the text.

```mermaid
sequenceDiagram
    participant C as Client
    participant Chat as social/chat.py
    participant T as social/tribulle.py
    C->>Chat: (60,3) code 52, sequence 7, "Bob#0001", "hi"
    Chat->>T: is_muted(player)
    T-->>Chat: False
    Chat->>T: tribulle(53)
    Chat-->>C: (60,3) 53, int 7, byte 1, utf ""
    Chat->>T: tribulle(66), community(player)
    Chat-->>C: (60,3) 66 sender, community, target, "hi"
```

## Gotchas

- `result()` always writes exactly `code, sequence, outcome`. Some results carry extra fields (the whisper result adds a text, the channel member list adds names); those are built by hand in their modules instead of with `result()`.
- `community()` silently maps any unknown community to English. A new community code added elsewhere but not here will show up as English in friend chat.
- `is_registered()` is the guard against guests touching the database. Forgetting it in a new handler would let guest names (which have no account row) reach SQL code that expects one.
- `is_muted()` hits SQLite on every call; it is fine for chat volumes but not something to call in a tight loop.
- `OFFLINE` and `TRANSFORMICE` are protocol values, not booleans: `0` is not a valid "offline".
