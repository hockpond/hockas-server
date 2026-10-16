# tools/fetch_consumables.py

What this file does: downloads the list of released consumables (the items in a player's inventory bag: coins, chests, throwables, fireworks, costumes, pets, ...) from two pages of the Transformice fandom wiki, `Inventory` and `Chest`, and writes them to `server/data/consumables.json`. For each item it records id, name, kind, inventory category, maximum stack, whether it can be traded, and kind-specific data (costume fur, pet id, paint colour, wallpaper name, chest rewards). The server loads that JSON at start (`server/consumables/items.py`). Run it by hand when the wiki changes; it is not used at runtime.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Called by | a human | `python tools/fetch_consumables.py` |
| Writes | `server/data/consumables.json` | the consumables catalog (185 items in the committed file) |
| Read by | `server/consumables/items.py` (`CATALOG_PATH`, `load_catalog`) | builds `Item` dataclasses; `category` is sent in the inventory packet, `tradable` gates trades, `data` drives item effects |
| Depends on | `https://transformice.fandom.com/api.php` | network access |

No test imports this script (the committed JSON is used by the consumables/trade tests instead).

```mermaid
flowchart LR
    inv[(wiki: Inventory)] --> fc[tools/fetch_consumables.py]
    chest[(wiki: Chest)] --> fc
    fc --> json[server/data/consumables.json]
    json --> items[server/consumables/items.py]
```

## Key ideas

- **Wikitext**: the raw markup of a wiki page, fetched with the MediaWiki API (`action=parse&prop=wikitext`).
- **Wiki table syntax**:

  ```
  {| class="wikitable"
  ! ID !! ... (header cells start with !)
  |-
  | 1
  | [[File:Pufferfish.png]]
  | Pufferfish
  | 80
  |}
  ```

  `{|` opens a table, `|-` starts a row, `| ...` is a cell, `! ...` is a header cell, `|}` closes the table. A cell may have attributes before a pipe: `| style="..." | value`.
- **Section headings**: `== Coins ==`, `=== Sub ===`.
- **Templates**: `{{yes}}`, `{{ColorPalette|#5EC93E}}`, `{{Shop clickpic|head|189}}` are wiki templates (calls with arguments separated by `|`).
- **Kind / category**: `kind` is a readable type string used by the server's logic; `category` is the number the game client uses to group items in the inventory:

  | Wiki section | kind | category |
  |---|---|---|
  | Coins | coin | 10 |
  | Chests | chest | 20 |
  | Throwables, Fireworks | throwable, firework | 30 |
  | Wallpapers, Paintbrushes, Tag, Selfie, Letters | wallpaper, paintbrush, tag, selfie, letter | 40 |
  | Costumes, Pets | costume, pet | 50 |
  | Miscellaneous | misc | 100 |

- **Regular expression (regex)**: a pattern language for matching text (`re` module). `(?=...)` is a lookahead (match only if followed by ...), `re.M` makes `^`/`$` match at each line, `re.I` ignores case.

## Walkthrough

### Lines 1–5 — shebang and docstring

```python
#!/usr/bin/env python3
"""Download the released consumables (wiki pages Inventory and Chest) into server/data/consumables.json.

Usage: python tools/fetch_consumables.py
"""
```

- Purpose and usage; no arguments.

### Lines 7–13 — imports

```python
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
```

- Stdlib only: `json`, `os` paths, `re` regexes, `urllib` for HTTP.

### Lines 15–17 — paths and API

```python
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'server', 'data', 'consumables.json')
API = 'https://transformice.fandom.com/api.php'
```

- Repo root, output file, wiki API endpoint.

### Lines 18–31 — `SECTIONS`

```python
SECTIONS = {
    'Coins': ('coin', 10),
    'Chests': ('chest', 20),
    'Throwables': ('throwable', 30),
    'Fireworks': ('firework', 30),
    'Wallpapers': ('wallpaper', 40),
    'Paintbrushes': ('paintbrush', 40),
    'Tag': ('tag', 40),
    'Selfie': ('selfie', 40),
    'Letters': ('letter', 40),
    'Costumes': ('costume', 50),
    'Pets': ('pet', 50),
    'Miscellaneous': ('misc', 100),
}
```

- Which headings of the `Inventory` page to read, and the `(kind, category)` given to every item in that section (see table above). Sections not listed are ignored.

### Line 32 — `UNTRADABLE_NAME`

```python
UNTRADABLE_NAME = re.compile(r'untradable', re.I)
```

- Matches "untradable" anywhere in a name, any case, e.g. `Yellow fireworks (untradable)`. Used when a table has no "Tradable" column.

### Lines 33–45 — `SHOP_CATEGORIES`

```python
SHOP_CATEGORIES = {
    'head': 0,
    'eyes': 1,
    'ears': 2,
    'mouth': 3,
    'neck': 4,
    'hair': 5,
    'tail': 6,
    'contacts': 7,
    'hands': 8,
    'tattoo': 11,
    'fur': 22,
}
```

- Wiki clothing category names (as used in `{{Shop clickpic|head|189}}` on the Chest page) -> the server's clothing slot numbers (the same numbers as in `tools/fetch_shop_prices.py`).

### Lines 46–51 — `EXTRAS`

```python
EXTRAS = {
    'costume': ('fur', r'Shop-fur(\d+)', int),
    'pet': ('pet', r'Familier (\d+)', int),
    'paintbrush': ('color', r'ColorPalette\|#([0-9A-Fa-f]{6})', lambda v: int(v, 16)),
    'wallpaper': ('wallpaper', r'/wallpaper/(\w+)\.jpg', str),
}
```

- For some kinds, extra data is pulled from the raw row cells with a regex; the format is `kind: (key in data, regex, converter)`.

  | kind | Regex looks for | Stored as | Example |
  |---|---|---|---|
  | costume | an image name like `Shop-fur10` | `data.fur` int (the fur the costume gives) | Skeleton -> `{'fur': 10}` |
  | pet | `Familier 2` (French "pet", an image name) | `data.pet` int | Reindeer -> `{'pet': 2}` |
  | paintbrush | `{{ColorPalette\|#56C93E}}` | `data.color` int from hex | Green paintbrush -> `{'color': 5687614}` |
  | wallpaper | a URL `.../wallpaper/fishing.jpg` | `data.wallpaper` string | `{'wallpaper': 'fishing'}` |

### Line 52 — `DEFAULT_MAX`

```python
DEFAULT_MAX = 80
```

- Stack limit used when a row has no number for it.

### Lines 55–61 — `wikitext`

```python
def wikitext(page: str) -> str:
    query = urllib.parse.urlencode(
        {'action': 'parse', 'page': page, 'prop': 'wikitext', 'format': 'json', 'formatversion': 2}
    )
    request = urllib.request.Request(f'{API}?{query}', headers={'User-Agent': 'tfm-server/fetch_consumables'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['parse']['wikitext']
```

- Calls the API for the page's raw source; `formatversion=2` returns `wikitext` as a plain string. Custom User-Agent, 60 s timeout. Unlike `fetch_shop_prices.py` it does not pass `redirects=1`, so a renamed page would fail with a `KeyError` (the API returns an `error` object instead of `parse`).

### Lines 64–68 — `plain`

```python
def plain(cell: str) -> str:
    cell = re.sub(r'<ref[^>]*>.*?</ref>|<ref[^>]*/>', '', cell)
    cell = re.sub(r'\[\[(?:[^|\]]*\|)?([^\]]*)\]\]', r'\1', cell)
    cell = re.sub(r"'{2,}|\{\{[^}]*\}\}|<[^>]+>", '', cell)
    return cell.strip()
```

- Turns a wikitext cell into plain text.
- Line 65: drop footnotes `<ref>...</ref>` and `<ref ... />`.
- Line 66: links `[[Page|label]]` -> `label`, `[[Page]]` -> `Page`.
- Line 67: drop bold/italic quotes (`''`, `'''`), simple templates `{{...}}` (no nested braces), and HTML tags.
- Line 68: trim.

### Lines 71–75 — `rows`

```python
def rows(table: str):
    for row in re.split(r'\n\|-[^\n]*', table)[1:]:
        lines = (line[1:] for line in row.split('\n') if line.startswith('|'))
        cells = [cell for cell in lines if not cell.startswith('}')]
        yield [re.sub(r'^[^|\[]*=[^|\[]*\|', '', cell).strip() for cell in cells]
```

- Yields each table row as a list of raw cell strings.
- Line 72: split the table on row separators (`|-` lines, with any attributes); `[1:]` skips the part before the first separator (table start and headers).
- Line 73: cell lines start with `|`; remove that first character.
- Line 74: skip the table end `|}` (which became `}`).
- Line 75: remove cell attributes: `style="color:red" | value` -> `value`. The regex removes "text with `=` and no `|`/`[` up to the first `|`".
- It assumes one cell per line; inline `||` cells are not split.

### Lines 78–80 — `table_headers`

```python
def table_headers(table: str) -> list:
    header_block = table.split('\n|-')[0]
    return [plain(header.split('|')[-1]) for header in re.findall(r'^!(.*)$', header_block, re.M)]
```

- Header cells are the `!` lines before the first row separator. For each, drop attributes (keep what follows the last `|`) and convert to plain text, e.g. `['ID', 'Image', 'Name', 'Max', 'Tradable']`. One header per line is assumed (`!!` inline headers would stay merged).

### Lines 83–105 — `parse_item`

```python
def parse_item(cells: list, headers: list, kind: str, category: int) -> dict:
    texts = [plain(cell) for cell in cells if 'File:' not in cell]
    name = texts[1] if len(texts) > 1 else ''
    numbers = [text.replace(',', '') for text in texts[2:] if text.replace(',', '').isdigit()]
    if 'Tradable' in headers:
        tradable = '{{yes}}' in cells[headers.index('Tradable')].lower()
    else:
        tradable = kind != 'chest' and not UNTRADABLE_NAME.search(name)
    item = {
        'id': int(cells[0]),
        'name': name,
        'kind': kind,
        'category': category,
        'max': int(numbers[0]) if numbers else DEFAULT_MAX,
        'tradable': tradable,
        'data': {},
    }
    if kind in EXTRAS:
        key, pattern, convert = EXTRAS[kind]
        found = re.search(pattern, ' '.join(cells))
        if found:
            item['data'][key] = convert(found.group(1))
    return item
```

- Line 84: plain texts of the cells, skipping image cells (`[[File:...]]`).
- Line 85: after the id, the next text cell is the name.
- Line 86: the numeric cells after the name (commas removed).
- Lines 87–88: if the table has a "Tradable" column, the item is tradable when that cell contains `{{yes}}` (checked lowercase, so `{{Yes}}` also counts). The cell is looked up by header position in the **raw** cells (images included), so headers and cells must line up one-to-one.
- Lines 89–90: no such column: chests are never tradable; names containing "untradable" are not; everything else is.
- Lines 91–99: the item dict. `max` = first number after the name (the stack limit column), else 80.
- Lines 100–104: kind-specific extra data from the raw cells (images included, which is where `Shop-fur10` / `Familier 2` appear).

### Lines 108–123 — `parse`

```python
def parse(text: str) -> list:
    items, section = [], None
    for chunk in re.split(r'\n(?==+[^=\n]+=+\s*\n)', text):
        heading = re.match(r'=+([^=\n]+)=+', chunk)
        if heading:
            section = heading.group(1).strip()
        if section not in SECTIONS or '{|' not in chunk:
            continue
        kind, category = SECTIONS[section]
        table_start = chunk.index('{|')
        table = chunk[table_start : chunk.index('|}', table_start)]
        headers = table_headers(table)
        for cells in rows(table):
            if cells and cells[0].strip().isdigit():
                items.append(parse_item(cells, headers, kind, category))
    return sorted({item['id']: item for item in items}.values(), key=lambda item: item['id'])
```

- Line 110: split the page before every heading line (`\n` followed by `== Name ==`); the lookahead keeps the heading at the start of the next chunk.
- Lines 111–113: remember the current section name. Any heading (including sub-headings) replaces it, so a sub-heading not in `SECTIONS` makes its chunk be skipped.
- Lines 114–115: skip unknown sections and chunks with no table.
- Lines 116–118: take the **first** table of the chunk, from `{|` to `|}`. A chunk with `{|` but no `|}` would raise `ValueError` (`str.index`).
- Line 119: its headers.
- Lines 120–122: rows whose first cell is a number are items; other rows (e.g. notes) are skipped.
- Line 123: de-duplicate by id (the last occurrence wins) and sort by id.

### Lines 126–140 — `chest_rewards`

```python
def chest_rewards(text: str) -> dict:
    rewards = {}
    for row in re.split(r'\n\|-(?= id=)', text)[1:]:
        chest = re.match(r' id="(\d+)"', row)
        if not chest:
            continue
        clothing = [
            [SHOP_CATEGORIES[category], int(index)]
            for category, index in re.findall(r'\{\{Shop clickpic\|(\w+)\|(\d+)', row)
            if category in SHOP_CATEGORIES
        ]
        titles = [int(title) for title in re.findall(r'\{\{MouseTitle\|[^|}]*\|(\d+)', row)]
        badges = [int(badge) for badge in re.findall(r'\{\{Badge clickpic\|(\d+)', row)]
        rewards[int(chest.group(1))] = {'titles': titles, 'badges': badges, 'clothing': clothing}
    return rewards
```

- Reads what each chest can give, from the `Chest` page.
- Line 128: on that page, each chest is a table row with an HTML id: `|- id="2474"`. Split there (lookahead keeps ` id=...` in the row).
- Lines 129–131: the chest's item id; rows without one are skipped.
- Lines 132–136: clothing rewards from `{{Shop clickpic|<category>|<index>}}` -> `[slot, index]`, e.g. `[0, 189]` = head item 189. Unknown categories are skipped.
- Line 137: titles from `{{MouseTitle|<text>|<id>}}`.
- Line 138: badges from `{{Badge clickpic|<id>}}`.
- Line 139: store `{'titles': [...], 'badges': [...], 'clothing': [...]}` by chest id.

### Lines 143–154 — `main`

```python
def main() -> None:
    items = parse(wikitext('Inventory'))
    rewards = chest_rewards(wikitext('Chest'))
    for item in items:
        if item['id'] in rewards:
            item['data']['rewards'] = rewards[item['id']]
    with open(OUT, 'w', encoding='utf-8', newline='\n') as file:
        json.dump(
            {'source': 'https://transformice.fandom.com/wiki/Inventory + /wiki/Chest', 'items': items}, file, indent=1
        )
        file.write('\n')
    print(f'{len(items)} consumables -> {OUT}')
```

- Lines 144–145: download and parse both pages (both downloads happen before writing, so a network failure leaves the old file untouched).
- Lines 146–148: attach chest rewards to the matching chest items.
- Lines 149–153: write UTF-8 JSON with 1-space indent, Unix newlines (`newline='\n'` avoids `\r\n` on Windows), and a final newline (nice for git diffs).
- Line 154: e.g. `185 consumables -> .../server/data/consumables.json`.

Example entries from the committed file:

```json
{"id": 1, "name": "Pufferfish", "kind": "throwable", "category": 30, "max": 80, "tradable": true, "data": {}}
{"id": 2474, "name": "Christmas chest", "kind": "chest", "category": 20, "max": 5, "tradable": false,
 "data": {"rewards": {"titles": [127, 128], "badges": [33, 34], "clothing": [[0, 189], [2, 68]]}}}
```

(Reward lists shortened.)

### Lines 157–158 — entry point

```python
if __name__ == '__main__':
    main()
```

## How it behaves at runtime

1. `python tools/fetch_consumables.py`
2. Downloads `Inventory` wikitext; splits it into sections; for each known section reads the first table; each numeric row becomes an item with kind/category from the section.
3. Downloads `Chest` wikitext; reads every chest row's titles, badges and clothing.
4. Merges chest rewards into the chest items, writes `server/data/consumables.json`, prints the count.
5. Restart the server: `server/consumables/items.py` loads the file into `CATALOG` (`{id: Item}`) at import time.

## Gotchas

- **Fragile to wiki layout changes**: column order (id first, name second, max after), one cell per line, `|- id="..."` rows on the Chest page, the image names used by `EXTRAS`. A layout change silently gives wrong `max`/`tradable`/`data` rather than an error.
- **Hand-written server logic depends on ids** (e.g. `THROWN_OBJECTS`, `LETTERS` in `server/consumables/items.py`); a refetch that drops an item can break those features.
- Only the first table per section is read.
- Duplicate ids: the last row wins.
- No `redirects=1`: a renamed wiki page makes the script crash with `KeyError: 'parse'`.
- Overwrites `consumables.json` entirely, including any hand edits.
