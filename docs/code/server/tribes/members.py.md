# server/tribes/members.py

**What this file does.** Five small lookup helpers that answer membership questions for the tribe code: "which tribe and rank does this player have?", "is this person online on the social network?", "which members of this tribe are online right now?", "find this member by name", and "does this tribe have more than one chief?". They combine the database store (`world.tribes`) with the live list of connected players (`world`), and contain no rules of their own.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/tribes/requests.py` | all five functions |
| imported by | `server/tribes/house.py` | `membership`, `find_member` |
| imported by | `server/social/handlers.py` (as `tribe_members`) | `membership` (tribe part of the login packet) |
| depends on | `server/tribes/store.py` | `Member`, `Membership`, `Tribe`; `world.tribes` methods `membership`, `members` |
| depends on | `server/social/tribulle.py` | `is_registered` |
| depends on | `server/accounts/nicknames.py` | `name_key` |
| depends on (via `world`) | `server/game/world.py` | `find_player`, `players()` |

```mermaid
flowchart LR
    handlers[social/handlers.py] --> M[tribes/members.py]
    requests[tribes/requests.py] --> M
    house[tribes/house.py] --> M
    M --> store[(tribes/store.py)]
    M --> world[game/world.py<br/>live players]
    M --> T[social/tribulle.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Membership | A `(tribe, rank)` pair from `tribes/store.py`, or `None` when the player has no tribe. |
| Online | Here "online" means connected **and** `tribulle_online` (logged into the social network, which only registered players are). A connected guest is not online in this sense. |
| `name_key` | Lower-case name without the `#1234` tag; used to compare names safely. |
| Generator expression with `next(..., None)` | `next((x for x in items if cond), None)` returns the first matching item, or `None` if none match, without building a full list. |
| Set comprehension | `{f(x) for x in items}` builds a set; checking `in` a set is fast. |

## Walkthrough

### Line 1 — module docstring

```python
"""Who belongs to which tribe, and which members are online."""
```

- Who belongs to which tribe, and which members are online.

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Type hints are strings, so `Player`/`World` can be imported for type checking only.

### Lines 5–9 — imports

```python
from typing import TYPE_CHECKING, List, Optional

from server.accounts.nicknames import name_key
from server.social.tribulle import is_registered
from server.tribes.store import Member, Membership, Tribe
```

- Typing helpers, `name_key` for comparisons, `is_registered` (guests have no tribe), and the store's data types.

### Lines 11–13 — type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World
```

- `Player` and `World` are only needed by type checkers; importing them at runtime would create an import cycle (`game/world.py` imports `tribes/store.py`, `game/player.py` imports `social/handlers.py`, which imports this file).

### Lines 16–17 — membership of a player

```python
def membership(player: Player) -> Optional[Membership]:
    return player.world.tribes.membership(player.name) if is_registered(player) else None
```

- Guests (and connections with no name yet) never touch the database and get `None`.
- Registered players: one store query that returns the tribe and the player's rank.

### Lines 20–22 — online player by name

```python
def online(world: World, name: str) -> Optional[Player]:
    player = world.find_player(name)
    return player if player and player.tribulle_online else None
```

- Finds a connected player by name (case-insensitive), and keeps them only if they are on the social network. Returns `None` otherwise.

### Lines 25–27 — online members of a tribe

```python
def online_members(world: World, tribe: Tribe) -> List[Player]:
    names = {name_key(member.name) for member in world.tribes.members(tribe.id)}
    return [player for player in world.players() if player.tribulle_online and name_key(player.name) in names]
```

- Line 26: the set of name keys of every member of the tribe (one query).
- Line 27: walks every connected player and keeps those that are on the social network and in that set. The result is a list of live `Player` objects to send packets to.
- Cost is "all members + all connected players" on each call; this is called for most tribe events.

### Lines 30–32 — find a member by name

```python
def find_member(world: World, tribe: Tribe, name: str) -> Optional[Member]:
    key = name_key(name)
    return next((member for member in world.tribes.members(tribe.id) if name_key(member.name) == key), None)
```

- Loads the member list and returns the `Member` whose name matches (case-insensitive, tag ignored), or `None`. Works for offline members too, because it reads the database.

### Lines 35–36 — more than one chief?

```python
def several_chiefs(world: World, tribe: Tribe) -> bool:
    return sum(tribe.rank(member.rank_id).is_chief for member in world.tribes.members(tribe.id)) > 1
```

- Counts members whose rank has the chief bit (`rank.is_chief`). `sum` of booleans counts the `True` values.
- Returns `True` when two or more members are chiefs. Several chiefs happen when the chief right is granted to another rank, or when several members share the top rank.
- Used to block leaving or dissolving: a sole chief can't leave (it would leave the tribe without a chief), and a tribe with several chiefs can't be dissolved by one of them.

## How it behaves at runtime

A tribe member sends a tribe chat message; `requests.message` needs the list of recipients:

1. `membership(player)` reads `tribe_members` + the tribe and its ranks: `Membership(Tribe('Cheesers'), Rank('${trad#TG_4}'))` (the Recruiter rank).
2. `online_members(world, tribe)` reads all member names, e.g. `{'chief', 'mouse', 'cat'}`, then scans connected players: Chief and Mouse are connected and online, Cat is not.
3. The message packet is sent to Chief and Mouse.

```mermaid
sequenceDiagram
    participant R as requests.message
    participant M as members.py
    participant DB as tribes store
    participant W as world (live players)
    R->>M: membership(player)
    M->>DB: membership(name)
    R->>M: online_members(world, tribe)
    M->>DB: members(tribe.id)
    M->>W: players() filtered by tribulle_online and name
    M-->>R: [Chief, Mouse]
```

## Gotchas

- "Online" excludes players who are connected but not `tribulle_online` (guests, or a player in the middle of logging in).
- Every helper hits the database; none caches. `find_member` and `several_chiefs` each load the whole member list (up to 2000 rows). Fine at this scale, but avoid calling them in loops.
- `several_chiefs` counts **members**, not ranks: a tribe where a chief-bit rank exists but has nobody in it still has one chief.
- `membership` returns `None` for guests even if a guest somehow had the same name as a tribe member.
