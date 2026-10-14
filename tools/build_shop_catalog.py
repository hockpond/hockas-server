#!/usr/bin/env python3
"""Build server/shop_catalog.json from the graphics libraries in the tfm-assets checkout (run its tools/mirror.py first).

The real server sends the shop catalog itself; we derive it from what the client can actually draw:
- clothing: every `$Costume_<category>_<index>` symbol in the x_bibliotheques libraries; its colour slot
  count is the number of `Couleur<N>_<hex>` children (the same rule as AnimationLibrary.collectColorClips)
- furs (category 22): ids drawn by the built-in fur libraries (<= 217, FurLoader.isFurLoaded) plus every fourrures/f<id>.swf
- shaman object skins: every chamanes/o<base>,<skin>.swf
Prices are not in any client file: they come from server/shop_prices.json (official prices, written by
tools/fetch_shop_prices.py). Items it lists as not sold are left out of the shop; items it doesn't know
(newer than the wiki) get the most common official price of their category.
"""
import json, lzma, os, re, struct, zlib
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.environ.get('TFM_ASSETS', os.path.join(ROOT, '..', 'tfm-assets', 'assets'))
LIBS = os.path.join(ASSETS, 'www.transformice.com', 'images', 'x_bibliotheques')
BANNERS = os.path.join(ASSETS, 'www.transformice.com', 'images', 'x_transformice', 'x_banniere')
OUT = os.path.join(ROOT, 'server', 'shop_catalog.json')
PRICES = os.path.join(ROOT, 'server', 'shop_prices.json')
BUILTIN_FUR_MAX = 217


class Bits:
    def __init__(self, data, pos):
        self.data, self.bit = data, pos * 8

    def ub(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | (self.data[self.bit >> 3] >> (7 - (self.bit & 7)) & 1)
            self.bit += 1
        return v

    def sb(self, n):
        v = self.ub(n)
        return v - (1 << n) if n and v >> (n - 1) else v

    def aligned(self):
        return (self.bit + 7) >> 3


def swf_body(path):
    with open(path, 'rb') as f:
        raw = f.read()
    sig, length = raw[:3], struct.unpack('<I', raw[4:8])[0]
    if sig == b'FWS':
        body = raw[8:]
    elif sig == b'CWS':
        body = zlib.decompress(raw[8:])
    elif sig == b'ZWS':  # LZMA: 4-byte compressed size, 5-byte props, then raw stream
        props = raw[12:17]
        dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[lzma._decode_filter_properties(lzma.FILTER_LZMA1, props)])
        body = dec.decompress(raw[17:], length - 8)
    else:
        raise ValueError(f'{path}: not a SWF')
    nbits = body[0] >> 3
    return body, ((5 + nbits * 4) + 7) // 8 + 4  # skip RECT frame size + frame rate/count


def tags(data, pos, end):
    while pos < end:
        code_len = struct.unpack_from('<H', data, pos)[0]
        pos += 2
        code, length = code_len >> 6, code_len & 0x3F
        if length == 0x3F:
            length = struct.unpack_from('<I', data, pos)[0]
            pos += 4
        yield code, pos, length
        pos += length
        if code == 0:
            return


def cstring(data, pos):
    end = data.index(b'\0', pos)
    return data[pos:end].decode('utf8', 'replace'), end + 1


def skip_matrix(data, pos):
    b = Bits(data, pos)
    if b.ub(1):
        n = b.ub(5); b.ub(n); b.ub(n)
    if b.ub(1):
        n = b.ub(5); b.ub(n); b.ub(n)
    n = b.ub(5); b.ub(n); b.ub(n)
    return b.aligned()


def skip_cxform_alpha(data, pos):
    b = Bits(data, pos)
    add, mult, n = b.ub(1), b.ub(1), None
    n = b.ub(4)
    b.ub(n * 4 * (add + mult))
    return b.aligned()


def placement(data, pos, code):
    """(character id or None, instance name or None) of a PlaceObject2/3 tag."""
    flags = data[pos]
    flags2 = data[pos + 1] if code == 70 else 0
    pos += 2 if code == 70 else 1
    pos += 2  # depth
    if code == 70 and (flags2 & 0x08 or (flags2 & 0x10 and flags & 0x02)):
        _, pos = cstring(data, pos)
    char = None
    if flags & 0x02:
        char = struct.unpack_from('<H', data, pos)[0]
        pos += 2
    if flags & 0x04:
        pos = skip_matrix(data, pos)
    if flags & 0x08:
        pos = skip_cxform_alpha(data, pos)
    if flags & 0x10:
        pos += 2
    name = None
    if flags & 0x20:
        name, pos = cstring(data, pos)
    return char, name


