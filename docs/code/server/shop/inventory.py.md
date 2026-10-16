# server/shop/inventory.py

**What this file does.** This module is one player's wallet and wardrobe. The `Inventory` dataclass holds the shop currencies (cheese and strawberries), the fur and clothes currently worn, every clothing item and shaman skin owned (with custom colours), which shaman skins are equipped, and the banners owned and shown. It knows the rules that touch only this data: paying for something, toggling an item on and off, building the "look string" the client draws a mouse from, computing fur badges, and converting to and from the JSON form saved in the database. It sends no packets; `server/shop/handlers.py` does that.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| Depends on | `server/shop/catalog.py` | `FUR_CATEGORY`, `CatalogItem`, `clothing_id`, `split_clothing_id` |
| Used by | `server/game/player.py` | `Inventory(...)` with `GUEST_CHEESE`/`GUEST_FRAISE` for a new connection; `look_string()`; `to_dict()` in `save_inventory`; `DEFAULT_FUR_COLOR`; `STARTING_CONSUMABLES` |
| Used by | `server/accounts/login.py` | `Inventory.from_saved(...)` after a successful login |
| Used by | `server/accounts/store.py` | `STARTING_CHEESE`, `STARTING_FRAISE`, `STARTING_CONSUMABLES` for new accounts |
| Used by | `server/shop/handlers.py` | `DEFAULT_FUR_COLOR`, `Colors`, `Inventory` methods |
| Used by | `server/fashion/handlers.py` | `DEFAULT_FUR`, `Inventory` (wearing a bought outfit) |
| Used by | `server/progression/handlers.py`, `server/consumables/handlers.py` | `inventory.badges(...)` |
| Used by | tests | `tests/test_shop_model.py` (unit tests of every method), `tests/test_accounts.py` (starting money) |

```mermaid
flowchart LR
    login[accounts/login.py] -- from_saved --> inv[Inventory]
    player[game/player.py] -- to_dict --> store[accounts/store.py<br/>accounts.shop_items JSON]
    store -- items dict --> login
    shop[shop/handlers.py] -- pay / toggle_* --> inv
    fashion[fashion/handlers.py] -- wear outfit --> inv
    inv -- uses ids --> catalog[shop/catalog.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| Item id | One integer for a clothing `(category, index)`; see `clothing_id` in `server/shop/catalog.py`. |
| Slot | The client draws 12 clothing categories (0–11; e.g. 0 = hats). `worn[c]` is the index worn in category `c`, `0` meaning nothing. The fur (category 22) is stored separately in `fur`. |
| Colours | Items with colour slots can be recoloured. Stored per owned item as `None` (colours not unlocked, default look), `[]` (unlocked but none chosen) or a list of RGB integers such as `0x78583A`. |
| Look string | Text the client parses to draw a mouse: `fur;slot0,slot1,...,slot11`, each slot an index with optional `_hex+hex` colours. Example: `1;5_ff0000+ff00,0,0,...`. |
| Shaman skin | Cosmetic variant of a shaman object; only one skin per base object can be equipped. |
| `@dataclass` | Decorator that generates `__init__` etc. from the annotated fields. `field(default_factory=...)` builds a fresh list/dict/set for every instance (a plain `[]` default would be shared by all instances). |
| Type alias | `Colors = Optional[List[int]]` just gives a short name to a type hint. |

## Walkthrough

### Lines 1–1 — module docstring
```python
"""A player's wallet and wardrobe: currencies, owned items, outfit, shaman object skins, banners."""
```
- Lists everything the class holds.

### Lines 3–8 — imports
```python
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from server.shop.catalog import FUR_CATEGORY, CatalogItem, clothing_id, split_clothing_id
```
- `from __future__ import annotations` lets `from_saved` return `Inventory` inside the class body.
- `dataclass`, `field` define the class. `Dict, List, Optional, Set` are type hints only.
- From the catalog: the fur category number, the item type (for shaman toggling) and the id <-> `(category, index)` helpers.

### Lines 10–15 — constants
```python
STARTING_CHEESE, STARTING_FRAISE = 0, 0
GUEST_CHEESE, GUEST_FRAISE = 100, 100
STARTING_CONSUMABLES = {0: 10}  # 10 untradable yellow fireworks, like new official accounts
CLOTHING_SLOTS = 12
DEFAULT_FUR = 1
DEFAULT_FUR_COLOR = 0x78583A
```
- `STARTING_CHEESE, STARTING_FRAISE = 0, 0`: a new account starts with no shop money. `server/accounts/store.py` uses these as column defaults when creating an account.
- `GUEST_CHEESE, GUEST_FRAISE = 100, 100`: guests (players without an account) get 100 of each so they can try the shop. `server/game/player.py` creates every connection with these; login replaces the inventory.
- `STARTING_CONSUMABLES = {0: 10}`: consumable item 0 (yellow fireworks) x10, given to new accounts and guests. It lives here because it is part of the "starting kit", even though consumables are handled in `server/consumables/`.
- `CLOTHING_SLOTS = 12`: number of clothing categories in a look string.
- `DEFAULT_FUR = 1`: the fur every mouse has.
- `DEFAULT_FUR_COLOR = 0x78583A`: the brown colour of the default fur, sent in look packets.

### Lines 17–17 — `Colors` alias
```python
Colors = Optional[List[int]]
```
- `None` = colours locked/default, a list = custom colours (possibly empty).

### Lines 20–30 — the `Inventory` fields
```python
@dataclass
class Inventory:
    cheese: int = STARTING_CHEESE
    strawberries: int = STARTING_FRAISE
    fur: int = DEFAULT_FUR
    worn: List[int] = field(default_factory=lambda: [0] * CLOTHING_SLOTS)
    clothing: Dict[int, Colors] = field(default_factory=dict)
    shaman_items: Dict[int, Colors] = field(default_factory=dict)
    equipped_shaman_items: Set[int] = field(default_factory=set)
    banners: List[int] = field(default_factory=list)
    banner: int = 0
