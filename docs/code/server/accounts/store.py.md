# server/accounts/store.py

**What this file does.** It is the account database layer. The `Accounts` class owns the `accounts`, `sanctions`,
`friends` and `ignores` tables in the SQLite file `server/accounts.db`. It creates and upgrades those tables at
startup, creates accounts with safely stretched passwords, checks logins, and offers one small method per thing
the game needs to read or save: stats, XP, shop wallet and wardrobe, skills, consumables, titles, roles, bans and
mutes, friend/ignore lists, marriage, last-seen time and playtime. Each method opens its own short transaction, so
callers never deal with SQL.

## Where it fits

| Who | Uses |
|---|---|
| `server/app.py` | `DEFAULT_PATH` (default of `--db`); creates `Accounts(args.db)` and passes it to `World` |
| `server/game/world.py` | holds the `Accounts` object as `world.accounts`; every handler reaches it as `player.world.accounts` |
| `server/accounts/login.py` | `authenticate`, `create`, `get`, `soulmate`, `active_sanction`; catches `NameTaken`, `EmailTaken` |
| `server/progression/rewards.py`, `server/progression/handlers.py` | `add_stats`, `add_mode_stats`, `get`, `set_title`, `save_skills`, `soulmate`; `Account` type |
| `server/game/player.py` | `save_inventory`, `add_playtime` |
| `server/game/gameplay.py`, `server/social/tribulle.py` | `active_sanction(name, 'mute')` |
| `server/commands/moderation.py` | `add_sanction`, `revoke_sanction`, `sanctions`; `Sanction` type |
| `server/commands/admin.py` | `set_roles`, `add_shop_currency` |
| `server/social/friends.py` | `contacts`, `contact_info`, `followers`, `set_gender`, `marry`, `divorce`; `ContactInfo` type |
| `server/social/handlers.py` | `set_last_seen` |
| `server/consumables/items.py`, `server/consumables/handlers.py` | `save_timed`, `save_consumables`, `add_reward` |
| `tools/set_role.py` | `DEFAULT_PATH`, `Accounts.set_roles` (CLI to grant staff roles) |
| `tools/extract_maps.py`, `tools/gen_codes.py`, `tools/maps_sync.py` | `DEFAULT_PATH` only (they open the same file) |
| `tests/test_accounts.py` (+ most server tests) | direct unit tests of this class |

Depends on: `server/__init__.py` (`PACKAGE_DIR`), `server/accounts/nicknames.py` (`base_name`, `random_tag`,
`tagged`), `server/db.py` (`transaction`), `server/progression/rules.py` (`STAT_COLUMNS`),
`server/shop/inventory.py` (starting balances).

```mermaid
flowchart LR
    login[accounts/login.py] --> S[(Accounts)]
    prog[progression/*] --> S
    social[social/friends.py] --> S
    mod[commands/moderation.py] --> S
    player[game/player.py] --> S
    S --> db[db.py transaction]
    db --> file[(server/accounts.db)]
    S --> nick[accounts/nicknames.py]
    S --> rules[progression/rules.py STAT_COLUMNS]
```

## Key ideas

| Term | Meaning |
|---|---|
| **SQLite** | A database stored in one file, built into Python (`sqlite3`). No server process. |
| **Transaction / context manager** | `with transaction(path) as conn:` (from `server/db.py`) opens a connection, commits if the block ends normally, rolls back if it raises, and always closes. A *context manager* is any object usable in `with` that runs setup and cleanup code. |
| **`COLLATE NOCASE`** | Column comparison ignores ASCII case, so `bob` finds `Bob`, and the UNIQUE/PRIMARY KEY treats them as the same. |
| **Migration** | Code that upgrades an existing database to the current schema (here: create missing tables, add missing columns). |
| **`PRAGMA table_info(t)`** | SQLite command listing the columns of table `t` (column name is field 1 of each row). |
| **dataclass** | `@dataclass` generates `__init__`, `__repr__` and `__eq__` from the annotated fields. `frozen=True` makes instances read-only. `field(default_factory=dict)` gives each instance its own new dict. |
| **Salt** | Random bytes stored next to a password hash so equal passwords hash differently. |
| **PBKDF2** | "Password-Based Key Derivation Function 2": repeats HMAC-SHA256 many times (here 600 000) to make guessing passwords slow. |
| **`hmac.compare_digest`** | Compares two byte strings in constant time, so an attacker cannot learn how many leading bytes matched. |
| **Tag** | The `#1234` after a name. Stored as an int; staff roles display a reserved tag instead (`tagged()` in `nicknames.py`). `base_name()` strips a trailing `#dddd`. |
| **Sanction** | A ban or mute row: kind, end time (`until`, `None` = permanent), reason, author, revocation info. |
| **JSON columns** | Several columns hold JSON text (items, skills, roles, consumables...). SQLite stores them as strings; this file encodes/decodes with `json`. JSON object keys are always strings, hence the `int(...)` conversions. |

