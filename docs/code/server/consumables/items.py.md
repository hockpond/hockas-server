# server/consumables/items.py

**What this file does.** This is the data layer of the *inventory bag* — the in-game bag of **consumables** (single-use items such as fireworks, throwable pufferfish, costumes, pets, chests and coins). It loads the item catalog from `server/data/consumables.json` once at import time, defines which item ids do what (thrown objects, emotes, special "misc" items), builds the inventory packet the client draws, and offers the small helpers every other module uses to change a player's bag: `give`, `set_quantity`, quick-bar equip/unequip, and "timed" effects (costume and pet that expire). It does **not** decide what happens when an item is used — that lives in `server/consumables/handlers.py`.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| imported by | `server/consumables/handlers.py` | almost every constant plus `give`, `notify_received`, `pet_packet`, `save_timed`, `send_inventory`, `set_equipped`, `set_quantity` |
| imported by | `server/consumables/trade.py` | `CATALOG`, `save`, `send_inventory` |
| imported by | `server/game/player.py` | `active` (to put an active costume in the look string) |
| imported by | `server/game/room.py` | `pet_packet` (re-sends a pet when a mouse spawns) |
| imported by | `server/accounts/login.py` | `send_inventory` (sent right after login) |
| imported by | `server/shop/handlers.py` | `save_timed` (buying/wearing a fur drops an active costume) |
| imported by | `server/commands/admin.py` | `CATALOG`, `give` (admin `/giveitem <player> <id or all> [amount]`) |
| imported by | `tests/test_inventory.py` | `load_catalog` (checks the wiki catalog) |
| depends on | `server/__init__.py` | `DATA_DIR` (path of `server/data/`) |
| depends on | `server/net/opcodes.py`, `server/net/protocol.py` | `Outgoing` packet codes, `Packet` builder |
| depends on (runtime) | `player.world.accounts` (`server/accounts/store.py`) | `save_consumables`, `save_timed` |

```mermaid
flowchart LR
    json[(server/data/consumables.json)] --> items[consumables/items.py]
    items --> handlers[consumables/handlers.py]
    items --> trade[consumables/trade.py]
    items --> player[game/player.py]
    items --> room[game/room.py]
    items --> login[accounts/login.py]
    items --> shop[shop/handlers.py]
    items --> admin[commands/admin.py]
    items -->|save_consumables / save_timed| store[(accounts.db via accounts/store.py)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Consumable | An item in the bag with a count (for example 10 fireworks). Using one usually removes 1 from the count. |
| Catalog | The fixed list of all consumables that exist (id, name, kind, max count...). Loaded from JSON into `CATALOG`, a `dict` from id to `Item`. |
| Kind | A word from the JSON (`coin`, `chest`, `throwable`, `firework`, `wallpaper`, `paintbrush`, `tag`, `selfie`, `letter`, `costume`, `pet`, `misc`) that groups items by behaviour. |
| Quick bar | Up to 3 bag items the player pinned for fast use (keyboard shortcuts in the client). Stored as an ordered list `player.quickbar`. |
| Timed effect | A costume or pet that lasts a while. Stored in `player.timed` as `{'costume': [value, expires_at_unix_seconds]}`. |
| Shaman object | Things the shaman (the player who builds for the others each round) can summon: planks, balloons, anvils... Thrown consumables reuse the same "summon object" packet with an object type number. |
| Packet | A binary message. `Packet(code)` starts one with a `(category, code)` pair; `.short()`, `.byte()`, `.bool()`, `.int()` append big-endian fields and return the packet so calls can be chained. |
| dataclass | `@dataclass` makes Python generate `__init__`, `__repr__` and `__eq__` from the annotated fields of a class. |
| `frozenset` | An immutable set; fine for constants and fast `in` checks. |
| `TYPE_CHECKING` | A flag that is `False` at runtime and `True` for type checkers. Imports under it are only for type hints, which avoids import cycles (player.py imports this file too). |

## Walkthrough

### Line 1 — Module docstring

```python
"""Consumables (the inventory bag): the item catalog from the wiki, each player's bag and quick bar."""
```

- One-line summary: the catalog comes from the Transformice wiki, and the module also holds each player's bag and quick bar helpers.

### Line 3 — Postponed annotations

```python
from __future__ import annotations
```

- `from __future__ import annotations` makes every type hint a plain string that is not evaluated. That lets the file write `Player` in hints even though `Player` is only imported for type checkers (lines 15–16).

### Lines 5–9 — Standard library imports

```python
import json
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, Optional
```

- `json` reads the catalog file; `os` builds its path; `time` compares expiry timestamps.
- `dataclass` and `field` build the `Item` class; `field(default_factory=dict)` gives each item its own empty dict.
- `TYPE_CHECKING`, `Dict`, `Optional` are typing helpers (the project targets Python 3.9, so it uses `Dict[...]` rather than `dict[...]`).

### Lines 11–13 — Project imports

```python
from server import DATA_DIR
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
```

- `DATA_DIR` is `server/data` (computed in `server/__init__.py`).
- `Outgoing` holds the codes of packets the server sends (for example `Outgoing.INVENTORY = (31, 1)`).
- `Packet` is the outgoing packet builder from `server/net/protocol.py`.

### Lines 15–16 — Type-only import

```python
if TYPE_CHECKING:
    from server.game.player import Player
