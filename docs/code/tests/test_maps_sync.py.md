# tests/test_maps_sync.py

## What this file does

Tests for `tools/maps_sync.py`, the command-line tool that copies custom maps between two server databases through a
gzip-compressed JSON file (for example from a local PC to a cloud server) without touching accounts. They prove that an
import adds new maps and updates changed ones but never deletes maps missing from the file, that importing the same
file twice is a no-op, and that malformed files are rejected before anything is written.

## Where it fits

- Tests: `tools/maps_sync.py` (`export_maps`, `import_maps`, which uses `read_maps` and `is_valid_entry`).
- Uses `server/game/maps.py`: `CustomMap` (a map record), `save_maps` (insert or update rows) and `Maps.load`
  (read the table back).
- No `support` import and no server: two SQLite files in a temporary directory stand for the "local" and "cloud"
  databases.

```mermaid
flowchart LR
    L[(local.db)] -->|export_maps| F[maps.json.gz]
    F -->|import_maps| C[(cloud.db)]
    T[tests/test_maps_sync.py] -.-> L
    T -.-> C
```

## Key ideas

| Term | Meaning |
|---|---|
| Map code | The number players type after `@` (e.g. `@1001`); the primary key of the `maps` table. |
| Map XML | A Transformice map is an XML document like `<C><P /><Z><S /></Z></C>` (`C` = map, `P` = properties, `Z` = content, `S` = grounds). |
| Category | Map rotation category (`P1`, `P17` = racing, ...). Stored as an int. |
| `CustomMap(code, xml, author, category)` | Dataclass for one map. |
| Export format | gzip + JSON `{"format": 1, "maps": [{"code", "xml", "author", "category"}, ...]}`. |
| Upsert | "Insert, or update if it exists" — SQLite `INSERT ... ON CONFLICT (code) DO UPDATE`. |
| `tempfile.TemporaryDirectory` | Makes a temp folder; `.cleanup()` deletes it with everything inside. |

## Walkthrough

### Lines 1–8 — imports

```python
import gzip
import json
import os
import tempfile
import unittest

from server.game.maps import CustomMap, Maps, save_maps
from tools import maps_sync
```

- `gzip` and `json`: write deliberately bad export files in the third test.
- `os`, `tempfile`: temporary folder and paths.
- `CustomMap`, `Maps`, `save_maps` from the server's map module; `maps_sync` is the tool under test.

### Line 10 — a minimal map

```python
XML = '<C><P /><Z><S /></Z></C>'
```

- The smallest valid map XML used for every map in these tests.

### Lines 13–19 — setUp: temp folder and three paths

```python
class MapsSyncTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.local = os.path.join(self.dir.name, 'local.db')
        self.cloud = os.path.join(self.dir.name, 'cloud.db')
        self.file = os.path.join(self.dir.name, 'maps.json.gz')
```

- Creates a temporary directory and schedules its deletion.
- `local` and `cloud` are two database paths (created on first use); `file` is the export file path.

### Lines 21–24 — test_import_adds_and_updates_without_removing: the setup

```python
    def test_import_adds_and_updates_without_removing(self):
        save_maps(self.cloud, [CustomMap(1001, XML, 'Cloud', 1), CustomMap(1002, XML, 'Kept', 1)])
        save_maps(self.local, [CustomMap(1001, XML + '<!-- v2 -->', 'Local', 1), CustomMap(1003, XML, 'New', 17)])
        self.assertEqual(maps_sync.export_maps(self.local, self.file), 2)
```

- Cloud has maps 1001 (by "Cloud") and 1002 ("Kept").
- Local has a newer 1001 (different XML, author "Local") and a new 1003 in category 17.
- Exporting local writes 2 maps (`export_maps` returns the count).

### Lines 26–33 — test_import_adds_and_updates_without_removing: the result

```python
        result = maps_sync.import_maps(self.cloud, self.file)

        self.assertEqual(result, {'in_file': 2, 'new': 1, 'updated': 1, 'total': 3})
        maps = Maps.load(self.cloud).by_code
        self.assertEqual(sorted(maps), [1001, 1002, 1003])
        self.assertEqual((maps[1001].xml, maps[1001].author), (XML + '<!-- v2 -->', 'Local'))
        self.assertEqual(maps[1002].author, 'Kept')
        self.assertEqual((maps[1003].author, maps[1003].category), ('New', 17))
```

- `import_maps(cloud, file)` returns a summary: 2 maps in the file, 1 new (1003), 1 updated (1001), 3 in the database afterwards.
- Reloading the cloud database shows all three codes, so 1002 (absent from the file) was **not** removed.
- 1001 now has local's XML and author: an import overwrites the author too (`keep_author=False`).
- 1003 kept its author and category 17.

### Lines 35–41 — test_importing_the_same_file_twice_changes_nothing

```python
    def test_importing_the_same_file_twice_changes_nothing(self):
        save_maps(self.local, [CustomMap(1001, XML, 'A', 1)])
        maps_sync.export_maps(self.local, self.file)
        maps_sync.import_maps(self.cloud, self.file)
        self.assertEqual(
            maps_sync.import_maps(self.cloud, self.file), {'in_file': 1, 'new': 0, 'updated': 0, 'total': 1}
        )
```

- Exports one map and imports it into an empty cloud database.
- A second import reports 0 new and 0 updated: "updated" only counts maps whose `(xml, author, category)` actually differs from what is stored.

### Lines 43–53 — test_bad_files_are_refused_before_writing

```python
    def test_bad_files_are_refused_before_writing(self):
        for data in (
            {'maps': []},
            {'format': 1, 'maps': [{'code': '1', 'xml': XML, 'author': '', 'category': 0}]},
            {'format': 1, 'maps': [{'code': 1, 'xml': '', 'author': '', 'category': 0}]},
        ):
            with gzip.open(self.file, 'wt') as f:
                json.dump(data, f)
            with self.assertRaises(ValueError):
                maps_sync.import_maps(self.cloud, self.file)
        self.assertEqual(Maps.load(self.cloud).by_code, {})
```

- Three bad files are written with `gzip.open(..., 'wt')` + `json.dump`:
  1. no `format` key — not an export of this tool;
  2. `code` is the string `'1'` instead of an int;
  3. `xml` is empty.
- Each import must raise `ValueError`. `read_maps` validates the **whole** file before `save_maps` runs.
- Line 53: the cloud database has no maps at all, proving nothing was partly written.

### Lines 56–57 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

`python tools/maps_sync.py import maps.json.gz --db server/accounts.db` does what the first test checks:

1. `read_maps` opens the gzip file, checks `format == 1` and that `maps` is a list, and validates each entry (int code
   and category, non-empty string XML, string author). Any problem raises `ValueError` before touching the database.
2. It reads the current `(xml, author, category)` of every stored map and counts how many file maps differ.
3. `save_maps(..., keep_author=False)` upserts all maps in one transaction and returns the codes that are new.
4. It returns `{'in_file', 'new', 'updated', 'total'}`; `main()` prints it. The running server must be restarted to
   see the maps (it loads them at start).

## Gotchas

- Import never deletes. To remove a map from the target you must do it another way.
- Import overwrites `author` (unlike `save_maps`'s default `keep_author=True`), so the file is the source of truth.
- `type(...) is int` is used on purpose: `True`/`False` (which are `int` subclasses) are rejected as codes.
- The temporary databases are created by `connect()` on first use, so `Maps.load(cloud)` on an untouched path returns
  an empty table instead of failing.