## Walkthrough

### Line 1 — module docstring

```python
"""Registered accounts in SQLite: credentials, stats, progression and the saved inventory."""
```

- Summary: registered accounts and everything saved about them.

### Lines 3–12 — standard library imports

```python
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
```

- `hashlib` (PBKDF2), `hmac` (constant-time compare), `json` (JSON columns), `os` (paths, random salt), `sqlite3` (types), `time` (timestamps).
- `dataclass`, `field` for the record classes; typing helpers for hints.

### Lines 14–18 — project imports

```python
from server import PACKAGE_DIR
from server.accounts.nicknames import base_name, random_tag, tagged
from server.db import transaction
from server.progression.rules import STAT_COLUMNS
from server.shop.inventory import STARTING_CHEESE, STARTING_CONSUMABLES, STARTING_FRAISE
```

- `PACKAGE_DIR`: the `server/` directory, to place the database file there.
- `base_name`, `random_tag`, `tagged`: name/tag helpers.
- `transaction`: the commit/rollback/close context manager from `server/db.py`.
- `STAT_COLUMNS`: the bootcamp + mode stat column names.
- Starting shop cheese/strawberries (both 0) and starting consumables (`{0: 10}` = 10 fireworks).

### Lines 20–23 — path and hashing cost

```python
DEFAULT_PATH = os.path.join(PACKAGE_DIR, 'accounts.db')
# OWASP 2023 for PBKDF2-HMAC-SHA256; older hashes are upgraded at their next login
PBKDF2_ROUNDS = 600_000
LEGACY_PBKDF2_ROUNDS = 200_000
```

- `DEFAULT_PATH`: `server/accounts.db`. All stores in the project share this file.
- `PBKDF2_ROUNDS = 600_000`: current cost (OWASP 2023 recommendation for PBKDF2-HMAC-SHA256). The `_` is just a digit separator.
- `LEGACY_PBKDF2_ROUNDS = 200_000`: cost used by older databases; such hashes are re-hashed at the next successful login.

### Line 24 — `LISTS`

```python
LISTS = ('friends', 'ignores')
```

- The two contact tables: `friends` and `ignores` (blacklist). Same schema.

### Lines 25–46 — `ADDED_COLUMNS`

```python
ADDED_COLUMNS = {
    'cheese': 0,
    'firsts': 0,
    'shop_cheese': STARTING_CHEESE,
    'shop_fraise': STARTING_FRAISE,
    'shop_items': "'{}'",
    'xp': 0,
    'title': 0,
    'skills': "'{}'",
    'gender': 0,
    'roles': "'[]'",
    'playtime': 0,
    'last_seen': 0,
    'tag': 0,
    'pbkdf2_rounds': LEGACY_PBKDF2_ROUNDS,
    'soulmate': "''",
    'consumables': '\'{"0": 10}\'',
    'quickbar': "'[]'",
    'timed': "'{}'",
    'rewards': "'{}'",
    **{column: 0 for column in STAT_COLUMNS},
}
```

- Columns added to `accounts` after its first version, with the SQL **default literal** used when adding them to an existing database. Values are pasted into SQL, so text defaults include their own quotes (`"'{}'"` becomes `'{}'` in SQL).

| Column | Default | Holds |
|---|---|---|
| `cheese`, `firsts`, `xp` | 0 | lifetime progression totals |
| `shop_cheese`, `shop_fraise` | starting balances | spendable wallet (fraise = strawberries) |
| `shop_items` | `{}` | JSON wardrobe: fur, worn look, badges, banner... |
| `title` | 0 | chosen title id |
| `skills` | `{}` | JSON `{skill_id: level}` |
| `gender` | 0 | gender the player picked (saved by `social/friends.py`) |
| `roles` | `[]` | JSON list of staff role ints |
| `playtime` | 0 | seconds played |
| `last_seen` | 0 | Unix time of last logout |
| `tag` | 0 | the `#dddd` number (0 = not assigned yet) |
| `pbkdf2_rounds` | 200 000 | cost the stored hash was made with |
| `soulmate` | `''` | married partner name |
| `consumables` | `{"0": 10}` | JSON `{item_id: count}` |
| `quickbar` | `[]` | JSON list of consumable ids |
| `timed` | `{}` | JSON of time-limited items |
| `rewards` | `{}` | JSON `{"titles": [...], "badges": [...]}` from reward items |
| every `STAT_COLUMNS` name | 0 | bootcamp and mode counters |

- Line 45: `**{...}` unpacks a dict comprehension into this dict, adding one entry per stat column.

### Lines 47–48 — sanction columns and hour length

