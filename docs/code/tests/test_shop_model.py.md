# tests/test_shop_model.py

What this file does: pure unit tests (no server, no network) for the shop's data model: how clothing and shaman-item ids are encoded, that the shipped catalog file loads with the expected entries, which furs give a badge or must be downloaded by the client, and how a player's `Inventory` behaves — starting money and look, the look string with colours, paying with cheese or strawberries, wearing/removing clothes and furs, one skin per shaman object, banners, fur badges, and saving/loading the inventory through JSON.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `server/shop/catalog.py` (`FUR_CATEGORY`, `LAST_BUILT_IN_FUR`, `Catalog`, `CatalogItem`, `clothing_id`, `shaman_item_id`, `split_clothing_id`), `server/shop/inventory.py` (`DEFAULT_FUR`, `STARTING_CHEESE`, `STARTING_FRAISE`, `Inventory`) |
| Data files read | `server/data/shop_catalog.json` (built by `tools/build_shop_catalog.py`), `server/data/fur_badges.json` |
| Real users of the tested code | `server/shop/handlers.py` (buy/equip packets), `server/fashion/handlers.py`, `server/game/player.py` (`Inventory`, `look_string`, `save_inventory`), `server/accounts/login.py` (`Inventory.from_saved`), `server/progression/handlers.py` (badges on profile), `server/commands/player.py` (gift codes add clothing) |
| How it is run | `python3 -m unittest discover -s tests -p test_shop_model.py` |

```mermaid
flowchart LR
    T[tests/test_shop_model.py] --> CA[shop/catalog.py]
    T --> IN[shop/inventory.py]
    IN --> CA
    CA --> J[(data/shop_catalog.json, fur_badges.json)]
    SH[shop/handlers.py] --> IN
    PL[game/player.py] --> IN
```

## Key ideas