```

- `Player` is needed only for hints. Importing it for real would create a cycle: `server/game/player.py` imports `active` from this file.

### Lines 18–22 — Path and basic constants

```python
CATALOG_PATH = os.path.join(DATA_DIR, 'consumables.json')
QUICK_BAR_SLOTS = 3
THROW_COOLDOWN = 10
CHEESE_COIN, FRAISE_COIN = 800, 801
TOMBSTONE, FISH = 11, 24
```

- `CATALOG_PATH`: full path of `server/data/consumables.json`.
- `QUICK_BAR_SLOTS = 3`: the quick bar holds at most 3 items.
- `THROW_COOLDOWN = 10`: value sent to the client for throwable items (seconds the client waits before allowing another throw; the server itself does not enforce it).
- `CHEESE_COIN, FRAISE_COIN = 800, 801`: the two coins that turn into 1 cheese / 1 fraise (strawberry, the premium currency) when used.
- `TOMBSTONE, FISH = 11, 24`: two throwables with special behaviour (the tombstone kills the user; the fish is dropped, not thrown).

### Line 23 — Items that only play a visual effect

```python
EFFECTS = frozenset({0, 2, 3, 4, 10, 14, 15, 16, 23, 2232, 2346, 2378, 2447})
```

- `EFFECTS` lists ids whose use is just "show an animation on this mouse" (fireworks 0/2/3/16/23, tag 4, Mistletoe 10, Snow 14, Snowmouse 15, Rainbow trail 2232, Rose petals 2346, Leaves 2378, Transformice Adventures tag 2447). The client draws the effect when it gets the `CONSUMABLE_USED` packet.

### Lines 24–38 — Thrown objects

```python
# consumable id -> (shaman object type, collidable)
THROWN_OBJECTS = {
    1: (65, True),
    5: (6, True),
    6: (34, True),
    8: (89, True),
    TOMBSTONE: (90, True),
    20: (33, True),
    FISH: (63, False),
    25: (80, False),
    26: (95, True),
    2250: (97, True),
    2578: (7, True),
    2579: (2, False),
}
```

- Maps a consumable id to `(shaman object type, collidable)`. When used, the server summons that object type in the room as if a shaman had placed it.
- `collidable` says whether other mice and objects bump into it. The fish (24), item 25 and item 2579 are not collidable (they are decorative / pass-through).
- `TOMBSTONE` → object 90 and `FISH` → object 63 use the named constants from line 22.
- There are exactly 12 entries, matching the 12 items of kind `throwable` in the JSON. If a new throwable is added to the JSON but not here, it is simply not usable (see `USABLE` on line 63).

| Consumable | Object type | Collidable |
|---|---|---|
| 1 Pufferfish | 65 | yes |
| 11 Tombstone | 90 | yes |
| 24 Fish | 63 | no |
| 2578 | 7 | yes |
| 2579 | 2 | no |

### Lines 39–49 — Named special items

```python
GOLDEN_TICKET, SEASHELL = 2257, 2497
FORTUNE_COOKIE, CAMPFIRE, HOT_AIR_BALLOON, MICROPHONE, CHEESE_COUNTER, CARNIVAL_DANCE, PLAYTIME_COUNTER, PRESENT = (
    7,
    28,
    35,
    2234,
    2239,
    2246,
    2259,
    2498,
)
```

- `GOLDEN_TICKET` (2257) and `SEASHELL` (2497) are rewards handed out by chests and presents.
- The tuple unpacking on lines 40–49 names eight "misc" items: Fortune cookie 7, Campfire 28, Hot air balloon 35, Jigglypuff's microphone 2234, Shop cheese counter 2239, Carnival dance 2246, Playtime counter 2259, Present 2498. The long form is just how the formatter wraps a line longer than 120 characters.

### Lines 50–51 — Campfire object and emote items

```python
CAMPFIRE_OBJECT = 86
EMOTES = {MICROPHONE: 20, CARNIVAL_DANCE: 24}
```

- `CAMPFIRE_OBJECT = 86`: the shaman object type summoned for the campfire.
- `EMOTES`: using the microphone plays emote 20, carnival dance plays emote 24 (emotes are the mouse animations like dancing or laughing).

### Lines 52–61 — The `MISC` set

```python
MISC = {
    FORTUNE_COOKIE,
    CAMPFIRE,
    HOT_AIR_BALLOON,
    MICROPHONE,
    CHEESE_COUNTER,
    CARNIVAL_DANCE,
    PLAYTIME_COUNTER,
    PRESENT,
}
```

- The same eight named items as a set, so `USABLE` can include them. Note the Fortune cookie (7) has no explicit branch in `use_misc` (handlers.py): it is accepted and consumed but does nothing visible server-side.

### Lines 62–63 — What counts as usable

```python
USABLE_KINDS = {'costume', 'pet', 'paintbrush', 'wallpaper', 'selfie', 'letter', 'chest'}
USABLE = EFFECTS | set(THROWN_OBJECTS) | MISC | {CHEESE_COIN, FRAISE_COIN}
```

- `USABLE_KINDS`: every item of these kinds can be used, whatever its id.
- `USABLE`: for other kinds, only these ids are usable: all visual effects, all thrown objects, the misc set, and the cheese/fraise coins. `|` is set union. Other coins (racing coin, golden ticket...) and misc items like Dice (2255) are therefore *not* usable — they just sit in the bag.

### Lines 64–66 — Letters, durations, chest fallback

```python
LETTERS = (29, 30, 2241, 2330, 2351, 2522, 2576, 2581, 2585, 2591, 2609, 2612)
COSTUME_SECONDS, PET_SECONDS = 20 * 60, 60 * 60
CHEST_FALLBACK_TICKETS = 40
```

- `LETTERS`: the 12 letter (stationery) items. The client sends a *paper index* 0–11 and this tuple maps it to the item id (index 0 is item 29, the Halloween letter).
- `COSTUME_SECONDS = 1200` (20 minutes), `PET_SECONDS = 3600` (1 hour): how long a costume or pet lasts.
- `CHEST_FALLBACK_TICKETS = 40`: a chest that has nothing new left to give pays out 40 golden tickets instead.

### Lines 69–77 — The `Item` dataclass

```python
@dataclass
class Item:
    id: int
    name: str
    kind: str
    category: int
    max: int
    tradable: bool
    data: dict = field(default_factory=dict)
