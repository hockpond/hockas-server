# server/shop/gift_codes.py

**What this file does.** This module stores single-use gift codes in SQLite. An admin generates codes (with `/gencode` in game or `tools/gen_codes.py`), each one tied to a reward pack defined in `CODE_REWARDS` (`server/shop/catalog.py`). A player types a code in the client's `/code` box; the server receives it as the chat command `codecadeau` (`server/commands/player.py`; `code` itself is listed in `CLIENT_COMMANDS` in `server/commands/registry.py` because the client handles it); the code is marked as redeemed by that player exactly once, and the command gives the reward's clothing. Codes look like `ABCD-EFGH-JKMN`: 12 characters from an alphabet without look-alike characters, shown in groups of 4.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| Depends on | `server/db.py` | `transaction(path)`: open, commit or roll back, close |
| Depends on | `server/shop/catalog.py` | `CODE_REWARDS` (valid reward names) |
| Used by | `server/game/world.py` | `self.gift_codes = GiftCodes(accounts.path)` (same `accounts.db` file) |
| Used by | `server/commands/player.py` | `codecadeau` command (the client's `/code`): `gift_codes.get`, `gift_codes.redeem`, `normalize` |
| Used by | `server/commands/admin.py` | `/gencode`: `gift_codes.generate`, `MAX_PER_BATCH`, `show` |
| Used by | `tools/gen_codes.py` | `GiftCodes(...).generate` / `.unused`, `MAX_PER_BATCH`, `show` |
| Used by | `tests/test_gift_codes.py` | unit tests (generate, redeem once, bad requests, the tool) and server tests (`/gencode` then `/code`) |

```mermaid
sequenceDiagram
    participant Admin
    participant Player
    participant Cmd as commands/*.py
    participant GC as GiftCodes
    participant DB as accounts.db (gift_codes)
    Admin->>Cmd: /gencode 2 japan_expo
    Cmd->>GC: generate('japan_expo', 2, admin)
    GC->>DB: INSERT OR IGNORE x2
    Cmd-->>Admin: ABCD-EFGH-JKMN, ...
    Player->>Cmd: codecadeau abcd efgh jkmn
    Cmd->>GC: get(text)
    GC->>DB: SELECT ... WHERE code = 'ABCDEFGHJKMN'
    Cmd->>GC: redeem(code, player)
    GC->>DB: UPDATE ... WHERE redeemed_by IS NULL
    Cmd-->>Player: Code accepted!
```

## Key ideas

| Term | Meaning |
|---|---|
| SQLite | A database stored in one file (`accounts.db`), used through Python's `sqlite3` module. |
| `transaction(path)` | A *context manager* (something used with `with`) from `server/db.py`: it opens a connection, commits if the block ends normally, rolls back if it raises, and always closes the connection. |
| `rowcount` | After an `INSERT`/`UPDATE`, the number of rows changed. Used here to know whether an insert or a redeem actually happened. |
| `INSERT OR IGNORE` | SQLite: if the row would break a uniqueness rule (here the `PRIMARY KEY` on `code`), skip it silently instead of failing. |
| Conditional update | `UPDATE ... WHERE ... AND redeemed_by IS NULL` changes the row only if nobody redeemed it yet. Doing the check and the write in one statement means two players cannot both win. |
| `secrets` | Stdlib module for cryptographically strong random choices (unlike `random`, which is predictable). |
| `?` placeholders | Values passed separately to `execute`, so user text is never pasted into SQL (prevents SQL injection). |

## Walkthrough

### Lines 1–1 — module docstring
```python
"""Single-use gift codes typed in /code, each worth one reward pack (catalog.CODE_REWARDS)."""
```
- One code = one reward pack, used once.

### Lines 3–11 — imports
```python
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import List, Optional

from server.db import transaction
from server.shop.catalog import CODE_REWARDS
```
- `secrets` for random characters, `time` for Unix timestamps.
- `dataclass` for the read-only `GiftCode` record; `List`, `Optional` for hints.
- `transaction` from `server/db.py`; `CODE_REWARDS` to validate reward names.

### Lines 13–16 — constants
```python
ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
GROUPS, GROUP_LENGTH = 3, 4
MAX_PER_BATCH = 100
SELECT_CODES = 'SELECT code, reward, created, author, redeemed_by, redeemed_at FROM gift_codes'
```
- `ALPHABET`: 32 characters, upper-case letters and digits minus `I`, `O`, `0` and `1`, which are easy to confuse when read aloud or typed.
- `GROUPS, GROUP_LENGTH = 3, 4`: a code is 3 x 4 = 12 characters. 32 choices per character gives 32^12 = 2^60 possible codes, so guessing is hopeless.
- `MAX_PER_BATCH = 100`: upper bound for one generation request (in game and in the tool).
- `SELECT_CODES`: shared start of the SELECT queries; the column order matches the `GiftCode` fields so rows can be unpacked with `GiftCode(*row)`.

### Lines 19–20 — `normalize`
```python
def normalize(text: str) -> str:
    return ''.join(char for char in text.upper() if char.isalnum())
```
- Upper-cases the text and drops everything that is not a letter or digit. So `abcd-efgh jkmn` and `ABCDEFGHJKMN` are the same code. Every lookup goes through this.

### Lines 23–24 — `show`
```python
def show(code: str) -> str:
    return '-'.join(code[start : start + GROUP_LENGTH] for start in range(0, len(code), GROUP_LENGTH))
```
- Display form: cuts the stored code into chunks of 4 and joins them with `-`: `ABCDEFGHJKMN` -> `ABCD-EFGH-JKMN`.

### Lines 27–28 — `new_code`
```python
def new_code() -> str:
    return ''.join(secrets.choice(ALPHABET) for _ in range(GROUPS * GROUP_LENGTH))
```
- 12 independent `secrets.choice` picks from the alphabet, stored without dashes.

### Lines 31–38 — `GiftCode`
```python
@dataclass(frozen=True)
class GiftCode:
    code: str
    reward: str
    created: int
    author: str
    redeemed_by: Optional[str]
    redeemed_at: Optional[int]
```
- A frozen dataclass mirroring one table row.
- `created`, `redeemed_at` are Unix timestamps (seconds). `author` is who generated it (the admin's name, or `'tools/gen_codes.py'` when the tool made it). `redeemed_by` / `redeemed_at` are `None` until the code is used.

### Lines 41–48 — `GiftCodes.__init__`
```python
class GiftCodes:
    def __init__(self, path: str):
        self.path = path
        with transaction(self.path) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS gift_codes (code TEXT PRIMARY KEY, reward TEXT, created INTEGER,'
                ' author TEXT, redeemed_by TEXT, redeemed_at INTEGER)'
            )
```
- Remembers the database path (each method opens its own short transaction).
- Creates the `gift_codes` table on first use. `code` is the primary key, which guarantees uniqueness and makes lookups by code fast.

### Lines 50–65 — `generate`
```python
    def generate(self, reward: str, count: int, author: str) -> List[str]:
        if reward not in CODE_REWARDS:
            raise ValueError(f'unknown reward {reward}')
        if not 0 < count <= MAX_PER_BATCH:
            raise ValueError(f'count must be 1 to {MAX_PER_BATCH}')
        codes = []
        with transaction(self.path) as conn:
            while len(codes) < count:
                code = new_code()
                inserted = conn.execute(
                    'INSERT OR IGNORE INTO gift_codes (code, reward, created, author) VALUES (?, ?, ?, ?)',
                    (code, reward, int(time.time()), author),
                ).rowcount
                if inserted:
                    codes.append(code)
        return codes
```
- Validates the reward name and the count; raises `ValueError` with a readable message otherwise (the admin command checks first, so this mainly protects the tool and tests).
- Opens one transaction for the whole batch, so either all codes are saved or none.
- Loops until enough codes were inserted: each new random code is inserted with `INSERT OR IGNORE`; `rowcount` is `1` when it was new and `0` on the (astronomically unlikely) collision with an existing code, in which case the loop just tries another.
- Returns the raw codes (without dashes); callers format them with `show`.

### Lines 67–70 — `get`
```python
    def get(self, code: str) -> Optional[GiftCode]:
        with transaction(self.path) as conn:
            row = conn.execute(SELECT_CODES + ' WHERE code = ?', (normalize(code),)).fetchone()
        return GiftCode(*row) if row else None
```
- Looks up a code after normalising the typed text. Returns a `GiftCode` or `None`.
- Does not check whether it was redeemed; the caller reads `redeemed_by` to give a precise message ("already used" vs "invalid").

### Lines 72–80 — `redeem`
```python
    def redeem(self, code: str, name: str) -> bool:
        with transaction(self.path) as conn:
            return (
                conn.execute(
                    'UPDATE gift_codes SET redeemed_by = ?, redeemed_at = ? WHERE code = ? AND redeemed_by IS NULL',
                    (name, int(time.time()), normalize(code)),
                ).rowcount
                == 1
            )
```
- Marks the code as used by `name` now, only if it is still unused, in a single SQL statement.
- Returns `True` only if exactly one row changed. If two players race for the same code, only one `UPDATE` matches `redeemed_by IS NULL`; the other gets `False`.

### Lines 82–88 — `unused`
```python
    def unused(self, reward: Optional[str] = None) -> List[GiftCode]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                SELECT_CODES + ' WHERE redeemed_by IS NULL AND (? IS NULL OR reward = ?) ORDER BY created, code',
                (reward, reward),
            ).fetchall()
        return [GiftCode(*row) for row in rows]
```
- Lists codes not yet redeemed, oldest first, optionally for one reward.
- The trick `(? IS NULL OR reward = ?)` with `(reward, reward)`: when `reward` is `None` the first part is true and every reward matches; otherwise it filters on that reward. Used by `tools/gen_codes.py` to print the stock of codes.

## How it behaves at runtime

1. An admin types `/gencode 3 japan_expo`. `server/commands/admin.py` validates, calls `generate('japan_expo', 3, 'Admin#0001')`, writes an audit log line, and sends back three chat messages with the codes formatted with `show`.
2. A player enters `abcd-efgh-jkmn` in `/code`, which reaches the server as `codecadeau abcd-efgh-jkmn`. `server/commands/player.py` refuses guests, then calls `get(text)`.
3. Unknown code -> "Invalid code."; already redeemed -> "This code has already been used." (both logged as `gift_code_refused`).
4. If the player already owns every item of the pack, the code is *not* consumed.
5. Otherwise `redeem(code.code, name)`: on `True` the items are added to `inventory.clothing`, the inventory is saved, and each item is shown off in the room; on `False` (lost a race) the player sees "already used".

## Gotchas

- Codes are stored without dashes and upper case; always pass user text through `normalize` (both `get` and `redeem` already do).
- `normalize` keeps any Unicode letter or digit (`str.isalnum`), not only the alphabet; such text simply never matches.
- `redeem` is the only thing that prevents double use. Do not replace it with "read, check, then write" in two statements.
- `generate` holds one write transaction for the whole batch; with `MAX_PER_BATCH = 100` that is quick.
- The table lives in `accounts.db` next to the accounts tables; deleting that file deletes all codes.
- Rewards are referenced by name. Renaming a key in `CODE_REWARDS` makes older unredeemed codes with that name raise `KeyError` when redeemed.