```
- `cheese`, `strawberries`: shop currencies. (The cheese counted in the profile stats is a different column.)
- `fur`: fur index worn (not an item id).
- `worn`: 12 indexes, one per category, `0` = nothing. `default_factory` gives a fresh `[0, 0, ...]` list per inventory.
- `clothing`: owned clothing item id -> colours. Owning means "present as a key", whatever the value.
- `shaman_items`: owned shaman skin id -> colours.
- `equipped_shaman_items`: set of shaman skin ids currently used.
- `banners`: owned banner ids; `banner`: the one displayed (`0` = none).

### Lines 32–39 — `look_string`
```python
    def look_string(self) -> str:
        """`fur;item0,item1,...` with `_hex+hex` colours after an item (client: MouseLook.setFromLookString)."""
        slots = []
        for category, index in enumerate(self.worn):
            colors = self.worn_colors(category, index)
            hex_colors = '_' + '+'.join(f'{color:x}' for color in colors) if colors else ''
            slots.append(str(index) + hex_colors)
        return f'{self.fur};' + ','.join(slots)
```
- Builds the text format the client's `MouseLook.setFromLookString` parses.
- For each category `0..11` (via `enumerate(self.worn)`), get the custom colours of the worn item.
- Line 37: if there are colours, format each as lower-case hex without `0x` (`f'{color:x}'`), join with `+`, and prefix with `_`. An empty list or `None` adds nothing.
- Line 38: slot text is the index plus that suffix, e.g. `5_ff0000+ff00` or `0`.
- Line 39: fur, `;`, then the slots joined by commas. A fresh inventory gives `1;0,0,0,0,0,0,0,0,0,0,0,0`.

### Lines 41–42 — `worn_colors`
```python
    def worn_colors(self, category: int, index: int) -> Colors:
        return self.clothing.get(clothing_id(category, index)) if index else None
```
- Colours stored for the item worn in `category` at `index`. If nothing is worn (`index == 0`) or the item is somehow not owned, returns `None`.

### Lines 44–47 — `badges`
```python
    def badges(self, fur_badges: Dict[int, int]) -> List[int]:
        owned = (split_clothing_id(item_id) for item_id in self.clothing)
        furs = (index for category, index in owned if category == FUR_CATEGORY)
        return sorted(fur_badges[fur] for fur in furs if fur in fur_badges)
```
- Badges come from owned furs. Line 45 turns every owned item id into `(category, index)` lazily (a generator).
- Line 46 keeps only fur indexes.
- Line 47 maps each fur that has a badge to its badge id and returns them sorted. Takes `fur_badges` as a parameter so the inventory does not need a reference to the catalog.

### Lines 49–57 — `pay`
```python
    def pay(self, use_strawberries: bool, cheese_price: int, fraise_price: int) -> bool:
        # a price of 0 means the item isn't sold for that currency
        if use_strawberries and 0 < fraise_price <= self.strawberries:
            self.strawberries -= fraise_price
        elif not use_strawberries and 0 < cheese_price <= self.cheese:
            self.cheese -= cheese_price
        else:
            return False
        return True
```
- Tries to charge one currency; returns `True` and deducts if it worked, `False` and changes nothing otherwise.
- Strawberries path: the fraise price must be positive (0 means "not sold for strawberries") and affordable.
- Cheese path: same rule on the cheese price.
- Anything else (zero price, not enough money) returns `False`. This blocks a client from buying a cheese-only item "with strawberries" for free.

### Lines 59–64 — `toggle_clothing`
```python
    def toggle_clothing(self, item_id: int) -> None:
        category, index = split_clothing_id(item_id)
        if category == FUR_CATEGORY:
            self.fur = DEFAULT_FUR if self.fur == index else index
        elif category < CLOTHING_SLOTS:
            self.worn[category] = 0 if self.worn[category] == index else index
