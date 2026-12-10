# tools/maps_sync.py

What this file does: copies custom maps from one server database to another without touching player accounts. `export` dumps the `maps` table of a database into a gzip-compressed JSON file; `import` reads such a file and adds new maps or updates existing ones in another database. Typical use: you collected maps on your laptop and want them on the cloud server. Import never deletes maps, and the server only loads maps at startup, so restart it after an import.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Depends on | `server/accounts/store.py` | `DEFAULT_PATH` (`server/accounts.db`) |
| Depends on | `server/game/maps.py` | `CustomMap` dataclass, `connect()` (opens DB and creates `maps` table), `save_maps()` (upsert) |
| Tested by | `tests/test_maps_sync.py` | export/import round trip, idempotent re-import, rejecting bad files |
| Related | `tools/extract_maps.py` | also writes into the `maps` table (from a packet capture) via `save_maps` |

```mermaid
flowchart LR
    A[(laptop accounts.db)] -->|export| F[maps.json.gz]
    F -->|import| B[(server accounts.db)]
    subgraph tools/maps_sync.py
      export_maps
      read_maps --> import_maps
    end
    import_maps --> save_maps[server/game/maps.py save_maps]
```

## Key ideas

- **Map**: a Transformice level, stored as XML text. Each has a numeric `code` (players type `@123456`), an `author` and a `category` (the "P" category number that decides the map rotation, e.g. racing maps).
- **`CustomMap`**: a dataclass (a class whose `__init__` is generated from typed fields) in `server/game/maps.py`: `code`, `xml`, `author=''`, `category=0`. On creation it also zlib-compresses the XML for sending to clients.
- **Upsert**: "insert, or update if the key already exists". SQLite spells it `INSERT ... ON CONFLICT (code) DO UPDATE SET ...`.
- **gzip + JSON**: the export file is a JSON document compressed with gzip. `gzip.open(..., 'wt')` gives a text file object that compresses on write.
- **`contextlib.closing`**: a context manager (an object used with `with` that runs cleanup on exit) that calls `.close()` at the end. Needed because `sqlite3.Connection`'s own `with` only commits/rolls back, it does not close.

## Walkthrough

### Lines 1–8 — docstring

```python
"""Copy maps between server databases without touching accounts.

    python tools/maps_sync.py export maps.json.gz [--db server/accounts.db]
    python tools/maps_sync.py import maps.json.gz [--db server/accounts.db]

Import only adds and updates maps (XML, author, category): maps missing from the file stay. The server loads maps at
start, so restart it after an import.
"""
```

- Usage for both actions. Its first line is also reused as the `--help` description (line 79). No shebang, so run it with `python`.

### Lines 10–18 — imports

```python
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from contextlib import closing
from typing import List
```

- Line 10: lazy type hints (repo convention).
- Lines 12–18: argparse for CLI, gzip/json for the file format, os/sys for the import path, `closing` for DB connections, `List` for type hints.

### Lines 20–22 — project imports

```python
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server.accounts.store import DEFAULT_PATH  # noqa: E402
from server.game.maps import CustomMap, connect, save_maps  # noqa: E402
```

- Line 20: put the repo root (parent of `tools/`) first on `sys.path` so `server` imports work.
- Line 21: default DB path.
- Line 22: `connect(db_path)` opens SQLite and runs `CREATE TABLE IF NOT EXISTS maps (code INTEGER PRIMARY KEY, xml TEXT NOT NULL, author TEXT NOT NULL DEFAULT '', category INTEGER NOT NULL DEFAULT 0)`. `save_maps` upserts a list of `CustomMap` and returns the codes that were new.

### Lines 24–25 — constants

```python
FORMAT = 1
ENTRY_PREVIEW_CHARS = 80
```

- `FORMAT`: version number written into every export and checked on import. Bump it if the file layout ever changes so old files are rejected cleanly.
- `ENTRY_PREVIEW_CHARS`: how much of a bad entry to show in an error message (map XML can be huge).

### Lines 28–34 — `export_maps`

```python
def export_maps(db_path: str, out_path: str) -> int:
    with closing(connect(db_path)) as conn:
        rows = conn.execute('SELECT code, xml, author, category FROM maps ORDER BY code').fetchall()
    maps = [{'code': code, 'xml': xml, 'author': author, 'category': category} for code, xml, author, category in rows]
    with gzip.open(out_path, 'wt', encoding='utf-8', compresslevel=9) as file:
        json.dump({'format': FORMAT, 'maps': maps}, file, separators=(',', ':'))
    return len(maps)
```

- Line 29: open the source DB; `closing` closes it after the block. If the DB had no `maps` table, `connect` creates an empty one.
- Line 30: read every map, sorted by code so the file is deterministic.
- Line 31: turn each row tuple into a dict.
- Line 32: open the output as gzip text, UTF-8, maximum compression (9). XML compresses very well.
- Line 33: write `{"format":1,"maps":[...]}`. `separators=(',', ':')` removes spaces for a smaller file.
- Line 34: return how many maps were exported (printed by `main`).

Example file content (before gzip):

```json
{"format":1,"maps":[{"code":7000001,"xml":"<C><P/>...</C>","author":"Mouse","category":0}]}
```

### Lines 37–45 — `is_valid_entry`

```python
def is_valid_entry(entry) -> bool:
    return (
        isinstance(entry, dict)
        and type(entry.get('code')) is int
        and type(entry.get('category')) is int
        and isinstance(entry.get('xml'), str)
        and bool(entry['xml'])
        and isinstance(entry.get('author'), str)
    )
```