```python
SANCTION_COLUMNS = 'kind, until, reason, author, created, revoked, revoked_by, revoked_at, offline'
SECONDS_PER_HOUR = 3600
```

- `SANCTION_COLUMNS`: the column list used in `SELECT`s; its order matches the `Sanction` dataclass fields so `Sanction(*row)` works.
- `SECONDS_PER_HOUR = 3600`: sanctions are given in hours.

### Lines 51–56 — exceptions

```python
class NameTaken(Exception):
    pass


class EmailTaken(Exception):
    pass
```

- `NameTaken` and `EmailTaken` are raised by `create`; `login.py` turns them into the right login result code.

### Lines 59–72 — `Sanction` dataclass

```python
@dataclass(frozen=True)
class Sanction:
    kind: str
    until: Optional[int]
    reason: str
    author: str
    created: int
    revoked: bool
    revoked_by: str = ''
    revoked_at: Optional[int] = None
    offline: bool = False

    def seconds_left(self) -> Optional[int]:
        return None if self.until is None else max(0, self.until - int(time.time()))
```

- Read-only record of one ban/mute row. Field order = `SANCTION_COLUMNS` order.
- `kind`: `'ban'` or `'mute'` (strings used by callers).
- `until`: Unix end time, or `None` for permanent.
- `revoked` / `revoked_by` / `revoked_at`: set when a staff member lifts it or a new sanction of the same kind replaces it. SQLite returns `0/1` for booleans; the dataclass does not convert them.
- `offline`: the target was not connected when sanctioned.
- `seconds_left()`: `None` for permanent, otherwise seconds until `until`, never negative.

### Lines 75–99 — `Account` dataclass

```python
@dataclass(frozen=True)
class Account:
    name: str
    created: int
    cheese: int
    firsts: int
    xp: int
    title: int
    shop_cheese: int
    shop_fraise: int
    items: dict
    skills: Dict[int, int]
    gender: int
    roles: List[int]
    playtime: int
    tag: int = 0
    stats: Dict[str, int] = field(default_factory=dict)
    consumables: Dict[int, int] = field(default_factory=dict)
    quickbar: List[int] = field(default_factory=list)
    timed: dict = field(default_factory=dict)
    rewards: dict = field(default_factory=dict)

    @property
    def full_name(self) -> str:
        return tagged(self.name, self.roles, self.tag)
```

- Read-only snapshot of one account row, built by `get()`. Fields without defaults come first (Python requires that).
- `items`, `skills`, `roles`, `consumables`, `quickbar`, `timed`, `rewards` are already decoded from JSON; `stats` maps each stat column to its value.
- `full_name`: the display name with tag, e.g. `Bob#0042`, or the staff tag for staff roles.
- Frozen means you cannot assign fields, but the dicts inside are still mutable; `login.py` hands them to the live `Player`.

### Lines 102–107 — `ContactInfo` dataclass

```python
@dataclass
class ContactInfo:
    id: int
    name: str
    gender: int
    last_seen: int
```

- Small record used by the friend list: numeric id (the SQLite `rowid`), tagged name, gender, last seen time.

### Lines 110–112 — `stretch`

```python
def stretch(client_hash: str, salt: bytes, rounds: Optional[int] = None) -> bytes:
    """The client sends a salted SHA-256 (PasswordHasher), which is password-equivalent: never store it as is."""
    return hashlib.pbkdf2_hmac('sha256', client_hash.encode(), salt, rounds or PBKDF2_ROUNDS)
```

- Turns the client hash into the stored hash: PBKDF2-HMAC-SHA256 with the per-account salt and the given rounds (default 600 000).
- The docstring explains why: the client already sends a salted SHA-256, but anyone holding that value could log in with it, so storing it directly would be like storing the password.

### Lines 115–119 — `Accounts.__init__`

```python
class Accounts:
    def __init__(self, path: str = DEFAULT_PATH):
        self.path = path
        with transaction(self.path) as conn:
            self._migrate(conn)
```

- Keeps only the file path (no connection is held open). Runs the migration once in a transaction at startup.

### Lines 121–132 — `_migrate`: accounts table

```python
    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        conn.execute(
            'CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
            ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB, created INTEGER)'
        )
        columns = {row[1] for row in conn.execute('PRAGMA table_info(accounts)')}
        if 'created' not in columns:
            conn.execute('ALTER TABLE accounts ADD COLUMN created INTEGER')
            conn.execute("UPDATE accounts SET created = strftime('%s', 'now')")
        for column in ADDED_COLUMNS.keys() - columns:
            conn.execute(f'ALTER TABLE accounts ADD COLUMN {column} NOT NULL DEFAULT {ADDED_COLUMNS[column]}')
```

