# tools/gen_codes.py

What this file does: a command-line script that creates single-use gift codes (the ones players type with `/code XXXX-XXXX-XXXX` in game to get a reward), or lists the codes that nobody has used yet. Codes are written straight into the server's SQLite database, in the `gift_codes` table, so a running server accepts them immediately without a restart. Admins can do the same thing in game with `/gencode`.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Depends on | `server/accounts/store.py` | `DEFAULT_PATH` (path of `server/accounts.db`) |
| Depends on | `server/shop/catalog.py` | `CODE_REWARDS`: the reward names a code can give (today only `japan_expo`) |
| Depends on | `server/shop/gift_codes.py` | `GiftCodes` store, `MAX_PER_BATCH` (100), `show()` formatter |
| Tested by | `tests/test_gift_codes.py` | `test_tool` calls `gen_codes.main(['3', '--db', path])` and checks 3 codes are printed and stored |
| Sibling | `server/commands/admin.py` | the in-game `/gencode` command uses the same `GiftCodes` store |

```mermaid
flowchart LR
    shell[shell] --> gen[tools/gen_codes.py]
    test[tests/test_gift_codes.py] --> gen
    gen --> gc[server/shop/gift_codes.py]
    gen --> cat[server/shop/catalog.py]
    gc --> db[(accounts.db: gift_codes table)]
```

## Key ideas

- **Gift code**: 12 random characters from the alphabet `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (no `I`, `O`, `0`, `1`, which are easy to confuse). Stored without dashes, shown in groups of 4: `ABCD-EFGH-JKLM`.
- **Reward**: a key in `CODE_REWARDS`. `japan_expo` gives two clothing items that can only be obtained by code.
- **Single-use**: a row has `redeemed_by` / `redeemed_at`; it is "unused" while `redeemed_by` is `NULL`.
- **argparse `choices`**: argparse rejects any value not in the given list and shows the allowed ones.
- **`secrets`**: the stdlib module for cryptographically secure randomness; `gift_codes.new_code()` uses it so codes cannot be predicted.

## Walkthrough

### Lines 1–5 — shebang and docstring

```python
#!/usr/bin/env python3
"""Generate or list single-use /code gift codes: python3 tools/gen_codes.py [count] [--reward japan_expo] [--list]

Codes go in the server database (--db); they work at once, no restart needed. In game, admins can use /gencode.
"""
```

- Line 1: shebang so the file can run as `./tools/gen_codes.py`.
- Lines 2–5: usage summary. Codes are live immediately because the server queries the table on every `/code`, it does not cache it.

### Line 7 — future annotations

```python
from __future__ import annotations
```

- Repo-wide convention; no effect in this file (no type hints).

### Lines 9–11 — stdlib imports

```python
import argparse
import os
import sys
```

- Command-line parsing, path helpers, import-path editing.

### Line 13 — make the `server` package importable

```python
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
```

- Two `dirname` calls go from `.../tools/gen_codes.py` to the repo root, which is put first on `sys.path` so `import server...` works from any working directory.

### Lines 15–17 — project imports

```python
from server.accounts.store import DEFAULT_PATH  # noqa: E402
from server.shop.catalog import CODE_REWARDS  # noqa: E402
from server.shop.gift_codes import MAX_PER_BATCH, GiftCodes, show  # noqa: E402
```

- Line 15: default database path, `server/accounts.db`.
- Line 16: `CODE_REWARDS` dict, e.g. `{'japan_expo': (clothing_id(1, 16), clothing_id(3, 32))}`.
- Line 17: `MAX_PER_BATCH = 100`; `GiftCodes(path)` creates the `gift_codes` table if missing; `show(code)` inserts dashes every 4 characters.
- `# noqa: E402`: silence the linter warning about imports after code (they must follow the `sys.path` line).

### Lines 20–26 — argument parser

