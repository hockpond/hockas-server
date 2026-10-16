# tools/build_shop_catalog.py

What this file does: builds `server/data/shop_catalog.json`, the list of everything the private server's shop sells. The official server sends its own catalog, which we do not have, so this script derives one from what the game client can actually draw: it opens the Flash graphics libraries (`.swf` files) from a local `tfm-assets` mirror, parses their binary structure with a small hand-written SWF reader, and collects every clothing item, fur and shaman object skin, together with how many colour slots each one has. It then attaches prices from `server/data/shop_prices.json` (made by `tools/fetch_shop_prices.py`), guessing a usual price where the wiki has none, and lists the available profile banners.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Called by | a human | `python3 tools/build_shop_catalog.py` (after `tfm-assets/tools/mirror.py`) |
| Depends on | `server/shop/catalog.py` | `FUR_CATEGORY` (22) and `LAST_BUILT_IN_FUR` (217) |
| Reads | `server/data/shop_prices.json` | official prices, from `tools/fetch_shop_prices.py` |
| Reads | `../tfm-assets/assets/www.transformice.com/images/...` (or `$TFM_ASSETS`) | the client's SWF libraries and banner PNGs |
| Writes | `server/data/shop_catalog.json` | loaded by `Catalog.load()` in `server/shop/catalog.py` at server start |
| Tested by | `tests/test_build_shop_catalog.py` | `Bits` bit reader, `color_slots`, `Prices` + `priced` (and `fetch_shop_prices.collect`) |

```mermaid
flowchart LR
    assets[(tfm-assets: x_bibliotheques/*.swf, fourrures/, chamanes/, x_banniere/)] --> b[tools/build_shop_catalog.py]
    prices[server/data/shop_prices.json] --> b
    catalog_py[server/shop/catalog.py constants] --> b
    b --> out[server/data/shop_catalog.json]
    out --> load[server/shop/catalog.py Catalog.load]
```

## Key ideas

- **SWF**: the Adobe Flash file format. It holds graphics, animations and code. Layout: an 8-byte header (`FWS` uncompressed, `CWS` zlib-compressed, `ZWS` LZMA-compressed; then version byte and total uncompressed length), then a body: a frame-size rectangle, frame rate and frame count, then a list of **tags**.
- **Tag**: a typed record. Its header is a 16-bit little-endian number: top 10 bits = tag code, bottom 6 bits = length. Length `0x3F` (63) means "long tag": the real length follows as 32 bits.

  | Tag code | Name | Used for |
  |---|---|---|
  | 0 | End | end of a tag list |
  | 26 | PlaceObject2 | put a child object on a sprite's timeline (may have an instance name) |
  | 39 | DefineSprite | a movie clip, with its own nested tag list |
  | 70 | PlaceObject3 | like PlaceObject2 with extra fields |
  | 76 | SymbolClass | maps ActionScript class names (e.g. `$Costume_0_1`) to character ids |

