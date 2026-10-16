# server/game/maps.py

## What this file does

This file is the server's map library. Transformice maps are XML documents; the vanilla maps (codes 0–210) are built into the Flash client, while every other map must be sent to the client as zlib-compressed XML. This module defines the `CustomMap` record, the `Maps` collection the rooms read from, the SQLite `maps` table that stores them (filled by `tools/extract_maps.py` and `tools/maps_sync.py`), and the per-category game rules: how many shamans a map has, how long its round lasts, and which categories each room mode's rotation plays.

## Where it fits

| Direction | Files |
|---|---|
| Loads the library | `server/app.py` (`Maps.load(args.db)`, passed to `World`) |
| Reads rules and maps | `server/game/room.py` (`ROTATIONS`, `shamans`, `round_seconds`, `RACING`, `VANILLA`, `DEFAULT_TRIBE_HOUSE_MAP`, `default_tribe_house`, `world.maps.get / in_categories`), `server/tribes/house.py` (`world.maps.get`) |
| Writes the table | `tools/extract_maps.py` (`CustomMap`, `save_maps`), `tools/maps_sync.py` (`CustomMap`, `connect`, `save_maps`) |
| Tests | `tests/test_racing.py`, `tests/test_rotation.py`, `tests/test_maps_sync.py`, `tests/test_tribes.py`, `tests/test_mode_stats.py`, `tests/test_extract_maps.py` (via the tool) |
| Depends on | stdlib only, plus `server.DATA_DIR` (`server/__init__.py`) for `server/data/tribe_house.xml` |

```mermaid
flowchart LR
    X[tools/extract_maps.py] -->|save_maps| DB[(maps table in accounts.db)]
    S[tools/maps_sync.py] -->|save_maps / connect| DB
    DB -->|Maps.load| app[server/app.py]
    app --> W[World.maps]
    W --> R[Room.pick_map / start_round]
    TH[server/data/tribe_house.xml] -->|default_tribe_house| R
```

## Key ideas