```

- One catalog entry. Field names match the keys of each JSON object exactly, which is what lets `Item(**item)` work on line 86.
- `id`: consumable id. `name`: English wiki name. `kind`: behaviour group. `category`: tab/sort number the client uses (10 coins, 20 chests, 30 throwables/fireworks, 40 wallpapers/paintbrushes/letters/tag/selfie, 50 costumes/pets, 100 misc). `max`: the most a player may hold. `tradable`: whether trades and letter gifts accept it.
- `data`: kind-specific extras (`fur` for costumes, `pet` for pets, `color` for paintbrushes, `wallpaper` for wallpapers, `rewards` for chests). `default_factory=dict` avoids the shared-mutable-default bug.

### Lines 79–81 — `Item.usable` property

```python
    @property
    def usable(self) -> bool:
        return self.id in USABLE or self.kind in USABLE_KINDS
```

- An item is usable if its id is in `USABLE` or its kind is in `USABLE_KINDS`. Used both to tell the client whether to show a "use" button and to refuse use on the server.

### Lines 84–86 — `load_catalog`

```python
def load_catalog(path: str = CATALOG_PATH) -> Dict[int, Item]:
    with open(path, encoding='utf-8') as file:
        return {item['id']: Item(**item) for item in json.load(file)['items']}
