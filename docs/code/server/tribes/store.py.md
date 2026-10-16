# server/tribes/store.py

**What this file does.** It is the persistence layer for tribes (the game's guilds/clans). It creates four SQLite tables in the shared `accounts.db` (tribes, their ranks, their members, and a history log), defines the rank rights as bit flags, the eleven default ranks a new tribe gets, and small frozen dataclasses (`Tribe`, `Rank`, `Member`, `HistoryEntry`, `Membership`) that the rest of the code reads. The `Tribes` class offers one method per database operation (create a tribe, add/remove a member, change rank, edit ranks, dissolve, log and read history). It has no game logic and sends no packets; the rules (who may do what) live in `tribes/requests.py`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/game/world.py` | `Tribes` (creates `world.tribes = Tribes(accounts.path)`) |
| imported by | `server/tribes/requests.py` | `History`, `Member`, `Membership`, `Rank`, `Right`, `Tribe`, `TribeNameTaken` and every `Tribes` method |
| imported by | `server/tribes/members.py` | `Member`, `Membership`, `Tribe` |
| imported by | `server/tribes/house.py` | `Right`, `Tribe` |
| imported by | `server/commands/room.py` | `Right` (`Right.LOAD_MAP` for `/np` in a tribe house) |
| used via `world.tribes` | `server/game/room.py` (`house_map`), `server/progression/handlers.py` (profile shows tribe name) | `find`, `membership` |
| imported by | `tests/test_tribes.py` | `ALL_RIGHTS`, `History`, `Right` |
| depends on | `server/db.py` | `transaction` |
| depends on | `server/accounts/nicknames.py` | `base_name`, `tagged` |
| depends on (SQL join) | `accounts` table from `server/accounts/store.py` | name, roles, tag, gender, last_seen |

```mermaid
erDiagram
    tribes ||--o{ tribe_ranks : "tribe = tribes.id"
    tribes ||--o{ tribe_members : "tribe = tribes.id"
    tribes ||--o{ tribe_history : "tribe = tribes.id"
    tribe_ranks ||--o{ tribe_members : "rank = tribe_ranks.id"
    accounts ||--o| tribe_members : "name"
```

## Key ideas

| Term | Meaning |
|---|---|
| Tribe | A player-created group with a name, a greeting message, a "tribe house" map, ranks and members. A player belongs to at most one tribe. |
| Rank | A title in the tribe (e.g. "Recruiter"). Ranks are ordered by `position`: 0 is the lowest ("new member"), the highest is the chief rank. Each rank has a set of rights. |
| Bit mask | An integer used as a set of on/off flags: flag number `n` is "on" when bit `n` is 1. `1 << n` is the integer with only bit `n` set; `a | b` combines, `a & b` tests, `a & ~b` removes. |
| `IntEnum` | An enum whose members are also real integers, so `Right.INVITE == 5` and `1 << Right.INVITE` both work. |
| `@dataclass(frozen=True)` | Generates `__init__`, `__eq__` and `__repr__` from the field list; `frozen` makes instances read-only (and hashable), so a loaded `Tribe` is a snapshot that never changes in place. |
| `NamedTuple` | A tuple with named fields; `Membership(tribe, rank)` can be unpacked as `tribe, rank = found`. |
| Context manager / `transaction` | `with transaction(path) as conn:` opens a SQLite connection, commits if the block finishes, rolls back if it raises, and always closes the connection (`server/db.py`). Every method here opens its own short transaction. |
| `COLLATE NOCASE` | SQLite compares that column ignoring ASCII letter case, so `'Cheesers' = 'cheesers'`. |
| `${trad#...}` | A placeholder the client replaces with a translated string from its language files, so default rank names appear in each player's language. |
| History | An append-only log of tribe events (created, joined, kicked...) shown in the client's history window. Payloads are JSON objects with French keys (`auteur` = author, `membreAjoute` = member added, ...), as the client expects. |
| Base name / tagged name | Accounts are stored without the `#1234` tag (`base_name`); `tagged()` rebuilds the displayed `Name#1234` (staff get fixed tags). |

## Walkthrough

### Line 1 — module docstring

```python
"""Tribes in the accounts database: ranks with their rights, members and the history log."""
```

- Tribes in the accounts database: ranks with rights, members, history.

### Line 3 — postponed annotations

```python
from __future__ import annotations
```

- Type hints are kept as strings and never evaluated at runtime, the same convention as every module in the package.

### Lines 5–13 — imports

```python
import json
import sqlite3
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import List, NamedTuple, Optional, Tuple

from server.accounts.nicknames import base_name, tagged
from server.db import transaction
```

- `json` encodes history payloads and decodes the `roles` column; `sqlite3` for the connection type and `IntegrityError`; `time` for timestamps.
- `dataclass` and `IntEnum` define the data types; typing helpers for hints.
- `base_name` strips `#1234` before storing; `tagged` rebuilds it for display.
- `transaction` is the shared commit/rollback/close helper.

### Lines 16–28 — rights as bit indexes

```python
class Right(IntEnum):
    """Bit index of each rank right; the chief right implies every other one."""

    CHIEF = 1
    GREETING = 2
    EDIT_RANKS = 3
    ASSIGN_RANKS = 4
    INVITE = 5
    KICK = 6
    MUSIC = 7
    HOUSE_MAP = 8
    LOAD_MAP = 9
    FORUM = 10
```

- Each right is a **bit number**, not a mask value. `CHIEF` is bit 1 (mask value 2), `FORUM` is bit 10 (mask value 1024). Bit 0 is unused.
- The client sends these same numbers when it toggles a rank right (`requests.change_right` turns the number into `1 << right`).

| Right | Bit | Lets a rank... |
|---|---|---|
| `CHIEF` | 1 | do everything (implies every other right) |
| `GREETING` | 2 | change the tribe greeting message |
| `EDIT_RANKS` | 3 | create, rename, delete, reorder ranks and change their rights |
| `ASSIGN_RANKS` | 4 | change members' ranks |
| `INVITE` | 5 | invite players into the tribe |
| `KICK` | 6 | exclude lower-ranked members |
| `MUSIC` | 7 | play music in the tribe house (`/music`) |
| `HOUSE_MAP` | 8 | change the tribe house map |
| `LOAD_MAP` | 9 | load maps in the tribe house (`/np`) and invite guests to it (`/inv`) |
| `FORUM` | 10 | stored only; nothing in this server checks it |

### Lines 31–41 — history event kinds

```python
class History(IntEnum):
    """Kinds of tribe history entries (client: the history window)."""

    CREATED = 1
    JOINED = 2
    KICKED = 3
    LEFT = 4
    RANK_CHANGED = 5
    GREETING_CHANGED = 6
    DISSOLVED = 7
    HOUSE_CHANGED = 8
```

- Numeric kinds of history entries, as the client's history window understands them.
- `DISSOLVED` is defined but never logged: dissolving deletes the history anyway (see `dissolve`).

### Lines 44–45 — build a rights mask

```python
def rights_mask(*granted: Right) -> int:
    return sum(1 << right for right in set(granted))
```

- Turns a list of rights into one integer: `rights_mask(Right.INVITE, Right.MUSIC)` is `(1<<5) + (1<<7) = 160`.
- `set(granted)` removes duplicates first. That matters because `sum` would otherwise add the same bit twice (e.g. `Rank.has(Right.CHIEF)` calls `rights_mask(CHIEF, CHIEF)`; without the set it would produce `4` instead of `2`).

### Line 48 — all rights

```python
ALL_RIGHTS = rights_mask(*Right)
```

- Every right at once: bits 1 to 10 set, i.e. `2046`.

### Lines 49–66 — default ranks of a new tribe

```python
# a new tribe's ranks, lowest first (client language keys), with the rights the long-running open servers give
# them (paranormalactivity22/TFM-Source); New member (1.110) has none and can't get any
DEFAULT_RANKS = (
    ('${trad#tribu.nouv}', 0),
    ('${trad#TG_0}', 0),  # Stooge
    ('${trad#TG_1}', 0),  # Cooker
    ('${trad#TG_2}', 0),  # Soldier
    ('${trad#TG_3}', 0),  # Treasurer
    ('${trad#TG_4}', rights_mask(Right.INVITE)),  # Recruiter
    ('${trad#TG_5}', rights_mask(Right.INVITE, Right.MUSIC)),  # Hunteress
    ('${trad#TG_6}', rights_mask(Right.INVITE, Right.MUSIC, Right.HOUSE_MAP)),  # Initiated
    (
        '${trad#TG_7}',  # Shaman Apprentice
        rights_mask(Right.GREETING, Right.INVITE, Right.MUSIC, Right.HOUSE_MAP, Right.LOAD_MAP),
    ),
    ('${trad#TG_8}', ALL_RIGHTS & ~rights_mask(Right.CHIEF)),  # Tribe's Shaman
    ('${trad#TG_9}', ALL_RIGHTS),  # Spiritual Chief
)
```

- The comment explains the source: rank names are client translation keys, and the rights copy what long-running open-source servers give (the `paranormalactivity22/TFM-Source` project).
- Listed from lowest (position 0) to highest (position 10):

| Position | Name key | Shown as | Rights |
|---|---|---|---|
| 0 | `${trad#tribu.nouv}` | New member | none (and can't get any: position 0 can't be edited, see `requests.rank_to_edit`) |
| 1 | `${trad#TG_0}` | Stooge | none |
| 2 | `${trad#TG_1}` | Cooker | none |
| 3 | `${trad#TG_2}` | Soldier | none |
| 4 | `${trad#TG_3}` | Treasurer | none |
| 5 | `${trad#TG_4}` | Recruiter | invite |
| 6 | `${trad#TG_5}` | Hunteress | invite, music |
| 7 | `${trad#TG_6}` | Initiated | invite, music, house map |
| 8 | `${trad#TG_7}` | Shaman Apprentice | greeting, invite, music, house map, load map |
| 9 | `${trad#TG_8}` | Tribe's Shaman | everything except chief |
| 10 | `${trad#TG_9}` | Spiritual Chief | everything (`ALL_RIGHTS`) |

- `ALL_RIGHTS & ~rights_mask(Right.CHIEF)` means "all bits, then clear the chief bit".
- Lines 60–63 are one tuple split over several lines by the formatter.

### Lines 69–70 — name-taken error

```python
class TribeNameTaken(Exception):
    pass
```

- Raised by `create` when another tribe already has that name (case-insensitively). `requests.create` turns it into the `NAME_TAKEN` outcome.

### Lines 73–85 — Rank

```python
@dataclass(frozen=True)
class Rank:
    id: int
    position: int
    name: str
    rights: int

    def has(self, right: int) -> bool:
        return bool(self.rights & rights_mask(Right.CHIEF, right))

    @property
    def is_chief(self) -> bool:
        return self.has(Right.CHIEF)
```

- `id`: database row id (stable even when ranks move). `position`: order in the tribe (0 = lowest). `name`, `rights` (bit mask).
- `has(right)`: true when the rank has that right **or** the chief right. This is where "chief implies everything" is implemented.
- `is_chief`: a read-only property (`rank.is_chief`, no parentheses), true when the chief bit is set. A tribe can have several ranks with the chief bit (an editor can grant it), so "several chiefs" is possible.

### Lines 88–101 — Tribe

```python
@dataclass(frozen=True)
class Tribe:
    id: int
    name: str
    greeting: str
    house_map: int
    ranks: Tuple[Rank, ...]

    def rank(self, rank_id: int) -> Rank:
        return next(rank for rank in self.ranks if rank.id == rank_id)

    @property
    def top(self) -> int:
        return len(self.ranks) - 1
```

- A snapshot of one tribe: `id`, `name`, `greeting`, `house_map` (map code of the tribe house), and `ranks` sorted by position (lowest first). A tuple, so it can't be changed by accident.
- `rank(rank_id)`: the rank with that database id. `next()` without a default raises `StopIteration` if the id is not in this tribe; callers always pass ids read from the same tribe.
- `top`: the highest position, i.e. the index of the chief rank in `ranks`. With the defaults it is 10.

### Lines 104–106 — Membership

```python
class Membership(NamedTuple):
    tribe: Tribe
    rank: Rank
```

- The answer to "which tribe is this player in, and with which rank?". A `NamedTuple`, so callers write `tribe, rank = found`.

### Lines 109–115 — Member

```python
@dataclass(frozen=True)
class Member:
    account_id: int
    name: str
    gender: int
    last_seen: int
    rank_id: int
```

- One row of the member list: account id (`accounts.rowid`), tagged display name, gender, last-seen Unix time, and the id of their rank.

### Lines 118–122 — HistoryEntry

```python
@dataclass(frozen=True)
class HistoryEntry:
    time: int
    kind: int
    payload: str
```

- One history row: Unix `time`, `kind` (a `History` value), and `payload` (the JSON text stored by `log`).

### Lines 125–144 — Tribes store and schema

```python
class Tribes:
    def __init__(self, path: str):
        self.path = path
        with transaction(self.path) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribes (id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE,'
                " greeting TEXT NOT NULL DEFAULT '', house_map INTEGER NOT NULL DEFAULT 0, created INTEGER)"
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribe_ranks (id INTEGER PRIMARY KEY, tribe INTEGER,'
                ' position INTEGER, name TEXT, rights INTEGER NOT NULL DEFAULT 0)'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribe_members (name TEXT PRIMARY KEY COLLATE NOCASE,'
                ' tribe INTEGER, rank INTEGER, joined INTEGER)'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribe_history (id INTEGER PRIMARY KEY, tribe INTEGER,'
                ' time INTEGER, kind INTEGER, payload TEXT)'
            )
```

- `path` is the SQLite file (`accounts.db`, the same file the accounts store uses).
- The constructor creates the four tables if they don't exist yet (safe to run on every start):
  - `tribes`: `id` (auto), `name` unique ignoring case, `greeting` (default empty), `house_map` (default `0`), `created` (Unix time).
  - `tribe_ranks`: `id` (auto), owning `tribe`, `position`, `name`, `rights` (default `0`).
  - `tribe_members`: `name` is the **primary key**, so one player can be in at most one tribe (enforced by the database), compared case-insensitively; plus `tribe`, `rank` (a `tribe_ranks.id`) and `joined` time.
  - `tribe_history`: `id` (auto, also gives the order), `tribe`, `time`, `kind`, `payload` (JSON text).
- There are no `FOREIGN KEY` constraints; consistency is kept by the methods (for example `dissolve` deletes from every table).
- Strings split across lines are joined by Python before being sent to SQLite.

### Lines 146–154 — load one tribe with its ranks

```python
    @staticmethod
    def _load(conn: sqlite3.Connection, tribe_id: int) -> Optional[Tribe]:
        row = conn.execute('SELECT id, name, greeting, house_map FROM tribes WHERE id = ?', (tribe_id,)).fetchone()
        if not row:
            return None
        ranks = conn.execute(
            'SELECT id, position, name, rights FROM tribe_ranks WHERE tribe = ? ORDER BY position', (tribe_id,)
        ).fetchall()
        return Tribe(*row, ranks=tuple(Rank(*rank) for rank in ranks))
```

- A static method (no `self`) that works on an already open connection, so other methods can call it inside their own transaction.
- Reads the tribe row; returns `None` if the id doesn't exist.
- Reads its ranks sorted by position and builds `Rank` objects.
- `Tribe(*row, ranks=...)`: the four columns fill `id, name, greeting, house_map` positionally, `ranks` is passed by name.

### Lines 156–158 — get by id

```python
    def get(self, tribe_id: int) -> Optional[Tribe]:
        with transaction(self.path) as conn:
            return self._load(conn, tribe_id)
```

- Opens a transaction and loads the tribe, or `None`.

### Lines 160–163 — find by name

```python
    def find(self, name: str) -> Optional[Tribe]:
        with transaction(self.path) as conn:
            row = conn.execute('SELECT id FROM tribes WHERE name = ?', (name,)).fetchone()
            return self._load(conn, row[0]) if row else None
```

- Case-insensitive (the column is `NOCASE`). Returns the full `Tribe` or `None`. Used for tribe house rooms, whose name contains the tribe name.

### Lines 165–169 — membership of a player

```python
    def membership(self, name: str) -> Optional[Membership]:
        with transaction(self.path) as conn:
            row = conn.execute('SELECT tribe, rank FROM tribe_members WHERE name = ?', (base_name(name),)).fetchone()
            tribe = self._load(conn, row[0]) if row else None
        return Membership(tribe, tribe.rank(row[1])) if tribe else None
```

- Looks up the member row by base name (tag stripped).
- Loads the tribe inside the same transaction; outside it, returns `Membership(tribe, rank)` or `None` if the player is in no tribe (or, defensively, if the tribe row is gone).

### Lines 171–179 — member list

```python
    def members(self, tribe_id: int) -> List[Member]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                'SELECT accounts.rowid, accounts.name, roles, tag, gender, last_seen, rank'
                ' FROM tribe_members JOIN accounts ON accounts.name = tribe_members.name'
                ' WHERE tribe = ? ORDER BY accounts.name',
                (tribe_id,),
            ).fetchall()
        return [Member(row[0], tagged(row[1], json.loads(row[2]), row[3]), row[4], row[5], row[6]) for row in rows]
```

- Joins `tribe_members` with `accounts` on the name to get each member's account id (`rowid`), roles, tag, gender and last-seen time, sorted by name.
- Line 179: builds `Member` objects; the display name is rebuilt with `tagged(name, roles, tag)` (the `roles` column is JSON text).
- Because it is an inner join, a member whose account row disappeared is silently left out.

### Lines 181–183 — member count

```python
    def member_count(self, tribe_id: int) -> int:
        with transaction(self.path) as conn:
            return conn.execute('SELECT COUNT(*) FROM tribe_members WHERE tribe = ?', (tribe_id,)).fetchone()[0]
```

- `COUNT(*)` of members of the tribe; used for the 2000-member limit.

### Lines 185–204 — create a tribe

```python
    def create(self, name: str, chief: str) -> Tribe:
        now = int(time.time())
        with transaction(self.path) as conn:
            try:
                tribe_id = conn.execute('INSERT INTO tribes (name, created) VALUES (?, ?)', (name, now)).lastrowid
            except sqlite3.IntegrityError:
                raise TribeNameTaken(name) from None
            conn.executemany(
                'INSERT INTO tribe_ranks (tribe, position, name, rights) VALUES (?, ?, ?, ?)',
                [(tribe_id, position, rank, rights) for position, (rank, rights) in enumerate(DEFAULT_RANKS)],
            )
            top = len(DEFAULT_RANKS) - 1
            conn.execute(
                'INSERT INTO tribe_members (name, tribe, rank, joined) SELECT ?, ?, id, ? FROM tribe_ranks'
                ' WHERE tribe = ? AND position = ?',
                (base_name(chief), tribe_id, now, tribe_id, top),
            )
            tribe = self._load(conn, tribe_id)
        assert tribe
        return tribe
```

- Lines 189–191: inserts the tribe. If the unique name constraint fails, SQLite raises `IntegrityError`, re-raised as `TribeNameTaken`. `from None` hides the original SQLite traceback. Because this happens inside `transaction`, nothing is committed.
- Lines 192–195: inserts the eleven default ranks; `enumerate` gives each its position 0..10.
- Lines 196–201: makes the creator a member at the top rank. `INSERT ... SELECT` looks up the id of the rank at the top position in the same statement, so the code doesn't need a separate query.
- Line 202: reloads the complete tribe (with rank ids) before the transaction closes.
- Lines 203–204: `assert` documents that the tribe must exist here (it was just inserted) and narrows the type from `Optional[Tribe]` to `Tribe`.

### Lines 206–211 — add a member

```python
    def add_member(self, tribe: Tribe, name: str) -> None:
        with transaction(self.path) as conn:
            conn.execute(
                'INSERT INTO tribe_members (name, tribe, rank, joined) VALUES (?, ?, ?, ?)',
                (base_name(name), tribe.id, tribe.ranks[0].id, int(time.time())),
            )
```

- Inserts the player at the lowest rank (`tribe.ranks[0]`, the new member rank) with the current time.
- If the player is already in a tribe, the primary key makes this raise `IntegrityError`; `requests.answer_invite` checks membership before calling it.

### Lines 213–215 — remove a member

```python
    def remove_member(self, name: str) -> None:
        with transaction(self.path) as conn:
            conn.execute('DELETE FROM tribe_members WHERE name = ?', (base_name(name),))
```

- Deletes the player's member row (whatever tribe). Used for leave and kick.

### Lines 217–219 — change a member's rank

```python
    def set_rank(self, name: str, rank: Rank) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_members SET rank = ? WHERE name = ?', (rank.id, base_name(name)))
```

- Stores the new rank id for the player.

### Lines 221–227 — greeting and house map

```python
    def set_greeting(self, tribe: Tribe, greeting: str) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribes SET greeting = ? WHERE id = ?', (greeting, tribe.id))

    def set_house_map(self, tribe: Tribe, code: int) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribes SET house_map = ? WHERE id = ?', (code, tribe.id))
```

- Update one column of the tribe row. Validation (length, map exists) is done by the caller.

### Lines 229–235 — add a rank

```python
    def add_rank(self, tribe: Tribe, name: str) -> None:
        """New ranks go right above the new members."""
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE tribe_ranks SET position = position + 1 WHERE tribe = ? AND position >= 1', (tribe.id,)
            )
            conn.execute('INSERT INTO tribe_ranks (tribe, position, name) VALUES (?, 1, ?)', (tribe.id, name))
```

- The docstring states the rule: a new rank is inserted at position 1, just above "new member".
- Line 233: every rank at position 1 or higher moves up by one to make room.
- Line 235: inserts the new rank at position 1 with no rights (column default `0`).

### Lines 237–248 — delete a rank

```python
    def delete_rank(self, tribe: Tribe, rank: Rank) -> List[str]:
        """Members of the deleted rank go down to the rank below; returns their names."""
        below = tribe.ranks[rank.position - 1]
        with transaction(self.path) as conn:
            demoted = [row[0] for row in conn.execute('SELECT name FROM tribe_members WHERE rank = ?', (rank.id,))]
            conn.execute('UPDATE tribe_members SET rank = ? WHERE rank = ?', (below.id, rank.id))
            conn.execute('DELETE FROM tribe_ranks WHERE id = ?', (rank.id,))
            conn.execute(
                'UPDATE tribe_ranks SET position = position - 1 WHERE tribe = ? AND position > ?',
                (tribe.id, rank.position),
            )
        return demoted
```

- Line 239: the rank directly below (by position). This assumes positions are contiguous (0..n-1) so `ranks[position - 1]` is the one below; every method here keeps them contiguous. Callers never delete position 0.
- Line 241: remembers who held the deleted rank (returned so the caller can tell them their new rank).
- Line 242: moves them down to the rank below.
- Line 243: deletes the rank.
- Lines 244–247: closes the gap by moving every higher rank down one position.
- All four statements run in one transaction, so a failure leaves nothing half done.

### Lines 250–252 — rename a rank

```python
    def rename_rank(self, rank: Rank, name: str) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_ranks SET name = ? WHERE id = ?', (name, rank.id))
```

- Updates the name by rank id.

### Lines 254–256 — set a rank's rights

```python
    def set_rights(self, rank: Rank, rights: int) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_ranks SET rights = ? WHERE id = ?', (rights, rank.id))
```

- Stores the new bit mask.

### Lines 258–261 — swap two ranks

```python
    def swap_ranks(self, first: Rank, second: Rank) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_ranks SET position = ? WHERE id = ?', (second.position, first.id))
            conn.execute('UPDATE tribe_ranks SET position = ? WHERE id = ?', (first.position, second.id))
```

- Exchanges the `position` values of two ranks in one transaction. There is no unique constraint on `(tribe, position)`, so the temporary duplicate after the first update is allowed.

### Lines 263–267 — dissolve a tribe

```python
    def dissolve(self, tribe: Tribe) -> None:
        with transaction(self.path) as conn:
            for table in ('tribe_members', 'tribe_ranks', 'tribe_history'):
                conn.execute(f'DELETE FROM {table} WHERE tribe = ?', (tribe.id,))
            conn.execute('DELETE FROM tribes WHERE id = ?', (tribe.id,))
```

- Deletes all members, ranks and history of the tribe, then the tribe row itself.
- The table names in the f-string come from a fixed tuple in the code, never from user input, so this is not an SQL injection risk.

### Lines 269–277 — log a history entry

```python
    def log(self, tribe: Tribe, kind: int, **payload: object) -> None:
        text = json.dumps(
            {key: str(value) for key, value in payload.items()}, separators=(',', ':'), ensure_ascii=False
        )
        with transaction(self.path) as conn:
            conn.execute(
                'INSERT INTO tribe_history (tribe, time, kind, payload) VALUES (?, ?, ?, ?)',
                (tribe.id, int(time.time()), kind, text),
            )
```

- `**payload` collects keyword arguments into a dict (`auteur='Bob#0001', tribu='Cheesers'`).
- Every value is converted to `str` (map codes become text), and the dict is encoded as compact JSON (`separators=(',', ':')` removes spaces; `ensure_ascii=False` keeps accented letters as-is instead of `\u00e9` escapes). Example stored payload: `{"auteur":"Chief#1234","tribu":"Cheesers"}`.
- Inserts the row with the current time. Keys keep the order they were passed in.

### Lines 279–287 — read history page

```python
    def history(self, tribe: Tribe, start: int, count: int) -> Tuple[List[HistoryEntry], int]:
        """Newest first."""
        with transaction(self.path) as conn:
            total = conn.execute('SELECT COUNT(*) FROM tribe_history WHERE tribe = ?', (tribe.id,)).fetchone()[0]
            rows = conn.execute(
                'SELECT time, kind, payload FROM tribe_history WHERE tribe = ? ORDER BY id DESC LIMIT ? OFFSET ?',
                (tribe.id, max(0, count), max(0, start)),
            ).fetchall()
        return [HistoryEntry(*row) for row in rows], total
```

- "Newest first": rows are ordered by `id DESC` (insertion order, reversed).
- Returns one page (`LIMIT count OFFSET start`) plus the total number of entries, so the client can paginate.
- `max(0, ...)` clamps negative values sent by the client. This matters: in SQLite a negative `LIMIT` means "no limit", so without the clamp a client could ask for the whole log.

## How it behaves at runtime

A player creates the tribe "Cheesers", invites a friend, then the chief promotes them:

1. `create('Cheesers', 'Chief#1234')`: one transaction inserts `tribes(1, 'Cheesers')`, eleven `tribe_ranks` rows (positions 0–10), and `tribe_members('Chief', tribe 1, rank = id of position 10)`.
2. `log(tribe, History.CREATED, auteur='Chief#1234', tribu='Cheesers')` appends a history row.
3. `add_member(tribe, 'Mouse#5678')` inserts `('Mouse', 1, id of position 0)`.
4. `set_rank('Mouse#5678', tribe.ranks[5])` makes Mouse a Recruiter.
5. `membership('Mouse')` now returns `Membership(Tribe(...), Rank(position=5, name='${trad#TG_4}', rights=32))`, and `rank.has(Right.INVITE)` is `True`.

```mermaid
sequenceDiagram
    participant R as tribes/requests.py
    participant S as Tribes (store.py)
    participant DB as accounts.db
    R->>S: create("Cheesers", "Chief#1234")
    S->>DB: BEGIN; INSERT tribes; INSERT 11 ranks; INSERT member; SELECT tribe; COMMIT
    S-->>R: Tribe(id=1, ranks=(...11...))
    R->>S: log(tribe, CREATED, auteur=..., tribu=...)
    S->>DB: INSERT tribe_history
```

## Gotchas

- `Right` values are **bit numbers**. Use `1 << right` or `rights_mask(...)` to get the mask; comparing `rights & Right.INVITE` directly is a bug.
- `Rank.has()` returns `True` for chiefs whatever the right. To ask "is this exactly the chief bit", use `is_chief`.
- Loaded `Tribe` objects are snapshots. After a write (rank change, rename...) reload with `get()` / `membership()`; the old object still shows the old data.
- Every method opens and closes its own SQLite connection. A sequence like "check then write" in `requests.py` is therefore not atomic; it is safe only because the server runs all game logic on one asyncio thread.
- Positions must stay contiguous from 0; `delete_rank` and `Tribe.top` rely on it.
- A player can only be in one tribe: inserting a second member row raises `sqlite3.IntegrityError` rather than returning an error code.
- `FORUM` and `History.DISSOLVED` exist for client compatibility but nothing uses them.
