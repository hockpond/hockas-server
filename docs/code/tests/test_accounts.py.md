# tests/test_accounts.py

## What this file does

Unit tests for the SQLite account store `server/accounts/store.py` (`Accounts`). They run without a network server:
each test creates a fresh database file and calls the store directly. They prove that names and e-mails are unique
regardless of letter case, that login works by name or e-mail, that the password is never stored as sent, what a
new account looks like, that progress is saved and read back, roles/playtime, marriage, and that a database created
by the very first schema version is upgraded in place (migration).

## Where it fits

- Tests: `server/accounts/store.py` (`Accounts`, `NameTaken`, `EmailTaken`), `server/shop/inventory.py`
  (`STARTING_CHEESE`, `STARTING_FRAISE`).
- Helpers: `tests/support.py` (`temp_db_path`; importing it also fixes new account tags to `#1234`).
- Run with `python3 -m unittest discover -s tests -p test_accounts.py`.

```mermaid
flowchart LR
    TA[tests/test_accounts.py] --> ST[server/accounts/store.py]
    TA --> INV[server/shop/inventory.py]
    TA --> SUP[tests/support.py]
    ST --> DB[(temp SQLite file)]
```

## Key ideas

| Term | Meaning |
|---|---|
| SQLite | A database stored in one file, built into Python (`sqlite3`). The server keeps every table in `accounts.db`. |
| `COLLATE NOCASE` | SQLite column option: comparisons ignore ASCII letter case, so `'Mouse' = 'MOUSE'`. |
| `UNIQUE` and `NULL` | A `UNIQUE` column allows many `NULL`s. The store saves an empty e-mail as `NULL`, so many accounts may have none. |
| Client hash | The salted SHA-256 the game client sends instead of the password (see `support.client_hash`). Here plain strings like `'hash'` stand in for it. |
| PBKDF2 | A deliberately slow hash (`hashlib.pbkdf2_hmac`, 600 000 rounds here). The store keeps `PBKDF2(client hash, random salt)`, 32 bytes. |
| Migration | Code that upgrades an older table layout (adds missing columns) when the store opens the file. |
| Tag | The `#1234` suffix of a full name. `support` forces it to 1234. |
| `contextlib.closing` | Wraps an object so `with` calls its `.close()` at the end. A `sqlite3` connection used as `with conn:` only commits; `closing` also closes it. |
| `setUp` | `unittest` runs it before every test method. |

## Walkthrough

### Lines 1–6 — imports

```python
import sqlite3
import unittest
from contextlib import closing

from server.accounts.store import Accounts, EmailTaken, NameTaken
from server.shop.inventory import STARTING_CHEESE, STARTING_FRAISE
```

- `sqlite3` and `closing`: open the database directly to look at raw rows.
- `unittest`: the test framework.
- `Accounts` is the store under test; `NameTaken` and `EmailTaken` are the exceptions `create` raises.
- `STARTING_CHEESE`, `STARTING_FRAISE`: the shop balances a new account starts with (both `0` today).

### Line 8 — shared helpers

```python
import support
```

- `import support` gives `temp_db_path` and, as a side effect, makes every new tag `1234`.

### Lines 11–14 — AccountsTest.setUp

```python
class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.accounts.create('Mouse', 'a@b.cd', 'hash')
```

- Every test starts with a brand-new database file and one account: name `Mouse`, e-mail `a@b.cd`, client hash `'hash'`.

### Lines 16–22 — test_names_and_emails_are_unique_case_insensitively

```python
    def test_names_and_emails_are_unique_case_insensitively(self):
        with self.assertRaises(NameTaken):
            self.accounts.create('MOUSE', '', 'x')
        with self.assertRaises(EmailTaken):
            self.accounts.create('Other', 'A@B.CD', 'x')
        self.accounts.create('Other', '', 'x')
        self.accounts.create('Third', '', 'x')
```

- Creating `MOUSE` raises `NameTaken`: the name column is `COLLATE NOCASE`.
- Creating `Other` with `A@B.CD` raises `EmailTaken`: e-mails compare without case too.
- Lines 21–22: two accounts with an empty e-mail both succeed, proving an empty e-mail is not treated as a duplicate (it is stored as `NULL`).

### Lines 24–28 — test_authenticate_by_name_or_email

