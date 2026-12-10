# tools/set_role.py

What this file does: a tiny command-line script that gives staff roles (moderator, admin, map crew, ...) to an account, or removes all of them, by writing straight into the server's SQLite database (`server/accounts.db`). It does not talk to a running server; it edits the stored account row. The player has to log in again for the change to show up, because the server reads roles when a player logs in.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Depends on | `server/accounts/roles.py` | `Role` (the list of staff roles) and `parse_role` (text name -> `Role`) |
| Depends on | `server/accounts/store.py` | `Accounts` (the SQLite account store) and `DEFAULT_PATH` (path of `server/accounts.db`) |
| Called by | a human, from a shell | `python3 tools/set_role.py Name admin` |
| Related | `tests/test_accounts.py` | tests `Accounts.set_roles` directly (not this script) |

No test imports this script itself.

```mermaid
flowchart LR
    shell[shell: python3 tools/set_role.py] --> set_role[tools/set_role.py]
    set_role --> roles[server/accounts/roles.py]
    set_role --> store[server/accounts/store.py]
    store --> db[(server/accounts.db)]
```

## Key ideas

- **Role / IntEnum**: `Role` is an `IntEnum`, a Python enum whose members are also integers. `Role.ADMIN == 10`. The database stores roles as a JSON list of these integers.
- **Role values** (from `server/accounts/roles.py`):

  | Name | Number |
  |---|---|
  | arbitre | 3 |
  | moderator | 5 |
  | admin | 10 |
  | mapcrew | 11 |
  | luateam | 12 |
  | funcorp | 13 |
  | fashion_squad | 15 |

- **argparse**: the stdlib module that parses command-line arguments and prints `--help` / errors for you.
- **`sys.path` trick**: scripts in `tools/` are run as plain files, so Python does not know where the `server` package is. Adding the repo root to `sys.path` fixes that.
- **SQLite**: a database stored in one file. `Accounts` opens it, and creates/migrates tables if needed.

## Walkthrough

### Lines 1–5 — shebang and docstring

```python
#!/usr/bin/env python3
"""Give or remove staff roles: python3 tools/set_role.py <account> [role ...]  (no roles = remove all).

Roles: arbitre, moderator, admin, mapcrew, luateam, funcorp, fashion_squad. The player must log in again.
"""
```

- Line 1: the "shebang". On Linux/macOS it lets you run `./tools/set_role.py` directly; the OS uses `python3` found on `PATH`.
- Lines 2–5: the module docstring. It documents usage: an account name and zero or more roles. Giving no roles clears all roles. It also warns that the player must re-login.

### Line 7 — future annotations

```python
from __future__ import annotations
```

- Makes type hints lazy strings. Used across the repo for consistency; this file has no type hints, so it has no real effect here.

### Lines 9–11 — stdlib imports

```python
import argparse
import os
import sys
```

- `argparse` parses the command line, `os` builds paths, `sys` edits the import path.

### Line 13 — make `server` importable

```python
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
```

- `os.path.abspath(__file__)` = full path of this script, e.g. `/repo/tools/set_role.py`.
- The first `dirname` gives `/repo/tools`, the second gives `/repo` (the repo root).
- Inserting it at position 0 of `sys.path` means `import server...` works no matter which directory you run the script from.

### Lines 15–16 — project imports

```python
from server.accounts.roles import Role, parse_role  # noqa: E402
from server.accounts.store import DEFAULT_PATH, Accounts  # noqa: E402
```

- Line 15: `Role` enum and `parse_role(name)`, which does `Role[name.upper().replace('-', '_')]`. So `fashion-squad`, `Fashion_Squad` and `FASHION_SQUAD` all work. An unknown name raises `KeyError`.
- Line 16: `DEFAULT_PATH` is `server/accounts.db`; `Accounts` is the account store class.
- `# noqa: E402` tells the linter "yes, I know this import is not at the top of the file"; it has to come after the `sys.path` line.

### Lines 19–24 — argument parser