```

- Opens the JSON as UTF-8, takes the `items` list and builds `{id: Item}`.
- `Item(**item)` passes each JSON key as a keyword argument. An unknown or missing key raises `TypeError` at startup — a cheap schema check.
- The `path` parameter lets tests load another file.

### Line 89 — Module-level catalog

```python
CATALOG = load_catalog()
```

- Loaded once when the module is first imported. Every importer shares this same dict. Restart the server to pick up JSON changes.

### Lines 92–107 — `item_entry` — one item in the inventory packet

```python
def item_entry(packet: Packet, item: Item, quantity: int, slot: int) -> Packet:
    return (
        packet.short(item.id)
        .short(quantity)
        .short(0)
        .byte(0)
        .bool(False)
        .bool(item.usable)
        .bool(item.usable)
        .bool(item.tradable)
        .byte(item.category)
        .byte(THROW_COOLDOWN if item.id in THROWN_OBJECTS else 0)
        .bool(item.kind == 'coin')
        .bool(False)
        .byte(slot)
    )
```

- Appends one item's fields to `packet` in the exact order the client reads them. The chain returns the same packet.
- `.short(item.id)` and `.short(quantity)`: id and how many the player has.
- `.short(0)`, `.byte(0)`, `.bool(False)`: fields the client expects but this server always leaves at zero/false. Their exact meaning is not documented in this repo.
- `.bool(item.usable)` twice: two client flags that both mean "can be used" in practice (the client separates them; this server sets both the same).
- `.bool(item.tradable)`: shows or hides the item in the trade window.
- `.byte(item.category)`: sorting/tab category.
- `.byte(THROW_COOLDOWN if ... else 0)`: 10 for thrown objects, 0 for the rest.
- `.bool(item.kind == 'coin')`: marks coins (the client shows them differently).
- `.bool(False)`: another always-false flag (unclear purpose).
- `.byte(slot)`: quick-bar slot 1–3, or 0 if not on the quick bar.

### Lines 110–111 — `quick_bar_slot`

```python
def quick_bar_slot(player: Player, item_id: int) -> int:
    return player.quickbar.index(item_id) + 1 if item_id in player.quickbar else 0
```

- Returns the 1-based position of the item in `player.quickbar`, or 0 when it is not there. `list.index` is 0-based, hence `+ 1`.

### Lines 114–123 — `send_inventory` — the whole bag

```python
def send_inventory(player: Player) -> None:
    owned = [
        (CATALOG[item_id], quantity)
        for item_id, quantity in sorted(player.consumables.items())
        if quantity > 0 and item_id in CATALOG
    ]
    packet = Packet(Outgoing.INVENTORY).short(len(owned))
    for item, quantity in owned:
        item_entry(packet, item, quantity, quick_bar_slot(player, item.id))
    player.send(packet)
```

- Builds a list of `(Item, quantity)` for every owned item, sorted by id (`sorted(dict.items())` sorts by key).
- Skips counts of 0 or below and ids that are not in the catalog (for example an item removed from the JSON but still saved in an old account) — sending an unknown id could break the client.
- `Packet(Outgoing.INVENTORY)` is `(31, 1)`; the first field is the number of entries as a short, then one `item_entry` per item.

### Lines 126–128 — `save_timed`

```python
def save_timed(player: Player) -> None:
    if not player.is_guest:
        player.world.accounts.save_timed(player.name, player.timed)
```

- Persists `player.timed` (costume/pet with expiry) in SQLite. Guests are never saved.

### Lines 131–136 — `active` — read a timed effect

```python
def active(player: Player, key: str) -> Optional[int]:
    entry = player.timed.get(key)
    if not entry:
        return None
    value, expires = entry
    return value if expires > time.time() else None
```

- Looks up `player.timed[key]` (`'costume'` or `'pet'`).
- Stored value is a 2-element list `[value, expires]`; unpacking it gives the fur/pet id and the Unix timestamp when it ends.
- Returns the value only if it has not expired yet, else `None`. Expired entries are not deleted here; they are just ignored.

### Lines 139–141 — `pet_packet`

```python
def pet_packet(player: Player) -> Optional[Packet]:
    pet = active(player, 'pet')
    return None if pet is None else Packet(Outgoing.PET).int(player.id).byte(pet)
```

- If the player has an active pet, builds `Outgoing.PET` `(100, 70)` with the player id and the pet number; otherwise `None`. `server/game/room.py` calls it so newcomers see existing pets.

### Lines 144–145 — `notify_received`

```python
def notify_received(player: Player, item_id: int, amount: int) -> None:
    player.send(Packet(Outgoing.ITEM_RECEIVED).byte(0).short(item_id).short(amount))
```

- Sends `ITEM_RECEIVED` `(100, 67)`: the client shows a "you got N of item X" popup. The leading `byte(0)` is a type field the server always sets to 0.

### Lines 148–150 — `save`

```python
def save(player: Player) -> None:
    if not player.is_guest:
        player.world.accounts.save_consumables(player.name, player.consumables, player.quickbar)