def read_swf(path):
    """{class name: character id}, {sprite id: [(child char id, child name)]}"""
    data, pos = swf_body(path)
    classes, sprites = {}, {}
    for code, p, length in tags(data, pos, len(data)):
        if code == 76:  # SymbolClass
            count = struct.unpack_from('<H', data, p)[0]
            q = p + 2
            for _ in range(count):
                char = struct.unpack_from('<H', data, q)[0]
                name, q = cstring(data, q + 2)
                classes[name] = char
        elif code == 39:  # DefineSprite
            sid = struct.unpack_from('<H', data, p)[0]
            children = []
            for c2, p2, _ in tags(data, p + 4, p + length):
                if c2 in (26, 70):
                    children.append(placement(data, p2, c2))
            sprites[sid] = children
    return classes, sprites


def color_slots(sprites, char, seen=None):
    """Highest Couleur<N> index + 1 inside char, following slot_* children like collectColorClips."""
    seen = seen or set()
    if char in seen:
        return 0
    seen.add(char)
    count = 0
    for child, name in sprites.get(char, []):
        if not name:
            continue
        if name.startswith('Couleur') and name[7:8].isdigit():
            count = max(count, int(name[7]) + 1)
        elif name.startswith('slot_') and child is not None:
            count = max(count, color_slots(sprites, child, seen))
    return count


def shaman_item_id(base, skin):
    """Same as catalog.shaman_item_id (client: ShamanObjectSkins.composeObjectCode)."""
    return base * 10000 + skin + 10000 if skin > 99 else base * 100 + skin


class Prices:
    """Official [cheese, fraises] per item; `None` = not sold; unknown items get their category's usual price
    (or the most common price overall for a category the wiki doesn't list)."""

    def __init__(self, known):
        self.known = known
        self.usual = {}
        by_group, overall = {}, Counter()
        for key, price in known.items():
            if price is not None:
                by_group.setdefault(key[0], Counter())[tuple(price)] += 1
                overall[tuple(price)] += 1
        for group, counts in by_group.items():
            self.usual[group] = list(counts.most_common(1)[0][0])
        self.overall = list(overall.most_common(1)[0][0])
        self.guessed = []

    def get(self, group, key):
        """[cheese, fraises] for `key`, or None when the item is officially not sold."""
        if key in self.known:
            return self.known[key]
        self.guessed.append(key)
        return self.usual.get(group, self.overall)


def load_prices(path=PRICES):
    with open(path) as f:
        data = json.load(f)
    clothing = {tuple(map(int, key.split('_'))): price for key, price in data['clothing'].items()}
    shaman = {}
    for key, price in data['shaman'].items():
        item_id = int(key)
        base = (item_id - 10000) // 10000 if item_id > 9999 else item_id // 100
        skin = (item_id - 10000) % 10000 if item_id > 9999 else item_id % 100
        shaman[(base, skin)] = price
    return Prices(clothing), Prices(shaman)


def priced(rows, prices):
    """[group, index, slots] rows -> [group, index, slots, cheese, fraises], dropping items that aren't sold."""
    out = []
    for group, index, slots in rows:
        price = prices.get(group, (group, index))
        if price is not None:
            out.append([group, index, slots, *price])
    return out


def build():
    clothing, furs, shaman = {}, set(), []
    for f in sorted(os.listdir(LIBS)):
        if not f.endswith('.swf'):
            continue
        classes, sprites = read_swf(os.path.join(LIBS, f))
        for name, char in classes.items():
            m = re.fullmatch(r'\$Costume_(\d+)_(\d+)', name)
            if m:
                clothing[(int(m[1]), int(m[2]))] = color_slots(sprites, char)
            m = re.match(r'_Corps_\d+_(\d+)_', name)  # _<part clip name>_<fur>_<variant>
            if m and int(m[1]) <= BUILTIN_FUR_MAX:
                furs.add(int(m[1]))
    for f in os.listdir(os.path.join(LIBS, 'fourrures')):
        m = re.fullmatch(r'f(\d+)\.swf', f)
        if m:
            furs.add(int(m[1]))
    for f in os.listdir(os.path.join(LIBS, 'chamanes')):
        m = re.fullmatch(r'o(\d+),(\d+)\.swf', f)
        if m:
            classes, sprites = read_swf(os.path.join(LIBS, 'chamanes', f))
            slots = max([color_slots(sprites, c) for c in classes.values()] or [0])
            shaman.append([int(m[1]), int(m[2]), slots])
    clothing_prices, shaman_prices = load_prices()
    catalog = {
        'clothing': priced([[cat, idx, slots] for (cat, idx), slots in sorted(clothing.items())]
                           + [[22, fur, 0] for fur in sorted(furs) if fur > 1], clothing_prices),
        'shaman': priced([[base, skin, slots] for base, skin, slots in sorted(shaman)], shaman_prices),
        'banners': sorted(int(f[:-4]) for f in os.listdir(BANNERS) if f.endswith('.png') and f[:-4].isdigit()),
    }
    return catalog, clothing_prices.guessed + shaman_prices.guessed


def main():
    catalog, guessed = build()
    with open(OUT, 'w') as f:
        json.dump(catalog, f)
    print(f"{len(catalog['clothing'])} clothing/fur items, {len(catalog['shaman'])} shaman skins -> {OUT}")
    print(f"{len(guessed)} items without an official price got their category's usual price")


if __name__ == '__main__':
    main()
