# server/db.py

**What this file does.** It provides one helper, `transaction(path)`, used by every store that keeps data in SQLite. It opens a connection to the database file, lets the caller run SQL inside a `with` block, **commits** if the block finishes normally, **rolls back** if the block raises, and **always closes** the connection. All tables (accounts, sanctions, tribes, fashion, gift codes, ...) live in the same file, `server/accounts.db` by default.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | stdlib: `sqlite3`, `contextlib.contextmanager` |
| Used by | `server/accounts/store.py` (`Accounts`), `server/fashion/store.py` (`Fashion`), `server/shop/gift_codes.py` (`GiftCodes`), `server/tribes/store.py` (`Tribes`) |
| Not used by | `server/game/maps.py`, which opens its own `sqlite3.connect(db_path)` for the `maps` table |
| Database path | comes from `--db` in `server/app.py` → `Accounts(args.db)`; `World` passes `accounts.path` to `Fashion`, `GiftCodes` and `Tribes` |

```mermaid
flowchart LR
    App["app.main --db"] --> Acc["Accounts(path)"]
    Acc -->|accounts.path| F[Fashion]
    Acc -->|accounts.path| G[GiftCodes]
    Acc -->|accounts.path| T[Tribes]
    Acc --> TX[db.transaction]
    F --> TX
    G --> TX
    T --> TX
    TX --> DB[(accounts.db)]
```

## Key ideas

| Term | Meaning |
|---|---|
| SQLite | A database stored in one ordinary file, built into Python (`sqlite3`). No server process. |
| Transaction | A group of SQL statements that is applied all together (commit) or not at all (rollback). |
| Context manager | An object used with `with ...:` that runs setup code before the block and cleanup code after it, even if the block raises. |
| `@contextmanager` | Turns a generator function into a context manager: code before `yield` is setup, the yielded value is what `as` receives, code after (here the `finally`) is cleanup. |
| `with conn:` on a sqlite3 connection | Python's built-in transaction scope: commits on success, rolls back on exception. It does **not** close the connection; that is why there is an explicit `close()`. |
| Generator / `Iterator` | A function with `yield`. The type hint `Iterator[sqlite3.Connection]` says it yields one connection. |

## Walkthrough

### Lines 1–7 — docstring and imports

```python
"""SQLite access shared by the stores: every store keeps its tables in the accounts database file."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator
```

- Docstring: SQLite access shared by the stores; every store keeps its tables in the accounts database file.
- `sqlite3` opens connections; `contextmanager` builds the `with` helper; `Iterator` is a type hint.

### Lines 10–18 — `transaction`

```python
@contextmanager
def transaction(path: str) -> Iterator[sqlite3.Connection]:
    """A connection that commits when the block succeeds, rolls back when it raises, and is always closed."""
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()
```

- Line 10: `@contextmanager` lets callers write `with transaction(path) as conn:`.
- Line 12: docstring states the three guarantees: commit on success, rollback on error, always closed.
- Line 13: open (or create) the database file. A new connection per call.
- Line 14: `try` so the `finally` on line 17 always runs.
- Line 15: `with conn:` starts sqlite3's transaction scope.
- Line 16: hand the connection to the caller's block. The caller's SQL runs "inside" this `yield`. If the caller raises, the exception is re-raised here, `with conn` rolls back, and the exception keeps propagating.
- Lines 17–18: close the connection whatever happened.

Typical use (from `server/shop/gift_codes.py`):

```python
with transaction(self.path) as conn:
    return (
        conn.execute(
            'UPDATE gift_codes SET redeemed_by = ?, redeemed_at = ? WHERE code = ? AND redeemed_by IS NULL',
            (name, int(time.time()), normalize(code)),
        ).rowcount
        == 1
    )
```

A `return` inside the block also counts as success: the generator is resumed normally, `with conn` commits, then the connection is closed.

## How it behaves at runtime

An admin types `/givecheese Mouse 100` while Mouse is offline:

1. `give_currency` in `server/commands/admin.py` calls `Accounts.add_shop_currency('Mouse', True, 100)`.
2. That method does `with transaction(self.path) as conn:` → `sqlite3.connect('server/accounts.db')`.
3. It runs `UPDATE ... SET shop_cheese = MAX(0, shop_cheese + ?)` and then a `SELECT` to read the new total.
4. The block returns the total; `with conn` commits; `finally` closes the connection.
5. If the `UPDATE` had raised (e.g. database locked), the change would be rolled back and the error would reach the command handler, where `Player.handle` logs it.

## Gotchas

- **One connection per call.** Simple and safe, but each call pays the cost of opening the file. Fine for this server's load; a hot path doing many small calls would benefit from batching them in one `with` block.
- **Blocking I/O on the event loop.** `sqlite3` calls are synchronous, so a slow disk stalls every player for that moment. The expensive password hashing runs in a worker thread (`server/accounts/login.py`), but plain queries do not.
- **Python's sqlite3 implicit transactions:** before Python 3.12's `autocommit` attribute, `sqlite3` opens a transaction automatically only before `INSERT/UPDATE/DELETE/REPLACE`. Plain `SELECT`s run outside a transaction, and DDL like `CREATE TABLE` commits differently. The helper still commits/rolls back correctly for the writes.
- **No timeout or WAL configured.** Default `sqlite3.connect` waits up to 5 s if another connection holds a write lock (e.g. a `tools/` script writing at the same time), then raises `sqlite3.OperationalError: database is locked`.
- The `maps` table is accessed without this helper (`server/game/maps.py`), so changes here do not affect map loading.
