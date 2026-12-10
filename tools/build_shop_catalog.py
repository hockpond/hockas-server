#!/usr/bin/env python3
"""Build server/data/shop_catalog.json from the graphics libraries in the tfm-assets checkout
(run its tools/mirror.py first).

The real server sends the shop catalog itself; we derive it from what the client can actually draw:
- clothing: every `$Costume_<category>_<index>` symbol in the x_bibliotheques libraries; its colour slot
  count is the number of `Couleur<N>_<hex>` children (the same rule as AnimationLibrary.collectColorClips)
- furs (category 22): ids drawn by the built-in fur libraries (<= 217, FurLoader.isFurLoaded) plus every
  fourrures/f<id>.swf
- shaman object skins: every chamanes/o<base>,<skin>.swf
Prices come from server/data/shop_prices.json (tools/fetch_shop_prices.py).
"""

from __future__ import annotations

import json
import lzma
import os
import re
import struct
import sys
import zlib
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server.shop.catalog import FUR_CATEGORY, LAST_BUILT_IN_FUR  # noqa: E402

ASSETS = os.environ.get('TFM_ASSETS', os.path.join(ROOT, '..', 'tfm-assets', 'assets'))
LIBS = os.path.join(ASSETS, 'www.transformice.com', 'images', 'x_bibliotheques')
BANNERS = os.path.join(ASSETS, 'www.transformice.com', 'images', 'x_transformice', 'x_banniere')
OUT = os.path.join(ROOT, 'server', 'data', 'shop_catalog.json')
PRICES = os.path.join(ROOT, 'server', 'data', 'shop_prices.json')

SWF_HEADER_SIZE = 8
TAG_END = 0
TAG_PLACE_OBJECT2 = 26
TAG_DEFINE_SPRITE = 39
TAG_PLACE_OBJECT3 = 70
TAG_SYMBOL_CLASS = 76
LONG_TAG_LENGTH = 0x3F

PLACE_HAS_CHARACTER = 0x02
PLACE_HAS_MATRIX = 0x04
PLACE_HAS_COLOR_TRANSFORM = 0x08
PLACE_HAS_RATIO = 0x10
PLACE_HAS_NAME = 0x20
PLACE3_HAS_CLASS_NAME = 0x08
PLACE3_HAS_IMAGE = 0x10

COLOR_CLIP_PREFIX = 'Couleur'
SLOT_CLIP_PREFIX = 'slot_'
SKIN_ID_SPLIT = 10000


class Bits:
    def __init__(self, data, pos):
        self.data, self.bit = data, pos * 8

    def ub(self, count):
        value = 0
        for _ in range(count):
            value = (value << 1) | (self.data[self.bit >> 3] >> (7 - (self.bit & 7)) & 1)
            self.bit += 1
        return value

    def sb(self, count):
        value = self.ub(count)
        return value - (1 << count) if count and value >> (count - 1) else value

    def aligned(self):
        return (self.bit + 7) >> 3


def swf_body(path):
    with open(path, 'rb') as file:
        raw = file.read()
    signature, length = raw[:3], struct.unpack('<I', raw[4:8])[0]
    if signature == b'FWS':
        body = raw[SWF_HEADER_SIZE:]
    elif signature == b'CWS':
        body = zlib.decompress(raw[SWF_HEADER_SIZE:])
    elif signature == b'ZWS':  # LZMA: 4-byte compressed size, 5-byte props, then raw stream
        props = raw[12:17]
        lzma_filter = lzma._decode_filter_properties(lzma.FILTER_LZMA1, props)
        decompressor = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[lzma_filter])
        body = decompressor.decompress(raw[17:], length - SWF_HEADER_SIZE)
    else:
        raise ValueError(f'{path}: not a SWF')
    rect_bits = body[0] >> 3
    rect_bytes = (5 + rect_bits * 4 + 7) // 8
    return body, rect_bytes + 4  # skip RECT frame size + frame rate/count


