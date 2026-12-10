# server/accounts/captcha.py

**What this file does.** Produces the captcha shown on the sign-up screen: it picks four random letters and draws them as a small black-and-white picture, with each letter shifted up or down a little, using a tiny 5x7 pixel font built into the file. The picture is returned as compressed bytes in the exact layout the Flash client's captcha component (`InCaptcha`) decodes. No image library is needed: the code only builds a list of pixel colours.

## Where it fits

| Who | How |
|---|---|
| `server/accounts/login.py` | `send_new_captcha` stores `captcha.new_text()` in `player.captcha` and sends `captcha.render(text)` in a `CAPTCHA` packet (prefixed with its length as an `int`); `on_create_account` compares the typed answer (uppercased) and allows one guess per image |
| `tests/support.py` | `read_captcha()` decodes the image and recognises the letters using `FONT`, `SCALE`, `INK`, `LETTERS`, `LETTER_WIDTH`, `GLYPH_WIDTH` |
| `tests/test_login_rules.py` | `CaptchaTest`: letters come only from the font, no `I`, `O`, `Q`; a rendered image reads back to its text |

Depends on: the standard library only (`random`, `struct`, `zlib`).

```mermaid
sequenceDiagram
    participant C as Client (sign-up screen)
    participant L as accounts/login.py
    participant K as accounts/captcha.py
    C->>L: REQUEST_CAPTCHA
    L->>K: new_text()
    K-->>L: "ZAPW"
    L->>K: render("ZAPW")
    K-->>L: zlib bytes
    L-->>C: CAPTCHA int(length) + bytes
    C->>L: CREATE_ACCOUNT name, hash, email, "zapw"
    L->>L: "ZAPW" == "zapw".upper()? then clear player.captcha
```

## Key ideas

| Term | Meaning |
|---|---|
| Captcha | A picture of text a human can read and a simple bot cannot, used to slow down automated sign-ups. |
| Glyph | The drawing of one letter. Here each glyph is 5 pixels wide and 7 tall. |
| Bit mask row | Each glyph row is a number whose 5 lowest bits are the 5 pixels, leftmost pixel = highest bit. `14` = `01110` draws the top of an `A`. |
| `>>` and `& 1` | `row >> n & 1` shifts the bits right by `n` and keeps the last one: it reads bit `n` (0 or 1). |
| Cell vs pixel | The letters are drawn on a coarse grid of *cells* (27 x 11). Each cell becomes a `SCALE x SCALE` (3 x 3) block of real pixels, so the final image is 81 x 33 pixels. |
| ARGB | A 32-bit colour: alpha (opacity), red, green, blue, one byte each. `0xFF000000` is opaque black, `0xFFFFFFFF` opaque white. |
| `struct.pack` | Converts numbers to bytes. `>` = big-endian, `H` = unsigned 16-bit, `I` = unsigned 32-bit. |
| `zlib` | Standard compression; most of the image is white, so it compresses from about 10 KB to under 200 bytes. |
| Set comprehension | `{expr for ... if ...}` builds a `set`; `cells \|= other` adds all items of `other` to `cells`. |

## Walkthrough

### Lines 1–8 — docstring and imports

```python
"""Registration captcha: random letters drawn as a bitmap with a small built-in 5x7 font (client: InCaptcha)."""

from __future__ import annotations

import random
import struct
import zlib
from typing import Set, Tuple
```

- Line 1: what the module does and the client class that reads the image.
- Line 3: lazy annotations.
- Line 5: `random` picks letters and vertical offsets (not cryptographically strong; fine for a captcha).
- Line 6: `struct` packs the header and pixels.
- Line 7: `zlib` compresses the result.
- Line 8: hints for the set of `(x, y)` cells.

### Lines 10–16 — layout constants

```python
LETTERS = 4
SCALE = 3
LETTER_WIDTH = 6
GLYPH_WIDTH = 5
LEFT_MARGIN = 2
MIN_TOP, MAX_TOP = 1, 3
GRID_COLUMNS, GRID_ROWS = LETTERS * LETTER_WIDTH + 3, 11
```

