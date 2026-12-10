# server/shop/catalog.py

**What this file does.** This module describes *what the shop sells*. It loads the shop catalog (every clothing item, every shaman object skin, every banner, with prices and colour slots) from `server/data/shop_catalog.json`, and the "fur badges" table from `server/data/fur_badges.json`. It also holds the small arithmetic the game client uses to turn a `(category, index)` pair into a single numeric item id and back, and the list of items that can only be obtained through a gift code (never bought). It does not know anything about a particular player: what a player *owns* lives in `server/shop/inventory.py`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| Depends on | `server/__init__.py` | `DATA_DIR` (the `server/data/` folder) |
| Depends on | `server/data/shop_catalog.json` | built by `tools/build_shop_catalog.py` from `server/data/shop_prices.json` |
| Depends on | `server/data/fur_badges.json` | fur index -> badge id |
| Used by | `server/app.py` | `Catalog.load()` at start-up, passed into `World` |
| Used by | `server/game/world.py` | stores it as `world.catalog` |
| Used by | `server/shop/inventory.py` | `FUR_CATEGORY`, `CatalogItem`, `clothing_id`, `split_clothing_id` |
| Used by | `server/shop/handlers.py` | `BANNER_PRICE`, `CODE_ONLY_CLOTHING`, `FUR_CATEGORY`, `HIDDEN_UNLESS_OWNED`, `Catalog`, `split_clothing_id` |
| Used by | `server/shop/gift_codes.py` | `CODE_REWARDS` |
| Used by | `server/fashion/handlers.py` | `FUR_CATEGORY`, `clothing_id` |
| Used by | `server/consumables/handlers.py` | `clothing_id` (chest rewards) |
| Used by | `server/commands/player.py` | `CODE_REWARDS`, `REWARD_NAMES` (`/code`) |
| Used by | `server/commands/admin.py`, `tools/gen_codes.py` | `CODE_REWARDS` |
| Used by | `tools/build_shop_catalog.py` | `FUR_CATEGORY`, `LAST_BUILT_IN_FUR` |
| Used by | tests | `tests/test_shop_model.py`, `tests/test_gift_codes.py`, `tests/test_fashion.py` and almost every server test (`Catalog.load()` to build a `World`) |