```
- Wearing and taking off is the same action: clicking a worn item removes it.
- For a fur: wear it, or go back to `DEFAULT_FUR` if it was already worn.
- For a category 0–11: set the slot to the index, or `0` if it was already that index.
- Any other category (should not happen with real data) is ignored. Ownership is checked by the caller (`on_equip_clothing`), not here.

### Lines 66–73 — `toggle_shaman_item`
```python
    def toggle_shaman_item(self, item_id: int, catalog: Dict[int, CatalogItem]) -> None:
        """One skin per shaman object: equipping a skin drops the others of the same base object."""
        if item_id in self.equipped_shaman_items:
            self.equipped_shaman_items.discard(item_id)
            return
        base = catalog[item_id].category
        other_objects = {equipped for equipped in self.equipped_shaman_items if catalog[equipped].category != base}
        self.equipped_shaman_items = other_objects | {item_id}
```
- If the skin is equipped, un-equip it and stop.
- Otherwise read its base object from the catalog (`CatalogItem.category` holds the base object for skins).
- Line 72 keeps every equipped skin that belongs to a *different* base object.
- Line 73 replaces the set: those others plus the new skin. So equipping a plank skin drops any other plank skin but keeps balloon skins.

### Lines 75–76 — `toggle_banner`
```python
    def toggle_banner(self, banner: int) -> None:
        self.banner = 0 if self.banner == banner else banner
```
- Show the banner, or hide it (`0`) if it was already shown.

### Lines 78–90 — `to_dict`
```python
    def to_dict(self, fur_badges: Dict[int, int]) -> dict:
        """Saved form; `look` and `badges` are kept too so offline profiles don't need the catalog."""
        return {
            'fur': self.fur,
            'worn': self.worn,
            'look': self.look_string(),
            'clothing': list(self.clothing.items()),
            'shaman': list(self.shaman_items.items()),
            'equipped_shaman': sorted(self.equipped_shaman_items),
            'badges': self.badges(fur_badges),
            'banners': self.banners,
            'banner': self.banner,
        }
```
- Builds the dict saved as JSON in the `shop_items` column (via `Accounts.save_inventory`, called by `Player.save_inventory`). Cheese and strawberries are saved in their own columns, not here.
- `clothing` and `shaman` are saved as lists of `[id, colours]` pairs, not as dicts: JSON object keys must be strings, and a list of pairs keeps the integer ids intact.
- `equipped_shaman` is sorted so the saved text is stable (sets have no order and are not JSON-serialisable).
- `look` and `badges` are derived values, saved anyway: `server/progression/handlers.py` reads `items['look']`, `items['badges']` and `items['banner']` to show the profile of an *offline* player.

### Lines 92–102 — `from_saved`
```python
    @classmethod
    def from_saved(cls, cheese: int, strawberries: int, items: dict) -> Inventory:
        inventory = cls(cheese=cheese, strawberries=strawberries)
        inventory.fur = items.get('fur', DEFAULT_FUR)
        inventory.worn = items.get('worn', inventory.worn)
        inventory.clothing = dict(items.get('clothing', []))
        inventory.shaman_items = dict(items.get('shaman', []))
        inventory.equipped_shaman_items = set(items.get('equipped_shaman', []))
        inventory.banners = items.get('banners', [])
        inventory.banner = items.get('banner', 0)
        return inventory
```
- The reverse of `to_dict`, used at login with the account's two currency columns and the decoded `shop_items` dict.
- Every key is read with `.get(default)`, so an empty `{}` (a brand-new account) gives a fresh inventory, and older saves missing newer keys still load.
- `dict(list_of_pairs)` rebuilds the id -> colours dicts; `set(...)` rebuilds the equipped set. `look` and `badges` are ignored on load because they are recomputed.

## How it behaves at runtime

A player buys a hat and recolours it:

1. Login: `Inventory.from_saved(0, 60, {...})` gives 60 strawberries.
2. `on_buy_clothing` calls `pay(True, 500, 50)`: `0 < 50 <= 60`, so strawberries become 10 and the hat (id 1) is stored as `clothing[1] = None`.
3. `on_equip_clothing(1)` calls `toggle_clothing(1)`: `split_clothing_id(1) == (0, 1)`, so `worn[0] = 1`. `look_string()` is now `1;1,0,0,...`.
4. `on_unlock_clothing_colors(1)` sets `clothing[1] = []`; `on_set_clothing_colors` then sets `clothing[1] = [0xFF0000]`, so `look_string()` becomes `1;1_ff0000,0,...`.
5. After each of these handlers, `Player.handle` calls `save_inventory()`, which stores `to_dict(...)` as JSON.

## Gotchas

- `worn` holds *indexes*, `clothing` holds *item ids*. Converting between them always goes through `clothing_id` / `split_clothing_id`.
- `None` vs `[]` colours is meaningful: `None` = colours not unlocked, `[]` = unlocked. The shop handlers check `is None` explicitly.
- `pay` treats price 0 as "not for sale in that currency", never as "free".
- `toggle_shaman_item` indexes the catalog with `catalog[...]`. If an owned or equipped skin was removed from the catalog, it raises `KeyError`; the handler loop in `Player.handle` catches and logs it.
- `from_saved` does not validate: whatever is in the database is trusted (lengths of `worn`, ids that are no longer in the catalog...).
- `look_string` ignores consumable costumes; `Player.look_string` in `server/game/player.py` wraps it to swap the fur while a costume is active.