- Lines 123–126: create the original table if missing: name (primary key, case-insensitive), email (unique, case-insensitive, may be NULL), salt, password hash, creation time.
- Line 127: the set of columns that exist now.
- Lines 128–130: very old databases lacked `created`; add it and set it to "now" for everyone.
- Lines 131–132: add every missing column from `ADDED_COLUMNS` (dict keys minus existing columns) as `NOT NULL DEFAULT <literal>`. Existing rows get the default.

### Lines 133–144 — `_migrate`: sanctions table

```python
        conn.execute(
            'CREATE TABLE IF NOT EXISTS sanctions (id INTEGER PRIMARY KEY, name TEXT COLLATE NOCASE,'
            ' kind TEXT, until INTEGER, reason TEXT, author TEXT, created INTEGER, revoked INTEGER DEFAULT 0)'
        )
        sanction_columns = {row[1] for row in conn.execute('PRAGMA table_info(sanctions)')}
        for column, definition in (
            ('revoked_by', "TEXT NOT NULL DEFAULT ''"),
            ('revoked_at', 'INTEGER'),
            ('offline', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if column not in sanction_columns:
                conn.execute(f'ALTER TABLE sanctions ADD COLUMN {column} {definition}')
```

- Create the sanctions table if missing, then add the three newer columns (`revoked_by`, `revoked_at`, `offline`) when absent.

### Lines 145–146 — `_migrate`: assign tags

```python
        for (name,) in conn.execute('SELECT name FROM accounts WHERE tag = 0').fetchall():
            conn.execute('UPDATE accounts SET tag = ? WHERE name = ?', (random_tag(), name))
```

- Accounts created before tags existed have `tag = 0`; each gets a random free-form tag (1–9999, never a reserved staff tag). `fetchall()` first, so the rows are read before updating.

### Lines 147–151 — `_migrate`: contact tables

```python
        for table in LISTS:
            conn.execute(
                f'CREATE TABLE IF NOT EXISTS {table} (owner TEXT COLLATE NOCASE, name TEXT COLLATE NOCASE,'
                ' PRIMARY KEY (owner, name))'
            )
```

- Create `friends` and `ignores`: one row per `(owner, name)` pair, both case-insensitive, the pair is the primary key (no duplicates).

### Lines 153–160 — `create`: checks

```python
    def create(self, name: str, email: str, client_hash: str) -> None:
        name = base_name(name)
        salt = os.urandom(16)
        with transaction(self.path) as conn:
            if conn.execute('SELECT 1 FROM accounts WHERE name = ?', (name,)).fetchone():
                raise NameTaken(name)
            if email and conn.execute('SELECT 1 FROM accounts WHERE email = ?', (email,)).fetchone():
                raise EmailTaken(email)
```

- Line 154: drop any `#tag` the client sent.
- Line 155: 16 random bytes of salt from the OS.
- Lines 157–160: refuse a taken name or a taken email (case-insensitive thanks to `NOCASE`). An empty email skips the email check.

### Lines 161–177 — `create`: insert

```python
            # explicit: older databases keep the previous starting balances as column defaults
            conn.execute(
                'INSERT INTO accounts (name, email, salt, password, created, shop_cheese, shop_fraise, tag,'
                ' pbkdf2_rounds, consumables) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    name,
                    email or None,
                    salt,
                    stretch(client_hash, salt),
                    int(time.time()),
                    STARTING_CHEESE,
                    STARTING_FRAISE,
                    random_tag(),
                    PBKDF2_ROUNDS,
                    json.dumps(STARTING_CONSUMABLES),
                ),
            )
```

- Inserts the row with explicit starting balances, a random tag, the current round count and the starting consumables. The comment explains why they are explicit: an old database may have different *column defaults* from when the column was added.
- `email or None` stores NULL for no email, so many accounts can have "no email" despite the UNIQUE constraint (NULLs never collide).
- The hash is computed inside the transaction; that is the ~0.25 s part, which `login.py` runs in a worker thread.

### Lines 179–188 — `authenticate`: find the row

```python
    def authenticate(self, login: str, client_hash: str) -> Optional[str]:
        """Account name when `login` (name or email) and the password match."""
        login = base_name(login)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT name, salt, password, pbkdf2_rounds FROM accounts WHERE name = ? OR email = ?', (login, login)
            ).fetchone()
        if not row:
            stretch(client_hash, b'\0' * 16)  # same cost as a real check, so timing doesn't reveal unknown names
            return None
```

- Accepts a name or an email (`WHERE name = ? OR email = ?`). The tag is stripped first.
- Line 187: unknown login still runs a full PBKDF2 with a dummy salt, so the response time is the same and an attacker cannot tell "no such account" from "wrong password".

### Lines 189–191 — `authenticate`: compare

```python
        name, salt, stored, rounds = row
        if not hmac.compare_digest(stretch(client_hash, salt, rounds), stored):
            return None
```

