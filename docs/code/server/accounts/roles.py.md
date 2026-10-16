# server/accounts/roles.py

**What this file does.** Defines the staff roles an account can have (admin, moderator, arbitre, map crew, Lua team, FunCorp, Fashion Squad) as numbered constants, plus two helpers: `profile_role` picks the one role whose colour the client uses for the name on a player's profile, and `parse_role` turns a typed role name (`'fashion-squad'`) into the constant. Roles are stored per account in SQLite as a JSON list of these numbers.

## Where it fits

| Who | What they use |
|---|---|
| `server/accounts/nicknames.py` | `Role` for the staff tags (`#0001`, `#0010`...) |
| `server/game/player.py` | `Role` in `Player.has_role()` (admins pass every role check) |
| `server/commands/registry.py`, `admin.py`, `moderation.py`, `player.py` | `Role` to restrict chat commands and list online staff; `admin.py` uses `parse_role` in `/setrole` |
| `server/funcorp/handlers.py`, `server/fashion/handlers.py` | `Role.FUNCORP`, `Role.FASHION_SQUAD` to gate their commands |
| `server/progression/handlers.py` | `profile_role` in the profile packet |
| `server/progression/rules.py` | `Role.ADMIN` unlocks admin titles |
| `tools/set_role.py` | `Role`, `parse_role` for the command-line role tool |
| `tests/test_nicknames.py`, `test_progress.py`, `test_gift_codes.py`, `test_server.py`, `test_fashion.py`, `test_commands.py` | `Role` to set up staff accounts |

Depends on: the standard library only (`enum`, `typing`).

```mermaid
flowchart LR
    R[accounts/roles.py] --> nick[accounts/nicknames.py]
    R --> player[game/player.py has_role]
    R --> cmds[commands/*]
    R --> prog[progression/handlers.py + rules.py]
    R --> teams[funcorp, fashion handlers]
    R --> tool[tools/set_role.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| `IntEnum` | An enumeration whose members are also real `int`s: `Role.ADMIN == 10` is `True`, it can be stored as a number and compared with plain ints from the database. `Role(10)` gives `Role.ADMIN`, `Role['ADMIN']` looks a member up by name. |
| Role numbers | The values are stored in the database and one of them is sent to the client in the profile packet (the byte that colours the name), so they must not be renumbered. |
| Arbitre | French for referee: the staff who handle sanctions and reports. |
| Map crew | Staff who review player-made maps. |
| Lua team | Staff who review Lua mini-game scripts (modules). |
| FunCorp | Staff who run fun events in rooms. |
| Fashion Squad | Staff who curate shop outfits. |
| `Collection` | Typing hint for anything sized and iterable with `in` (list, set, tuple). |

## Walkthrough

### Lines 1–4 — imports

```python
from __future__ import annotations

from enum import IntEnum
from typing import Collection
```

- Line 1: lazy annotations.
- Line 3: `IntEnum` for numbered constants that behave like ints.
- Line 4: `Collection` for the `roles` hint.

### Lines 7–14 — the `Role` enum

```python
class Role(IntEnum):
    ARBITRE = 3
    MODERATOR = 5
    ADMIN = 10
    MAPCREW = 11
    LUATEAM = 12
    FUNCORP = 13
    FASHION_SQUAD = 15
```

| Member | Value | Grants in this server |
|---|---|---|
| ARBITRE | 3 | moderation commands (with MODERATOR), tag `#0015` |
| MODERATOR | 5 | moderation and staff commands, tag `#0010` |
| ADMIN | 10 | everything (`Player.has_role` always passes), admin titles, tag `#0001` |
| MAPCREW | 11 | staff commands, tag `#0020` |
| LUATEAM | 12 | listed by the `/lslua` command |
| FUNCORP | 13 | FunCorp commands |
| FASHION_SQUAD | 15 | Fashion Squad commands |

- The gaps (no 4, 6–9, 14) are numbers this server does not use; whether the client defines roles for them is not documented in this repo.

### Line 17 — profile colour priority

```python
PROFILE_COLOR_ORDER = (Role.ADMIN, Role.MODERATOR, Role.MAPCREW, Role.FUNCORP)
```

- The order in which roles win when choosing the colour of a name on the profile: admin first, then moderator, map crew, FunCorp. Arbitre, Lua team and Fashion Squad do not colour the profile name.

### Lines 20–21 — `profile_role()`

```python
def profile_role(roles: Collection[int]) -> int:
    return next((role for role in PROFILE_COLOR_ORDER if role in roles), 0)
```

- Returns the first role from `PROFILE_COLOR_ORDER` that the account has, or `0` (no colour) if none. The result is written as one byte into the `PROFILE` packet (`progression/handlers.py`). Example: roles `{11, 13}` -> `Role.MAPCREW`.

### Lines 24–25 — `parse_role()`

```python
def parse_role(name: str) -> Role:
    return Role[name.upper().replace('-', '_')]
```

- Turns user input into a `Role`: uppercases it and replaces `-` with `_`, so `'fashion-squad'`, `'Fashion_Squad'` and `'FASHION-SQUAD'` all give `Role.FASHION_SQUAD`.
- An unknown name raises `KeyError`; both callers catch it (`/setrole` replies "Unknown role ...", `tools/set_role.py` prints a usage error).

## How it behaves at runtime

1. An admin types `/setrole Mouse moderator mapcrew`.
2. `commands/admin.py` calls `parse_role` on each word -> `{Role.MODERATOR, Role.MAPCREW}`, sorts them and stores `[5, 11]` for the account.
3. Next time Mouse's name is shown, `nicknames.tagged` sees role 5 first in its own priority order -> `Mouse#0010`.
4. Opening Mouse's profile, `profile_role([5, 11])` -> `Role.MODERATOR` (5), sent as the profile role byte; the client colours the name accordingly.
5. When Mouse runs a moderator-only command, `Player.has_role(Role.MODERATOR, ...)` checks the list.

## Gotchas

- Never change the numbers: they are stored in the database and sent to the client.
- Three different priority orders exist: `PROFILE_COLOR_ORDER` here, `STAFF_TAGS` in `nicknames.py`, and per-command role tuples in `commands/`. They are intentionally separate.
- ADMIN is a super-role only because of `Player.has_role`; code that checks `role in roles` directly (like `profile_role`) does not treat admin specially beyond its listed priority.
- `parse_role` accepts any member name, so a typo is an error, not a silent no-op.