| Constant | Value | Meaning |
|---|---|---|
| `LETTERS` | 4 | letters per captcha |
| `SCALE` | 3 | each cell becomes 3x3 pixels |
| `LETTER_WIDTH` | 6 | horizontal step between letters, in cells (5 for the glyph + 1 gap) |
| `GLYPH_WIDTH` | 5 | glyph width in cells |
| `LEFT_MARGIN` | 2 | empty cells before the first letter |
| `MIN_TOP`, `MAX_TOP` | 1, 3 | each letter's top row is chosen at random in 1..3, so letters bob up and down |
| `GRID_COLUMNS` | 4*6+3 = 27 | grid width in cells (letters end at column 24; the rest is margin) |
| `GRID_ROWS` | 11 | grid height in cells (lowest letter: rows 3..9) |

- Line 15 and 16 use tuple assignment to set two names at once.

### Lines 17–41 — the 5x7 font

```python
FONT = {
    'A': (14, 17, 17, 31, 17, 17, 17),
    'B': (30, 17, 17, 30, 17, 17, 30),
    'C': (14, 17, 16, 16, 16, 17, 14),
    'D': (30, 17, 17, 17, 17, 17, 30),
    'E': (31, 16, 16, 30, 16, 16, 31),
    'F': (31, 16, 16, 30, 16, 16, 16),
    'G': (14, 17, 16, 23, 17, 17, 15),
    'H': (17, 17, 17, 31, 17, 17, 17),
    'J': (7, 2, 2, 2, 2, 18, 12),
    'K': (17, 18, 20, 24, 20, 18, 17),
    'L': (16, 16, 16, 16, 16, 16, 31),
    'M': (17, 27, 21, 21, 17, 17, 17),
    'N': (17, 17, 25, 21, 19, 17, 17),
    'P': (30, 17, 17, 30, 16, 16, 16),
    'R': (30, 17, 17, 30, 20, 18, 17),
    'S': (15, 16, 16, 14, 1, 1, 30),
    'T': (31, 4, 4, 4, 4, 4, 4),
    'U': (17, 17, 17, 17, 17, 17, 14),
    'V': (17, 17, 17, 17, 17, 10, 4),
    'W': (17, 17, 17, 21, 21, 21, 10),
    'X': (17, 17, 10, 4, 10, 17, 17),
    'Y': (17, 17, 10, 4, 4, 4, 4),
    'Z': (31, 1, 2, 4, 8, 16, 31),
}
```

- A dict from letter to 7 numbers, one per row from top to bottom; each number is a 5-bit mask (see Key ideas). Example, `'T'`:

| Row value | Bits | Drawing |
|---|---|---|
| 31 | `11111` | `#####` |
| 4 | `00100` | `..#..` |
| 4 ... (5 more rows) | `00100` | `..#..` |

- Only 23 letters: `I`, `O` and `Q` are left out because they are easy to confuse with `1`, `0` and each other (the test `test_text_uses_only_unambiguous_letters` checks this). Digits are not used at all.
- The dict order is also the order `tests/support.py` tries letters when reading an image back.

### Line 42 — colours

```python
INK, PAPER = 0xFF000000, 0xFFFFFFFF
```

- `INK` is opaque black (letter pixels), `PAPER` opaque white (background).

### Lines 45–46 — `new_text()`

```python
def new_text() -> str:
    return ''.join(random.choices(list(FONT), k=LETTERS))
```

- Picks 4 letters from the font's keys, with repetition allowed (`random.choices`), and joins them: e.g. `'ZAPW'`. 23^4 ≈ 280 000 combinations.

### Lines 49–55 — `inked_cells()`

```python
def inked_cells(text: str) -> Set[Tuple[int, int]]:
    cells = set()
    for position, letter in enumerate(text):
        left, top = LEFT_MARGIN + position * LETTER_WIDTH, random.randint(MIN_TOP, MAX_TOP)
        for y, glyph_row in enumerate(FONT[letter]):
            cells |= {(left + x, top + y) for x in range(GLYPH_WIDTH) if glyph_row >> (GLYPH_WIDTH - 1 - x) & 1}
    return cells
```