- Re-stretches with the row's salt and its stored round count, then compares in constant time.

### Lines 192–198 — `authenticate`: upgrade old hashes

```python
        if rounds < PBKDF2_ROUNDS:
            with transaction(self.path) as conn:
                conn.execute(
                    'UPDATE accounts SET password = ?, pbkdf2_rounds = ? WHERE name = ?',
                    (stretch(client_hash, salt), PBKDF2_ROUNDS, name),
                )
        return name
```

- On success with an old (200 000-round) hash, re-hash at 600 000 rounds and save. Possible only now, because only now the server has the client hash.
- Returns the stored name, in its stored capitalisation.

### Lines 200–209 — `get`: query

```python
    def get(self, name: str) -> Optional[Account]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT name, created, cheese, firsts, xp, title, shop_cheese, shop_fraise, shop_items,'
                ' skills, gender, roles, playtime, tag, consumables, quickbar, timed, rewards, '
                + ', '.join(STAT_COLUMNS)
                + ' FROM accounts WHERE name = ?',
                (name,),
            ).fetchone()
```

- One `SELECT` of every field the game needs, plus all stat columns appended from `STAT_COLUMNS`.

### Lines 210–232 — `get`: unpack

```python
        if not row:
            return None
        (
            name,
            created,
            cheese,
            firsts,
            xp,
            title,
            shop_cheese,
            shop_fraise,
            items,
            skills,
            gender,
            roles,
            playtime,
            tag,
            consumables,
            quickbar,
            timed,
            rewards,
            *stats,
        ) = row
```

- No row -> `None`.
- Otherwise tuple-unpack the row; `*stats` collects all trailing stat values into a list.

### Lines 233–253 — `get`: build `Account`

```python
        return Account(
            name,
            created,
            cheese,
            firsts,
            xp,
            title,
            shop_cheese,
            shop_fraise,
            items=json.loads(items),
            skills={int(skill_id): level for skill_id, level in json.loads(skills).items()},
            gender=gender,
            roles=json.loads(roles),
            playtime=playtime,
            tag=tag,
            consumables={int(item_id): count for item_id, count in json.loads(consumables).items()},
            quickbar=json.loads(quickbar),
            timed=json.loads(timed),
            rewards=json.loads(rewards),
            stats=dict(zip(STAT_COLUMNS, stats)),
        )
```

- Decode JSON columns. `skills` and `consumables` keys are converted back to `int` because JSON keys are strings.
- `stats=dict(zip(STAT_COLUMNS, stats))` pairs each column name with its value.

### Lines 255–263 — `add_stats`

```python
    def add_stats(self, name: str, cheese: int, firsts: int, xp: int) -> Tuple[int, int, int]:
        """Adds to the totals and returns the new (cheese, firsts, xp)."""
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE accounts SET cheese = cheese + ?, firsts = firsts + ?, xp = xp + ? WHERE name = ?',
                (cheese, firsts, xp, name),
            )
            return conn.execute('SELECT cheese, firsts, xp FROM accounts WHERE name = ?', (name,)).fetchone()
```

- Adds to the lifetime cheese, firsts and XP in one `UPDATE` (the database does the addition, so concurrent updates cannot lose increments) and returns the new `(cheese, firsts, xp)` tuple from the same transaction.
- Returns `None` if the account does not exist.

### Lines 265–281 — `add_mode_stats`

```python
    def add_mode_stats(self, name: str, deltas: Dict[str, int]) -> Dict[str, int]:
        name = base_name(name)
        unknown = deltas.keys() - set(STAT_COLUMNS)
        if unknown:
            raise ValueError(f'unknown stats {sorted(unknown)}')
        with transaction(self.path) as conn:
            if deltas:
                conn.execute(
                    'UPDATE accounts SET '
                    + ', '.join(f'{column} = {column} + ?' for column in deltas)
                    + ' WHERE name = ?',
                    (*deltas.values(), name),
                )
            row = conn.execute(
                'SELECT ' + ', '.join(STAT_COLUMNS) + ' FROM accounts WHERE name = ?', (name,)
            ).fetchone()
        return dict(zip(STAT_COLUMNS, row)) if row else {}
```

- Lines 267–269: refuse unknown column names. This check matters: column names are pasted into the SQL text below (they cannot be `?` parameters), so only known names may reach it.
- Lines 271–277: build `UPDATE accounts SET a = a + ?, b = b + ? WHERE name = ?` for the given deltas.
- Lines 278–281: return every stat column after the update, or `{}` for a missing account.

### Lines 283–289 — `save_inventory`

```python
    def save_inventory(self, name: str, cheese: int, strawberries: int, items: dict) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE accounts SET shop_cheese = ?, shop_fraise = ?, shop_items = ? WHERE name = ?',
                (cheese, strawberries, json.dumps(items), name),
            )
```