```

- Writes the whole bag and the quick bar to the database for registered players. Called after every change, so a crash never loses a use or a trade.

### Lines 153–158 — `give`

```python
def give(player: Player, item_id: int, amount: int) -> int:
    item = CATALOG[item_id]
    previous = player.consumables.get(item_id, 0)
    total = max(0, min(item.max, previous + amount))
    set_quantity(player, item_id, total)
    return total - previous
```

- Adds (or, with a negative `amount`, removes) items while clamping the result between 0 and the item's `max`.
- Returns how many were actually added. Example: max 80, player has 78, `give(..., 5)` sets 80 and returns 2. Callers that ignore the return value silently lose the overflow.
- `CATALOG[item_id]` raises `KeyError` for an unknown id; callers check the id first.

### Lines 161–173 — `set_quantity` — the single write path

```python
def set_quantity(player: Player, item_id: int, quantity: int) -> None:
    previous = player.consumables.get(item_id, 0)
    if quantity > 0:
        player.consumables[item_id] = quantity
    else:
        player.consumables.pop(item_id, None)
        if item_id in player.quickbar:
            player.quickbar.remove(item_id)
    save(player)
    if previous and quantity:
        player.send(Packet(Outgoing.CONSUMABLE_COUNT).short(item_id).short(quantity))
    elif previous != quantity:
        send_inventory(player)
```

- Sets an exact count. A count of 0 or less removes the key and also takes the item off the quick bar.
- `save(player)` persists immediately.
- If the item existed before and still exists, only a small `CONSUMABLE_COUNT` `(31, 2)` update (id + new count) is sent.
- Otherwise, if the count changed (item appeared or disappeared), the full inventory is re-sent, because the client must add or remove a row.
- If nothing changed, nothing is sent.

### Lines 176–178 — `can_equip`

```python
def can_equip(player: Player, item_id: int) -> bool:
    item = CATALOG.get(item_id)
    return bool(item and item.usable and player.consumables.get(item_id) and len(player.quickbar) < QUICK_BAR_SLOTS)
```

- True only if the item exists, is usable, the player owns at least one, and the quick bar has a free slot. `bool(...)` turns the `and` chain (which could return an `Item` or a number) into a clean boolean.

### Lines 181–186 — `set_equipped`

```python
def set_equipped(player: Player, item_id: int, equipped: bool) -> None:
    if item_id in player.quickbar:
        player.quickbar.remove(item_id)
    if equipped and can_equip(player, item_id):
        player.quickbar.append(item_id)
    save(player)
```

- Always removes the item from the quick bar first, so equipping something already there moves it to the end instead of duplicating it.
- If `equipped` is true and the checks pass, appends it. Then saves.
- No packet is sent back: the client already updated its own view.

## How it behaves at runtime

A registered player logs in, opens the bag and pins a firework:

```mermaid
sequenceDiagram
    participant C as Client
    participant L as accounts/login.py
    participant H as consumables/handlers.py
    participant I as consumables/items.py
    participant DB as accounts.db
    L->>I: send_inventory(player)
    I->>C: (31,1) count + item entries
    C->>H: (31,4) EQUIP_CONSUMABLE id=2 equipped=true
    H->>I: set_equipped(player, 2, True)
    I->>I: can_equip? (usable, owned, < 3 slots)
    I->>DB: save_consumables(name, bag, quickbar)
    C->>H: (31,3) USE_CONSUMABLE id=2
    H->>I: set_quantity(player, 2, n-1)
    I->>DB: save_consumables
    I->>C: (31,2) CONSUMABLE_COUNT 2, n-1  (or full (31,1) when it hits 0)
```

## Gotchas

- `CATALOG` is built at import time. A broken `consumables.json` makes the whole server fail to start (good: you notice at once).
- `give` clamps to `max` and returns the real delta; ignoring the return value loses the overflow (letters in handlers.py do exactly that for the receiver).
- `set_quantity` sends the cheap count packet only when the item existed before **and** after; anything else re-sends the whole bag. Keep that rule if you add new paths, or the client's list gets out of sync.
- Expired timed effects stay in `player.timed` and in the database; only `active()` hides them.
- `THROWN_OBJECTS` must contain every throwable you want usable; there is no automatic link from the JSON `kind`.
- Several fields of `item_entry` are written as constant zero/false with unknown meaning. Do not reorder them: the client reads by position.
- Guests: nothing is saved (`save`, `save_timed` return early), so their bag lives only for the session.