- Validates one entry of an untrusted file before it reaches the DB.
- Line 39: must be a JSON object.
- Lines 40–41: `type(...) is int` (not `isinstance`) on purpose: in Python `True` is an `int` subclass, so `isinstance(True, int)` is `True`. The strict check rejects `true`/`false` as code or category.
- Lines 42–43: XML must be a non-empty string (`xml` column is `NOT NULL`, and an empty map is useless).
- Line 44: author must be a string (may be empty).
- It does not check that the XML is well-formed.

### Lines 48–58 — `read_maps`

```python
def read_maps(path: str) -> List[CustomMap]:
    with gzip.open(path, 'rt', encoding='utf-8') as file:
        data = json.load(file)
    if not isinstance(data, dict) or data.get('format') != FORMAT or not isinstance(data.get('maps'), list):
        raise ValueError(f'{path} is not a maps_sync export (format {FORMAT})')
    maps = []
    for entry in data['maps']:
        if not is_valid_entry(entry):
            raise ValueError(f'bad map entry in {path}: {str(entry)[:ENTRY_PREVIEW_CHARS]}')
        maps.append(CustomMap(entry['code'], entry['xml'], entry['author'], entry['category']))
    return maps
```

- Lines 49–50: decompress and parse JSON. A non-gzip file raises `gzip.BadGzipFile`; bad JSON raises `json.JSONDecodeError` (a `ValueError` subclass).
- Lines 51–52: the top level must be an object with `format == 1` and a `maps` list, else `ValueError`.
- Lines 54–57: validate every entry; the first bad one aborts the whole import with a short preview. Nothing is written yet at this point, so a bad file never half-imports.
- Line 57: build `CustomMap` objects (this also compresses each XML once, a small cost).

### Lines 61–75 — `import_maps`

```python
def import_maps(db_path: str, in_path: str) -> dict:
    maps = read_maps(in_path)
    with closing(connect(db_path)) as conn:
        existing = {
            code: (xml, author, category)
            for code, xml, author, category in conn.execute('SELECT code, xml, author, category FROM maps')
        }
    updated = sum(
        1
        for custom_map in maps
        if custom_map.code in existing
        and existing[custom_map.code] != (custom_map.xml, custom_map.author, custom_map.category)
    )
    new_codes = save_maps(db_path, maps, keep_author=False)
    return {'in_file': len(maps), 'new': len(new_codes), 'updated': updated, 'total': len(existing) + len(new_codes)}
```

- Line 62: read and validate the whole file first.
- Lines 63–67: load the current maps into a dict `code -> (xml, author, category)`, so we can tell which imported maps really change something.
- Lines 68–73: count "updated" maps: the code already exists and at least one of xml/author/category differs. Identical maps are not counted.
- Line 74: `save_maps(..., keep_author=False)` upserts all maps in one transaction. `keep_author=False` means the author column is overwritten too (by default `save_maps` keeps the stored author, which is what `extract_maps.py` wants). Returns the sorted list of codes that did not exist before.
- Line 75: summary dict. `total` = old count + new ones (since import never deletes).
- Note: the "existing" snapshot and the write are two separate connections, so if another process writes in between, the counts may be slightly off. Harmless for a manual tool.

### Lines 78–91 — `main`

```python
def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('action', choices=('export', 'import'))
    parser.add_argument('file', help='.json.gz export')
    parser.add_argument('--db', default=DEFAULT_PATH, help="server database (default: the server's accounts.db)")
    args = parser.parse_args(argv)
    if args.action == 'export':
        print(f'exported {export_maps(args.db, args.file)} maps to {args.file}')
    else:
        result = import_maps(args.db, args.file)
        print(
            f'imported {result["in_file"]} maps: {result["new"]} new, {result["updated"]} updated, '
            f'{result["total"]} in the database'
        )
```

- Line 79: description = first docstring line.
- Line 80: action must be `export` or `import`.
- Line 81: the `.json.gz` path (output for export, input for import).
- Line 82: database to read/write.
- Lines 84–85: export and report the count.
- Lines 86–91: import and print e.g. `imported 120 maps: 15 new, 3 updated, 980 in the database`. A `ValueError` from a bad file is not caught, so it shows as a traceback.

### Lines 94–95 — entry point

```python
if __name__ == '__main__':
    main()
```

- Run only when executed directly.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant U as You
    participant L as laptop accounts.db
    participant F as maps.json.gz
    participant S as server accounts.db
    U->>L: maps_sync.py export maps.json.gz
    L-->>F: all rows of maps, gzip JSON
    U->>S: maps_sync.py import maps.json.gz --db server/accounts.db
    F-->>S: validate all, then upsert in one transaction
    U->>S: restart the server so it reloads maps
```

`tests/test_maps_sync.py` proves: maps only in the target stay, changed maps are updated (including author), new maps are added; importing the same file twice reports `new 0, updated 0`; malformed files raise `ValueError` without writing.

## Gotchas

- **Restart required**: the server loads maps into memory at startup (`Maps` in `server/game/maps.py`); a running server will not see imported maps.
- **No deletes**: removing a map on the source and re-importing does not remove it on the target.
- **Author is overwritten** on import (`keep_author=False`), unlike `extract_maps.py`.
- **All-or-nothing validation**, but no XML validation: broken XML in a valid entry is stored as-is.
- `type(x) is int` rejects booleans on purpose; do not "simplify" it to `isinstance`.
- Exporting from a DB path that does not exist creates an empty DB file and an export with 0 maps.
