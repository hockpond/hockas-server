# server/game/messages.py

**What this file does.** Small helpers to show text to players in the chat box or in a pop-up window. `send_message` sends raw text; `send_translated` looks a key up in the game's own translation files (in the player's language and grammatical gender), wraps it in a colour tag and sends it; `broadcast_translated` does that for every player in a room (each in their own language); `send_info_window` opens the client's "info window" with HTML content. It is the one place that knows the two packet layouts involved.

## Where it fits

| Who | What they call |
|---|---|
| `server/game/gameplay.py` | `send_translated` (mute notice) with `PINK` |
| `server/game/room.py` | `broadcast_translated` |
| `server/commands/registry.py`, `admin.py`, `player.py`, `room.py`, `moderation.py` | `send_message`, `send_translated`, `broadcast_translated`; `moderation.py` also uses `send_info_window` (the `casier` sanction history window) and `PINK` |
| `server/funcorp/handlers.py`, `server/fashion/handlers.py` | `send_message`, `broadcast_translated` |
| `server/tribes/house.py`, `server/tribes/requests.py`, `server/consumables/handlers.py` | `send_translated` |

Depends on: `server/game/translations.py` (`translate`), `server/net/opcodes.py` (`Outgoing`), `server/net/protocol.py` (`Packet`). `Player` and `Room` are imported only for type hints.

```mermaid
flowchart LR
    callers[commands / tribes / funcorp / gameplay / room ...] --> M[game/messages.py]
    M --> T[game/translations.py]
    M --> P[net/protocol.Packet]
    M --> O[net/opcodes.Outgoing]
    M -->|player.send| client[Client]
```

## Key ideas

| Term | Meaning |
|---|---|
| Packet | A binary message. It starts with a two-byte code `(category, code)` and then fields written in order. `Packet(...)` in `net/protocol.py` is a builder: each method appends a field and returns the packet, so calls can be chained. |
| `utf` field | A string on the wire: 2-byte big-endian length, then the UTF-8 bytes. Limited to 65 535 bytes. |
| Translation key | An identifier like `chat.message.erreurMute` that the client's language files map to a sentence ("You have been muted."). |
| Colour tags | The client's chat understands HTML-like tags. `<BL>...</BL>` is the default blue chat colour, `<ROSE>...</ROSE>` is pink (used for system notices). |
| `TYPE_CHECKING` | A constant that is `False` at runtime and `True` for type checkers. Imports under it exist only for hints, which avoids circular imports (`room.py` imports this module, so this module must not import `room.py` at runtime). |
| Big-endian | Most significant byte first; the order the Flash client reads numbers in. |

## Walkthrough

### Lines 1–11 — imports

```python
from __future__ import annotations

from typing import TYPE_CHECKING

from server.game.translations import translate
from server.net.opcodes import Outgoing
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
```

- Line 1: lazy annotations, so `Player` and `Room` can be used in hints without being imported at runtime.
- Line 3: `TYPE_CHECKING` guard for hint-only imports.
- Line 5: `translate(language, key, *args, female=...)` turns a key into text.
- Line 6: `Outgoing` holds the packet codes the server sends: `MESSAGE = (6, 9)` and `INFO_WINDOW = (28, 46)` are used here.
- Line 7: `Packet` is the outgoing packet builder.
- Lines 9–11: imported only for type checkers; at runtime nothing is imported, which avoids an import cycle with `room.py` (it imports `broadcast_translated` from here).

### Lines 13–15 — constants

```python
PINK = 'ROSE'
DEFAULT_COLOR = 'BL'
INFO_WINDOW_LENGTH_BYTES = 3
```

- Line 13: `PINK = 'ROSE'` — colour tag name for system/warning messages. Exported, so callers write `color=PINK`.
- Line 14: `DEFAULT_COLOR = 'BL'` — the normal message colour.
- Line 15: the info window's HTML length is written as a 3-byte number (see line 34), not the usual 2-byte `utf` length, so the HTML can be longer than 64 KB.

### Lines 18–19 — `send_message()`

```python
def send_message(player: Player, text: str) -> None:
    player.send(Packet(Outgoing.MESSAGE).utf(text))
```

- Builds a `MESSAGE (6, 9)` packet with one `utf` field holding the text, and sends it to one player. The text is shown as-is in the chat box (it may contain colour tags or other client markup).

### Lines 22–24 — `send_translated()`

```python
def send_translated(player: Player, key: str, *args: object, color: str = DEFAULT_COLOR) -> None:
    text = translate(player.language, key, *args, female=player.gender == 1)
    send_message(player, f'<{color}>{text}</{color}>')
```

- Line 22: `key` is the translation key; `*args` fill `%1`, `%2`... placeholders; `color` is keyword-only (after `*args`) and defaults to blue.
- Line 23: translates into `player.language` (a language code such as `br`). `female=player.gender == 1` picks the feminine form of gendered words (`gender` 1 = female in the client). Missing keys come back unchanged (see `translations.py`).
- Line 24: wraps the text in `<BL>...</BL>` (or the chosen colour) and sends it through `send_message`.

### Lines 27–29 — `broadcast_translated()`

```python
def broadcast_translated(room: Room, key: str, *args: object, color: str = DEFAULT_COLOR) -> None:
    for player in room.players:
        send_translated(player, key, *args, color=color)
```

- Loops over every player in the room and calls `send_translated` for each. Translation is done per player, so a mixed room (possible in `*` rooms) gets each player's own language and gender.

### Lines 32–35 — `send_info_window()`

```python
def send_info_window(player: Player, key: str, html: str) -> None:
    encoded = html.encode('utf-8')
    length = len(encoded).to_bytes(INFO_WINDOW_LENGTH_BYTES, 'big')
    player.send(Packet(Outgoing.INFO_WINDOW).byte(0).utf(key).raw(length + encoded))
```

- Line 32: `key` names the window type for the client (the only caller uses `'casier'`, the moderation record); `html` is its content.
- Line 33: encodes the HTML to UTF-8 bytes, because the length must be counted in bytes, not characters.
- Line 34: writes that byte count as a 3-byte big-endian number (max 16 777 215 bytes).
- Line 35: packet `INFO_WINDOW (28, 46)`: a `0` byte (a flag the client expects; its meaning is not documented in this repo), the key as a `utf` string, then the 3-byte length and the HTML bytes appended raw.

## How it behaves at runtime

A muted player types in chat (`gameplay.on_chat`):

1. `send_translated(player, 'chat.message.erreurMute', color=PINK)` is called.
2. `translate('br', 'chat.message.erreurMute', female=...)` returns the Portuguese sentence (or the English one, or the key itself if neither file has it).
3. The text becomes `<ROSE>...</ROSE>`.
4. A `(6, 9)` packet with that string is framed and written to the player's socket; the client shows it in pink.

## Gotchas

- `send_message` does not escape anything. Text that contains `<`, `>` or player-supplied content is interpreted by the client as markup.
- `color` must be a tag the client knows; an unknown tag is shown as raw text or ignored by the client (not verified here).
- `broadcast_translated` translates once per player. That is correct but costs one lookup per player; the language tables themselves are cached (`lru_cache` in `translations.py`).
- The info window uses a 3-byte length, unlike every other string in the protocol. Using `.utf(html)` there instead would break the client's parsing.