```mermaid
flowchart LR
    prices[server/data/shop_prices.json] --> build[tools/build_shop_catalog.py]
    build --> json[server/data/shop_catalog.json]
    json --> catalog[server/shop/catalog.py<br/>Catalog.load]
    badges[server/data/fur_badges.json] --> catalog
    app[server/app.py] --> catalog
    catalog --> world[World.catalog]
    world --> shop[server/shop/handlers.py]
    world --> fashion[server/fashion/handlers.py]
    world --> inv[server/shop/inventory.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Clothing category / index | Transformice clothes are grouped in numbered categories (0 = hats, 1 = eyes, ... 11; 22 = furs). Inside a category each item has an index (1, 2, 3...). The shipped catalog uses categories 0–11 and 22. |
| Item id | One integer that encodes `(category, index)`. The client computes it in `ClothingItemDef.computeShopItemId`; this file copies that formula so both sides agree. |
| Fur | The mouse's body skin. Category 22. Fur 1 is the default fur everyone has. |
| Shaman | The player who builds things for the others in a round. Shaman objects (planks, balloons, cannons...) can have cosmetic *skins* bought in the shop. |
| Fraise / strawberries | The premium currency (French *fraise* = strawberry). Cheese is the normal currency, earned in rounds. |
| Fur badge | A profile badge granted when you own a given fur. |
| Banner | A profile banner image sold in the shop. |
| `@dataclass` | A decorator that writes `__init__`, `__repr__` and `__eq__` for a class from its annotated fields. `frozen=True` makes instances read-only (and hashable). `field(default_factory=dict)` gives each instance its own new dict instead of one shared default. |
| `@classmethod` | A method that receives the class (`cls`) instead of an instance; used here as an alternative constructor (`Catalog.load()`). |
| `frozenset` | An immutable set; fast `in` checks. |
| `divmod(a, b)` | Returns `(a // b, a % b)` in one call. |

## Walkthrough

### Lines 1–1 — module docstring
```python
"""Shop catalog (server/data/shop_catalog.json, built by tools/build_shop_catalog.py) and fur badges."""
```
- States the two data sources: the catalog JSON (and which tool builds it) and the fur badges.

### Lines 3–11 — imports
```python
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from server import DATA_DIR
```
- `from __future__ import annotations` makes every type hint a lazy string, so `-> Catalog` can be written inside the `Catalog` class before the class name exists.
- `json`, `logging`, `os` are stdlib: read files, log a warning, join paths.
- `dataclass, field` build the two data classes below.
- `Dict, List, Optional, Tuple` are only for type hints (the code targets older Pythons that lack `dict[int, int]` syntax).
- `DATA_DIR` is `server/data/`, computed in `server/__init__.py` from the package location, so the server finds its data whatever the current directory is.

### Lines 13–18 — logger and constants
```python
log = logging.getLogger(__name__)

FUR_CATEGORY = 22
LAST_BUILT_IN_FUR = 217
BANNER_PRICE = (500, 50)
HIDDEN_UNLESS_OWNED = 10
```
- `log` is a logger named `server.shop.catalog`; used once, to warn when the catalog file is missing.
- `FUR_CATEGORY = 22`: the clothing category number the client uses for furs. Everything fur-specific (badges, default fur, preloading) checks this.
- `LAST_BUILT_IN_FUR = 217`: furs 1–217 ship inside the client's own files; higher fur indexes are separate downloadable SWF (Flash) files the client must be told to preload (see `downloadable_furs`).
- `BANNER_PRICE = (500, 50)`: every banner costs 500 cheese or 50 strawberries (a tuple: cheese first, fraise second).
- `HIDDEN_UNLESS_OWNED = 10`: a "visibility" byte the shop packet sends for an item; the client then hides the item unless the player owns it. Used for gift-code-only items.

### Lines 21–29 — `CatalogItem`
```python
@dataclass(frozen=True)
class CatalogItem:
    """A clothing item (category, index) or a shaman object skin (base object, skin)."""

    category: int
    index: int
    color_slots: int
    cheese_price: int
    fraise_price: int
```
- A frozen (read-only) dataclass: one row of the catalog.
- The same class serves two kinds of things (docstring): a clothing item, where `category`/`index` are the clothing category and index, and a shaman object skin, where `category` is the *base shaman object* id and `index` is the *skin* number.
- `color_slots`: how many colours the player can customise on the item (0 = none).
- `cheese_price` / `fraise_price`: prices; `0` means "not sold for that currency" (see `Inventory.pay`).
- The field order matters: `Catalog.load` builds items with `CatalogItem(*entry)` from 5-element JSON lists in exactly this order.

### Lines 32–34 — `clothing_id`
```python
def clothing_id(category: int, index: int) -> int:
    """client: ClothingItemDef.computeShopItemId"""
    return category * 10000 + index + 10000 if index > 99 else category * 100 + index
```
- Turns `(category, index)` into one integer, copying the client's `ClothingItemDef.computeShopItemId`.
- Small indexes (0–99): `category * 100 + index`. Example: hat category 0, index 5 -> `5`; eyes category 1, index 16 -> `116`.
- Large indexes (100+): `category * 10000 + index + 10000`. Example: fur 218 -> `22 * 10000 + 218 + 10000 = 230218`. The extra `+ 10000` keeps these ids above 9999, so they never collide with the small-index form, and `split_clothing_id` can tell the two forms apart.

### Lines 37–39 — gift-code rewards
```python
CODE_REWARDS = {'japan_expo': (clothing_id(1, 16), clothing_id(3, 32))}
REWARD_NAMES = {'japan_expo': 'Japan Expo'}
CODE_ONLY_CLOTHING = frozenset(item_id for reward_items in CODE_REWARDS.values() for item_id in reward_items)
```
- `CODE_REWARDS` maps a reward name to the tuple of clothing ids a gift code grants. Today only `'japan_expo'`: eyes 16 (id 116) and category 3 item 32 (id 332).
- `REWARD_NAMES` is the human label used in the "Code accepted!" chat message (`server/commands/player.py`).
- `CODE_ONLY_CLOTHING` flattens every reward's ids into one frozenset (`{116, 332}`). These items are listed in the shop as hidden-unless-owned and refused by `sold_clothing`, so they can only come from `/code`.

### Lines 42–45 — `split_clothing_id`
```python
def split_clothing_id(item_id: int) -> Tuple[int, int]:
    if item_id > 9999:
        return divmod(item_id - 10000, 10000)
    return divmod(item_id, 100)
```
- The inverse of `clothing_id`.
- Ids above 9999 are the large-index form: subtract the 10000 offset, then `divmod(…, 10000)` gives `(category, index)`. Example: `230218 -> 220218 -> (22, 218)`.
- Otherwise `divmod(item_id, 100)`: `116 -> (1, 16)`.
- `tests/test_shop_model.py::test_clothing_ids_round_trip` checks both directions.

### Lines 48–50 — `shaman_item_id`
```python
def shaman_item_id(base: int, skin: int) -> int:
    """client: ShamanObjectSkins.composeObjectCode"""
    return base if skin == 0 else clothing_id(base, skin)
```
- Copies the client's `ShamanObjectSkins.composeObjectCode`.
- Skin 0 is the plain object, whose id is just the base object number. Any other skin reuses the clothing formula: base 1, skin 43 -> `143`.

### Lines 53–58 — `Catalog` fields
```python
@dataclass
class Catalog:
    clothing: Dict[int, CatalogItem] = field(default_factory=dict)
    shaman: Dict[int, CatalogItem] = field(default_factory=dict)
    banners: List[int] = field(default_factory=list)
    fur_badges: Dict[int, int] = field(default_factory=dict)
```
- A mutable dataclass holding the whole catalog in memory.
- `clothing`: clothing item id -> `CatalogItem` (1822 items in the shipped data).
- `shaman`: shaman item id -> `CatalogItem` (402 skins shipped).
- `banners`: list of banner ids on sale (9 shipped).
- `fur_badges`: fur index -> badge id.
- Every field has `default_factory`, so `Catalog()` is a valid empty catalog (used when the JSON file is missing).

### Lines 60–75 — `Catalog.load`
```python
    @classmethod
    def load(cls, data_dir: str = DATA_DIR) -> Catalog:
        with open(os.path.join(data_dir, 'fur_badges.json')) as file:
            fur_badges = {int(fur): badge for fur, badge in json.load(file).items()}
        path = os.path.join(data_dir, 'shop_catalog.json')
        if not os.path.isfile(path):
            log.warning('no %s: shop is empty (run tools/build_shop_catalog.py)', path)
            return cls(fur_badges=fur_badges)
        with open(path) as file:
            data = json.load(file)
        return cls(
            clothing={clothing_id(entry[0], entry[1]): CatalogItem(*entry) for entry in data['clothing']},
            shaman={shaman_item_id(entry[0], entry[1]): CatalogItem(*entry) for entry in data['shaman']},
            banners=data.get('banners', []),
            fur_badges=fur_badges,
        )
```
- Alternative constructor; `data_dir` defaults to the real `server/data/` but tests can point elsewhere.
- Lines 62–63: open `fur_badges.json`. JSON object keys are always strings, so `int(fur)` converts them back to integers. This file is required: if it is missing, `open` raises and the server does not start.
- Lines 64–67: if `shop_catalog.json` does not exist (it is generated, not hand-written), log a warning telling the operator which tool to run, and return a catalog with badges but an empty shop. The server still runs.
- Lines 68–69: read the JSON. Its shape is `{"clothing": [[category, index, color_slots, cheese, fraise], ...], "shaman": [[base, skin, color_slots, cheese, fraise], ...], "banners": [1, 2, ...]}`. Example clothing row: `[0, 1, 5, 500, 50]` = hat 1, 5 colour slots, 500 cheese or 50 strawberries.
- Line 71: dict comprehension keyed by `clothing_id(category, index)`; the value is the row unpacked into a `CatalogItem`.
- Line 72: same for shaman skins, keyed by `shaman_item_id(base, skin)`.
- Line 73: `banners` is optional in the JSON (`.get(..., [])`).

### Lines 77–78 — `sold_clothing`
```python
    def sold_clothing(self, item_id: int) -> Optional[CatalogItem]:
        return None if item_id in CODE_ONLY_CLOTHING else self.clothing.get(item_id)
```
- The lookup every *purchase* path uses: returns the item only if it exists and is not a gift-code-only item. Callers: `on_buy_clothing` (shop), outfit pricing and validation in `server/fashion/handlers.py`.
- Code that only needs to *display* an item (for example the catalog packet) reads `self.clothing` directly.

### Lines 80–81 — `fur_badge`
```python
    def fur_badge(self, item: CatalogItem) -> Optional[int]:
        return self.fur_badges.get(item.index) if item.category == FUR_CATEGORY else None
```
- If the item is a fur, return the badge that fur unlocks (or `None` when that fur has no badge); for any other category, `None`. Used after buying clothing to announce the badge.

### Lines 83–89 — `downloadable_furs`
```python
    def downloadable_furs(self) -> List[int]:
        """Furs past the ones built into the client; each is a separate SWF the client must preload."""
        return [
            item.index
            for item in self.clothing.values()
            if item.category == FUR_CATEGORY and item.index > LAST_BUILT_IN_FUR
        ]
```
- Lists the indexes of every catalog fur above 217. These are the furs not built into the client; the login code sends this list (`send_fur_preload` in `server/shop/handlers.py`) so the client downloads them and shop icons are not blank. 185 furs with the shipped data.
- Order follows the dict order of `clothing`, which is the JSON order.

## How it behaves at runtime

1. `python -m server` runs `server/app.py`, which calls `Catalog.load()` once and passes the result to `World(...)`.
2. `Catalog.load` reads `fur_badges.json` and `shop_catalog.json` and builds two dicts keyed by item id.
3. A player logs in: `server/accounts/login.py` calls `send_fur_preload`, which asks `world.catalog.downloadable_furs()`.
4. The player opens the shop: `send_shop` writes every `catalog.clothing` item, marking 116 and 332 with visibility `HIDDEN_UNLESS_OWNED`.
5. The player buys item 116: `catalog.sold_clothing(116)` returns `None` because it is code-only, so the purchase is silently ignored.
6. The player buys fur 218 (id 230218): `sold_clothing` returns the item; after payment `fur_badge(item)` looks up `fur_badges[218]` and, if present, the badge is announced.

## Gotchas

- The catalog is loaded once at start-up. Editing the JSON needs a restart.
- `shop_catalog.json` missing is only a warning (empty shop); `fur_badges.json` missing is a crash.
- `clothing_id` and `split_clothing_id` must stay identical to the client formulas; any change breaks every saved inventory (ids are stored in the database).
- `CatalogItem` is reused for shaman skins, where `category` really means "base object". `Inventory.toggle_shaman_item` relies on that.
- `sold_clothing` vs `clothing`: use `sold_clothing` for anything that charges or grants by purchase, otherwise code-only items leak into the shop.
- Shaman item ids go into 2-byte `short` fields in packets. The largest shipped id is 30104, so it fits, but a base object of 4 or more with a skin index of 100 or more would not fit.
- Adding a reward to `CODE_REWARDS` automatically hides its items from the shop and makes it accepted by `/gencode` and `tools/gen_codes.py`; remember a `REWARD_NAMES` entry too, or `/code` will raise `KeyError` when building its message.
