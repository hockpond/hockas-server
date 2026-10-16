# server/data/shop_catalog.json

**What this file does.** It is the **shop catalog**: every clothing item, fur and shaman-object skin the server offers, with how many colour slots it has and its price in cheese and fraises, plus the list of banner ids. The real Transformice server sends this catalog to the client itself, so this private server must provide one. It is built by `tools/build_shop_catalog.py` from what the client can actually draw (the graphics libraries in the sibling `tfm-assets` checkout) combined with official prices from `server/data/shop_prices.json`. The file is a single line of compact JSON (about 50 KB, no trailing newline).

## Where it fits

| Direction | File | How |
|---|---|---|
| written by | `tools/build_shop_catalog.py` | scans SWF libraries for `$Costume_<category>_<index>` symbols, fur files and shaman skin files, adds prices, writes with `json.dump` (no indent) |
| read by | `server/shop/catalog.py` | `Catalog.load()` → `Catalog.clothing`, `Catalog.shaman`, `Catalog.banners` |
| loaded at | `server/app.py` (`Catalog.load()` passed to `World`) and many tests (`Catalog.load()` at module level) | |
| used by | `server/shop/handlers.py` | `write_clothing_catalog`, `write_shaman_catalog`, `write_banners`, purchases, `downloadable_furs` preload |
| tested by | `tests/test_shop_model.py`, `tests/test_build_shop_catalog.py` | lookups of real entries; builder parsing |

```mermaid
flowchart LR
    assets[(../tfm-assets/assets SWF libraries)] --> build[tools/build_shop_catalog.py]
    prices[server/data/shop_prices.json] --> build
    build --> json[server/data/shop_catalog.json]
    json -->|Catalog.load| catalog[shop/catalog.py]
    catalog --> shop[shop/handlers.py shop packets]
```

## Key ideas

| Term | Meaning |
|---|---|
| Clothing category | Which body slot: 0 head, 1 eyes, 2 ears, 3 mouth, 4 neck, 5 hair style, 6 tail, 7 contact lenses, 8 hands, 9 and 10 (one item each), 11 tattoo, 22 fur. |
| Index | The item number inside its category. |
| Clothing id | One integer for (category, index): `category*100 + index` when index ≤ 99, else `category*10000 + index + 10000` (`clothing_id` in `server/shop/catalog.py`, copied from the client). |
| Colour slots | How many parts of the item the player can recolour. Counted from `Couleur<N>_<hex>` child clips in the SWF; furs always get 0. |
| Shaman object skin | An alternative look for a shaman object (base object type + skin number). Id: the base alone for skin 0, otherwise the same formula as clothing (`shaman_item_id`). |
| Banner | A profile banner image; all banners cost the fixed `BANNER_PRICE = (500, 50)`. |
| SWF | Adobe Flash file; the client's graphics are stored in them. |

## Walkthrough

The file is one JSON object with three keys:

```json
{"clothing": [[0, 1, 5, 500, 50], [0, 2, 1, 200, 40], ...],
 "shaman":   [[1, 43, 7, 1500, 50], [1, 44, 7, 1500, 50], ...],
 "banners":  [1, 2, 3, 4, 5, 6, 7, 8, 9]}
```

### `clothing` — 1822 rows

Each row is `[category, index, color_slots, cheese_price, fraise_price]`, the exact field order of `CatalogItem` (loaded with `CatalogItem(*entry)`).

| Example row | Meaning | Clothing id |
|---|---|---|
| `[0, 1, 5, 500, 50]` | head item 1, 5 colour slots, 500 cheese or 50 fraises | `1` |
| `[0, 3, 2, 20, 0]` | head item 3, costs 20 cheese, fraise price 0 = cannot be bought with fraises | `3` |
| `[0, 101, 3, 300, 40]` | head item 101 (index > 99) | `0*10000 + 101 + 10000 = 10101` |
| `[22, 27, 0, 6000, 350]` | fur 27 (furs always 0 slots) | `2227` |
| `[9, 1, 0, 6500, 450]`, `[10, 1, 0, 6500, 450]` | the only items in categories 9 and 10 | `901`, `1001` |

Rows per category: 22 (fur) 400, 0 → 342, 5 → 177, 2 → 174, 7 → 156, 4 → 135, 8 → 126, 3 → 109, 6 → 102, 1 → 71, 11 → 28, 9 → 1, 10 → 1.

Fur rows come from two sources in the builder: furs drawn by built-in libraries (index ≤ 217, `LAST_BUILT_IN_FUR`) and every `fourrures/f<id>.swf` file. Fur 1 is skipped (`if fur > 1`), presumably because it is the default fur everybody has.

### `shaman` — 402 rows

Each row is `[base object, skin, color_slots, cheese_price, fraise_price]`, one per `chamanes/o<base>,<skin>.swf` file.

| Example row | Meaning | Shaman item id |
|---|---|---|
| `[1, 43, 7, 1500, 50]` | skin 43 of object 1 | `143` |
| `[1, 100, 6, 1500, 50]` | skin 100 of object 1 | `1*10000 + 100 + 10000 = 20100` |

### `banners` — 9 ids

Banner ids found as `<number>.png` in `x_banniere`. Prices are not stored; `BANNER_PRICE` in `catalog.py` applies to all.

### What the server sends

`write_clothing_catalog` in `server/shop/handlers.py` turns each clothing row into: category (short), index (short), colour slots (byte), `False`, a visibility byte (`HIDDEN_UNLESS_OWNED = 10` for code-only items such as the Japan Expo rewards, else 0), cheese price (int), fraise price (int), `False`.

## How it behaves at runtime

1. `server/app.py` calls `Catalog.load()` once at startup. If this file is missing it logs `no ... shop is empty (run tools/build_shop_catalog.py)` and starts with an empty shop (fur badges still load).
2. A player opens the shop; the server sends the whole catalog, prices included.
3. The player buys head item 1 with fraises: `Inventory.pay` takes 50 fraises (a price of 0 would refuse that currency), the item id `1` joins the wardrobe.
4. To rebuild: `python tools/fetch_shop_prices.py` (optional, online), then `python tools/build_shop_catalog.py` (needs `../tfm-assets/assets` or `TFM_ASSETS`), then restart.

## Gotchas

- Generated file: edit `shop_prices.json` or the assets and rebuild instead of editing by hand.
- Prices for items the wiki marks as **not sold** (`null` in `shop_prices.json`) or does not list at all are *guessed* by the builder: it uses the most common price of the same category. For example head item 182 is `null` in the prices file but `[0, 182, 5, 400, 40]` here. The builder prints how many prices it guessed.
- The row order matters only for readability; the loader indexes by computed id. Two rows that compute to the same id would overwrite each other.
- The client must have the graphics for every listed item; the builder guarantees this by only listing what it found in the SWFs.
- Code-only items (`CODE_ONLY_CLOTHING`) are in the catalog but cannot be bought (`sold_clothing` hides them).
