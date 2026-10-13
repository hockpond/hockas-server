"""Registration captcha: random letters drawn as a bitmap with a small built-in 5x7 font (client: InCaptcha)."""
from __future__ import annotations

import random
import struct
import zlib

LETTERS = 4
SCALE = 3
LETTER_WIDTH = 6
GLYPH_WIDTH = 5
FONT = {
    'A': (14, 17, 17, 31, 17, 17, 17), 'B': (30, 17, 17, 30, 17, 17, 30), 'C': (14, 17, 16, 16, 16, 17, 14),
    'D': (30, 17, 17, 17, 17, 17, 30), 'E': (31, 16, 16, 30, 16, 16, 31), 'F': (31, 16, 16, 30, 16, 16, 16),
    'G': (14, 17, 16, 23, 17, 17, 15), 'H': (17, 17, 17, 31, 17, 17, 17), 'J': (7, 2, 2, 2, 2, 18, 12),
    'K': (17, 18, 20, 24, 20, 18, 17), 'L': (16, 16, 16, 16, 16, 16, 31), 'M': (17, 27, 21, 21, 17, 17, 17),
    'N': (17, 17, 25, 21, 19, 17, 17), 'P': (30, 17, 17, 30, 16, 16, 16), 'R': (30, 17, 17, 30, 20, 18, 17),
    'S': (15, 16, 16, 14, 1, 1, 30), 'T': (31, 4, 4, 4, 4, 4, 4), 'U': (17, 17, 17, 17, 17, 17, 14),
    'V': (17, 17, 17, 17, 17, 10, 4), 'W': (17, 17, 17, 21, 21, 21, 10), 'X': (17, 17, 10, 4, 10, 17, 17),
    'Y': (17, 17, 10, 4, 4, 4, 4), 'Z': (31, 1, 2, 4, 8, 16, 31),
}
INK, PAPER = 0xFF000000, 0xFFFFFFFF


def new_text() -> str:
    return ''.join(random.choices(list(FONT), k=LETTERS))


def render(text: str) -> bytes:
    """zlib(varint colour mode 0, width, height, pixel count, ARGB pixels), as InCaptcha reads it."""
    columns, rows = LETTERS * LETTER_WIDTH + 3, 11
    ink = set()
    for i, letter in enumerate(text):
        top = random.randint(1, 3)
        for y, glyph_row in enumerate(FONT[letter]):
            ink |= {(2 + i * LETTER_WIDTH + x, top + y) for x in range(GLYPH_WIDTH) if glyph_row >> (4 - x) & 1}
    width, height = columns * SCALE, rows * SCALE
    pixels = [INK if (x // SCALE, y // SCALE) in ink else PAPER for y in range(height) for x in range(width)]
    return zlib.compress(b'\x00' + struct.pack('>HHH', width, height, len(pixels))
                         + struct.pack(f'>{len(pixels)}I', *pixels))
