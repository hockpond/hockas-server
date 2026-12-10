# server/progression/rewards.py

**What this file does.** It applies the progression rules from `rules.py` to a live connected player. It sends the
level bar, adds XP, records mini-game ("mode") stats, and tells the room when a player unlocks a new title or badge.
It also computes the full title list of an account (earned titles plus titles granted as rewards). It is the bridge
between pure rules (`rules.py`), the database (`Accounts` in `accounts/store.py`) and the network (`Packet`).

## Where it fits

| Who | Uses |
|---|---|
| `server/game/room.py` | `gain_xp`, `record_stats`, `add_first` at round end |
| `server/progression/handlers.py` | `account_titles`, `announce_titles`, `send_level` (and re-exports `send_level`) |
| `server/accounts/login.py` | `account_titles` (title check at login); `send_level` via `progression.handlers` |
| `server/consumables/handlers.py` | `account_titles`, `announce_badge`, `announce_titles` (title/badge reward items) |

Depends on: `server/net/opcodes.py` (`Outgoing` codes), `server/net/protocol.py` (`Packet`, `legacy_packet`),
`server/progression/rules.py`. `Account` and `Player` are imported only for type hints.

```mermaid
flowchart LR
    room[game/room.py] --> rewards[progression/rewards.py]
    handlers[progression/handlers.py] --> rewards
    login[accounts/login.py] --> rewards
    cons[consumables/handlers.py] --> rewards
    rewards --> rules[progression/rules.py]
    rewards --> proto[net/protocol.py]
    rewards -. player.world.accounts .-> store[accounts/store.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| **Packet** | Builder for an outgoing binary message. `Packet((8, 8))` starts with the two-byte code (category 8, code 8); `.short()`, `.int()` append 2- and 4-byte big-endian numbers. Each method returns the packet so calls chain. |
| **Legacy packet** | The game's older text protocol: packet `(1, 1)` carrying one string of fields separated by the byte `\x01`. Some messages (like "title unlocked") still use it. |
| **Broadcast** | `room.broadcast(packet)` sends the same packet to everyone in the player's room. |
| **Guest** | A player without an account (name starts with `*`). Guests earn nothing persistent. |
| **`TYPE_CHECKING`** | `typing.TYPE_CHECKING` is `False` at runtime; imports under it are only seen by type checkers. Used to avoid import cycles. |
| **`**deltas`** | Keyword arguments collected into a dict: `record_stats(p, racing_rounds=1)` gives `{'racing_rounds': 1}`. |

## Walkthrough

### Line 1 — module docstring

```python
"""Stat-driven rewards: level bar, titles (with stars), mode stats and their badges."""
```

- One-line summary of the module.

### Lines 3–9 — imports

```python
from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Iterable

from server.net.opcodes import Outgoing
from server.net.protocol import Packet, legacy_packet
from server.progression.rules import MODE_STATS, level_progress, unlocked_titles
```

- Lazy annotations (`__future__`), typing helpers.
- `Outgoing` holds outgoing packet codes; `Packet` / `legacy_packet` build packets.
- From `rules.py`: the mode stat table, the XP-to-level function and the title calculator.

### Lines 11–13 — type-only imports

```python
if TYPE_CHECKING:
    from server.accounts.store import Account
    from server.game.player import Player
```

- `Account` (the frozen dataclass from `store.py`) and `Player` are only needed in hints. Keeping them type-only avoids importing the heavy game/account modules here and the risk of an import cycle.

### Lines 16–21 — `send_level`

```python
def send_level(player: Player, gained: int = 0) -> None:
    """The client counts levels from 0 (LevelUpPopup shows level + 1) and animates `gained` onto the bar."""
    level, xp, needed = level_progress(player.xp)
    player.send(Packet(Outgoing.LEVEL).short(level - 1).int(max(0, xp - gained)).int(needed))
    if gained:
        player.send(Packet(Outgoing.XP_GAIN).int(gained))
```

- Sends the shaman level bar to *this* player only.
- Line 18: converts the lifetime XP into `(level, xp in level, xp needed)` using `rules.level_progress`.
- Line 19: packet `LEVEL` (8, 8): `short` level **minus 1** (the client counts from 0 and shows `level + 1`), `int` XP already in the bar, `int` XP needed. `max(0, xp - gained)` sends the bar *before* this gain, so the client can animate the gain on top of it.
- Lines 20–21: if XP was gained, also send `XP_GAIN` (8, 9) with the amount, which triggers the "+20 XP" animation.
- Edge case: if the gain crossed a level, `xp - gained` is negative and is clamped to 0; the bar starts empty in the new level.

### Lines 24–28 — `announce`

```python
def announce(player: Player, packet: Packet) -> None:
    if player.room:
        player.room.broadcast(packet)
    else:
        player.send(packet)
```

- Sends a packet to the whole room if the player is in one, otherwise to the player alone (e.g. during login, before joining a room).

### Lines 31–34 — `announce_titles`

```python
def announce_titles(player: Player, before: Dict[int, int], after: Dict[int, int]) -> None:
    for title, stars in after.items():
        if before.get(title) != stars:
            announce(player, legacy_packet(Outgoing.LEGACY_TITLE_UNLOCKED, player.id, title, stars, player.gender))
