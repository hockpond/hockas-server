# server/progression/handlers.py

**What this file does.** It holds the progression code that talks to the client: the shaman skill list packet, the two
incoming skill packets (upgrade one skill, reset all skills), the reward for bringing a cheese to the hole, changing the
displayed title (`/title`), and building the big profile window packet (`/profile`). The numbers and rules it uses
live in `rules.py`; the shared "announce / level bar" helpers live in `rewards.py`.

## Where it fits

| Who | Uses |
|---|---|
| `server/app.py` | imports the module (listed in `HANDLER_MODULES`) so its `@handles` packet handlers get registered |
| `server/game/gameplay.py` | `CHEESE_PER_HOLE`, `reward_cheese` (in `bank_hole_cheese`) |
| `server/commands/player.py` | `send_profile` (`/profil`, `/profile`, ...), `choose_title` (`/titre`, `/title`, ...) |
| `server/accounts/login.py` | `send_skills`, `send_level` (re-exported from `rewards.py`) at login |

Depends on: `accounts/roles.py` (`profile_role`), `net/dispatch.py` (`handles`), `net/opcodes.py`,
`net/protocol.py`, `progression/rewards.py`, `progression/rules.py`. At runtime it also reaches
`player.world.accounts` (the `Accounts` store), `player.world.tribes` and `player.world.catalog`.

```mermaid
flowchart LR
    app[app.py] -->|import registers| h[progression/handlers.py]
    gp[game/gameplay.py] -->|reward_cheese| h
    cmd[commands/player.py] -->|send_profile, choose_title| h
    login[accounts/login.py] -->|send_skills, send_level| h
    h --> rewards[progression/rewards.py]
    h --> rules[progression/rules.py]
    h -. world.accounts .-> store[accounts/store.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| **`@handles(code)`** | Decorator from `net/dispatch.py`. It stores the function in the `ROUTES` dict under the packet code `(category, code)`. When a packet with that code arrives, `Player.handle` calls `handler(player, PacketReader(payload))`. |
| **`PacketReader`** | Reads fields from an incoming payload in order: `.byte()`, `.short()`, `.utf()` (2-byte length + UTF-8 text)... |
| **`Packet`** | Outgoing builder; methods append big-endian fields and return the packet so calls chain. |
| **Shaman skill** | Upgrade bought with skill points (one per level above 1) in one of five trees; see `rules.py`. |
| **Title / stars** | Numbered text under the name; some have 1–9 stars. |
| **Profile** | The window showing an account's stats, titles, badges and look. The client class reading it is `InPlayerProfile` / `ProfileWindow.showPlayerProfile`. |
| **Look string** | Text encoding the fur and worn clothes, e.g. `"1;0"` = fur 1, nothing worn. |

## Walkthrough

### Line 1 — module docstring

```python
"""Experience, level, shaman skills, titles, mode stats and badges, and the profile window."""
```

- Summary of what the module covers.

### Lines 3–20 — imports

```python
from __future__ import annotations

from typing import TYPE_CHECKING

from server.accounts.roles import profile_role
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.progression.rewards import account_titles, announce_titles, send_level
from server.progression.rules import (
    MODE_STATS,
    STARTING_TITLE,
    XP_PER_CHEESE,
    can_upgrade_skill,
    level_of,
    stat_badges,
    unlocked_titles,
)
```

- `profile_role` picks which staff role colours the profile name.
- `handles` registers packet handlers; `Incoming` / `Outgoing` are packet code tables.
- `account_titles`, `announce_titles`, `send_level` come from `rewards.py`. `send_level` is used by `reward_cheese`; `login.py` also imports `send_level` from this module, so the import doubles as a re-export.
- From `rules.py`: the mode stat table, starting title, XP per cheese, the skill check, level computation, stat badges, title calculator.

### Lines 22–23 — type-only import

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `Player` is only used in hints (`TYPE_CHECKING` is `False` at runtime), which avoids importing `game/player.py` at module load.

### Line 25 — `CHEESE_PER_HOLE`

```python
CHEESE_PER_HOLE = 1
```

- Each cheese brought to the hole adds 1 to the lifetime cheese total. `gameplay.py` also uses it for the shop cheese wallet and the "+1" currency popup.

### Lines 28–32 — `send_skills`

```python
def send_skills(player: Player, open_tree: bool) -> None:
    packet = Packet(Outgoing.SKILLS).byte(len(player.skills))
    for skill_id, level in player.skills.items():
        packet.byte(skill_id).byte(level)
    player.send(packet.bool(open_tree))