- Overwrites the wallet (cheese, strawberries) and the JSON wardrobe. Called by `Player.save_inventory` after shop packets.

### Lines 291–296 — `add_shop_currency`

```python
    def add_shop_currency(self, name: str, cheese: bool, amount: int) -> int:
        name = base_name(name)
        column = 'shop_cheese' if cheese else 'shop_fraise'
        with transaction(self.path) as conn:
            conn.execute(f'UPDATE accounts SET {column} = MAX(0, {column} + ?) WHERE name = ?', (amount, name))
            return conn.execute(f'SELECT {column} FROM accounts WHERE name = ?', (name,)).fetchone()[0]
```

- Adds (or subtracts) cheese or strawberries, never going below 0 (`MAX(0, ...)` in SQL), and returns the new balance. Used by the admin give-currency command when the target is offline (online targets are changed through their live inventory).
- The column name comes from a fixed choice of two strings, so the f-string is safe.
- Missing account -> `fetchone()` is `None` and `[0]` raises `TypeError`; the admin command looks the account up first.

### Lines 298–301 — `save_skills`

```python
    def save_skills(self, name: str, skills: Dict[int, int]) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET skills = ? WHERE name = ?', (json.dumps(skills), name))
```

- Overwrites the skills JSON.

### Lines 303–313 — `save_consumables`

```python
    def save_consumables(self, name: str, consumables: Dict[int, int], quickbar: List[int]) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE accounts SET consumables = ?, quickbar = ? WHERE name = ?',
                (
                    json.dumps({str(item_id): count for item_id, count in sorted(consumables.items())}),
                    json.dumps(quickbar),
                    name,
                ),
            )
```

- Saves consumables as JSON with string keys sorted by item id (stable output), and the quickbar list.

### Lines 315–318 — `save_timed`

```python
    def save_timed(self, name: str, timed: dict) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET timed = ? WHERE name = ?', (json.dumps(timed), name))
```

- Overwrites the timed-items JSON.

### Lines 320–327 — `add_reward`

```python
    def add_reward(self, name: str, kind: str, value: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute('SELECT rewards FROM accounts WHERE name = ?', (name,)).fetchone()
            if row:
                rewards = json.loads(row[0])
                rewards[kind] = sorted(set(rewards.get(kind, [])) | {value})
                conn.execute('UPDATE accounts SET rewards = ? WHERE name = ?', (json.dumps(rewards), name))
```

- Reads the rewards JSON, adds `value` to the list under `kind` (`'titles'` or `'badges'`) as a sorted, de-duplicated list, and writes it back, all in one transaction. Missing account: nothing happens.

### Lines 329–337 — `set_title`, `set_gender`

```python
    def set_title(self, name: str, title: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET title = ? WHERE name = ?', (title, name))

    def set_gender(self, name: str, gender: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET gender = ? WHERE name = ?', (gender, name))
```

- Single-column updates.

### Lines 339–347 — `set_roles`

```python
    def set_roles(self, name: str, roles: List[int]) -> bool:
        name = base_name(name)
        with transaction(self.path) as conn:
            return (
                conn.execute(
                    'UPDATE accounts SET roles = ? WHERE name = ?', (json.dumps(sorted(set(roles))), name)
                ).rowcount
                == 1
            )
```

- Saves roles as a sorted, de-duplicated JSON list. Returns `True` if exactly one row was updated, i.e. the account exists. `tools/set_role.py` uses the return value to report unknown accounts.

### Lines 349–360 — `add_sanction`

```python
    def add_sanction(
        self, name: str, kind: str, hours: Optional[int], reason: str, author: str, offline: bool = False
    ) -> None:
        name = base_name(name)
        now = int(time.time())
        with transaction(self.path) as conn:
            self._revoke(conn, name, kind, author, now)
            conn.execute(
                'INSERT INTO sanctions (name, kind, until, reason, author, created, offline)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                (name, kind, None if hours is None else now + hours * SECONDS_PER_HOUR, reason, author, now, offline),
            )
```

- Line 355: first revoke any active sanction of the same kind (so a new ban replaces the old one, and the history shows who replaced it).
- Lines 356–360: insert the new row. `hours=None` -> `until` NULL = permanent; otherwise now + hours × 3600.

### Lines 362–371 — `_revoke`

```python
    @staticmethod
    def _revoke(conn: sqlite3.Connection, name: str, kind: str, author: str, now: int) -> bool:
        return (
            conn.execute(
                'UPDATE sanctions SET revoked = 1, revoked_by = ?, revoked_at = ? WHERE name = ?'
                ' AND kind = ? AND revoked = 0 AND (until IS NULL OR until > ?)',
                (author, now, name, kind, now),
            ).rowcount
            > 0
        )
```

