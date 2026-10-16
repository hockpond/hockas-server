# server/accounts/nicknames.py

**What this file does.** Handles the `Name#0000` format of Transformice nicknames. Every account gets a random four-digit tag when it is created; staff members are shown with a fixed tag that reveals their role (`#0001` admin, `#0010` moderator, `#0015` arbitre, `#0020` map crew). The file also gives two helpers that strip the tag (`base_name`) and build a case-insensitive lookup key (`name_key`), used all over the server to compare names.

## Where it fits

| Who | What they use |
|---|---|
| `server/accounts/store.py` | `tagged` (an account's `full_name`, contact and soulmate names), `random_tag` (new accounts and accounts still on tag 0), `base_name` (normalises every name argument before SQL queries) |
| `server/tribes/store.py` | `base_name`, `tagged` for tribe members |
| `server/accounts/login.py` | `base_name` |
| `server/game/world.py`, `room.py`, `gameplay.py`, `server/social/friends.py`, `server/social/handlers.py`, `server/tribes/members.py`, `house.py`, `requests.py`, `server/funcorp/handlers.py`, `server/commands/room.py`, `server/consumables/trade.py` | `name_key` for lookups and comparisons |
| `tests/test_nicknames.py` | staff tags, tag stripping, random tags avoid reserved ones |

Depends on: `server/accounts/roles.py` (`Role`) and the standard library (`random`, `re`).

```mermaid
flowchart LR
    roles[accounts/roles.py Role] --> N[accounts/nicknames.py]
    N --> store[accounts/store.py]
    N --> tribes[tribes/store.py]
    N --> many[world, room, gameplay, social, tribes, commands, funcorp, trade: name_key]
```

## Key ideas

| Term | Meaning |
|---|---|
| Tag | The `#` plus four digits after a nickname. Two players may share a name with different tags in the official game; here names are unique and the tag is cosmetic. |
| Staff tag | A fixed tag replacing the random one for staff, so players can recognise staff. |
| Reserved tags | Tags never given at random: the staff tags and `0`. |
| Name key | `base_name(name).lower()`: the form used to compare names, so `mOUSE#1234` and `Mouse` are the same person. |
| Regex `#\d{4}$` | `#`, exactly four digits, then end of string. |
| `next(generator, default)` | Returns the first item a generator yields, or `default` if it yields nothing. |
| Format spec `:04d` | Formats an integer with at least 4 digits, padded with zeros (`42` -> `0042`). |

## Walkthrough

### Lines 1–9 — docstring and imports

```python
"""Name#0000 tags: a random one per account, a fixed one per staff role (wiki: Rules)."""

from __future__ import annotations

import random
import re
from typing import Iterable

from server.accounts.roles import Role
```

- Line 1: summary; "wiki: Rules" points to the official wiki page that lists the staff tags.
- Line 3: lazy annotations.
- Line 5: `random` picks tags.
- Line 6: `re` for the tag pattern.
- Line 7: `Iterable` for the `roles` hint (any list, set or tuple of ints).
- Line 9: `Role`, the staff role enum.

### Lines 11–13 — patterns and tag tables

```python
TAG = re.compile(r'#\d{4}$')
STAFF_TAGS = ((Role.ADMIN, 1), (Role.MODERATOR, 10), (Role.ARBITRE, 15), (Role.MAPCREW, 20))
RESERVED_TAGS = {tag for _, tag in STAFF_TAGS} | {0}
```

- Line 11: matches a tag at the end of a name.
- Line 12: staff tags as an ordered tuple of `(role, tag)`. The order is the priority: someone who is both admin and moderator shows `#0001`.

| Role | Shown tag |
|---|---|
| ADMIN | `#0001` |
| MODERATOR | `#0010` |
| ARBITRE | `#0015` |
| MAPCREW | `#0020` |

- Line 13: the set `{1, 10, 15, 20, 0}`; `0` is reserved because it means "no tag yet" in the database (`store.py` replaces tag 0 with a random one on start-up).

### Lines 16–17 — `base_name()`

```python
def base_name(name: str) -> str:
    return TAG.sub('', name)
```

- Removes a trailing `#dddd` tag, keeping the rest: `'Mouse#0001'` -> `'Mouse'`. Names without a tag, including guest names like `'*Souris'`, are returned unchanged.

### Lines 20–21 — `name_key()`

```python
def name_key(name: str) -> str:
    return base_name(name).lower()
```

- Tag removed and lowercased: the canonical key for dictionaries and comparisons (`world` player lookup, room bans, room creator, friends...).

### Lines 24–25 — `random_tag()`

```python
def random_tag() -> int:
    return random.choice([tag for tag in range(1, 10000) if tag not in RESERVED_TAGS])
```

- Builds the list of every tag from 1 to 9999 that is not reserved (9995 values) and picks one uniformly. It rebuilds the list on each call (about 10 000 items), fine for the rare calls (account creation, start-up repair).

### Lines 28–31 — `tagged()`

```python
def tagged(name: str, roles: Iterable[int], tag: int) -> str:
    role_set = set(roles)
    shown_tag = next((staff_tag for role, staff_tag in STAFF_TAGS if role in role_set), tag)
    return f'{name}#{shown_tag:04d}'
```

- Line 28: takes the base name, the account's role numbers and its stored random tag.
- Line 29: a `set` makes the `in` checks fast and accepts any iterable (the roles come from JSON in the database as a list of ints; `Role` is an `IntEnum`, so `Role.ADMIN == 10` and set membership works).
- Line 30: walks `STAFF_TAGS` in priority order and takes the first staff tag whose role the account has; otherwise uses the account's own tag. Roles without a staff tag (FunCorp, Lua team, Fashion Squad) keep their random tag.
- Line 31: formats `Name#0042`.

## How it behaves at runtime

1. A player signs up as `Mouse`. `store.py` saves the base name and `random_tag()`, say `42`.
2. When the profile is opened, `account.full_name` calls `tagged('Mouse', [], 42)` -> `'Mouse#0042'`.
3. An admin runs `/setrole Mouse moderator`. Now `tagged('Mouse', [5], 42)` -> `'Mouse#0010'`; the stored tag 42 is untouched and comes back if the role is removed.
4. Someone whispers `mouse#0010`. Every lookup goes through `name_key` -> `'mouse'`, so the tag the sender typed does not matter.

## Gotchas

- The tag is not part of identity: `base_name` throws away whatever tag is typed. Two accounts cannot share a base name.
- Priority comes from the order of `STAFF_TAGS`, not from the role numbers (MAPCREW is 11 but ranks after ARBITRE, which is 3).
- `TAG` only strips exactly four digits at the end; `Mouse#12345` keeps its suffix, and `Mouse#12` is left untouched.
- Changing `RESERVED_TAGS` does not re-tag existing accounts; only accounts with tag `0` are repaired at start-up.