```python
def main(argv=None):
    parser = argparse.ArgumentParser(description='Generate or list /code gift codes.')
    parser.add_argument('count', nargs='?', type=int, default=1, help=f'codes to generate (1-{MAX_PER_BATCH})')
    parser.add_argument('--reward', default='japan_expo', choices=sorted(CODE_REWARDS))
    parser.add_argument('--list', action='store_true', help='list unused codes instead of generating')
    parser.add_argument('--db', default=DEFAULT_PATH)
    args = parser.parse_args(argv)
```

- Line 20: `argv=None` means "read the real command line"; the test passes a list instead.
- Line 22: optional positional `count` (`nargs='?'` = zero or one), converted to `int`, default 1. A non-number makes argparse exit with an error.
- Line 23: `--reward` must be one of the `CODE_REWARDS` keys (sorted so the help is stable). Default `japan_expo`.
- Line 24: `--list` is a flag (`store_true` = `True` when present).
- Line 25: `--db` picks another database file.
- Line 26: parse; argparse exits with code 2 on bad input.

### Lines 27–31 — list mode

```python
    gift_codes = GiftCodes(args.db)
    if args.list:
        for code in gift_codes.unused(args.reward):
            print(show(code.code))
        return
```

- Line 27: open the store; creates the table if it does not exist yet.
- Line 28: in list mode, `count` is ignored.
- Line 29: `unused(reward)` returns `GiftCode` dataclass rows where `redeemed_by IS NULL` and the reward matches, ordered by creation time then code. Because `--reward` always has a value (default `japan_expo`), list mode always filters by one reward.
- Line 30: print each code with dashes, one per line.
- Line 31: stop; do not generate anything.

### Lines 32–33 — validate the count

```python
    if not 0 < args.count <= MAX_PER_BATCH:
        parser.error(f'count must be 1 to {MAX_PER_BATCH}')
```

- Chained comparison: valid when `1 <= count <= 100`. Otherwise print an argparse-style error and exit 2. `GiftCodes.generate` checks the same rule and would raise `ValueError`, but this gives a friendly message instead of a traceback.

### Lines 34–35 — generate and print

```python
    for code in gift_codes.generate(args.reward, args.count, 'tools/gen_codes.py'):
        print(show(code))
```

- `generate(reward, count, author)` inserts new random codes in one transaction with `INSERT OR IGNORE`, looping until `count` codes were really inserted (a collision with an existing code is just skipped and retried). The author column is set to the string `'tools/gen_codes.py'`, so you can tell later which codes came from this script versus `/gencode` (which stores the admin's name).
- `generate` returns plain code strings (not `GiftCode` objects), hence `show(code)` here versus `show(code.code)` in list mode.

### Lines 38–39 — entry point

```python
if __name__ == '__main__':
    main()
```

- Run `main()` only when executed as a script.

## How it behaves at runtime

`python3 tools/gen_codes.py 2`

1. argparse: `count=2`, `reward='japan_expo'`, `list=False`.
2. `GiftCodes('server/accounts.db')` ensures the table exists.
3. Count is within 1–100.
4. `generate` inserts 2 rows `(code, 'japan_expo', <unix time>, 'tools/gen_codes.py', NULL, NULL)`.
5. Output, e.g.:

   ```
   K7QM-2ZPA-HX9C
   TT4B-NWRE-83JD
   ```

6. A player types `/code k7qm2zpahx9c` in game; the server normalizes it (uppercase, drop non-alphanumerics), finds the row and marks it redeemed.

`python3 tools/gen_codes.py --list` prints every unused `japan_expo` code.

## Gotchas

- `--list` ignores `count` and only shows codes for the `--reward` value (default `japan_expo`).
- Codes are secrets: anyone who sees the output can redeem them. Do not paste them in public logs.
- A typo in `--db` creates a fresh database with the codes in it; the server will not see them.
- Adding a new reward means editing `CODE_REWARDS` in `server/shop/catalog.py`; this script picks it up automatically through `choices`.