- Marks every *active* sanction of that kind (not revoked, and permanent or not yet expired) as revoked by `author` at `now`. Returns `True` if at least one was revoked.
- Takes an open connection so it can run inside another method's transaction.

### Lines 373–381 — `active_sanction`

```python
    def active_sanction(self, name: str, kind: str) -> Optional[Sanction]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                f'SELECT {SANCTION_COLUMNS} FROM sanctions WHERE name = ?'
                ' AND kind = ? AND revoked = 0 AND (until IS NULL OR until > ?) ORDER BY id DESC',
                (name, kind, int(time.time())),
            ).fetchone()
        return Sanction(*row) if row else None
```

- Newest active sanction of that kind, or `None`. Used at login (`'ban'`) and before chat (`'mute'`).
- Expiry needs no cleanup job: an expired row simply stops matching `until > now`.

### Lines 383–386 — `revoke_sanction`

```python
    def revoke_sanction(self, name: str, kind: str, author: str = '') -> bool:
        name = base_name(name)
        with transaction(self.path) as conn:
            return self._revoke(conn, name, kind, author, int(time.time()))
```

- Public wrapper around `_revoke` for the unban/unmute commands; returns whether anything was lifted.

### Lines 388–394 — `sanctions`

```python
    def sanctions(self, name: str) -> List[Sanction]:
        name = base_name(name)
        with transaction(self.path) as conn:
            rows = conn.execute(
                f'SELECT {SANCTION_COLUMNS} FROM sanctions WHERE name = ? ORDER BY id DESC', (name,)
            ).fetchall()
        return [Sanction(*row) for row in rows]
```

- Full history for an account, newest first, for the moderation history command.

### Lines 396–406 — `contacts`

```python
    def contacts(self, table: str, owner: str) -> List[str]:
        owner = base_name(owner)
        with transaction(self.path) as conn:
            return [
                tagged(name, json.loads(roles), tag)
                for name, roles, tag in conn.execute(
                    f'SELECT accounts.name, roles, tag FROM {table} JOIN accounts'
                    f' ON accounts.name = {table}.name WHERE owner = ? ORDER BY accounts.name',
                    (owner,),
                )
            ]
```

- Names in `owner`'s `friends` or `ignores` list, alphabetically, with their tags. The JOIN with `accounts` hides entries whose account no longer exists and supplies roles/tag.
- `table` is pasted into SQL: callers must pass one of `LISTS` (they use constants from `social/friends.py`). It is not validated here.

### Lines 408–425 — `has_contact`, `add_contact`, `remove_contact`

```python
    def has_contact(self, table: str, owner: str, name: str) -> bool:
        owner = base_name(owner)
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(f'SELECT 1 FROM {table} WHERE owner = ? AND name = ?', (owner, name)).fetchone()
        return row is not None

    def add_contact(self, table: str, owner: str, name: str) -> None:
        owner = base_name(owner)
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(f'INSERT OR IGNORE INTO {table} (owner, name) VALUES (?, ?)', (owner, name))

    def remove_contact(self, table: str, owner: str, name: str) -> bool:
        owner = base_name(owner)
        name = base_name(name)
        with transaction(self.path) as conn:
            return conn.execute(f'DELETE FROM {table} WHERE owner = ? AND name = ?', (owner, name)).rowcount > 0
```

- `has_contact`: is `name` in `owner`'s list.
- `add_contact`: `INSERT OR IGNORE`, so adding twice is harmless (primary key on the pair).
- `remove_contact`: returns `True` if a row was deleted.
- All strip tags from both names first.

### Lines 427–430 — `followers`

```python
    def followers(self, name: str) -> List[str]:
        name = base_name(name)
        with transaction(self.path) as conn:
            return [row[0] for row in conn.execute('SELECT owner FROM friends WHERE name = ?', (name,))]
```

- Accounts that have `name` in *their* friend list (used to notify them when `name` connects).

### Lines 432–441 — `contact_info`

```python
    def contact_info(self, name: str) -> Optional[ContactInfo]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT rowid, name, gender, last_seen, roles, tag FROM accounts WHERE name = ?', (name,)
            ).fetchone()
        if not row:
            return None
        account_id, account_name, gender, last_seen, roles, tag = row
        return ContactInfo(account_id, tagged(account_name, json.loads(roles), tag), gender, last_seen)
```

- Builds a `ContactInfo` using the SQLite implicit `rowid` as a stable numeric id, the tagged name, gender and last seen time. `None` if no such account.

### Lines 443–454 — `soulmate`

```python
    def soulmate(self, name: str) -> Optional[str]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT partner.name, partner.roles, partner.tag FROM accounts JOIN accounts AS partner'
                ' ON partner.name = accounts.soulmate WHERE accounts.name = ?',
                (name,),
            ).fetchone()
        if not row:
            return None
        partner_name, partner_roles, partner_tag = row
        return tagged(partner_name, json.loads(partner_roles), partner_tag)
```