```

- Packet `SKILLS` (8, 22): `byte` number of skills, then for each skill `byte` id + `byte` level, then `bool open_tree`.
- `open_tree=True` makes the client open/refresh the skill tree window (after a click); `False` is used at login to just load the data.
- Uses `byte`, so skill ids and levels must stay below 256 (they are at most 94 and 5).

### Lines 35–44 — `reward_cheese`

```python
def reward_cheese(player: Player, first: bool) -> None:
    """Account stats, XP and any title the new totals unlock, for a cheese brought to the hole."""
    firsts_gained = int(first)
    cheese, firsts, player.xp = player.world.accounts.add_stats(
        player.name, CHEESE_PER_HOLE, firsts_gained, XP_PER_CHEESE
    )
    announce_titles(
        player, unlocked_titles(cheese - CHEESE_PER_HOLE, firsts - firsts_gained), unlocked_titles(cheese, firsts)
    )
    send_level(player, XP_PER_CHEESE)
```

- Called from `gameplay.bank_hole_cheese` only for registered players.
- Line 37: `True` -> 1, `False` -> 0 first gained.
- Lines 38–40: one SQL update adds 1 cheese, the first (if any) and 20 XP; returns the new `(cheese, firsts, xp)`; `player.xp` is refreshed.
- Lines 41–43: compute titles before (subtract the gains) and after, and announce the differences to the room.
- Line 44: send the level bar with a 20 XP gain animation.

### Lines 47–54 — `choose_title`

```python
def choose_title(player: Player, title: int) -> None:
    account = player.world.accounts.get(player.name)
    assert account is not None
    titles = account_titles(account, player.roles)
    if title in titles:
        player.title, player.title_stars = title, titles[title]
        player.world.accounts.set_title(player.name, title)
        player.send(Packet(Outgoing.TITLE_CHANGED).byte(player.gender).short(title))
```

- Called by the `/title <id>` chat command (`commands/player.py`, which already rejects guests and non-numbers).
- Line 48–49: re-reads the account from SQLite; the `assert` documents that a logged-in registered player always has a row.
- Line 50: all titles the account owns (computed + reward titles).
- Lines 51–54: only if the title is owned: update the live player (title and its stars), save it, and send `TITLE_CHANGED` (100, 72) with gender + title id. Unknown titles are silently ignored.

### Lines 57–61 — `send_profile`: load the account

```python
def send_profile(player: Player, name: str) -> None:
    """Profile of a registered account, online or not (client: InPlayerProfile)."""
    account = player.world.accounts.get(name)
    if not account:
        return
```

- `name` comes from the `/profile` command (or the sender's own name). Unknown or guest names get no answer at all.

### Lines 62–70 — `send_profile`: online vs offline data

```python
    online = player.world.find_player(account.name)
    if online:
        roles, gender, soulmate = online.roles, online.gender, online.soulmate
        look, banner = online.inventory.look_string(), online.inventory.banner
        badges = online.inventory.badges(player.world.catalog.fur_badges)
    else:
        roles, gender, soulmate = account.roles, account.gender, player.world.accounts.soulmate(account.name) or ''
        look, banner = account.items.get('look', '1;0'), account.items.get('banner', 0)
        badges = account.items.get('badges', [])
```

- Line 62: is the account connected right now? `find_player` matches names case-insensitively, ignoring the `#0000` tag.
- Lines 63–66: online -> take fresh values from the live player: roles, gender, soulmate, look string, banner, and badges (the inventory computes fur badges with the catalog).
- Lines 67–70: offline -> take the saved values: roles and gender from the account row, soulmate from the store, look/banner/badges from the saved `shop_items` JSON with defaults (`"1;0"`, banner 0, no badges).

### Lines 71–72 — `send_profile`: titles

```python
    titles = account_titles(account, roles)
    shown_title = account.title if account.title in titles else STARTING_TITLE
```

- Owned titles; the shown title falls back to `STARTING_TITLE` if the saved one is no longer owned (e.g. an admin lost the role).

### Lines 73–75 — `send_profile`: header fields

```python
    membership = player.world.tribes.membership(account.name)
    packet = Packet(Outgoing.PROFILE).utf(account.full_name).int(0).int(account.created).byte(profile_role(roles))
    packet.byte(gender).utf(membership.tribe.name if membership else '').utf(soulmate)
```

- Line 73: tribe membership, or `None`.
- Line 74: `PROFILE` (8, 16): full name with tag (`Name#1234`), `int 0` (unused id), `int` creation timestamp, `byte` role colour.
- Line 75: `byte` gender, tribe name (empty if none), soulmate name (empty if none).

### Lines 76–79 — `send_profile`: ten stat counters

```python
    bootcamp = account.stats.get('bootcamp', 0)
    # ProfileWindow.showPlayerProfile order
    for stat in (0, 0, account.firsts, account.cheese, 0, bootcamp, 0, 0, 0, 0):
        packet.int(stat)
```