```python
    def test_authenticate_by_name_or_email(self):
        self.assertEqual(self.accounts.authenticate('mouse', 'hash'), 'Mouse')
        self.assertEqual(self.accounts.authenticate('a@b.cd', 'hash'), 'Mouse')
        self.assertIsNone(self.accounts.authenticate('Mouse', 'wrong'))
        self.assertIsNone(self.accounts.authenticate('nobody', 'hash'))
```

- `authenticate` accepts the name in any case or the e-mail, and returns the **stored** spelling `'Mouse'`.
- A wrong hash returns `None`; an unknown login returns `None` (the store still spends the same hashing time so timing does not reveal which names exist).

### Lines 30–34 — test_password_is_not_stored_as_sent

```python
    def test_password_is_not_stored_as_sent(self):
        with closing(sqlite3.connect(self.accounts.path)) as conn:
            stored = conn.execute('SELECT password FROM accounts').fetchone()[0]
        self.assertNotIn(b'hash', stored)
        self.assertEqual(len(stored), 32)
```

- Opens the raw database and reads the `password` column.
- The bytes `hash` must not appear in it, and it must be 32 bytes long: the size of a PBKDF2-HMAC-SHA256 output. This proves the client hash is stretched before storage.

### Lines 36–43 — test_new_account_defaults

```python
    def test_new_account_defaults(self):
        account = self.accounts.get('mouse')
        self.assertEqual(account.name, 'Mouse')
        self.assertEqual((account.cheese, account.firsts, account.xp, account.title), (0, 0, 0, 0))
        self.assertEqual((account.shop_cheese, account.shop_fraise), (STARTING_CHEESE, STARTING_FRAISE))
        self.assertEqual((account.items, account.skills, account.gender), ({}, {}, 0))
        self.assertGreater(account.created, 1_700_000_000)
        self.assertIsNone(self.accounts.get('nobody'))
```

- `get('mouse')` finds the account case-insensitively and returns an `Account` dataclass.
- All game stats (`cheese`, `firsts`, `xp`, `title`) start at 0.
- Shop wallet starts at the inventory module's starting values.
- `items` and `skills` are empty dicts, `gender` is 0.
- `created` is a Unix timestamp after 1 700 000 000 (November 2023), i.e. it was filled with the current time.
- `get('nobody')` returns `None`.

### Lines 45–47 — test_stats_add_up

```python
    def test_stats_add_up(self):
        self.assertEqual(self.accounts.add_stats('Mouse', 3, 1, 40), (3, 1, 40))
        self.assertEqual(self.accounts.add_stats('mouse', 1, 0, 20), (4, 1, 60))
```

- `add_stats(name, cheese, firsts, xp)` adds to the stored counters and returns the new totals.
- Second call (lower-case name) proves the totals accumulate: `(3,1,40) + (1,0,20) = (4,1,60)`.

### Lines 49–56 — test_saved_progress

```python
    def test_saved_progress(self):
        self.accounts.save_inventory('mouse', 12, 3, {'fur': 7})
        self.accounts.save_skills('Mouse', {3: 2})
        self.accounts.set_title('Mouse', 5)
        self.accounts.set_gender('mouse', 1)
        account = self.accounts.get('Mouse')
        self.assertEqual((account.shop_cheese, account.shop_fraise, account.items), (12, 3, {'fur': 7}))
        self.assertEqual((account.skills, account.title, account.gender), ({3: 2}, 5, 1))
```

- Saves the wallet and wardrobe (`save_inventory`: 12 cheese, 3 fraises, items `{'fur': 7}`), the skills tree (`{3: 2}` = skill 3 at level 2), the chosen title and the gender, using different letter cases each time.
- Reading the account back returns every value unchanged; JSON-encoded columns come back as Python dicts with int keys for skills.

### Lines 58–64 — test_roles_and_playtime

```python
    def test_roles_and_playtime(self):
        self.assertTrue(self.accounts.set_roles('mouse', [11, 5, 11]))
        self.assertFalse(self.accounts.set_roles('nobody', [5]))
        self.accounts.add_playtime('Mouse', 30)
        self.accounts.add_playtime('Mouse', 12)
        account = self.accounts.get('Mouse')
        self.assertEqual((account.roles, account.playtime), ([5, 11], 42))
```

- `set_roles` with `[11, 5, 11]` returns `True` and stores the roles **sorted and de-duplicated** (`[5, 11]`: moderator and mapcrew in `server/accounts/roles.py`).
- For an unknown account it returns `False`.
- `add_playtime` adds seconds: 30 + 12 = 42.

