# server/data/fur_badges.json

**What this file does.** It maps a **fur** id to the **badge** id a player earns for owning that fur. In Transformice, buying certain furs (the mouse's body skin, shop category 22) also unlocks a profile badge. This small JSON object (338 pairs, one line, no trailing newline) is the lookup table the shop uses to announce the badge when a fur is bought, and that the profile code uses to list a player's fur badges.

## Where it fits

| Direction | File | How |
|---|---|---|
| read by | `server/shop/catalog.py` | `Catalog.load()` reads it into `Catalog.fur_badges: Dict[int, int]` (keys converted to `int`) |
| used by | `server/shop/handlers.py` | `catalog.fur_badge(item)` after a purchase → `announce_badge_unlocked` |
| used by | `server/shop/inventory.py` | `Inventory.badges(fur_badges)` lists badges from owned furs; `to_dict` saves them with the account |
| used by | `server/game/player.py` | passes `world.catalog.fur_badges` to `save_inventory` |
| used by | `server/consumables/handlers.py` | `owned_badges` (chests skip owned badges; the hot air balloon shows one) |
| tested by | `tests/test_shop_model.py` | `test_fur_badges`: fur 27 → badge 2; a non-fur item → `None` |
| written by | nobody in this repo | there is no generator tool; the README describes it only as "fur -> badge ids" |

```mermaid
flowchart LR
    json[server/data/fur_badges.json] -->|Catalog.load| cat[shop/catalog.py Catalog.fur_badges]
    cat --> shop[shop/handlers.py purchase badge]
    cat --> inv[shop/inventory.py badges / to_dict]
    cat --> cons[consumables/handlers.py owned_badges]
```

## Key ideas

| Term | Meaning |
|---|---|
| Fur | Shop category 22. A fur's *index* is its number inside that category (`CatalogItem.index`). |
| Badge | A collectible icon on the player's profile, identified by a number. |
| JSON object keys are strings | JSON only allows string keys, so `"27"` is stored and the loader turns it into the int `27`. |

## Walkthrough

The whole file is a single JSON object on one line. Its beginning and end:

```json
{"2":4,"3":31,"4":40,"5":38,"6":11,"7":49,"8":3,"9":5,"11":19,"12":24, ... ,"383":548,"384":549,"389":554}
```

| Part | Meaning | Example |
|---|---|---|
| key (string) | fur index (category 22) | `"27"` = fur 27 |
| value (int) | badge id unlocked by owning it | `2` |

Facts about the data (checked with a short script):

- 338 entries; fur keys range from 2 to 389 with gaps (not every fur has a badge).
- All 338 badge ids are different: one badge per fur.
- The order of keys does not matter to the server.

How the loader reads it (`server/shop/catalog.py`, lines 62–63):

```python
        with open(os.path.join(data_dir, 'fur_badges.json')) as file:
            fur_badges = {int(fur): badge for fur, badge in json.load(file).items()}
```

How a fur's badge is looked up (`Catalog.fur_badge`):

```python
        return self.fur_badges.get(item.index) if item.category == FUR_CATEGORY else None
```

## How it behaves at runtime

1. A player buys fur 27 in the shop.
2. `server/shop/handlers.py` pays, adds the clothing, then calls `catalog.fur_badge(item)` → `fur_badges[27]` = `2`.
3. The badge-unlocked popup is sent; when the inventory is saved, `Inventory.to_dict` stores `badges` computed from all owned furs, so offline profiles can show them without the catalog.
4. Later, opening a chest skips badge 2 because `owned_badges` includes fur badges.

## Gotchas

- Unlike `shop_catalog.json`, this file is **required**: `Catalog.load` opens it first and crashes if it is missing.
- Keys must be numeric strings; `int(fur)` fails on anything else.
- Fur badges are derived from owned furs every time, not stored per purchase (the saved `badges` list is a cache). Changing a mapping here changes every owner's badge on the next save.
- No tool regenerates it; edit carefully by hand and keep one line or pretty-print — both load the same.