- Self-JOIN: the `accounts` row of `name` joined to the row whose name equals its `soulmate` column. Returns the partner's tagged name, or `None` if single (empty `soulmate` matches no row).

### Lines 456–469 — `marry`

```python
    def marry(self, name: str, partner: str) -> bool:
        name, partner = base_name(name), base_name(partner)
        if name.lower() == partner.lower():
            return False
        with transaction(self.path) as conn:
            rows = conn.execute(
                "SELECT name FROM accounts WHERE name IN (?, ?) AND soulmate = ''", (name, partner)
            ).fetchall()
            if len(rows) != 2:
                return False
            stored_names = {stored.lower(): stored for (stored,) in rows}
            conn.execute('UPDATE accounts SET soulmate = ? WHERE name = ?', (stored_names[partner.lower()], name))
            conn.execute('UPDATE accounts SET soulmate = ? WHERE name = ?', (stored_names[name.lower()], partner))
        return True
```

- Line 458–459: cannot marry yourself.
- Lines 461–465: both accounts must exist and be single; otherwise `False`.
- Line 466: map lower-case names to their stored capitalisation.
- Lines 467–468: each partner's `soulmate` column gets the other's stored name. Both updates are in one transaction: either both are married or neither.

### Lines 471–477 — `divorce`

```python
    def divorce(self, name: str) -> Optional[str]:
        partner = self.soulmate(name)
        with transaction(self.path) as conn:
            conn.execute(
                "UPDATE accounts SET soulmate = '' WHERE name IN (?, ?)", (base_name(name), base_name(partner or name))
            )
        return partner
```

- Looks up the partner, then clears `soulmate` on both rows. If single, `partner or name` makes the query touch only the caller. Returns the former partner's tagged name (or `None`).
- The lookup and the update are two separate transactions.

### Lines 479–487 — `set_last_seen`, `add_playtime`

```python
    def set_last_seen(self, name: str, timestamp: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET last_seen = ? WHERE name = ?', (timestamp, name))

    def add_playtime(self, name: str, seconds: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET playtime = playtime + ? WHERE name = ?', (seconds, name))
```

- `set_last_seen`: stores the logout time (called from `social/handlers.py`).
- `add_playtime`: adds the session length in seconds (called from `Player` on disconnect).

## How it behaves at runtime

Server start, then a sign-up and a login:

1. `app.py` calls `Accounts(args.db)` and hands it to `World`. `_migrate` creates or upgrades tables in `server/accounts.db` (adds any new stat column declared in `rules.MODE_STATS`, assigns missing tags).
2. A new player signs up as `bob`. `login.py` normalises it to `Bob` and, in a worker thread, calls `create('Bob', '', client_hash)`: a 16-byte salt is generated, the hash is stretched 600 000 times, and a row is inserted with tag e.g. `4821` and 10 fireworks.
3. Later the player logs in with `bob#4821`. `authenticate` strips the tag, finds `Bob` (case-insensitive), re-stretches the client hash with the stored salt and compares in constant time. It returns `'Bob'`.
4. `login.load_account` calls `get('Bob')` and copies the `Account` snapshot into the `Player`; `full_name` gives `Bob#4821`.
5. During play, each hole adds stats with `add_stats`, shop actions call `save_inventory`, and on disconnect `add_playtime` and `set_last_seen` run.

## Gotchas

- **One connection per call.** Every method opens, commits and closes its own connection. Simple and safe, but two calls are two transactions: e.g. `divorce` reads then writes separately.
- **Methods take display names.** All of them strip a trailing `#dddd` with `base_name`, so `Bob#4821` and `bob` reach the same row.
- **SQL built with f-strings** (`add_mode_stats`, `add_shop_currency`, contact table names, migrations) is safe only because the pasted parts come from code constants or are validated. Never pass user text as `table` or as a stat name.
- **`ADDED_COLUMNS` defaults are raw SQL.** Text defaults need inner quotes; a wrong literal breaks the `ALTER TABLE` at startup.
- **Changing a default does not change old rows**, and does not even change the column default of an existing database; that is why `create` writes starting balances explicitly.
- Some methods return `None` / raise for a missing account (`add_stats` returns `None`, `add_shop_currency` raises), others silently do nothing (`save_*`, `set_*`). Callers check existence first.
- `create` checks then inserts; two simultaneous sign-ups for the same name can still collide on the primary key and raise `sqlite3.IntegrityError` (handled in `login.sign_up`).
- Lowering `PBKDF2_ROUNDS` would not downgrade hashes (the upgrade only runs when stored rounds are *below* the constant).
