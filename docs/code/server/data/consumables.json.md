# server/data/consumables.json

**What this file does.** It is the catalog of every **consumable** (inventory-bag item) the server knows: 185 items such as fireworks, throwable pufferfish, costumes, pets, coins, chests and letters. Each entry says what the item is called, which behaviour group (*kind*) it belongs to, how many a player may hold, whether it can be traded, and kind-specific extras (the fur a costume shows, the colour of a paintbrush, the rewards in a chest). It is generated from the Transformice fan wiki by `tools/fetch_consumables.py` and read once at startup by `server/consumables/items.py`.

## Where it fits

| Direction | File | How |
|---|---|---|
| written by | `tools/fetch_consumables.py` | downloads the wiki pages *Inventory* and *Chest*, parses their tables, writes this file with `indent=1` |
| read by | `server/consumables/items.py` | `load_catalog()` → `CATALOG: Dict[int, Item]` at import time |
| used through `CATALOG` by | `server/consumables/handlers.py`, `server/consumables/trade.py`, `server/commands/admin.py` | item behaviour, max counts, tradability, chest rewards |
| tested by | `tests/test_inventory.py` | `test_wiki_catalog` loads it with `load_catalog` |

```mermaid
flowchart LR
    wiki[(transformice.fandom.com Inventory + Chest)] -->|tools/fetch_consumables.py| json[server/data/consumables.json]
    json -->|load_catalog at import| items[consumables/items.py CATALOG]
    items --> handlers[consumables/handlers.py]
    items --> trade[consumables/trade.py]
    items --> admin[commands/admin.py /giveitem]
```

## Key ideas

| Term | Meaning |
|---|---|
| JSON | Plain-text data format: objects `{...}` with string keys, arrays `[...]`, numbers, strings, `true`/`false`, `null`. |
| Consumable id | The number the game client uses for the item (0–2659 here). It is the key of `CATALOG`. |
| Kind | Behaviour group. The server picks the "use" function from it (`USES` in handlers.py). |
| Category | A number the client uses to group/sort items in the bag. It follows the wiki section. |
| Clothing reference | In chest rewards, `[shop category, index]`, for example `[0, 189]` = head item 189. The server converts it with `clothing_id(category, index)`. |

## Walkthrough

The file is 3028 lines because `indent=1` puts every value on its own line. Its shape is always the same, so it is explained by structure with real excerpts.

### Top level

### Lines 1–3 — File header

```json
{
 "source": "https://transformice.fandom.com/wiki/Inventory + /wiki/Chest",
 "items": [
```

- `source`: where the data came from (informational; the server ignores it).
- `items`: an array of item objects, sorted by `id` (the tool deduplicates by id and sorts).
- The file ends with `]` and `}` on lines 3027–3028.

### The item object

### Lines 4–12 — A simple item (id 0)

```json
  {
   "id": 0,
   "name": "Yellow fireworks (untradable)",
   "kind": "firework",
   "category": 30,
   "max": 80,
   "tradable": false,
   "data": {}
  },
```

Every item has exactly these seven keys (they must match the fields of the `Item` dataclass, or startup fails with `TypeError`):

| Key | Type | Meaning | Example |
|---|---|---|---|
| `id` | int | consumable id | `0` |
| `name` | string | English wiki name (only shown in admin messages) | `"Yellow fireworks (untradable)"` |
| `kind` | string | behaviour group, see table below | `"firework"` |
| `category` | int | bag tab/sort group sent to the client | `30` |
| `max` | int | most a player can hold; `give` and trades clamp to it | `80` |
| `tradable` | bool | allowed in trades and letter gifts | `false` |
| `data` | object | extras for some kinds, else `{}` | `{}` |

How the tool fills them: `kind` and `category` come from the wiki section (`SECTIONS` in `fetch_consumables.py`); `max` from the "max" column or 80 by default; `tradable` from the "Tradable" column, or else true unless the item is a chest or its name contains "untradable".

### Kinds, categories and counts

| Kind | Category | Count | `data` extras | What using it does (handlers.py) |
|---|---|---|---|---|
| `coin` | 10 | 18 | — | cheese/fraise coins add 1 currency; other coins are not usable |
| `chest` | 20 | 22 | `rewards` | gives a random title, badge or clothing not yet owned |
| `throwable` | 30 | 12 | — | summons an object (see `THROWN_OBJECTS` in items.py) |
| `firework` | 30 | 5 | — | plays an effect |
| `wallpaper` | 40 | 4 | `wallpaper` | sets the client wallpaper, never consumed |
| `paintbrush` | 40 | 9 | `color` | enables painting in that colour |
| `tag` | 40 | 1 | — | plays an effect |
| `selfie` | 40 | 1 | — | plays emote 12 |
| `letter` | 40 | 12 | — | spent by sending a letter (28,15), not by "use" |
| `costume` | 50 | 48 | `fur` | replaces the fur for 20 minutes |
| `pet` | 50 | 35 | `pet` | shows a pet for 1 hour |
| `misc` | 100 | 18 | — | per-id behaviour (`use_misc`), some not usable |

Distinct `max` values in the file: 5 (chests), 10, 80 (default), 200, 250, 500, 1500 (cheese/fraise coins).

### Kind-specific `data`

### Lines 85–95 — Costume: `fur` (id 9, Skeleton)