### Lines 66–78 — test_marriage

```python
    def test_marriage(self):
        self.accounts.create('Other', '', 'x')
        self.accounts.create('Third', '', 'x')
        self.assertIsNone(self.accounts.soulmate('Mouse'))
        self.assertFalse(self.accounts.marry('Mouse', 'mouse'))
        self.assertFalse(self.accounts.marry('Mouse', 'Nobody'))
        self.assertTrue(self.accounts.marry('mouse', 'other#1234'))
        self.assertEqual(self.accounts.soulmate('Mouse').split('#')[0], 'Other')
        self.assertEqual(self.accounts.soulmate('Other').split('#')[0], 'Mouse')
        self.assertFalse(self.accounts.marry('Third', 'Other'))
        self.assertEqual(self.accounts.divorce('Other').split('#')[0], 'Mouse')
        self.assertIsNone(self.accounts.soulmate('Mouse'))
        self.assertIsNone(self.accounts.divorce('Mouse'))
```

- Two more accounts are created. At first `Mouse` has no soulmate.
- Marrying yourself (`mouse` with `Mouse`) or a non-existent account fails.
- `marry('mouse', 'other#1234')` works: the `#1234` tag is stripped before lookup. Both sides now point at each other; `soulmate` returns a tagged name, so the test compares only the part before `#`.
- `Third` cannot marry `Other`, who is already married.
- `divorce('Other')` returns the former partner and clears both sides; divorcing again returns `None`.

### Lines 81–90 — MigrationTest: first schema is upgraded

```python
class MigrationTest(unittest.TestCase):
    def test_first_schema_gets_upgraded(self):
        path = support.temp_db_path(self)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                'CREATE TABLE accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
                ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB)'
            )
            conn.execute("INSERT INTO accounts VALUES ('Old', NULL, x'00', x'00')")
        account = Accounts(path).get('Old')
```

- Creates a database by hand with the oldest `accounts` table (only name, email, salt, password) and one row `Old`.
- `with closing(...) as conn, conn:` opens a connection, commits at the end of the block, then closes it.
- `x'00'` is SQLite's literal for a one-byte blob.
- Line 90: opening it with `Accounts(path)` runs `_migrate`, which adds every missing column with its default.

### Lines 91–95 — MigrationTest: what the upgraded row contains

```python
        self.assertGreater(account.created, 1_700_000_000)
        self.assertEqual((account.shop_cheese, account.items, account.skills), (STARTING_CHEESE, {}, {}))
        self.assertEqual(account.gender, 0)
        self.assertEqual(account.full_name, 'Old#1234')
        self.assertEqual((account.consumables, account.quickbar), ({0: 10}, []))
```

- `created` was missing, so the migration filled it with "now".
- Wallet, items and skills got their defaults; gender is 0.
- `full_name` is `Old#1234`: the migration gives a random tag to rows with tag 0, and `support` forces that tag to 1234.
- Consumables default to `{0: 10}` (10 untradable yellow fireworks) and the quick bar is empty.

### Lines 98–99 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Lets you run the file directly with `python tests/test_accounts.py` (from `tests/` so `support` is importable).

## How it behaves at runtime

`test_marriage`, step by step:

1. `setUp` creates `Mouse`; the test adds `Other` and `Third` (all with tag 1234).
2. `marry('mouse', 'other#1234')`: the store strips tags (`base_name`), checks the two names differ, selects both rows
   whose `soulmate` is `''`, and writes each one's stored name into the other's `soulmate` column, in one transaction.
3. `soulmate('Mouse')` joins the table with itself and returns `Other#1234` (tag added by `tagged`).
4. `marry('Third', 'Other')` finds only one free row, so it returns `False`.
5. `divorce('Other')` reads the partner (`Mouse#1234`), then clears `soulmate` for both names.

## Gotchas

- The password check is real PBKDF2 with 600 000 rounds, so `create`/`authenticate` take a noticeable fraction of a
  second each; these tests are slower than they look.
- `soulmate()` returns a *tagged* name; compare `split('#')[0]` unless you know the tag.
- Roles are stored sorted and unique, so assertions must use the sorted list.
- The migration test relies on `support` having patched `random_tag`; without it, `Old#1234` would be a random tag.
- `get()` returns a snapshot; changing it does not write back to the database.
