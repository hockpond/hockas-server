# tests/test_nicknames.py

What this file does: a small, pure unit test (no server, no network, no database) for `server/accounts/nicknames.py`, the module that turns a player name into the `Name#0000` form the game shows. It proves three rules: staff roles replace the random tag with a fixed "staff tag", the `#0000` part is ignored when the server looks a name up, and freshly generated random tags never collide with a staff tag.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `server/accounts/nicknames.py` (`RESERVED_TAGS`, `base_name`, `name_key`, `random_tag`, `tagged`) |
| Other imports | `server/accounts/roles.py` (`Role` enum) |
| Real users of the tested code | `name_key` is used by `server/game/world.py`, `server/game/room.py`, `server/game/gameplay.py`, `server/social/friends.py`, `server/social/handlers.py`, `server/tribes/members.py`, `server/tribes/house.py`, `server/tribes/requests.py`, `server/funcorp/handlers.py`; `base_name` and `tagged` by `server/tribes/store.py` |
| How it is run | `python3 -m unittest discover -s tests` (README) or `-p test_nicknames.py`; also during `docker build --target test` (`Dockerfile` line 20) |
| Uses `tests/support.py`? | No. It does not start a server. |

```mermaid
flowchart LR
    T[tests/test_nicknames.py] --> N[server/accounts/nicknames.py]
    T --> R[server/accounts/roles.py]
    N --> R
```

## Key ideas

- **Tag**: the 4-digit number after `#` in `Mouse#1234`. Every account gets a random one so two players can share a base name.
- **Staff tag**: a fixed tag that replaces the random one for staff. In `nicknames.py`: `STAFF_TAGS = ((Role.ADMIN, 1), (Role.MODERATOR, 10), (Role.ARBITRE, 15), (Role.MAPCREW, 20))`. The first matching role in that order wins.
- **`RESERVED_TAGS`**: the set `{1, 10, 15, 20, 0}` — staff tags plus 0. Random tags must avoid them so nobody looks like staff.
- **`Role`**: an `IntEnum` (an enum whose members are also plain ints, e.g. `Role.ADMIN == 10`) in `server/accounts/roles.py`.
- **`base_name`**: strips a trailing `#dddd` with the regex `#\d{4}$`. **`name_key`**: `base_name(...).lower()`, the case-insensitive key used for lookups.
- **`unittest.TestCase`**: the stdlib test class; each `test_*` method is one test; `assertEqual`/`assertTrue` fail the test if the check is false.

## Walkthrough

### Lines 1–4 — imports

```python
import unittest

from server.accounts.nicknames import RESERVED_TAGS, base_name, name_key, random_tag, tagged
from server.accounts.roles import Role
```

- Line 1: stdlib test framework.
- Line 3: the five names under test from the nicknames module.
- Line 4: the `Role` enum so the test can pass real role values to `tagged`.

### Lines 7–14 — staff tags replace the random tag

```python
class NicknameTest(unittest.TestCase):
    def test_staff_tags(self):
        self.assertEqual(tagged('Mouse', [], 42), 'Mouse#0042')
        self.assertEqual(tagged('Mouse', [Role.ADMIN, Role.MODERATOR], 42), 'Mouse#0001')
        self.assertEqual(tagged('Mouse', [Role.MODERATOR], 42), 'Mouse#0010')
        self.assertEqual(tagged('Mouse', [Role.ARBITRE], 42), 'Mouse#0015')
        self.assertEqual(tagged('Mouse', [Role.MAPCREW, Role.FUNCORP], 42), 'Mouse#0020')
        self.assertEqual(tagged('Mouse', [Role.FUNCORP], 42), 'Mouse#0042')
```

- Line 7: one test class holds all three tests.
- Line 9: no roles means the account's own tag (42) is shown, zero-padded to 4 digits (`{shown_tag:04d}`).
- Line 10: admin + moderator gives `#0001`. Admin is first in `STAFF_TAGS`, so it beats moderator regardless of list order.
- Line 11: moderator alone gives `#0010`.
- Line 12: arbitre (the game's name for a "judge"/report-handling staff role) gives `#0015`.
- Line 13: map crew gives `#0020`; FunCorp has no staff tag, so it adds nothing.
- Line 14: FunCorp alone keeps the random tag — proves roles without a staff tag do not change the name.

### Lines 16–19 — tags are ignored for lookups

```python
    def test_tags_are_ignored_when_looking_names_up(self):
        self.assertEqual(base_name('Mouse#0001'), 'Mouse')
        self.assertEqual(base_name('*Souris'), '*Souris')
        self.assertEqual(name_key('mOUSE#1234'), name_key('Mouse'))
```

- Line 17: the `#0001` suffix is stripped.
- Line 18: a name without a tag is returned unchanged. `*Souris` is the game's guest name form (guests start with `*`); the `*` is kept because only `#dddd` at the end is removed.
- Line 19: case and tag both disappear in `name_key`, so `mOUSE#1234` and `Mouse` find the same player.

### Lines 21–22 — random tags avoid staff tags

```python
    def test_random_tags_avoid_staff_tags(self):
        self.assertTrue(all(0 < tag < 10000 and tag not in RESERVED_TAGS for tag in (random_tag() for _ in range(500))))
```

- Line 22: draws 500 random tags and checks each is in 1..9999 and not reserved. It is a probabilistic check: `random_tag` picks from a list that already excludes reserved values, so it can never fail unless that filter breaks; 500 draws make a broken filter (5 bad values out of 10 000) likely but not certain to be caught.

### Lines 25–26 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

- Lets you run `python3 tests/test_nicknames.py` on its own.

## How it behaves at runtime

1. `unittest` imports the module, which imports `server.accounts.nicknames` (pure functions, no side effects except compiling the regex).
2. Each test calls the functions with literal inputs and compares outputs. No I/O, finishes in milliseconds.

## Gotchas

- Staff tag priority comes from the order of `STAFF_TAGS`, not from the order of roles in the list passed in (line 10 proves this).
- `base_name` only strips exactly four digits at the end; `Mouse#12` stays as is.
- `tests/support.py` monkeypatches `store.random_tag` to always return 1234 for server tests; this file does not import `support`, so it tests the real random function. If `support` was imported first in the same process, `server.accounts.store.random_tag` is patched, but `nicknames.random_tag` imported here is the original function object, so this test is unaffected.