```json
  {
   "id": 9,
   "name": "Skeleton",
   "kind": "costume",
   "category": 50,
   "max": 80,
   "tradable": true,
   "data": {
    "fur": 10
   }
  },
```

- `fur`: the fur id put in the look string while the costume is active (`use_costume`).

### Lines 299–309 — Pet: `pet` (id 31, Reindeer)

```json
  {
   "id": 31,
   "name": "Reindeer",
   "kind": "pet",
   "category": 50,
   "max": 80,
   "tradable": true,
   "data": {
    "pet": 2
   }
  },
```

- `pet`: pet number sent in the `PET` packet (100,70).

### Lines 464–474 — Paintbrush: `color` (id 2252, Green paintbrush)

```json
  {
   "id": 2252,
   "name": "Green paintbrush",
   "kind": "paintbrush",
   "category": 40,
   "max": 80,
   "tradable": true,
   "data": {
    "color": 5687614
   }
  },
```

- `color`: RGB as a decimal integer. `5687614` is `0x56C93E`. The tool parses it from the wiki's `#RRGGBB`.

### Lines 2555–2565 — Wallpaper: `wallpaper` (id 2582)

```json
  {
   "id": 2582,
   "name": "Fishing wallpaper",
   "kind": "wallpaper",
   "category": 40,
   "max": 80,
   "tradable": true,
   "data": {
    "wallpaper": "fishing"
   }
  },
```

- `wallpaper`: a name the client turns into an image (`/wallpaper/fishing.jpg` on the wiki).

### Lines 722–736 — Chest with empty rewards (id 2473, Global event chest)

```json
  {
   "id": 2473,
   "name": "Global event chest",
   "kind": "chest",
   "category": 20,
   "max": 5,
   "tradable": false,
   "data": {
    "rewards": {
     "titles": [],
     "badges": [],
     "clothing": []
    }
   }
  },
```

- `rewards` always has three arrays: `titles` (title ids), `badges` (badge ids), `clothing` (`[category, index]` pairs).
- When all three are empty, `chest_reward_pool` uses the rewards of every chest instead.

The next chest (id 2474, Christmas chest, lines 737–852) has long lists; compacted it reads:

```json
{"id": 2474, "name": "Christmas chest", "kind": "chest", "category": 20, "max": 5, "tradable": false,
 "data": {"rewards": {
   "titles": [127, 128, 129, 130, 240, "... 47 ids in total"],
   "badges": [33, 34, 35, 174, 193, "... 19 ids in total"],
   "clothing": [[0, 189], [2, 68], [4, 64], [5, 123], [3, 86], [1, 57], [2, 138], [2, 159]]}}}
```

- Clothing categories use the shop numbering from the tool's `SHOP_CATEGORIES`: 0 head, 1 eyes, 2 ears, 3 mouth, 4 neck, 5 hair, 6 tail, 7 contacts, 8 hands, 11 tattoo, 22 fur.
- 21 of the 22 chests have at least one reward.

### Items with special ids

Some behaviour is keyed by id in `server/consumables/items.py`, not by kind:

### Lines 234–242 — The Fish (id 24), dropped instead of thrown

```json
  {
   "id": 24,
   "name": "Fish",
   "kind": "throwable",
   "category": 30,
   "max": 80,
   "tradable": true,
   "data": {}
  },
```

### Lines 359–367 — Cheese coin (id 800), max 1500

```json
  {
   "id": 800,
   "name": "Cheese coin",
   "kind": "coin",
   "category": 10,
   "max": 1500,
   "tradable": true,
   "data": {}
  },
```

| Id | Name | Special handling |
|---|---|---|
| 0 | Yellow fireworks (untradable) | new accounts start with 10 (`STARTING_CONSUMABLES` in `server/shop/inventory.py`) |
| 11 | Tombstone | kills the user |
| 24 | Fish | dropped, not thrown |
| 800 / 801 | Cheese / Fraise coin | +1 cheese / +1 fraise |
| 2257 | Golden ticket | chest fallback reward (40) |
| 2497 | Seashell | present reward |
| 29, 30, 2241, ... | Letters | paper index → id via `LETTERS` |

### Lines 281–289 — First letter (id 29), paper index 0

```json
  {
   "id": 29,
   "name": "Halloween letter",
   "kind": "letter",
   "category": 40,
   "max": 80,
   "tradable": true,
   "data": {}
  },
```

## How it behaves at runtime

1. `python -m server` imports `server/app.py`, which imports the handler modules; the first import of `server/consumables/items.py` runs `CATALOG = load_catalog()`.
2. Each JSON object becomes `Item(id=..., name=..., ...)`.
3. When a player uses item 9 (Skeleton), `CATALOG[9].kind == 'costume'` selects `use_costume`, which reads `CATALOG[9].data['fur']` → 10.
4. To refresh the data: `python tools/fetch_consumables.py` (needs internet), review the diff, restart the server.

## Gotchas

- The file is generated: hand edits are lost the next time the tool runs.
- Keys must be exactly the seven `Item` fields; an extra key crashes startup.
- Removing an item that players still own is safe: `send_inventory` skips ids missing from the catalog, but the count stays in their saved bag.
- `kind` alone does not make an item usable: misc and coin items also need their id in `USABLE` (items.py), and new throwables need an entry in `THROWN_OBJECTS`.
- Paintbrush colours are decimal integers, not hex strings.