def tags(data, pos, end):
    while pos < end:
        code_and_length = struct.unpack_from('<H', data, pos)[0]
        pos += 2
        code, length = code_and_length >> 6, code_and_length & LONG_TAG_LENGTH
        if length == LONG_TAG_LENGTH:
            length = struct.unpack_from('<I', data, pos)[0]
            pos += 4
        yield code, pos, length
        pos += length
        if code == TAG_END:
            return


def cstring(data, pos):
    end = data.index(b'\0', pos)
    return data[pos:end].decode('utf8', 'replace'), end + 1


def skip_bit_pair(bits):
    count = bits.ub(5)
    bits.ub(count)
    bits.ub(count)


def skip_matrix(data, pos):
    bits = Bits(data, pos)
    if bits.ub(1):
        skip_bit_pair(bits)
    if bits.ub(1):
        skip_bit_pair(bits)
    skip_bit_pair(bits)
    return bits.aligned()


def skip_cxform_alpha(data, pos):
    bits = Bits(data, pos)
    has_add, has_mult = bits.ub(1), bits.ub(1)
    count = bits.ub(4)
    bits.ub(count * 4 * (has_add + has_mult))
    return bits.aligned()


def placement(data, pos, code):
    """(character id or None, instance name or None) of a PlaceObject2/3 tag."""
    is_place3 = code == TAG_PLACE_OBJECT3
    flags = data[pos]
    flags3 = data[pos + 1] if is_place3 else 0
    pos += 2 if is_place3 else 1
    pos += 2  # depth
    if is_place3 and (flags3 & PLACE3_HAS_CLASS_NAME or (flags3 & PLACE3_HAS_IMAGE and flags & PLACE_HAS_CHARACTER)):
        _, pos = cstring(data, pos)
    char = None
    if flags & PLACE_HAS_CHARACTER:
        char = struct.unpack_from('<H', data, pos)[0]
        pos += 2
    if flags & PLACE_HAS_MATRIX:
        pos = skip_matrix(data, pos)
    if flags & PLACE_HAS_COLOR_TRANSFORM:
        pos = skip_cxform_alpha(data, pos)
    if flags & PLACE_HAS_RATIO:
        pos += 2
    name = None
    if flags & PLACE_HAS_NAME:
        name, pos = cstring(data, pos)
    return char, name


def symbol_classes(data, pos):
    classes = {}
    count = struct.unpack_from('<H', data, pos)[0]
    pos += 2
    for _ in range(count):
        char = struct.unpack_from('<H', data, pos)[0]
        name, pos = cstring(data, pos + 2)
        classes[name] = char
    return classes


def sprite_children(data, pos, length):
    return [
        placement(data, child_pos, child_code)
        for child_code, child_pos, _ in tags(data, pos + 4, pos + length)
        if child_code in (TAG_PLACE_OBJECT2, TAG_PLACE_OBJECT3)
    ]


def read_swf(path):
    """{class name: character id}, {sprite id: [(child char id, child name)]}"""
    data, pos = swf_body(path)
    classes, sprites = {}, {}
    for code, tag_pos, length in tags(data, pos, len(data)):
        if code == TAG_SYMBOL_CLASS:
            classes.update(symbol_classes(data, tag_pos))
        elif code == TAG_DEFINE_SPRITE:
            sprite_id = struct.unpack_from('<H', data, tag_pos)[0]
            sprites[sprite_id] = sprite_children(data, tag_pos, length)
    return classes, sprites


def color_slots(sprites, char, seen=None):
    """Highest Couleur<N> index + 1 inside char, following slot_* children like collectColorClips."""
    if seen is None:
        seen = set()
    if char in seen:
        return 0
    seen.add(char)
    count = 0
    digit_at = len(COLOR_CLIP_PREFIX)
    for child, name in sprites.get(char, []):
        if not name:
            continue
        if name.startswith(COLOR_CLIP_PREFIX) and name[digit_at : digit_at + 1].isdigit():
            count = max(count, int(name[digit_at]) + 1)
        elif name.startswith(SLOT_CLIP_PREFIX) and child is not None:
            count = max(count, color_slots(sprites, child, seen))
    return count


