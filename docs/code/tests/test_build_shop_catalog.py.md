# tests/test_build_shop_catalog.py

## What this file does

Unit tests for the two offline tools that build the shop data: `tools/build_shop_catalog.py` (reads the game's SWF
graphics libraries to list every clothing item and how many colour slots it has, and attaches prices) and
`tools/fetch_shop_prices.py` (parses the Transformice wiki's shop pages into official prices). Everything runs on tiny
in-memory inputs: one byte for the bit reader, a dict for the sprite tree, a price dict, and a hand-written piece of
wiki text. No files or network are used.

## Where it fits

- Tests: `tools/build_shop_catalog.py` (`Bits`, `color_slots`, `Prices`, `priced`) and `tools/fetch_shop_prices.py`
  (`collect`, which uses `row_templates`, `split_args`, `parse_row`, `price`, `shaman_item_id`).
- Output of these tools in real use: `server/data/shop_catalog.json` and `server/data/shop_prices.json`, loaded by
  `server/shop/catalog.py`.

```mermaid
flowchart LR
    W[wiki Shop pages] --> F[tools/fetch_shop_prices.py] --> SP[server/data/shop_prices.json]
    SWF[tfm-assets SWF libraries] --> B[tools/build_shop_catalog.py]
    SP --> B --> SC[server/data/shop_catalog.json] --> CAT[server/shop/catalog.py]
    T[tests/test_build_shop_catalog.py] -.-> F
    T -.-> B
```

## Key ideas

| Term | Meaning |
|---|---|
| SWF | The Flash file format. Its shape records store numbers packed into a stream of bits, not whole bytes. |
| `ub(n)` / `sb(n)` | Read `n` bits as an unsigned / signed (two's complement) number, most significant bit first. |
| Colour slot | A part of a clothing item the player can recolour. In the SWF it is a child clip named `Couleur<N>_<hex>`; the item has `max N + 1` slots. `slot_*` children are nested sprites that can hold more `Couleur` clips. |
| Item key `(category, index)` | Clothing is grouped by category (0 = head, 1 = eyes, ..., 22 = fur). The JSON keys look like `'0_40'`. |
| Price `[cheese, fraises]` | Two prices: in-game cheese and fraises (strawberries, the paid currency). `0` = not sold for that currency; `None`/`null` = not sold at all. |
| Guessed price | When the wiki has no price for an item, the builder uses the most common price of that category (or of everything) and remembers the key in `prices.guessed`. |
| Wiki template | MediaWiki text like `{{SR|he|1|Propeller hat|500|50|...}}`: `SR` is a shop-row template, fields are separated by `|`. |

## Walkthrough

### Lines 1–4 — imports

```python
import unittest

from tools import build_shop_catalog as builder
from tools import fetch_shop_prices
```

- `build_shop_catalog` is imported as `builder` for brevity; `fetch_shop_prices` keeps its name.

### Lines 7–11 — SwfParsingTest.test_bit_reader

```python
class SwfParsingTest(unittest.TestCase):
    def test_bit_reader(self):
        bits = builder.Bits(bytes([0b10110000]), 0)
        self.assertEqual(bits.ub(1), 1)
        self.assertEqual(bits.sb(3), 3)
```

- `Bits(data, 0)` starts reading at byte 0, bit 0. The data is one byte `0b10110000`.
- `ub(1)` reads the first bit, `1`.
- `sb(3)` reads the next three bits `011` = 3; its top bit is 0, so the signed value is still `+3`. (If the top bit were 1, `sb` would subtract `2**3`.)

### Lines 13–15 — SwfParsingTest.test_color_slots_follow_slot_children

```python
    def test_color_slots_follow_slot_children(self):
        sprites = {1: [(None, 'Couleur0_FF'), (2, 'slot_x')], 2: [(None, 'Couleur2_00')]}
        self.assertEqual(builder.color_slots(sprites, 1), 3)
```

- `sprites` maps a sprite id to its children as `(child sprite id or None, instance name)`.
- Sprite 1 has `Couleur0_FF` (slot index 0) and a child `slot_x` that is sprite 2; sprite 2 has `Couleur2_00` (index 2).
- `color_slots(sprites, 1)` follows the `slot_` child and returns the highest index + 1 = **3**. This mirrors the client's `AnimationLibrary.collectColorClips`.

### Lines 18–22 — PricesTest: the known prices

```python
class PricesTest(unittest.TestCase):
    def test_official_price_not_sold_and_unknown_items(self):
        prices = builder.Prices(
            {(0, 1): [500, 50], (0, 2): [200, 40], (0, 3): [200, 40], (0, 4): None, (22, 2): [6000, 300]}
        )
```

- Known prices: three items in category 0 (one at `[500, 50]`, two at `[200, 40]`), item `(0, 4)` explicitly not sold (`None`), and a fur `(22, 2)` at `[6000, 300]`.
- So the usual price of category 0 is `[200, 40]` (most common), and the overall most common price is also `[200, 40]`.

### Lines 23–25 — PricesTest: priced rows and guesses

```python
        rows = builder.priced([[0, 1, 5], [0, 4, 0], [0, 99, 1], [9, 1, 0]], prices)
        self.assertEqual(rows, [[0, 1, 5, 500, 50], [0, 4, 0, 200, 40], [0, 99, 1, 200, 40], [9, 1, 0, 200, 40]])
        self.assertEqual(prices.guessed, [(0, 4), (0, 99), (9, 1)])
```

- `priced` takes rows `[category, index, colour slots]` and appends `[cheese, fraises]`.
- `[0, 1, 5]`: known, gets `500, 50`.
- `[0, 4, 0]`: known as "not sold" (`None`), so a price is **guessed** from category 0: `200, 40`.
- `[0, 99, 1]`: unknown to the wiki, guessed from category 0.
- `[9, 1, 0]`: category 9 has no known prices at all, so the overall most common price is used.
- `prices.guessed` lists exactly the three keys that were guessed, in order.

### Lines 28–61 — WikiParsingTest.PAGE: sample wiki text

```python
class WikiParsingTest(unittest.TestCase):
    PAGE = """
{{SR|he|1|Propeller hat
|500
|50
|19 Jun 2010
|{{Version|0.26}}
|y
}}
{{SR|he|3|Helmet<ref group="note">Free customization.</ref>
|20
|-
|19 Jun 2010
|{{Version|0.26}}
|y
}}
{{SR|he|40|Party hat
|t=c
|1,500
|150
|1 Jan 2012
|{{Version|1.0}}
}}
{{SR|f|1|Default
|t=-
|1 May 2010
|{{Version|0}}|-}}
{{SR|sb|1|Heart
|1500
|50
|26 Jun 2014
|{{Version|1.173}}
}}
"""
```

- Five `{{SR|...}}` shop rows copied in the wiki's format, each spread over several lines:

| Row | Code | Id | Interesting part |
|---|---|---|---|
| Propeller hat | `he` (head) | 1 | plain prices 500 cheese / 50 fraises |
| Helmet | `he` | 3 | a `<ref>` footnote inside the name, fraise price `-` (not sold for fraises) |
| Party hat | `he` | 40 | `t=c` (collector item, still sold), price written `1,500` |
| Default | `f` (fur) | 1 | `t=-` (not sold), fewer fields |
| Heart | `sb` (shaman object 1 in `SHAMAN_CODES`) | 1 | a shaman object skin |

### Lines 63–66 — WikiParsingTest.test_rows

```python
    def test_rows(self):
        clothing, shaman = fetch_shop_prices.collect([self.PAGE])
        self.assertEqual(clothing, {'0_1': [500, 50], '0_3': [20, 0], '0_40': [1500, 150], '22_1': None})
        self.assertEqual(shaman, {'101': [1500, 50]})
```

- `collect([PAGE])` returns two dicts: clothing and shaman items.
- `'0_1': [500, 50]`: head (`he` → category 0), item 1.
- `'0_3': [20, 0]`: the `<ref>...</ref>` is stripped, and `-` becomes 0.
- `'0_40': [1500, 150]`: `t=c` counts as sold; the comma in `1,500` is removed.
- `'22_1': None`: fur code `f` maps to category 22; `t=-` means not sold.
- Shaman: `sb` is base object 1, skin 1, so its id is `1 * 100 + 1 = 101` → `[1500, 50]`.

### Lines 69–70 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

How the wiki row for the Party hat becomes `'0_40': [1500, 150]`:

1. `row_templates` finds `{{SR|` and the matching `}}` (counting nested `{{...}}` such as `{{Version|1.0}}`).
2. `split_top_level` splits the body on `|` only at nesting depth 0, so `{{Version|1.0}}` stays one field.
3. `split_args` removes `<ref>`s and comments, puts `t=c` in `named` and the rest in `positional`:
   `['he', '40', 'Party hat', '1,500', '150', '1 Jan 2012', '{{Version|1.0}}']`.
4. `parse_row`: `t` is `c` and there are at least 5 positional fields, so the item is sold; prices are fields 3 and 4.
5. `collect` maps `he` to category 0 and stores the key `'0_40'`.

## Gotchas

- A row with both prices 0 (e.g. `-` and `-`) becomes `None` (not sold), not `[0, 0]`.
- Any `t=` value other than empty or `c` means "not sold"; so does a named `a=` field.
- `Prices.get` treats an explicit `None` exactly like a missing key: both are guessed and listed in `guessed`.
- Ties in "most common price" are broken by `Counter.most_common`, i.e. by first insertion order.
- The SWF parsing itself (`read_swf`, LZMA/zlib bodies) is not covered by this file; only the bit reader and the
  colour-slot walk are.