- **Clothing id**: one integer for "item `index` of `category`". The client's formula (`ClothingItemDef.computeShopItemId`): `category * 100 + index` when `index <= 99`, else `category * 10000 + index + 10000`. `split_clothing_id` reverses it (values above 9999 use the second form).
- **Categories**: 0–11 are the 12 worn clothing slots (`CLOTHING_SLOTS = 12`). `FUR_CATEGORY = 22` is fur (the mouse's body colour/pattern); a fur is not worn in a slot but replaces `fur`.
- **Shaman item id**: a skin for a shaman object (e.g. a box or plank). Skin 0 is the base object itself (`id = base`); other skins use the clothing formula with the base object as category.
- **`CatalogItem(category, index, color_slots, cheese_price, fraise_price)`**: a frozen dataclass (read-only record). A price of 0 means "not sold for that currency". Strawberries ("fraises") are the premium currency.
- **Look string**: `fur;slot0,slot1,...,slot11`, each slot is an item index (0 = nothing) optionally followed by `_` and `+`-separated hex colours: `7;5_ff0000+ff00,0,...`.
- **Fur badges**: some furs give a profile badge; `fur_badges.json` maps fur index → badge id (fur 27 → badge 2).
- **Downloadable furs**: furs above `LAST_BUILT_IN_FUR = 217` are separate files the client must preload.
- **dataclass equality**: `Inventory` is a `@dataclass`, so `==` compares every field. That lets the JSON test compare whole inventories.

## Walkthrough

### Lines 1–13 — imports

```python
import json
import unittest

from server.shop.catalog import (
    FUR_CATEGORY,
    LAST_BUILT_IN_FUR,
    Catalog,
    CatalogItem,
    clothing_id,
    shaman_item_id,
    split_clothing_id,
)
from server.shop.inventory import DEFAULT_FUR, STARTING_CHEESE, STARTING_FRAISE, Inventory
```

- Line 1: to check the saved inventory survives a JSON round trip.
- Lines 4–12: catalog constants, classes and id helpers.
- Line 13: inventory defaults (`DEFAULT_FUR = 1`, starting money 0/0) and the class.

### Lines 15–19 — a tiny shaman catalog

```python
SHAMAN = {
    143: CatalogItem(1, 43, 7, 300, 30),
    144: CatalogItem(1, 44, 7, 300, 30),
    201: CatalogItem(2, 1, 0, 300, 30),
}
```

- Two skins (43 and 44) of shaman object 1, and skin 1 of object 2. Keys are the shaman item ids (`shaman_item_id(1, 43) == 143`). For shaman items, `category` holds the base object.

### Lines 22–26 — clothing ids round trip

```python
class ItemIdTest(unittest.TestCase):
    def test_clothing_ids_round_trip(self):
        for category, index in ((0, 5), (3, 99), (3, 150), (22, 400)):
            with self.subTest(category=category, index=index):
                self.assertEqual(split_clothing_id(clothing_id(category, index)), (category, index))
```

- Covers both encodings: indexes up to 99 (`305`... style) and above 99 (`40150` for `(3, 150)`), including the fur category. `subTest` reports which pair failed.

### Lines 28–32 — known ids

```python
    def test_known_ids(self):
        self.assertEqual(clothing_id(22, 27), 2227)
        self.assertEqual(shaman_item_id(1, 43), 143)
        self.assertEqual(shaman_item_id(1, 0), 1)
        self.assertEqual(shaman_item_id(1, 150), 20150)
```

- Line 29: fur 27 is item 2227.
- Line 30: skin 43 of object 1 is 143.
- Line 31: skin 0 is the plain object id 1.
- Line 32: skin 150 uses the large formula: `1*10000 + 150 + 10000 = 20150`.

### Lines 35–41 — the shipped catalog loads

```python
class CatalogTest(unittest.TestCase):
    catalog = Catalog.load()

    def test_shipped_catalog_loads(self):
        self.assertTrue(self.catalog.clothing and self.catalog.shaman and self.catalog.banners)
        self.assertEqual(self.catalog.clothing[1], CatalogItem(0, 1, 5, 500, 50))
        self.assertEqual(self.catalog.clothing[clothing_id(0, 3)].fraise_price, 0)
```

- Line 36: loaded once as a class attribute, shared by the tests.
- Line 39: clothing, shaman items and banners are all non-empty. If `shop_catalog.json` were missing, `Catalog.load` logs a warning and returns an empty shop, and this fails.
- Line 40: the first JSON entry `[0, 1, 5, 500, 50]`: category 0 item 1, 5 colour slots, 500 cheese or 50 strawberries.
- Line 41: item `(0, 3)` has strawberry price 0 (cheese only).

### Lines 43–45 — fur badges

```python
    def test_fur_badges(self):
        self.assertEqual(self.catalog.fur_badge(CatalogItem(FUR_CATEGORY, 27, 0, 500, 50)), 2)
        self.assertIsNone(self.catalog.fur_badge(CatalogItem(0, 27, 0, 200, 20)))
```

- Line 44: fur 27 gives badge 2 (from `fur_badges.json`).
- Line 45: the same index 27 in a non-fur category gives no badge.

### Lines 47–50 — downloadable furs

```python
    def test_downloadable_furs(self):
        furs = self.catalog.downloadable_furs()
        self.assertTrue(furs)
        self.assertTrue(all(fur > LAST_BUILT_IN_FUR for fur in furs))
```

- There is at least one, and all are above 217 (these are preloaded via `send_fur_preload` at login).

### Lines 53–57 — new inventory

```python
class InventoryTest(unittest.TestCase):
    def test_starts_with_default_outfit_and_money(self):
        inventory = Inventory()
        self.assertEqual((inventory.cheese, inventory.strawberries), (STARTING_CHEESE, STARTING_FRAISE))
        self.assertEqual(inventory.look_string(), '1;0,0,0,0,0,0,0,0,0,0,0,0')
```

- Default money, fur 1, and 12 empty slots.

### Lines 59–62 — look string with colours

```python
    def test_look_string_with_colours(self):
        inventory = Inventory(fur=7, clothing={clothing_id(0, 5): [0xFF0000, 0x00FF00]})
        inventory.worn[0] = 5
        self.assertEqual(inventory.look_string(), '7;5_ff0000+ff00,0,0,0,0,0,0,0,0,0,0,0')
```

- Line 60: fur 7, owns item `(0, 5)` with two custom colours (red, green).
- Line 61: wear it in slot 0.
- Line 62: colours are written in lower-case hex without zero padding (`0x00FF00` → `ff00`). Colours come from the owned item, looked up by the worn slot and index.

### Lines 64–70 — paying

```python
    def test_pay(self):
        inventory = Inventory(cheese=100, strawberries=10)
        self.assertTrue(inventory.pay(False, 100, 50))
        self.assertFalse(inventory.pay(False, 1, 0))
        self.assertFalse(inventory.pay(True, 0, 11))
        self.assertTrue(inventory.pay(True, 999, 10))
        self.assertEqual((inventory.cheese, inventory.strawberries), (0, 0))
```

- `pay(use_strawberries, cheese_price, fraise_price)`.
- Line 66: pay 100 cheese with exactly 100: allowed (the check is `<=`).
- Line 67: now 0 cheese; 1 cheese is too much.
- Line 68: 11 strawberries with only 10: refused.
- Line 69: pay 10 strawberries; the cheese price is irrelevant.
- Line 70: both currencies are now empty.

### Lines 72–76 — zero price means not for sale in that currency

```python
    def test_zero_price_means_not_sold_for_that_currency(self):
        inventory = Inventory(cheese=100, strawberries=10)
        self.assertFalse(inventory.pay(True, 20, 0))
        self.assertFalse(inventory.pay(False, 0, 5))
        self.assertEqual((inventory.cheese, inventory.strawberries), (100, 10))
```

- A price of 0 must not mean "free": paying with strawberries for a cheese-only item and vice versa is refused, and nothing is deducted.

### Lines 78–87 — wearing and removing clothes and fur

```python
    def test_toggle_clothing_and_fur(self):
        inventory = Inventory()
        inventory.toggle_clothing(clothing_id(3, 150))
        self.assertEqual(inventory.worn[3], 150)
        inventory.toggle_clothing(clothing_id(3, 150))
        self.assertEqual(inventory.worn[3], 0)
        inventory.toggle_clothing(clothing_id(FUR_CATEGORY, 40))
        self.assertEqual(inventory.fur, 40)
        inventory.toggle_clothing(clothing_id(FUR_CATEGORY, 40))
        self.assertEqual(inventory.fur, DEFAULT_FUR)
```

- Lines 80–83: equipping the same item twice puts it on then takes it off (slot back to 0). Uses an index above 99 to cover the large id form.
- Lines 84–87: a fur replaces `fur`; toggling it again goes back to the default fur 1.
- `toggle_clothing` does not check ownership; the packet handler does that.

### Lines 89–96 — one skin per shaman object

```python
    def test_one_skin_per_shaman_object(self):
        inventory = Inventory()
        inventory.toggle_shaman_item(143, SHAMAN)
        inventory.toggle_shaman_item(201, SHAMAN)
        inventory.toggle_shaman_item(144, SHAMAN)
        self.assertEqual(inventory.equipped_shaman_items, {144, 201})
        inventory.toggle_shaman_item(144, SHAMAN)
        self.assertEqual(inventory.equipped_shaman_items, {201})
```

- Lines 91–92: equip skin 43 of object 1 and skin 1 of object 2.
- Lines 93–94: equipping skin 44 of object 1 removes skin 43 (same base object) but keeps object 2's skin.
- Lines 95–96: toggling an equipped skin removes it.

### Lines 98–103 — banner toggle

```python
    def test_banner_toggle(self):
        inventory = Inventory(banners=[3])
        inventory.toggle_banner(3)
        self.assertEqual(inventory.banner, 3)
        inventory.toggle_banner(3)
        self.assertEqual(inventory.banner, 0)
```

- A banner is the profile background; selecting the current one again clears it (0).

### Lines 105–107 — badges come from owned furs

```python
    def test_badges_come_from_owned_furs(self):
        inventory = Inventory(clothing={clothing_id(FUR_CATEGORY, 27): None, clothing_id(0, 27): None})
        self.assertEqual(inventory.badges({27: 2}), [2])
```

- Owning fur 27 gives badge 2. Owning a normal item with index 27 gives nothing. `None` colours means default colours.

### Lines 109–123 — saved form round trips through JSON

```python
    def test_saved_form_round_trips_through_json(self):
        inventory = Inventory(
            cheese=12,
            strawberries=3,
            fur=40,
            clothing={clothing_id(0, 5): [1, 2], 101: None},
            shaman_items={143: [5]},
            equipped_shaman_items={143},
            banners=[1, 2],
            banner=2,
        )
        inventory.worn[0] = 5
        saved = json.loads(json.dumps(inventory.to_dict({})))
        self.assertEqual(Inventory.from_saved(12, 3, saved), inventory)
        self.assertEqual(saved['look'], inventory.look_string())
```

- Lines 110–120: an inventory using every field.
- Line 121: `to_dict` produces the form saved in the database (money is stored in separate columns, so it is not in the dict). Passing it through `json.dumps`/`loads` proves it is JSON-safe: dicts are stored as lists of `[key, value]` pairs because JSON object keys would turn the integer ids into strings; the set becomes a sorted list.
- Line 122: rebuilding with the same money gives an equal inventory (all fields).
- Line 123: the saved `look` is the current look string; it is stored so offline profiles do not need the catalog.

### Lines 125–126 — empty saved form

```python
    def test_empty_saved_form_is_a_fresh_inventory(self):
        self.assertEqual(Inventory.from_saved(STARTING_CHEESE, STARTING_FRAISE, {}), Inventory())
```

- A brand-new account has `{}` saved; every missing key falls back to the default.

### Lines 129–130 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

Example of the real flow built on these pieces: a player clicks "buy" on item `(3, 150)` with cheese. `shop/handlers.on_buy_clothing` reads id `40150`, looks it up with `catalog.sold_clothing`, calls `inventory.pay(False, cheese_price, fraise_price)`, adds the id to `inventory.clothing`, and the `@handles(..., saves_inventory=True)` flag makes `Player.save_inventory` write `inventory.to_dict(...)` to the database. When the player equips it, `toggle_clothing(40150)` sets slot 3 to 150 and the new `look_string()` is sent to the room.

## Gotchas

- `split_clothing_id` decides the encoding by `item_id > 9999`, so it relies on categories below 100 for the small form.
- A price of 0 means "not sold that way", never "free".
- `toggle_clothing` silently ignores categories 12–21 and above 22 (neither a slot nor fur).
- The catalog test depends on the exact first entry of `shop_catalog.json`; rebuilding the catalog with different data can break line 40.
- `to_dict` does not include cheese/strawberries; `from_saved` takes them as separate arguments.
