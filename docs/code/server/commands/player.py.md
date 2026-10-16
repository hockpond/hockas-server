# server/commands/player.py

**What this file does.** It defines the public chat commands about players: show a profile (`/profil`), pick a title (`/titre`), redeem a single-use gift code (`/codecadeau`), measure latency (`/ping`, plus the packet handler that receives the client's ping echo), show total play time (`/temps`), and list online moderators or map crew (`/mod`, `/mapcrew`). It also exports `online_names_with_role`, reused by moderation commands.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `server/accounts/roles.py` (`Role`), `server/commands/registry.py` (`command`), `server/game/messages.py`, `server/net/dispatch.py` (`handles`), `server/net/opcodes.py`, `server/net/protocol.py`, `server/net/security.py` (`audit`), `server/progression/handlers.py` (`send_profile`, `choose_title`), `server/shop/catalog.py` (`CODE_REWARDS`, `REWARD_NAMES`), `server/shop/gift_codes.py` (`normalize`) |
| Imported by | `server/app.py` (`HANDLER_MODULES`), `server/commands/moderation.py` (`online_names_with_role`) |
| Tests | `tests/test_commands.py` (`test_ping_measures_the_round_trip`, `test_profile_carries_the_staff_role_for_the_name_colour`, ...), `tests/test_gift_codes.py` (`test_admin_generates_and_player_redeems`, `test_guests_and_non_admins`) |

```mermaid
flowchart LR
    Reg[registry.on_command] --> P[player.py commands]
    P -->|send_profile / choose_title| Prog[progression/handlers.py]
    P -->|"gift_codes.get / redeem"| GC[shop/gift_codes.py]
    P -->|audit| Sec[net/security.py]
    Client -->|"28,6 ping echo"| Echo[on_ping_echo]
    Mod[moderation.py] -->|online_names_with_role| P
```

## Key ideas

| Term | Meaning |
|---|---|
| Guest | A player who logged in without an account; name starts with `*` (`player.is_guest`). Guests cannot keep items or titles. |
| Title | A text shown under a player's name (e.g. "Little Mouse"), unlocked by stats. Identified by a number. |
| Gift code | A single-use code stored in the `gift_codes` table that grants a reward (currently `japan_expo`: two clothing items not sold in the shop). |
| Clothing / wardrobe | `player.inventory.clothing` is a dict `item_id -> colours` (`None` = default colours). |
| Showcase | Packet `SHOWCASE_ITEM` makes an item pop above the mouse for the whole room to see. |
| `loop.call_later(delay, fn, *args)` | Runs `fn(*args)` once after `delay` seconds on the event loop, without blocking. |
| Monotonic time | `time.monotonic()`: a clock that only goes forward; good for measuring durations like ping. |
| `divmod(a, b)` | Returns `(a // b, a % b)` in one call; handy to split seconds into minutes and seconds. |

## Walkthrough

### Lines 1–21 — docstring and imports

```python
"""Chat commands about players: profile, title, gift codes, ping, play time, online staff."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, List

from server.accounts.roles import Role
from server.commands.registry import command
from server.game.messages import send_message, send_translated
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.net.security import audit
from server.progression.handlers import choose_title, send_profile
from server.shop.catalog import CODE_REWARDS, REWARD_NAMES
from server.shop.gift_codes import normalize

if TYPE_CHECKING:
    from server.game.player import Player
```

- Docstring lists the commands.
- `asyncio` (to schedule showcases), `time` (ping timing), `List` hint.
- Project imports are described in "Where it fits". `Player` only for type hints.

### Lines 23–24 — showcase constants

```python
SHOWCASE_CLOTHING = 0
SHOWCASE_SECONDS = 2.5
```

- `SHOWCASE_CLOTHING = 0`: the "kind" byte of a showcase packet meaning "clothing item".
- `SHOWCASE_SECONDS = 2.5`: delay between two showcased items, so they appear one after another.

### Lines 27–29 — `/profil`, `/profile`, `/perfil`, `/profiel`

```python
@command('profil', 'profile', 'perfil', 'profiel')
def profile(player: Player, argument: str) -> None:
    send_profile(player, argument or player.name)
```

- Public; four language aliases (French, English, Spanish/Portuguese, Dutch).
- Shows the profile of the named account, or your own when no name is given. `send_profile` handles unknown names (no answer if the account does not exist) and works for offline accounts.

### Lines 32–35 — `/titre`, `/title`, `/titel`, `/titulo`

```python
@command('titre', 'title', 'titel', 'titulo')
def title(player: Player, argument: str) -> None:
    if argument.isdigit() and not player.is_guest:
        choose_title(player, int(argument))
```

- Only digits and only for registered players (`choose_title` reads the account from the database and asserts it exists, so guests must be filtered here).
- `choose_title` changes the title only if the player has unlocked it, saves it and tells the client (`TITLE_CHANGED`). Otherwise nothing happens.

### Lines 38–40 — `showcase_item`

```python
def showcase_item(player: Player, item_id: int) -> None:
    if player.room:
        player.room.broadcast(Packet(Outgoing.SHOWCASE_ITEM).int(player.id).byte(SHOWCASE_CLOTHING).int(item_id))
```

- Broadcasts to the player's room: `int player id`, `byte 0` (clothing), `int item id`. Every client in the room shows the item above that mouse.
- Does nothing if the player left the room in the meantime (it runs later via `call_later`).

### Lines 43–65 — `/codecadeau` (redeem a gift code)

```python
@command('codecadeau')
def redeem_gift_code(player: Player, argument: str) -> None:
    if player.is_guest:
        return send_message(player, '<R>Create an account to use a code.')
    gift_codes = player.world.gift_codes
    code = gift_codes.get(argument)
    if not code or code.redeemed_by:
        audit('gift_code_refused', account=player.name, code=normalize(argument)[:32], used=bool(code))
        return send_message(player, '<R>Invalid code.' if not code else '<R>This code has already been used.')
    clothing = player.inventory.clothing
    new_items = [item_id for item_id in CODE_REWARDS[code.reward] if item_id not in clothing]
    if not new_items:
        return send_message(player, '<R>You already have every item of this code.')
    if not gift_codes.redeem(code.code, player.name):
        return send_message(player, '<R>This code has already been used.')
    for item_id in new_items:
        clothing[item_id] = None
    player.save_inventory()
    loop = asyncio.get_running_loop()
    for position, item_id in enumerate(new_items):
        loop.call_later(position * SHOWCASE_SECONDS, showcase_item, player, item_id)
    audit('gift_code_redeemed', account=player.name, code=code.code, reward=code.reward)
    send_message(player, f'<J>Code accepted! Your {REWARD_NAMES[code.reward]} items are in the shop.')
```

- Line 43: the command name is `codecadeau` ("gift code" in French). The tests send `codecadeau <code>`; `code` itself is in `CLIENT_COMMANDS` (handled by the client), and the README says players type the code in `/code`. That the client's `/code` window sends `/codecadeau` is implied but not visible in this repo.
- Lines 45–46: guests are told to create an account.
- Lines 48–51: look the code up (`get` normalises it: upper case, only letters and digits, so `abcd-efgh` and `ABCDEFGH` are equal). If it does not exist or is already used:
  - audit `gift_code_refused` with the account, the first 32 normalised characters of what was typed, and `used` (`True` = existed but already redeemed). Truncation keeps junk input from bloating the log.
  - reply `Invalid code.` or `This code has already been used.`
- Lines 52–55: work out which reward items the player does not own yet. If they own all of them, refuse **without consuming the code**, so it can still be given to someone else.
- Lines 56–57: `redeem` is an atomic SQL `UPDATE ... WHERE redeemed_by IS NULL`. If two players race for the same code, only one `UPDATE` changes a row; the other gets `False` and the "already used" message.
- Lines 58–60: add the items with default colours (`None`) and save the inventory to the database right away.
- Lines 61–63: schedule one showcase per new item: at 0 s, 2.5 s, 5 s, ...
- Line 64: audit `gift_code_redeemed` with the full code and the reward.
- Line 65: confirmation, e.g. "Your Japan Expo items are in the shop."

### Lines 68–72 — `/ping`

```python
@command('ping')
def ping(player: Player, argument: str) -> None:
    player.ping_sequence = (player.ping_sequence + 1) % 128
    player.ping_sent_at = time.monotonic()
    player.send(Packet(Outgoing.PING).byte(player.ping_sequence).bool(True))
```

- Line 70: next sequence number, wrapping at 128 so it always fits in a signed byte (0–127).
- Line 71: remember when it was sent.
- Line 72: send `Outgoing.PING (28, 6)` with the sequence byte and `True`. The client answers with `Incoming.PING_ECHO (28, 6)` carrying the same byte.

### Lines 75–80 — ping echo handler

```python
@handles(Incoming.PING_ECHO)
def on_ping_echo(player: Player, packet: PacketReader) -> None:
    if player.ping_sent_at is not None and packet.byte() == player.ping_sequence:
        milliseconds = round((time.monotonic() - player.ping_sent_at) * 1000)
        player.ping_sent_at = None
        send_message(player, f'<BL>Ping : <V>{milliseconds}</V> ms')
```

- A packet handler, not a command: registered for `Incoming.PING_ECHO`.
- Line 77: only counts if a ping is pending **and** the echoed byte matches the last sequence. A stale or forged echo with another number is ignored (`test_ping_measures_the_round_trip` sends a wrong one first).
- Lines 78–80: round-trip time in milliseconds; clear the pending ping so a second echo does not answer twice; show `Ping : <n> ms`.
- This measures server → client → server time *including* the server's own event-loop delay.

### Lines 83–90 — `/time`, `/temps`

```python
@command('time', 'temps')
def play_time(player: Player, argument: str) -> None:
    if player.is_guest:
        return
    minutes, seconds = divmod(player.playtime + player.session_seconds(), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    send_translated(player, 'TempsDeJeu', days, hours, minutes, seconds)
```

- Registered players only (guests get no answer).
- Total = `player.playtime` (seconds stored in the account from previous sessions) + seconds of the current session.
- Three `divmod`s split it into days, hours, minutes, seconds; `TempsDeJeu` is the translated "play time" sentence.

### Lines 93–94 — `online_names_with_role`

```python
def online_names_with_role(player: Player, role: Role) -> List[str]:
    return sorted(online.name for online in player.world.players() if role in online.roles)
```

- Sorted names of online players (in a room) who have exactly this role. It checks `role in online.roles`, **not** `has_role`, so an admin is not listed as a moderator unless they also hold the moderator role.
- Reused by the `/ls*` commands in `server/commands/moderation.py`.

### Lines 97–103 — `list_online_staff`

```python
def list_online_staff(player: Player, role: Role, online_key: str, offline_key: str) -> None:
    names = online_names_with_role(player, role)
    if names:
        send_translated(player, online_key)
        send_message(player, '<BV>' + ', '.join(names))
    else:
        send_translated(player, offline_key)
```

- If anyone with the role is online: a translated header (`online_key`) followed by the names in one line. Otherwise the translated "nobody online" message (`offline_key`).

### Lines 106–113 — `/mod`, `/mapcrew`

```python
@command('mod')
def online_moderators(player: Player, argument: str) -> None:
    list_online_staff(player, Role.MODERATOR, 'ModoEnLigne', 'ModoPasEnLigne')


@command('mapcrew')
def online_mapcrew(player: Player, argument: str) -> None:
    list_online_staff(player, Role.MAPCREW, 'MapcrewEnLigne', 'MapcrewPasEnLigne')
```

- Public commands that list online moderators (`ModoEnLigne` / `ModoPasEnLigne`) and map crew (`MapcrewEnLigne` / `MapcrewPasEnLigne`).

## How it behaves at runtime

Redeeming a gift code:

```mermaid
sequenceDiagram
    participant C as Client (Mouse)
    participant R as registry.on_command
    participant G as GiftCodes (SQLite)
    participant Room
    C->>R: /codecadeau abcd-efgh-...
    R->>G: get("abcd-efgh-...") (normalised)
    G-->>R: GiftCode(reward="japan_expo", redeemed_by=None)
    R->>R: new_items = reward items not owned
    R->>G: redeem(code, "Mouse#1234") -> True (atomic)
    R->>R: add items, save_inventory(), audit
    R-->>C: "Code accepted! Your Japan Expo items are in the shop."
    R->>Room: SHOWCASE_ITEM item 1 (now), item 2 (+2.5 s)
```

## Gotchas

- **The gift-code check order matters.** Ownership is checked before `redeem`, so a player who already has every item does not burn the code. But a player who owns *some* items burns the code and only gets the missing ones.
- **`redeem` is the real guard** against double use; the earlier `code.redeemed_by` check is only for a friendly message.
- **Guests must be filtered before `choose_title`**, which asserts the account exists. A guest reaching it would raise (caught and logged by `Player.handle`).
- **Ping sequence wraps at 128**, which also keeps it positive when read back with the signed `PacketReader.byte()`.
- **`/mod` does not show admins** unless they also have the moderator role.
- **Showcases run later.** If the player disconnects in between, `showcase_item` still runs. `on_disconnected` removes the player from the room but does not reset `player.room` (`Room.remove_player` leaves it set), so the remaining showcases are still broadcast to the old room. Harmless, but worth knowing.