- Ten `int`s in the order the client's `ProfileWindow.showPlayerProfile` reads them. Only position 3 (firsts), 4 (cheese) and 6 (bootcamp) are tracked by this server; the zeros are stats it does not record (the meaning of the zero slots is not named anywhere in this repo).

### Lines 80–82 — `send_profile`: title list

```python
    packet.short(shown_title).short(len(titles))
    for title, stars in titles.items():
        packet.short(title).byte(stars)
```

- `short` current title, `short` count, then `short` title + `byte` stars for each owned title.

### Lines 83–87 — `send_profile`: look, level and badges

```python
    packet.utf(look).short(level_of(account.xp))
    badges = sorted(set(badges) | set(stat_badges(account.stats)) | set(account.rewards.get('badges', [])))
    packet.short(len(badges) * 2)
    for badge in badges:
        packet.short(badge).short(1)
```

- Line 83: look string and `short` level computed from lifetime XP (here sent as-is, not minus 1 like `send_level`; this is what the profile window expects as far as the code shows).
- Line 84: badges = inventory/fur badges + mode-stat badges + reward badges, de-duplicated and sorted.
- Line 85: the count is sent as `len * 2` because the client reads it as a count of shorts and every badge is a pair (`badge id`, `1`).
- Lines 86–87: each badge id followed by `short 1`.

### Lines 88–90 — `send_profile`: mode stats

```python
    packet.byte(len(MODE_STATS))
    for stat in MODE_STATS:
        packet.byte(stat.stat_id).int(account.stats.get(stat.column, 0)).int(stat.goal).short(stat.badge)
```

- `byte` number of mode stats (11), then for each: `byte` stat id, `int` current value, `int` goal, `short` badge. The client draws these as progress bars.

### Lines 91–92 — `send_profile`: trailer

```python
    packet.byte(0).byte(0)
    player.send(packet.bool(banner != 0).int(0).short(banner))
```

- Two `byte 0`s (unused fields in this server), then `bool` "has banner", `int 0`, `short` banner id. Sent to the requesting player only.

### Lines 95–101 — `on_upgrade_skill` (packet 8, 21)

```python
@handles(Incoming.UPGRADE_SKILL)
def on_upgrade_skill(player: Player, packet: PacketReader) -> None:
    skill_id = packet.byte()
    if not player.is_guest and can_upgrade_skill(player.skills, skill_id, level_of(player.xp)):
        player.skills[skill_id] = player.skills.get(skill_id, 0) + 1
        player.world.accounts.save_skills(player.name, player.skills)
    send_skills(player, True)
```

- Reads the skill id (`byte`).
- Registered players only, and only when `rules.can_upgrade_skill` allows it (free point, tree open, tier reached, below max).
- Adds one level to the skill and saves the whole skills dict as JSON.
- Always answers with `send_skills(player, True)` so the client's tree matches the server even when the request was refused.

### Lines 104–109 — `on_reset_skills` (packet 8, 22)

```python
@handles(Incoming.RESET_SKILLS)
def on_reset_skills(player: Player, packet: PacketReader) -> None:
    if not player.is_guest:
        player.skills = {}
        player.world.accounts.save_skills(player.name, player.skills)
    send_skills(player, True)
```

- Registered players: clear all skills and save. Guests just get their (empty) list back. Free and unlimited in this server.

## How it behaves at runtime

A level-5 player clicks skill 20 in the first tree:

```mermaid
sequenceDiagram
    participant Cl as Client
    participant P as Player.handle
    participant H as on_upgrade_skill
    participant DB as Accounts
    Cl->>P: packet (8,21) byte 20
    P->>H: ROUTES[(8,21)](player, reader)
    H->>H: can_upgrade_skill(skills, 20, level_of(xp)=5) -> True (4 points, 0 used)
    H->>DB: save_skills(name, {20: 1})
    H->>Cl: SKILLS (8,22): 1 skill [20 -> 1], open_tree=True
```

Profile flow: the player types `/profile Alice`; `commands/player.py` calls `send_profile(player, "Alice")`, which
reads Alice's row, uses live data if Alice is online, and sends one `PROFILE` packet to the requester only.

## Gotchas

- **Field order is the protocol.** The profile packet has no field names; adding, removing or reordering a single `.int()` breaks the client's profile window.
- **Badge count is doubled** (`len(badges) * 2`) on purpose.
- **Level encoding differs**: `send_level` sends `level - 1`, the profile sends `level_of(xp)` unchanged.
- `reward_cheese` does not check `is_guest`; its only caller (`gameplay.bank_hole_cheese`) does. A new caller must check too: for a name with no account row, `add_stats` returns `None` and the tuple unpacking on line 38 raises `TypeError`.
- `choose_title` reads the account from SQLite on every call; fine for a chat command.
- Skills are saved immediately on each click (one SQLite transaction per click).