- Line 49: returns the set of grid cells `(x, y)` that should be black.
- Line 50: starts empty.
- Line 51: for each letter and its index (0..3).
- Line 52: the letter's left column (2, 8, 14, 20) and a random top row (1, 2 or 3). The random top is the only distortion.
- Line 53: for each of the 7 rows of the glyph, with its row index `y`.
- Line 54: for each of the 5 columns `x`, reads bit `4 - x` of the row (`x = 0` is the leftmost, highest bit); if it is 1, adds the cell at `(left + x, top + y)`.
- Line 55: returns all inked cells.

### Lines 58–65 — `render()`

```python
def render(text: str) -> bytes:
    """zlib(varint colour mode 0, width, height, pixel count, ARGB pixels), as InCaptcha reads it."""
    ink = inked_cells(text)
    width, height = GRID_COLUMNS * SCALE, GRID_ROWS * SCALE
    pixels = [INK if (x // SCALE, y // SCALE) in ink else PAPER for y in range(height) for x in range(width)]
    return zlib.compress(
        b'\x00' + struct.pack('>HHH', width, height, len(pixels)) + struct.pack(f'>{len(pixels)}I', *pixels)
    )
```

- Line 59: the docstring describes the payload: a colour mode byte `0`, width, height, pixel count, then ARGB pixels, all zlib-compressed. It calls the sizes "varint", but the code writes fixed 16-bit big-endian shorts (`>HHH`), and `tests/support.py` reads them back as shorts; the code is what the client receives.
- Line 60: which cells are black (letter offsets are random again on every call).
- Line 61: image size in pixels: 27*3 = 81 wide, 11*3 = 33 high.
- Line 62: one colour per pixel, row by row (outer loop `y`, inner loop `x`). A pixel is black if its cell (`x // 3`, `y // 3`) is inked. 81*33 = 2 673 pixels.
- Lines 63–65: the byte layout before compression:

| Bytes | Content |
|---|---|
| 1 | `0x00` colour mode |
| 2 | width (81) |
| 2 | height (33) |
| 2 | pixel count (2 673) |
| 4 x count | each pixel as a big-endian 32-bit ARGB number |

- The whole thing is compressed with `zlib.compress` and returned. `login.py` then sends `int(len(image))` followed by these bytes.

## How it behaves at runtime

1. The sign-up screen sends `REQUEST_CAPTCHA`. `login.send_new_captcha` calls `new_text()` -> `'ZAPW'` and keeps it in `player.captcha`.
2. `render('ZAPW')` draws Z at columns 2–6, A at 8–12, P at 14–18, W at 20–24, each at a random height, scales the grid by 3 and compresses: about 165 bytes.
3. The client decompresses and shows an 81x33 black-on-white image.
4. The player submits the form with the answer. `on_create_account` reads `player.captcha` and immediately clears it (one guess per image). The answer is uppercased, so `zapw` is accepted. A wrong answer replies `WRONG_CAPTCHA` and sends a fresh image.

## Gotchas

- The docstring on `render` says "varint" but the format is fixed-size shorts; changing it to varints would break both the client and `tests/support.py`.
- `GRID_COLUMNS`, `GRID_ROWS` and the offsets must keep every glyph inside the grid; increasing `MAX_TOP` above 3 or `LETTERS` without growing the grid would place ink outside the image (cells beyond the grid are silently not drawn).
- The captcha is easy for a program to read (`tests/support.py` does exactly that). It stops casual bots only; the real sign-up protection is the per-IP throttle in `login.py` (`signup_allowed`).
- `random` is the standard, predictable generator. Acceptable here because the answer never leaves the server, but do not reuse this pattern for secrets.
- The font only defines uppercase letters; `render` raises `KeyError` for any other character.
