# tests/test_login_rules.py

## What this file does

Fast unit tests (no server started) for the login-side rules in `server/accounts/login.py` and
`server/accounts/captcha.py`, plus two sanity checks on the packet routing table in `server/net/dispatch.py`. They
prove which account names are valid, how names are capitalised, how guest names are built, that the captcha only uses
easy-to-read letters and that its image can be read back, that every incoming packet code has a handler, that shop
routes save the inventory, and that a code cannot be registered twice.

## Where it fits

- Tests: `server/accounts/login.py` (`valid_name`, `normalize_name`, `guest_name`), `server/accounts/captcha.py`
  (`new_text`, `render`, `LETTERS`, `FONT`), `server/net/dispatch.py` (`ROUTES`, `handles`), `server/net/opcodes.py`
  (`Incoming`).
- `import server.app` is needed only for its side effect: it imports every handler module (`HANDLER_MODULES`), and
  each `@handles(...)` decorator fills `ROUTES`.
- Helper: `tests/support.py` (`read_captcha`).

```mermaid
flowchart LR
    T[tests/test_login_rules.py] --> APP[server/app.py imports all handlers]
    APP --> R[ROUTES in server/net/dispatch.py]
    T --> L[server/accounts/login.py]
    T --> C[server/accounts/captcha.py]
    T --> S[tests/support.py read_captcha]
```

## Key ideas

| Term | Meaning |
|---|---|
| `subTest` | `with self.subTest(name=...)` reports each failing value separately instead of stopping at the first one. |
| `NAME_PATTERN` | `[A-Za-z][A-Za-z0-9]*(_[A-Za-z0-9]+){0,3}` + length 3–12: starts with a letter, letters/digits, at most 3 single underscores, none at the end. |
| Guest | A player who logs in without a password. Guest names always start with `*` so they can't pose as a real account; the default is `*Souris` ("mouse" in French). |
| Captcha | 4 random letters drawn as a bitmap; the player types them to create an account. |
| `ROUTES` | Dict from incoming packet code `(category, code)` to a `Route(handler, saves_inventory)`. |
| `@handles(code)` | Decorator that registers a function in `ROUTES`; it raises `ValueError` if the code is already taken. |
| `saves_inventory` | Route flag: after the handler runs, the player's wallet/wardrobe is written to the database. |

## Walkthrough

### Lines 1–7 — imports

```python
import unittest

import server.app  # noqa: F401  (registers the packet handlers)
from server.accounts import captcha
from server.accounts.login import guest_name, normalize_name, valid_name
from server.net.dispatch import ROUTES, handles
from server.net.opcodes import Incoming
```

- `import server.app  # noqa: F401`: imported only to register all packet handlers (the linter would otherwise flag the unused import).
- `captcha` and the three name functions from `login` are the code under test.
- `ROUTES` and `handles` come from the dispatcher; `Incoming` lists every client-to-server code.

### Line 9 — shared helpers

```python
import support
```

- `support` provides `read_captcha`.

### Lines 12–19 — NameRulesTest.test_valid_names

```python
class NameRulesTest(unittest.TestCase):
    def test_valid_names(self):
        for name in ('Ab1', 'A_b_c_d', 'Abcdefghijkl'):
            with self.subTest(name=name):
                self.assertTrue(valid_name(name))
        for name in ('Ab', '1ab', 'A__b', 'A_b_c_d_e', 'Abcdefghijklm', 'Ab-c', 'Ab_'):
            with self.subTest(name=name):
                self.assertFalse(valid_name(name))
```

- Accepted: `Ab1` (3 chars, the minimum), `A_b_c_d` (3 underscores, the maximum), `Abcdefghijkl` (12 chars, the maximum).
- Rejected: `Ab` (too short), `1ab` (starts with a digit), `A__b` (double underscore), `A_b_c_d_e` (4 underscores), `Abcdefghijklm` (13 chars), `Ab-c` (dash not allowed), `Ab_` (trailing underscore).

### Lines 21–23 — NameRulesTest.test_normalize_like_the_registration_form

```python
    def test_normalize_like_the_registration_form(self):
        self.assertEqual(normalize_name('gUSTAVO'), 'Gustavo')
        self.assertEqual(normalize_name(''), '')
```

- `normalize_name` upper-cases the first letter and lower-cases the rest, like the client's registration form.
- An empty string stays empty (no `IndexError`, because it uses slicing `name[:1]`).

### Lines 25–30 — NameRulesTest.test_guest_names_always_have_the_prefix