| Term | Meaning |
|---|---|
| Map code | The number that identifies a map (players type `/np @744038`). Codes 0–210 are vanilla maps shipped inside the client. |
| Map XML | A map's content: grounds, objects, spawn and hole positions, written as XML. |
| Category (P-code) | Each map has a category number ("P1", "P17" ...) that decides its rules. The code groups them; for example 17/27/37/38 are racing, 3/13 bootcamp, 10/11/24 survivor, 18 défilante, 22 tribe house. `VANILLA = -1` is this server's own marker for "a built-in vanilla map". |
| Shaman | A mouse with special powers that builds objects to help the other mice reach the cheese. Some categories have none, some have two. |
| Cheese / hole | Mice grab the cheese and bring it to the hole to finish the round. |
| Racing / bootcamp / survivor / défilante | Game modes: race to the hole for points; practise jumps with respawns; survive a shaman who attacks; collect bonuses on a scrolling course. |
| Rotation | The ordered list of "slots" a room cycles through to choose its next map. |
| zlib | A standard compression format (Python's `zlib` module). The client expects map XML compressed with it. |
| dataclass | `@dataclass` writes `__init__`, `__repr__` and `__eq__` for a class from its annotated fields. |
| `field(init=False, repr=False)` | A dataclass field that is not a constructor argument and is hidden from `repr`. |
| `__post_init__` | Method a dataclass calls right after its generated `__init__`. |
| `functools.lru_cache` | Remembers a function's return value; with `maxsize=None` and no arguments the function body runs only once. |
| Context manager | An object used with `with`: it runs setup on entry and cleanup on exit. `closing(x)` calls `x.close()` on exit; a `sqlite3.Connection` used in `with` commits on success and rolls back on error. |
| Upsert | "Insert, or update if the key already exists": SQLite's `INSERT ... ON CONFLICT (...) DO UPDATE`. |
| `excluded` | In an SQLite upsert, `excluded.col` is the value the failed INSERT tried to write. |

## Walkthrough

### Lines 1–1 — module docstring

```python
"""Maps with their own XML (extracted from the official game by tools/extract_maps.py), kept in the `maps` table."""
```

- Says where the XML comes from (`tools/extract_maps.py` pulls it out of network captures of the official game) and where it is kept (the `maps` table).

### Lines 3–3 — postponed annotations

```python
from __future__ import annotations
```

- Lets `Maps.load` return type `Maps` inside the `Maps` class body (line 82) before the class is fully defined.

### Lines 5–11 — standard library imports

```python
import functools
import os
import sqlite3
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from typing import Container, Dict, Iterable, List, Optional, Set
```

- `functools`: `lru_cache` for the default tribe house.
- `os`: building the path of the XML file.
- `sqlite3`: the database.
- `zlib`: compressing XML for the client.
- `closing`: closes the SQLite connection at the end of a `with` block (a `sqlite3.Connection` used directly in `with` does *not* close itself, it only commits).
- `dataclass`, `field`: the `CustomMap` record.
- `typing` names for hints; `Container` means "anything that supports `in`" (a set, tuple, frozenset...).

### Lines 13–13 — data directory

```python
from server import DATA_DIR
```

- `DATA_DIR` is `server/data/`, defined in `server/__init__.py`.

### Lines 15–22 — category constants

```python
VANILLA = -1
RACING_CATEGORIES = frozenset({17, 27, 37, 38})
RACING = 17
BOOTCAMP_CATEGORIES = frozenset({3, 13})
SURVIVOR_CATEGORIES = frozenset({10, 11, 24})
NO_SHAMAN = frozenset({3, 7, 11, 13, 18}) | RACING_CATEGORIES
DUAL_SHAMAN = frozenset({8, 24})
TRIBE_HOUSE = 22
```

- `VANILLA = -1`: not a real game category; this server uses it for "built-in vanilla map". `Room.map_category` returns it when the room has no custom map.
- `RACING_CATEGORIES`: the four categories treated as racing. `frozenset` is an immutable set, good for constants and fast `in` checks.
- `RACING = 17`: the canonical racing category; `Room.new_map_packet` reports every racing map to the client as 17.
- `BOOTCAMP_CATEGORIES`, `SURVIVOR_CATEGORIES`: same idea for those modes.
- `NO_SHAMAN`: categories without a shaman: 3, 7, 11, 13, 18 plus all racing categories (`|` is set union).
- `DUAL_SHAMAN`: categories with two shamans (8 and 24).
- `TRIBE_HOUSE = 22`: the tribe-house category.

### Lines 23–25 — default tribe house

```python
DEFAULT_TRIBE_HOUSE_MAP = 0
# the default tribe house (map code 0 in a tribe house), as served by the NoFileFound/Transformice open server
DEFAULT_TRIBE_HOUSE_XML = os.path.join(DATA_DIR, 'tribe_house.xml')
```

- `DEFAULT_TRIBE_HOUSE_MAP = 0`: a tribe whose `house_map` is 0 gets the default house.
- Line 24 credits the source of the XML (another open-source server).
- Line 25: path to `server/data/tribe_house.xml`.

### Lines 26–34 — map rotations per room mode

```python
# map rotations from the Transformice wiki (Map, Normal and game mode pages); a slot lists the categories it takes
ROTATIONS = {
    'normal': ((0, 1), (VANILLA,), (4,), (9,), (5,), (0, 1), (VANILLA,), (8,), (6,), (7,), (66,)),
    'vanilla': ((VANILLA,),),
    'racing': (tuple(RACING_CATEGORIES),),
    'bootcamp': (tuple(BOOTCAMP_CATEGORIES),),
    'survivor': (tuple(SURVIVOR_CATEGORIES),),
    'defilante': ((18,),),
}
```

- Keys are the room modes returned by `Room.mode` (`normal`, `vanilla`, `racing`, `bootcamp`, `survivor`, `defilante`; tribe houses do not rotate).
- Each value is a tuple of *slots*; each slot is a tuple of categories that slot may draw from.
- `normal` has 11 slots in order: normal/protected (0, 1), vanilla, 4, 9, 5, 0/1 again, vanilla, dual shaman (8), 6, no-shaman (7), and 66. `Room.pick_map` moves one slot forward each round and wraps around.
- The single-slot modes just draw from their own categories every round. `tuple(RACING_CATEGORIES)` turns the frozenset into a tuple; order does not matter because it is only used with `in`.
- If no stored map matches a slot, the room plays a random vanilla map instead (see `Room.pick_map`).

### Lines 37–42 — shamans(category)

```python
def shamans(category: int) -> int:
    if category in NO_SHAMAN:
        return 0
    if category in DUAL_SHAMAN:
        return 2
    return 1
```

- Returns how many shamans a map of this category gets: 0 for `NO_SHAMAN`, 2 for `DUAL_SHAMAN`, otherwise 1.
- `VANILLA` (-1) is in neither set, so vanilla maps have one shaman.
- `Room.pick_shamans` further caps this at "number of players minus one".

### Lines 45–52 — round_seconds(category)

```python
def round_seconds(category: int) -> int:
    if category in RACING_CATEGORIES:
        return 60
    if category in BOOTCAMP_CATEGORIES:
        return 360
    if category in SURVIVOR_CATEGORIES:
        return 90
    return 120
```

- Round length in seconds: racing 60, bootcamp 360 (6 minutes), survivor 90, anything else 120 (2 minutes).
- Défilante (18) and vanilla fall into the 120 default.

### Lines 55–61 — CustomMap fields

```python
@dataclass
class CustomMap:
    code: int
    xml: str
    author: str = ''
    category: int = 0
    compressed: bytes = field(init=False, repr=False)
```

- `code`: map number. `xml`: the map text.
- `author`: shown by the client; defaults to empty.
- `category`: the P-code; defaults to 0 (normal).
- `compressed`: the zlib bytes sent to the client. `init=False` means you do not pass it; `repr=False` keeps big byte strings out of debug prints.

### Lines 63–64 — compress once at creation

```python
    def __post_init__(self) -> None:
        self.compressed = zlib.compress(self.xml.encode('utf-8'))
```

- Right after construction, the XML is UTF-8 encoded and compressed. Doing it once here means every `NEW_MAP` packet just reuses the bytes.
- Note: if you later change `xml` on an existing object, `compressed` is *not* updated.

### Lines 66–68 — is_racing

```python
    @property
    def is_racing(self) -> bool:
        return self.category in RACING_CATEGORIES
```

- `True` for any of the four racing categories. Used by `Maps.racing()` and `Room.new_map_packet`.

### Lines 71–74 — default_tribe_house()

```python
@functools.lru_cache(maxsize=None)
def default_tribe_house() -> CustomMap:
    with open(DEFAULT_TRIBE_HOUSE_XML, encoding='utf-8') as xml_file:
        return CustomMap(DEFAULT_TRIBE_HOUSE_MAP, xml_file.read().strip(), '', TRIBE_HOUSE)
```

- Reads `server/data/tribe_house.xml` the first time it is called and caches the resulting `CustomMap` forever (`lru_cache`, no arguments, so one cache entry).
- `.strip()` removes surrounding whitespace/newlines from the file.
- The map gets code 0, no author and category 22.
- Called by `Room.start_round` when a tribe house plays map 0 and no stored map 0 exists.

### Lines 77–79 — Maps container

```python
class Maps:
    def __init__(self, maps: Optional[Dict[int, CustomMap]] = None):
        self.by_code: Dict[int, CustomMap] = maps or {}
```

- A thin wrapper around a dict `{code: CustomMap}`.
- `maps or {}` gives each instance its own empty dict when nothing is passed (never use `{}` as a default argument value: it would be shared).

### Lines 81–85 — Maps.load(db_path)

```python
    @classmethod
    def load(cls, db_path: str) -> Maps:
        with closing(connect(db_path)) as conn:
            rows = conn.execute('SELECT code, xml, author, category FROM maps').fetchall()
        return cls({code: CustomMap(code, xml, author, category) for code, xml, author, category in rows})
```

- `@classmethod`: called on the class (`Maps.load(path)`), receives the class as `cls`.
- Line 83 opens the database through `connect` (which also creates the table if missing) and guarantees it is closed.
- Line 84 reads every stored map into memory.
- Line 85 builds a `CustomMap` per row (compressing each XML) and returns a new `Maps`.
- Everything is loaded once at start-up; maps added to the database later are not seen until a restart.

### Lines 87–88 — get(code)

```python
    def get(self, code: int) -> Optional[CustomMap]:
        return self.by_code.get(code)
```

- The stored map with that code, or `None` (then the room treats it as a vanilla code).

### Lines 90–91 — racing()

```python
    def racing(self) -> List[CustomMap]:
        return [custom_map for custom_map in self.by_code.values() if custom_map.is_racing]
```

- All racing maps. Only used by `tests/test_racing.py`; rooms use `in_categories` instead.

### Lines 93–94 — in_categories(categories)

```python
    def in_categories(self, categories: Container[int]) -> List[CustomMap]:
        return [custom_map for custom_map in self.by_code.values() if custom_map.category in categories]
```

- All maps whose category is in the given container (a rotation slot). Linear scan over the whole library, done once per round in `Room.pick_map`.

### Lines 97–103 — connect(db_path)

```python
def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS maps (code INTEGER PRIMARY KEY, xml TEXT NOT NULL,'
        " author TEXT NOT NULL DEFAULT '', category INTEGER NOT NULL DEFAULT 0)"
    )
    return conn
```

- Opens the SQLite file and makes sure the `maps` table exists (`CREATE TABLE IF NOT EXISTS` does nothing when it already does).
- Columns: `code` (primary key, so one row per map code), `xml` (required), `author` (default empty), `category` (default 0).
- Returns the open connection; the caller must close it.

### Lines 106–109 — save_maps() — choose columns to update

```python
def save_maps(db_path: str, maps: Iterable[CustomMap], keep_author: bool = True) -> List[int]:
    updated_columns = 'xml = excluded.xml, category = excluded.category'
    if not keep_author:
        updated_columns += ', author = excluded.author'
```

- Writes many maps and returns the codes that were *new*.
- `updated_columns` is the SET clause used when a code already exists: by default only `xml` and `category` are replaced, so an existing author is kept.
- With `keep_author=False` the author is overwritten too. Both `tools/extract_maps.py` and `tools/maps_sync.py` pass `keep_author=False`.
- The SQL is built by string concatenation, but only from these two fixed strings, never from user input, so there is no injection risk.

### Lines 110–117 — save_maps() — the upsert

```python
    with closing(connect(db_path)) as conn, conn:
        known_codes = stored_codes(conn)
        conn.executemany(
            'INSERT INTO maps (code, xml, author, category) VALUES (?, ?, ?, ?) ON CONFLICT (code)'
            ' DO UPDATE SET ' + updated_columns,
            [(custom_map.code, custom_map.xml, custom_map.author, custom_map.category) for custom_map in maps],
        )
        return sorted(stored_codes(conn) - known_codes)
```

- Line 110 stacks two context managers: `closing(...)` closes the connection at the end; the second `conn` opens a transaction that commits on success or rolls back on any exception, so a batch is all-or-nothing.
- Line 111 records which codes existed before.
- Lines 112–116: `executemany` runs the upsert once per map. `?` placeholders keep values safely separated from SQL. `ON CONFLICT (code) DO UPDATE SET ...` updates the existing row instead of failing.
- Line 115 turns each `CustomMap` into a `(code, xml, author, category)` tuple. `maps` may be any iterable, including a generator (as `tools/extract_maps.py` passes).
- Line 117 returns codes present now but not before, sorted ascending. The `return` sits inside the `with`, so the commit happens as the function exits.

### Lines 120–121 — stored_codes(conn)

```python
def stored_codes(conn: sqlite3.Connection) -> Set[int]:
    return {code for (code,) in conn.execute('SELECT code FROM maps')}
```

- Set of every map code in the table. `for (code,) in ...` unpacks each one-column row.

## How it behaves at runtime

**Start-up:** `server/app.py` calls `Maps.load('server/accounts.db')`. Each row becomes a `CustomMap`, compressed once, and the `Maps` object is stored on `World`.

**A normal room picks its next map:**

1. `Room.pick_map` advances `rotation_slot`, e.g. to slot 3 of `ROTATIONS['normal']`, which is `(9,)`.
2. It calls `world.maps.in_categories((9,))` and gets every stored category-9 map.
3. It picks one at random (avoiding the map just played when there is a choice); if the list is empty it picks a random vanilla code 0–210.
4. `Room.start_round` calls `world.maps.get(code)`. For a stored map it sends `custom_map.compressed`; `shamans(category)` and `round_seconds(category)` set the shaman count and timer.

**Importing maps:** `python tools/maps_sync.py import maps.json.gz` builds `CustomMap` objects and calls `save_maps(db, maps, keep_author=False)`, which upserts them in one transaction and returns the new codes. The running server must be restarted to see them.

```mermaid
sequenceDiagram
    participant R as Room
    participant M as Maps
    R->>M: in_categories(ROTATIONS[mode][slot])
    M-->>R: [CustomMap, ...]
    R->>R: random.choice(codes) or vanilla 0..210
    R->>M: get(code)
    M-->>R: CustomMap or None
    R->>R: shamans(category), round_seconds(category)
```

## Gotchas

- **No hot reload.** The library is read once in `Maps.load`; new rows in the table need a server restart.
- **`compressed` is computed once** in `__post_init__`. Mutating `xml` afterwards leaves stale compressed bytes.
- **`VANILLA` is `-1`, not a real category.** `Room.new_map_packet` sends `max(category, 0)` so the client never receives -1.
- **The vanilla rotation slot rarely matches stored maps.** Slots `(VANILLA,)` look for stored maps with category -1; maps imported by the tools normally carry real categories, so these slots usually fall back to a random built-in vanilla map 0–210 (that fallback is the intended result).
- **`save_maps` keeps existing authors by default**, but both tools pass `keep_author=False`. Re-importing with the default changes XML and category but not the author.
- **Upsert needs SQLite 3.24+** (`ON CONFLICT ... DO UPDATE`). Python builds since 3.7 ship a new enough SQLite in practice.
- **Category meanings beyond the groupings are game conventions** from the Transformice wiki; this file only relies on the sets defined at the top. The exact names of categories 27, 37, 38 and 66 are not documented in the code.