```python
def main(argv=None):
    parser = argparse.ArgumentParser(description='Give or remove staff roles.')
    parser.add_argument('account')
    parser.add_argument('roles', nargs='*', help=', '.join(role.name.lower() for role in Role))
    parser.add_argument('--db', default=DEFAULT_PATH)
    args = parser.parse_args(argv)
```

- Line 19: `main` takes an optional `argv` list. `None` means "use the real command line" (`sys.argv[1:]`); a list lets code call `main([...])` directly.
- Line 20: create the parser with a short description for `--help`.
- Line 21: one required positional argument, the account name.
- Line 22: `nargs='*'` means zero or more role names. The help text is built from the enum, so it always lists the current roles (`arbitre, moderator, admin, ...`).
- Line 23: `--db` lets you point at another database file (for example a copy or a test DB). Default is the server's own DB.
- Line 24: parse. On bad input argparse prints usage and exits with code 2.

### Lines 25–28 — turn role names into `Role` values

```python
    try:
        roles = [parse_role(name) for name in args.roles]
    except KeyError as error:
        parser.error(f'unknown role {error}')
```

- Line 26: convert each text name to a `Role`.
- Lines 27–28: an unknown name raises `KeyError`; `parser.error` prints a usage line plus `unknown role 'xyz'` and exits with code 2. Nothing is written to the DB in that case.

### Lines 29–31 — write to the database

```python
    accounts = Accounts(args.db)
    if not accounts.set_roles(args.account, [int(role) for role in roles]):
        parser.error(f'no account {args.account}')
```

- Line 29: open the store. The constructor also runs migrations (creates tables/columns if missing), so pointing `--db` at a new path creates an empty DB file.
- Line 30: `set_roles` strips any `#0000` tag from the name, de-duplicates and sorts the roles, saves them as JSON (`UPDATE accounts SET roles = ? WHERE name = ?`), and returns `True` only if exactly one row changed. The name match is case-insensitive (column is `COLLATE NOCASE`). The roles are passed as plain `int`s.
- Line 31: if no row matched, the account does not exist; print an error and exit 2.
- Note: this **replaces** the role list. It does not add to existing roles.

### Line 32 — confirmation output

```python
    print(f'{args.account}: {", ".join(role.name.lower() for role in roles) or "no roles"}')
```

- Prints e.g. `Mouse: admin, mapcrew`. If the list is empty, the joined string is `''`, which is falsy, so `or "no roles"` prints `Mouse: no roles`.
- It echoes the roles in the order you typed them (duplicates included), not the sorted stored list.

### Lines 35–36 — script entry point

```python
if __name__ == '__main__':
    main()
```

- Runs `main()` only when the file is executed as a script, not when imported.

## How it behaves at runtime

Example: `python3 tools/set_role.py Mouse#1234 moderator mapcrew`

1. `sys.path` gets the repo root; server modules import.
2. argparse gives `account='Mouse#1234'`, `roles=['moderator', 'mapcrew']`.
3. `parse_role` turns them into `[Role.MODERATOR, Role.MAPCREW]` = `[5, 11]`.
4. `Accounts('server/accounts.db')` opens (and migrates) the DB.
5. `set_roles` turns `Mouse#1234` into `Mouse`, writes `[5, 11]` to that row, returns `True`.
6. Prints `Mouse#1234: moderator, mapcrew`.
7. Next time Mouse logs in, the server loads the new roles.

`python3 tools/set_role.py Mouse` (no roles) writes `[]` and prints `Mouse: no roles`.

## Gotchas

- **Replaces, not adds**: to add `admin` to a moderator you must pass both: `moderator admin`.
- **Re-login needed**: a player who is online keeps their old roles in memory until they log in again. The in-game admin command `/setrole` (`server/commands/admin.py`) also updates the online player's in-memory roles and writes an audit entry (`roles_changed`); this script does neither.
- **Running while the server runs** is fine for SQLite (short transaction), but the online player still will not see it until re-login.
- **`--db` creates files**: a typo in `--db` silently creates a new empty database and then fails with `no account ...`.
- Role names accept `-` instead of `_` (`fashion-squad`) and any case.