def split_shaman_item_id(item_id):
    if item_id >= SKIN_ID_SPLIT:
        return divmod(item_id - SKIN_ID_SPLIT, SKIN_ID_SPLIT)
    return divmod(item_id, 100)


def most_common_price(counts):
    return list(counts.most_common(1)[0][0])


class Prices:
    def __init__(self, known):
        self.known = known
        self.guessed = []
        by_group, overall = {}, Counter()
        for key, price in known.items():
            if price is not None:
                group = key[0]
                by_group.setdefault(group, Counter())[tuple(price)] += 1
                overall[tuple(price)] += 1
        self.usual = {group: most_common_price(counts) for group, counts in by_group.items()}
        self.overall = most_common_price(overall)

    def get(self, group, key):
        if self.known.get(key) is not None:
            return self.known[key]
        self.guessed.append(key)
        return self.usual.get(group, self.overall)


def load_prices(path=PRICES):
    with open(path) as file:
        data = json.load(file)
    clothing = {tuple(map(int, key.split('_'))): price for key, price in data['clothing'].items()}
    shaman = {split_shaman_item_id(int(key)): price for key, price in data['shaman'].items()}
    return Prices(clothing), Prices(shaman)


def priced(rows, prices):
    return [[group, index, slots, *prices.get(group, (group, index))] for group, index, slots in rows]


def scan_libraries():
    clothing, furs = {}, set()
    for filename in sorted(os.listdir(LIBS)):
        if not filename.endswith('.swf'):
            continue
        classes, sprites = read_swf(os.path.join(LIBS, filename))
        for name, char in classes.items():
            costume = re.fullmatch(r'\$Costume_(\d+)_(\d+)', name)
            if costume:
                clothing[(int(costume[1]), int(costume[2]))] = color_slots(sprites, char)
            fur_part = re.match(r'_Corps_\d+_(\d+)_', name)  # _<part clip name>_<fur>_<variant>
            if fur_part and int(fur_part[1]) <= LAST_BUILT_IN_FUR:
                furs.add(int(fur_part[1]))
    return clothing, furs


def scan_fur_files():
    matches = (re.fullmatch(r'f(\d+)\.swf', filename) for filename in os.listdir(os.path.join(LIBS, 'fourrures')))
    return {int(match[1]) for match in matches if match}


def scan_shaman_skins():
    skins = []
    for filename in os.listdir(os.path.join(LIBS, 'chamanes')):
        match = re.fullmatch(r'o(\d+),(\d+)\.swf', filename)
        if match:
            classes, sprites = read_swf(os.path.join(LIBS, 'chamanes', filename))
            slots = max([color_slots(sprites, char) for char in classes.values()] or [0])
            skins.append([int(match[1]), int(match[2]), slots])
    return sorted(skins)


def banner_ids():
    stems = (filename[:-4] for filename in os.listdir(BANNERS) if filename.endswith('.png'))
    return sorted(int(stem) for stem in stems if stem.isdigit())


def build():
    clothing, furs = scan_libraries()
    furs |= scan_fur_files()
    clothing_prices, shaman_prices = load_prices()
    clothing_rows = [[category, index, slots] for (category, index), slots in sorted(clothing.items())]
    fur_rows = [[FUR_CATEGORY, fur, 0] for fur in sorted(furs) if fur > 1]
    catalog = {
        'clothing': priced(clothing_rows + fur_rows, clothing_prices),
        'shaman': priced(scan_shaman_skins(), shaman_prices),
        'banners': banner_ids(),
    }
    return catalog, clothing_prices.guessed + shaman_prices.guessed


def main():
    catalog, guessed = build()
    with open(OUT, 'w') as file:
        json.dump(catalog, file)
    print(f'{len(catalog["clothing"])} clothing/fur items, {len(catalog["shaman"])} shaman skins -> {OUT}')
    print(f"{len(guessed)} items without an official price got their category's usual price")


if __name__ == '__main__':
    main()