```

- `before` and `after` are `{title: stars}` dicts. For every title whose star count changed (new title, or more stars), send a legacy `LEGACY_TITLE_UNLOCKED` (8, 14) message with player id, title, stars and gender (the client picks the masculine/feminine title text).
- Titles that *disappear* (present in `before`, missing in `after`) are not announced; that never happens through normal play.

### Lines 37–38 — `announce_badge`

```python
def announce_badge(player: Player, badge: int) -> None:
    announce(player, Packet(Outgoing.BADGE_UNLOCKED).int(player.id).short(badge))
```

- Sends `BADGE_UNLOCKED` (8, 42): `int` player id + `short` badge id, to the room.

### Lines 41–44 — `gain_xp`

```python
def gain_xp(player: Player, xp: int) -> None:
    if not player.is_guest:
        _, _, player.xp = player.world.accounts.add_stats(player.name, 0, 0, xp)
        send_level(player, xp)
```

- Registered players only. Adds `xp` in the database through `Accounts.add_stats(name, 0 cheese, 0 firsts, xp)` which returns the new `(cheese, firsts, xp)`; the last value is copied to `player.xp`.
- Then refreshes the level bar with the gain animated. Used by `game/room.py` for survivor survival XP.

### Lines 47–61 — `record_stats`

```python
def record_stats(player: Player, **deltas: int) -> None:
    changes = {column: amount for column, amount in deltas.items() if amount}
    if player.is_guest or not changes:
        return
    after = player.world.accounts.add_mode_stats(player.name, changes)
    before = {column: value - changes.get(column, 0) for column, value in after.items()}
    for stat in MODE_STATS:
        if before[stat.column] < stat.goal <= after[stat.column]:
            announce_badge(player, stat.badge)
    if 'bootcamp' in changes:
        announce_titles(
            player,
            unlocked_titles(0, 0, bootcamp=before['bootcamp']),
            unlocked_titles(0, 0, bootcamp=after['bootcamp']),
        )
```

- Line 48: drop zero deltas (callers often pass `int(condition)` which can be 0).
- Lines 49–50: guests, or nothing to add, do nothing.
- Line 51: atomically add the deltas in SQLite; `add_mode_stats` returns all stat columns *after* the update.
- Line 52: rebuild the values *before* the update by subtracting the deltas. This avoids a second query.
- Lines 53–55: a badge is announced only when the goal is crossed by this update (`before < goal <= after`), so it is announced exactly once.
- Lines 56–61: when bootcamp changed, compare bootcamp titles before/after and announce new titles or new stars. Cheese and firsts are passed as 0 because only bootcamp titles can change here.
- Callers: `game/room.py`, e.g. `record_stats(player, racing_finished=1, racing_firsts=int(place == 1), racing_podiums=int(place <= 3))`.

### Lines 64–66 — `account_titles`

```python
def account_titles(account: Account, roles: Iterable[int]) -> Dict[int, int]:
    titles = unlocked_titles(account.cheese, account.firsts, roles, account.stats.get('bootcamp', 0))
    return {**{title: 1 for title in account.rewards.get('titles', [])}, **titles}
```

- All titles an account owns: computed titles from `unlocked_titles(cheese, firsts, roles, bootcamp)`, plus every title id stored under `rewards["titles"]` (granted by gift-chest consumables via `Accounts.add_reward`, see `consumables/handlers.py`) with 1 star.
- The dict merge `{**rewards, **computed}` lets the computed entry win, so an earned title keeps its real star count.
- `roles` is passed separately (not `account.roles`) because the caller may have fresher roles from the live player.

### Lines 69–72 — `add_first`

```python
def add_first(player: Player) -> None:
    if not player.is_guest:
        cheese, firsts, player.xp = player.world.accounts.add_stats(player.name, 0, 1, 0)
        announce_titles(player, unlocked_titles(cheese, firsts - 1), unlocked_titles(cheese, firsts))
```

- Adds one "first" to a registered player (used by `game/room.py` for the défilante winner after 10 rounds) and updates `player.xp` from the returned totals.
- Announces any first title just unlocked by comparing `firsts - 1` with `firsts`. No XP and no level bar here.

## How it behaves at runtime

A registered player finishes a bootcamp map and reaches 1 completion:

```mermaid
sequenceDiagram
    participant Room as game/room.py
    participant R as rewards.record_stats
    participant DB as Accounts (SQLite)
    participant C as Clients in room
    Room->>R: record_stats(player, bootcamp=1)
    R->>DB: add_mode_stats(name, {bootcamp: 1})
    DB-->>R: {bootcamp: 1, racing_rounds: ..., ...}
    R->>R: before = after - deltas (bootcamp 0)
    R->>R: no MODE_STATS goal crossed
    R->>R: unlocked_titles(bootcamp=0) vs (bootcamp=1)
    R->>C: legacy TITLE_UNLOCKED (id, 256, 1 star, gender)
```

## Gotchas

- **Level is off by one on the wire**: the server's level 1 is sent as 0.
- `record_stats` assumes the account row exists. If it does not, `add_mode_stats` returns `{}` and `before[stat.column]` raises `KeyError`; the dispatcher (`Player.handle`) or round loop would surface it as a logged exception.
- `record_stats` rebuilds "before" from "after"; this is correct only because the update and the read happen in one SQLite transaction.
- `gain_xp` and `add_first` silently skip guests; `handlers.reward_cheese` does **not** check, its caller (`gameplay.bank_hole_cheese`) does.
- `add_first` announces only first titles (passes `cheese` both times); it does not refresh the level bar.
- Title announcements use the **legacy** text packet, badge announcements the binary one: both are what the client expects.