```python
    def test_guest_names_always_have_the_prefix(self):
        self.assertEqual(guest_name('', set()), '*Souris')
        self.assertEqual(guest_name('***', set()), '*Souris')
        self.assertEqual(guest_name('Gustavo', set()), '*Gustavo')
        self.assertEqual(guest_name('*Gustavo', set()), '*Gustavo')
        self.assertEqual(guest_name('Gustavo', {'*Gustavo', '*Gustavo_2'}), '*Gustavo_3')
```

- Empty request or only stars (`***`) gives the default `*Souris`.
- `Gustavo` becomes `*Gustavo`; an already-prefixed `*Gustavo` is not double-prefixed (`lstrip('*')` first).
- If `*Gustavo` and `*Gustavo_2` are taken (online), the next free name `*Gustavo_3` is chosen.

### Lines 33–38 — CaptchaTest.test_text_uses_only_unambiguous_letters

```python
class CaptchaTest(unittest.TestCase):
    def test_text_uses_only_unambiguous_letters(self):
        text = captcha.new_text()
        self.assertEqual(len(text), captcha.LETTERS)
        self.assertTrue(set(text) <= set(captcha.FONT))
        self.assertFalse(set('IOQ') & set(captcha.FONT))
```

- A new captcha text has exactly `LETTERS` (4) characters, all from the font.
- The font has no `I`, `O` or `Q`, which are easy to confuse with `1`, `0` and each other.

### Lines 40–43 — CaptchaTest.test_image_is_readable

```python
    def test_image_is_readable(self):
        image = captcha.render('ZAPW')
        payload = len(image).to_bytes(4, 'big') + image
        self.assertEqual(support.read_captcha(payload), 'ZAPW')
```

- `render('ZAPW')` returns the zlib-compressed image.
- Line 42 rebuilds the CAPTCHA packet payload: a 4-byte big-endian length, then the image (the same layout `send_new_captcha` sends).
- `support.read_captcha` decodes pixels back to letters and must get `ZAPW`. This proves a human (or the test) can actually read what is drawn, whatever random vertical offset each letter got.

### Lines 46–49 — DispatchTest.test_every_incoming_code_is_routed

```python
class DispatchTest(unittest.TestCase):
    def test_every_incoming_code_is_routed(self):
        codes = {value for name, value in vars(Incoming).items() if name.isupper() and isinstance(value, tuple)}
        self.assertEqual(codes - set(ROUTES), set())
```

- Collects every upper-case attribute of `Incoming` whose value is a tuple (a packet code). Set-valued attributes like `UNLOGGED` are skipped by the `isinstance(value, tuple)` check.
- Subtracting the keys of `ROUTES` must leave nothing: a code defined in `opcodes.py` without a handler fails here.

### Lines 51–53 — DispatchTest.test_shop_routes_save_the_inventory

```python
    def test_shop_routes_save_the_inventory(self):
        self.assertTrue(ROUTES[Incoming.BUY_CLOTHING].saves_inventory)
        self.assertFalse(ROUTES[Incoming.CHAT].saves_inventory)
```

- Buying clothing is registered with `saves_inventory=True`; chat is not.

### Lines 55–57 — DispatchTest.test_a_code_can_only_be_handled_once

```python
    def test_a_code_can_only_be_handled_once(self):
        with self.assertRaises(ValueError):
            handles(Incoming.CHAT)(lambda player, packet: None)
```

- Registering a second handler for `Incoming.CHAT` raises `ValueError`. This guards against two modules silently overwriting each other's handler. Because it raises before inserting, `ROUTES` is left unchanged.

### Lines 60–61 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

How the captcha is used in a real sign-up (what `test_image_is_readable` protects):

1. The client sends `REQUEST_CAPTCHA`; `send_new_captcha` picks 4 letters, stores them in `player.captcha` and sends
   `int(len(image)) + image`.
2. The image is a grid of 27 x 11 cells, each 3 x 3 pixels; every letter is drawn at a random top row 1–3.
3. The player types the letters; `on_create_account` compares `answer.upper()` with the stored text and clears it, so
   each image allows one guess.

## Gotchas

- `test_every_incoming_code_is_routed` only works because `server.app` was imported; importing a single handler
  module would make it fail with many "missing" codes.
- `ROUTES` is a module-level global shared by all tests in the process. The duplicate-registration test relies on
  `handles` raising *before* writing.
- Guest-name numbering starts at `_2` and stops at `_998` (`MAX_GUEST_SUFFIX = 999`); if all are taken, `next()` would
  raise `StopIteration`.
- `valid_name` only checks shape and length; reserved words or existing names are checked elsewhere.