- **Character id**: the number a SWF uses to refer to a defined shape/sprite.
- **Bit fields**: some SWF structures (rectangle, matrix, colour transform) are packed bit by bit, not byte by byte, most significant bit first. The `Bits` class reads them. `ub(n)` = unsigned n-bit value, `sb(n)` = signed (two's complement: if the top bit is set, the value is negative).
- **Bit mask**: a number used with `&` to test individual flag bits, e.g. `flags & 0x02`.
- **Colour slots**: clothing in Transformice can be recoloured. The client finds child clips named `Couleur<N>_<hex>` (French "colour") inside the item clip, also inside children named `slot_*`; the number of slots is the highest `N` + 1. This script copies that rule from the client (`AnimationLibrary.collectColorClips`).
- **Clothing id**: category (slot) + index. Category 22 is furs (the mouse's body skin). Furs up to 217 are built into the client; later furs are separate `fourrures/f<id>.swf` files.
- **Shaman object skins**: the shaman (the player who builds objects to help others reach the cheese) can buy skins for objects; files `chamanes/o<base>,<skin>.swf`.
- **Banner**: a profile background image, `x_banniere/<id>.png`.
- **`Counter`**: a dict subclass from `collections` that counts things; `most_common(1)` gives the top one.

## Walkthrough

### Lines 1–12 — shebang and docstring

```python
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
```

- Summarizes the three sources of items and where prices come from. `AnimationLibrary.collectColorClips` and `FurLoader.isFurLoaded` are names of functions in the decompiled client that these rules mirror.

### Lines 14–23 — imports

```python
from __future__ import annotations

import json
import lzma
import os
import re
import struct
import sys
import zlib
from collections import Counter
```

- `zlib` and `lzma` decompress `CWS`/`ZWS` SWFs; `struct` reads binary numbers; `re` matches symbol and file names; `Counter` finds the usual price.

### Lines 25–27 — repo root and server constants

```python
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server.shop.catalog import FUR_CATEGORY, LAST_BUILT_IN_FUR  # noqa: E402
```

- Repo root on `sys.path` so `server` imports; `FUR_CATEGORY = 22`, `LAST_BUILT_IN_FUR = 217`, shared with the server so the two never disagree.

### Lines 29–33 — paths

```python
ASSETS = os.environ.get('TFM_ASSETS', os.path.join(ROOT, '..', 'tfm-assets', 'assets'))
LIBS = os.path.join(ASSETS, 'www.transformice.com', 'images', 'x_bibliotheques')
BANNERS = os.path.join(ASSETS, 'www.transformice.com', 'images', 'x_transformice', 'x_banniere')
OUT = os.path.join(ROOT, 'server', 'data', 'shop_catalog.json')
PRICES = os.path.join(ROOT, 'server', 'data', 'shop_prices.json')
```

- `ASSETS`: the mirror of the official asset site; by default a sibling checkout `../tfm-assets/assets`, override with `TFM_ASSETS`.
- `LIBS`: the graphics libraries folder (`x_bibliotheques` = "libraries"), with subfolders `fourrures` (furs) and `chamanes` (shamans).
- `BANNERS`: profile banner PNGs.
- `OUT`, `PRICES`: output and price input.

### Lines 35–41 — SWF constants

```python
SWF_HEADER_SIZE = 8
TAG_END = 0
TAG_PLACE_OBJECT2 = 26
TAG_DEFINE_SPRITE = 39
TAG_PLACE_OBJECT3 = 70
TAG_SYMBOL_CLASS = 76
LONG_TAG_LENGTH = 0x3F
```

- Header size and the tag codes from the table above; `0x3F` marks a long tag.

### Lines 43–49 — PlaceObject flag bits

```python
PLACE_HAS_CHARACTER = 0x02
PLACE_HAS_MATRIX = 0x04
PLACE_HAS_COLOR_TRANSFORM = 0x08
PLACE_HAS_RATIO = 0x10
PLACE_HAS_NAME = 0x20
PLACE3_HAS_CLASS_NAME = 0x08
PLACE3_HAS_IMAGE = 0x10
```

- Bits of the PlaceObject flags byte that say which optional fields follow, in this order: character id, transform matrix, colour transform, ratio, instance name. (0x01 "move", 0x40 "clip depth" and 0x80 "clip actions" come after the name, so they are not needed.)
- `PLACE3_*`: bits of PlaceObject3's second flags byte: "has class name" and "has image", which decide whether a class-name string sits right after the depth.

### Lines 51–53 — naming rules

```python
COLOR_CLIP_PREFIX = 'Couleur'
SLOT_CLIP_PREFIX = 'slot_'
SKIN_ID_SPLIT = 10000
```

- Child names that mark a colour slot or a sub-slot to recurse into, and the threshold used to unpack big shaman skin ids.

### Lines 56–72 — `Bits`

```python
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
```

- A reader over `data` starting at byte `pos`; it tracks a **bit** position.
- `ub(count)`: for each bit: byte index `bit >> 3` (divide by 8), bit inside the byte `7 - (bit & 7)` (most significant first), take it with `& 1`, shift it into `value`.
- `sb(count)`: read unsigned, then if the top bit (`value >> (count - 1)`) is 1, subtract `2^count` to get the negative value. `count == 0` returns 0.
- `aligned()`: the next whole byte position after the bits read (round up). SWF structures always end byte-aligned.
- Test: on `0b10110000`, `ub(1)` = 1, then `sb(3)` reads `011` = 3.

### Lines 75–92 — `swf_body`

```python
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
```

- Returns the uncompressed body and the offset of the first tag.
- Line 78: signature (3 bytes) and the total uncompressed file length (bytes 4–7, little-endian; byte 3 is the Flash version, unused).
- Lines 79–80: uncompressed SWF.
- Lines 81–82: zlib-compressed after the 8-byte header.
- Lines 83–87: LZMA SWF: bytes 8–11 compressed size (ignored), 12–16 the 5 LZMA "properties" bytes, then a raw LZMA stream without the usual `.lzma` header. `lzma._decode_filter_properties` (a private CPython helper) turns the 5 bytes into a filter description; then a raw decompressor reads up to `length - 8` bytes.
- Lines 88–89: anything else is not a SWF.
- Lines 90–92: the body begins with the stage RECT: 5 bits saying how many bits (`rect_bits`) each of its 4 values uses. Its size in bytes is `(5 + 4 * rect_bits)` bits rounded up. Then 2 bytes frame rate + 2 bytes frame count: `+ 4`.

### Lines 95–106 — `tags`

```python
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
```

- A generator over a tag list from `pos` to `end`, yielding `(code, start of tag body, body length)`.
- Line 99: split the 16-bit header: `>> 6` gives the code, `& 0x3F` the short length.
- Lines 100–102: long tag: 32-bit length follows.
- Lines 103–104: yield, then skip the body.
- Lines 105–106: stop after an End tag (it closes both the file and each sprite's inner list).

### Lines 109–111 — `cstring`

```python
def cstring(data, pos):
    end = data.index(b'\0', pos)
    return data[pos:end].decode('utf8', 'replace'), end + 1
```

- Reads a zero-terminated string (C style), returns it and the position after the `\0`.

### Lines 114–135 — skipping packed structures

```python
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
```

- We only need names and character ids, but must skip over the variable-size fields before them.
- `skip_bit_pair`: a 5-bit size `n`, then two `n`-bit values.
- `skip_matrix` (MATRIX): optional scale pair (if first bit is 1), optional rotate/skew pair, then the always-present translate pair; returns the next byte position.
- `skip_cxform_alpha` (colour transform with alpha): "has add terms" bit, "has multiply terms" bit, 4-bit size `n`, then 4 values (red, green, blue, alpha) of `n` bits for each present term set. One big `ub` call skips them all (Python integers have no size limit).

### Lines 138–160 — `placement`

```python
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
```

- Reads a child placement: which character is placed and under which instance name (e.g. `Couleur0_FF8800`).
- Lines 140–143: one flags byte for PlaceObject2, two for PlaceObject3.
- Line 144: skip the 2-byte depth (layer).
- Lines 145–146: PlaceObject3 may have a class-name string here; skip it.
- Lines 147–150: optional 16-bit character id.
- Lines 151–156: skip matrix, colour transform and ratio if present.
- Lines 157–159: optional instance name.
- A placement that only moves an existing child has no character id; `char` is `None`.

### Lines 163–171 — `symbol_classes`

```python
def symbol_classes(data, pos):
    classes = {}
    count = struct.unpack_from('<H', data, pos)[0]
    pos += 2
    for _ in range(count):
        char = struct.unpack_from('<H', data, pos)[0]
        name, pos = cstring(data, pos + 2)
        classes[name] = char
    return classes
```

- SymbolClass tag body: a count, then `count` pairs of (character id, class name). Returns `{class name: character id}`, e.g. `{'$Costume_0_1': <character id>}`.

### Lines 174–179 — `sprite_children`

```python
def sprite_children(data, pos, length):
    return [
        placement(data, child_pos, child_code)
        for child_code, child_pos, _ in tags(data, pos + 4, pos + length)
        if child_code in (TAG_PLACE_OBJECT2, TAG_PLACE_OBJECT3)
    ]
```

- A DefineSprite body is: sprite id (2 bytes), frame count (2 bytes), then a nested tag list. Skips those 4 bytes and returns `[(child char id, child name), ...]` for every placement on the sprite's timeline (all frames together).

### Lines 182–192 — `read_swf`

```python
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
```

- Walks the top-level tags of one SWF and returns the two maps everything else needs. Other tags (shapes, bitmaps, code) are skipped.

### Lines 195–211 — `color_slots`

```python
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
```

- Lines 197–201: `seen` avoids infinite loops if sprites reference each other, and avoids counting the same sprite twice. (A fresh set per top-level call; the default is `None`, not `set()`, because a mutable default would be shared between calls.)
- Line 203: the slot digit is right after `Couleur` (index 7).
- Lines 204–206: unnamed children are irrelevant.
- Lines 207–208: `Couleur<N>...` -> at least `N + 1` slots. Only **one** digit is read.
- Lines 209–210: `slot_*` children are searched recursively.
- Unknown sprite ids (`sprites.get(char, [])`) give 0.
- Test: sprite 1 has `Couleur0_FF` and `slot_x` -> sprite 2 with `Couleur2_00`, so the result is 3.

### Lines 214–221 — small helpers

```python
def split_shaman_item_id(item_id):
    if item_id >= SKIN_ID_SPLIT:
        return divmod(item_id - SKIN_ID_SPLIT, SKIN_ID_SPLIT)
    return divmod(item_id, 100)


def most_common_price(counts):
    return list(counts.most_common(1)[0][0])
```

- `split_shaman_item_id`: reverse of `fetch_shop_prices.shaman_item_id`: `101` -> `(1, 1)`; `20120` -> `(1, 120)`.
- `most_common_price`: the most frequent `(cheese, fraises)` tuple in a `Counter`, as a list. Raises `IndexError` on an empty counter.

### Lines 224–241 — `Prices`

```python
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
```

- `known`: `{(group, index): [cheese, fraises] or None}`. "Group" is the clothing category or the shaman base object.
- Lines 228–233: count how often each price appears per group and overall (prices become tuples because lists cannot be dict keys).
- Line 234: `usual[group]` = the most common price of that group.
- Line 235: `overall` = the most common price of all.
- Lines 237–241: `get` returns the official price if known and sold; otherwise records the key in `guessed` and returns the group's usual price, or the overall usual price for an unknown group.
- Test (`PricesTest`): known `(0,1) [500,50]`, `(0,2)` and `(0,3) [200,40]`, `(0,4) None`, `(22,2) [6000,300]`. Usual for group 0 is `[200, 40]` (2 votes), overall too. `(0,4)` (not sold), `(0,99)` (unknown) and `(9,1)` (unknown group) all get `[200, 40]` and are listed in `guessed`.

### Lines 244–249 — `load_prices`

```python
def load_prices(path=PRICES):
    with open(path) as file:
        data = json.load(file)
    clothing = {tuple(map(int, key.split('_'))): price for key, price in data['clothing'].items()}
    shaman = {split_shaman_item_id(int(key)): price for key, price in data['shaman'].items()}
    return Prices(clothing), Prices(shaman)
```

- Reads `shop_prices.json` and converts string keys back to tuples: `"0_1"` -> `(0, 1)`, `"101"` -> `(1, 1)`. Returns one `Prices` for clothing and one for shaman skins.

### Lines 252–253 — `priced`

```python
def priced(rows, prices):
    return [[group, index, slots, *prices.get(group, (group, index))] for group, index, slots in rows]
```

- Appends `cheese, fraises` to every `[group, index, slots]` row: `[0, 1, 5]` -> `[0, 1, 5, 500, 50]`. This 5-element row is exactly the field order of `CatalogItem(category, index, color_slots, cheese_price, fraise_price)` in `server/shop/catalog.py`.

### Lines 256–269 — `scan_libraries`

```python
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
```

- Reads every `.swf` directly in `x_bibliotheques` (not subfolders), in sorted order.
- Lines 263–265: a class named `$Costume_<category>_<index>` is a clothing item; store its colour slot count. If two libraries define the same item, the later file (alphabetically) wins.
- Lines 266–268: classes named like `_Corps_<n>_<fur>_...` (`Corps` = "body") are body parts drawn for a fur; any fur id up to 217 seen there is a built-in fur.
- Returns `{(category, index): slots}` and a set of built-in fur ids.

### Lines 272–274 — `scan_fur_files`

```python
def scan_fur_files():
    matches = (re.fullmatch(r'f(\d+)\.swf', filename) for filename in os.listdir(os.path.join(LIBS, 'fourrures')))
    return {int(match[1]) for match in matches if match}
```

- Every `fourrures/f<id>.swf` file is a downloadable fur; only the file name is checked, the SWF is not opened.

### Lines 277–285 — `scan_shaman_skins`

```python
def scan_shaman_skins():
    skins = []
    for filename in os.listdir(os.path.join(LIBS, 'chamanes')):
        match = re.fullmatch(r'o(\d+),(\d+)\.swf', filename)
        if match:
            classes, sprites = read_swf(os.path.join(LIBS, 'chamanes', filename))
            slots = max([color_slots(sprites, char) for char in classes.values()] or [0])
            skins.append([int(match[1]), int(match[2]), slots])
    return sorted(skins)
```

- For each `chamanes/o<base>,<skin>.swf`, open it and take the largest colour slot count of any exported class (`or [0]` handles a file with no classes, since `max([])` would fail).
- Returns sorted `[base, skin, slots]` rows, e.g. `[1, 43, 7]`.

### Lines 288–290 — `banner_ids`

```python
def banner_ids():
    stems = (filename[:-4] for filename in os.listdir(BANNERS) if filename.endswith('.png'))
    return sorted(int(stem) for stem in stems if stem.isdigit())
```

- Banner ids from `x_banniere/<id>.png`; non-numeric names are ignored. Banners are priced by the server itself (`BANNER_PRICE` in `server/shop/catalog.py`), so no price here.

### Lines 293–304 — `build`

```python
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
```

- Line 294–295: built-in furs + downloadable furs.
- Line 296: prices.
- Line 297: clothing rows sorted by (category, index).
- Line 298: fur rows in category 22 with 0 colour slots; fur ids 0 and 1 are skipped (the code does not say why; presumably the free default fur, which is not sold).
- Lines 299–303: the catalog document.
- Line 304: also return every key that got a guessed price.

### Lines 307–312 — `main`

```python
def main():
    catalog, guessed = build()
    with open(OUT, 'w') as file:
        json.dump(catalog, file)
    print(f'{len(catalog["clothing"])} clothing/fur items, {len(catalog["shaman"])} shaman skins -> {OUT}')
    print(f"{len(guessed)} items without an official price got their category's usual price")
```

- Writes compact JSON (one line, no indentation) and prints two summary lines.

Output structure (values from the committed file):

```json
{"clothing": [[0, 1, 5, 500, 50], [0, 2, 1, 200, 40], [0, 3, 2, 20, 0], ...],
 "shaman": [[1, 43, 7, 1500, 50], [1, 44, 7, 1500, 50], ...],
 "banners": [1, 2, 3, 4, 5, ...]}
```

The committed file has 1822 clothing/fur rows, 402 shaman skins and 9 banners. Each row is `[category or base, index or skin, colour slots, cheese, fraises]`.

### Lines 315–316 — entry point

```python
if __name__ == '__main__':
    main()
```

## How it behaves at runtime

1. You mirror the official assets (`tfm-assets/tools/mirror.py`) and refresh prices (`tools/fetch_shop_prices.py`).
2. `python3 tools/build_shop_catalog.py`:
   - opens every library SWF, decompresses it, walks its tags, finds the class `$Costume_0_1` -> its character id -> that sprite's children named `Couleur0_...` .. `Couleur4_...` -> 5 slots -> row `[0, 1, 5]` (the committed catalog does list `[0, 1, 5, ...]`);
   - finds built-in and downloadable furs, and shaman skin files;
   - looks up `(0, 1)` in the prices -> `[500, 50]` -> `[0, 1, 5, 500, 50]`;
   - writes `shop_catalog.json` and prints e.g. `1822 clothing/fur items, 402 shaman skins -> ...` and the number of guessed prices.
3. At the next start, `Catalog.load()` turns each row into a `CatalogItem` keyed by the client's item id (`clothing_id(category, index)`), and the shop packets list them.

## Gotchas

- **Needs the assets mirror** at `../tfm-assets/assets` or `$TFM_ASSETS`; otherwise `os.listdir` raises `FileNotFoundError`. Without the output file the server starts with an empty shop and logs a warning.
- **Not-sold items become sellable**: items the wiki marks `null` (not sold) still get a row with the group's usual price. Code-only rewards are hidden later by the server (`CODE_ONLY_CLOTHING` in `server/shop/catalog.py`), not here.
- **Uses a private CPython API** `lzma._decode_filter_properties` for `ZWS` files; a future Python could rename it.
- **Only one digit** of `Couleur<N>` is read, so 10+ colour slots would be miscounted.
- The SWF reader handles only the tags it needs; a malformed SWF raises `struct.error` / `ValueError` and stops the whole build.
- `most_common_price` on an empty price file raises `IndexError` (no sold item at all).
- `shop_prices.json` must exist; it is read with no fallback.
- `Couleur` and `slot_` naming rules come from the client; if the client changes, colour slot counts will silently be wrong.
