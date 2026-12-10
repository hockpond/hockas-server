# server/data/shop_prices.json

**What this file does.** It holds the **official shop prices** (in cheese and fraises) of clothing, furs and shaman-object skins, downloaded from the Transformice fan wiki by `tools/fetch_shop_prices.py` — the only tool in the repo that goes online. The game server never reads it directly: `tools/build_shop_catalog.py` merges these prices into `server/data/shop_catalog.json`, which is what the server loads. Keep it in the repo so the catalog can be rebuilt offline.

## Where it fits

| Direction | File | How |
|---|---|---|
| written by | `tools/fetch_shop_prices.py` | fetches 12 wiki pages (`Shop/Fur`, `Shop/Head`, ..., `Shop/Shaman`) through the MediaWiki API, parses `{{SR|...}}` row templates, writes with `indent=0, sort_keys=True` |
| read by | `tools/build_shop_catalog.py` | `load_prices()` → two `Prices` objects (clothing, shaman) used to price every row |
| not read by | `server/` | the running server only reads `shop_catalog.json` |
| tested by | `tests/test_build_shop_catalog.py` | `fetch_shop_prices.collect` on a sample wiki page (`test_rows`) |

```mermaid
flowchart LR
    wiki[(transformice.fandom.com/wiki/Shop/*)] -->|tools/fetch_shop_prices.py| prices[server/data/shop_prices.json]
    prices -->|load_prices| build[tools/build_shop_catalog.py]
    assets[(tfm-assets SWFs)] --> build
    build --> catalog[server/data/shop_catalog.json]
    catalog --> server[server/shop/catalog.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Cheese / fraises | The two in-game currencies; fraises (strawberries) are the premium one. |
| `[cheese, fraises]` | A price pair. `0` for one side = not sold for that currency. |
| `null` | The wiki lists the item but it is **not sold** in the shop (event item, collector-only with other tag, etc.). |
| Wiki row template | Lines like `{{SR|he|1|Name|500|50|...}}` on the wiki: shop code, item number, name, cheese, fraises, then extra fields. |
| `indent=0` | Python's `json.dump` puts every value on its own line without indentation — easy to diff, hence 9335 lines. |
| `sort_keys=True` | Object keys sorted as **strings**, so `"0_10"` comes before `"0_2"`. |

## Walkthrough

### The `clothing` object

### Lines 1–6 — Start of the file and the first clothing price

```json
{
"clothing": {
"0_1": [
500,
50
],
```

- Top level keys (sorted): `clothing`, `fetched`, `note`, `shaman`, `source`.
- `clothing` keys are `"<category>_<index>"`. `"0_1"` = head item 1, price 500 cheese or 50 fraises.
- Category numbers come from the wiki's shop codes (`CLOTHING_CODES` in the tool): `he` 0 head, `ey` 1 eyes, `ea` 2 ears, `m` 3 mouth, `n` 4 neck, `hs` 5 hair style, `ta` 6 tail, `co` 7 contact lenses, `ha` 8 hands, `tt` 11 tattoo, `f` 22 fur.
- 1707 clothing keys: furs 338, head 327, hair 171, ears 168, contacts 156, neck 128, hands 122, mouth 105, tail 99, eyes 67, tattoo 26.

### Line 367 — An item that is not sold

```json
"0_182": null,
```

- `null`: listed on the wiki but not sold. 66 clothing entries are `null`.

A price with `0` on one side, for example `"0_3": [20, 0]` (head item 3: 20 cheese, not buyable with fraises).

How the tool decides (`parse_row` in `tools/fetch_shop_prices.py`):

- sold only if the row has no `a=` argument, its `t=` is empty or `c` (collector, still sold), and it has at least 5 positional fields;
- prices `"-"` or non-numeric become `0`; commas are removed (`"1,500"` → 1500);
- `[0, 0]` becomes `null`.

### Metadata and the `shaman` object

### Lines 6632–6640 — End of clothing, metadata, start of shaman prices

```json
]
},
"fetched": "2026-10-15",
"note": "[cheese, fraises]; 0 = not sold for that currency; null = not sold in the shop",
"shaman": {
"1002": [
2000,
50
],
```

- `fetched`: date of the download (ISO format).
- `note`: a reminder of the value format, written by the tool itself.
- `shaman` keys are **shaman item ids** as strings, computed by the tool as `base*100 + skin` (skin ≤ 99) or `base*10000 + skin + 10000` (skin > 99). `"1002"` = object 10, skin 2.
- Base objects from the wiki codes (`SHAMAN_CODES`): `sb` 1 small box, `lb` 2 large box, `sp` 3 small plank, `lp` 4 large plank, `bl` 6 ball, `tr` 7 trampoline, `a` 10 anvil, `ca` 17 cannon, `bn` 28 balloon (names inferred from the codes; the tool only stores numbers).
- 674 shaman entries, none `null`.

### End of the file

### Lines 9329–9335 — Last shaman price and `source`

```json
"730": [
200,
10
]
},
"source": "https://transformice.fandom.com/wiki/Shop"
}
```

- `source`: the wiki page family the data came from.
- The file has no trailing newline (`json.dump` does not add one).

## How it behaves at runtime

The game server does not touch this file. The flow is offline:

1. `python tools/fetch_shop_prices.py` → prints e.g. `1707 clothing/fur items (1641 sold), 674 shaman skins (674 sold)` and rewrites this file.
2. `python tools/build_shop_catalog.py` → `load_prices()` turns `"0_1"` into the tuple key `(0, 1)` and `"1002"` into `(10, 2)` via `split_shaman_item_id`.
3. For each item found in the SWFs, the builder uses the known price, or, if the key is missing **or `null`**, the most common price of that category (`Prices.get`), and counts it as guessed.
4. Restart the server to load the new `shop_catalog.json`.

## Gotchas

- Not read by the server: editing prices here has no effect until the catalog is rebuilt.
- `null` means "not sold" on the wiki, but the builder still gives such items a guessed price, so they *are* buyable on this server.
- Keys sort as strings (`"0_10"` before `"0_2"`), so do not expect numeric order when reading.
- The fetch overwrites the whole file; any manual tweak is lost on the next fetch.
- Wiki markup changes can break `parse_row`; `tests/test_build_shop_catalog.py` pins the expected parsing of a sample page.
