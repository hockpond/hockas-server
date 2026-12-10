# tools/fetch_shop_prices.py

What this file does: downloads the official shop prices from the Transformice fandom wiki and writes them to `server/data/shop_prices.json`. It fetches the raw wiki source ("wikitext") of 12 shop pages through the MediaWiki API, finds every price row template `{{SR|...}}`, and records for each clothing item and shaman skin either `[cheese, fraises]` or `null` (not sold). `tools/build_shop_catalog.py` later reads that JSON to put prices into the shop catalog. Run it by hand when the wiki changes; it is not used at server runtime.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Called by | a human | `python3 tools/fetch_shop_prices.py` |
| Writes | `server/data/shop_prices.json` | the price table |
| Read by | `tools/build_shop_catalog.py` (`PRICES` path, `Prices` class) | merges prices into `server/data/shop_catalog.json` |
| Tested by | `tests/test_build_shop_catalog.py` (`WikiParsingTest`) | runs `collect()` on a sample wiki page |
| Depends on | `https://transformice.fandom.com/api.php` | network access |

```mermaid
flowchart LR
    wiki[(fandom wiki API)] --> fsp[tools/fetch_shop_prices.py]
    fsp --> prices[server/data/shop_prices.json]
    prices --> bsc[tools/build_shop_catalog.py]
    bsc --> cat[server/data/shop_catalog.json]
    cat --> server[server/shop/catalog.py]
```

## Key ideas

- **Wikitext**: the markup source of a wiki page. `{{Name|a|b|k=v}}` is a **template** call with positional arguments `a`, `b` and a named argument `k`. `[[Page|label]]` is a link. Templates can be nested, and their `|` separators must only be split at the top level.
- **`{{SR|...}}`**: the wiki's "shop row" template. Arguments: `code` (item slot, e.g. `he` = head), `id` (item number in that slot), `name`, `cheese price`, `fraise price`, then date/version/etc. `-` means "not sold for this currency". `t=c` means a collector item that is still sold; any other `t=...` means not sold.
- **Cheese / fraises**: the two in-game currencies. Cheese is earned by playing; fraises (strawberries) are the premium currency.
- **Clothing slots** (the number before `_` in the JSON key):

  | Wiki code | Slot | Wiki code | Slot |
  |---|---|---|---|
  | `he` head | 0 | `hs` hair style | 5 |
  | `ey` eyes | 1 | `ta` tail | 6 |
  | `ea` ears | 2 | `co` contact lenses | 7 |
  | `m` mouth | 3 | `ha` hands | 8 |
  | `n` neck | 4 | `tt` tattoo | 11 |
  | `f` fur | 22 | | |

- **Shaman skins**: the shaman is the player who builds objects to help the others reach the cheese; shaman objects (boxes, planks, ...) can have bought skins. `SHAMAN_CODES` maps the wiki code to the game's object type number: `sb` 1, `lb` 2, `sp` 3, `lp` 4, `bl` 6, `tr` 7, `a` 10, `ca` 17, `bn` 28. From the numbers, `sb`/`lb` look like small/large box and `sp`/`lp` small/large plank; the code itself does not name the others.
- **Generator**: a function using `yield`, producing values lazily one by one.

## Walkthrough

### Lines 1–6 — shebang and docstring

```python
#!/usr/bin/env python3
"""Download the official shop prices from https://transformice.fandom.com/wiki/Shop into server/data/shop_prices.json.

Wiki rows: {{SR|<code>|<id>|<name>|<cheese>|<fraises>|...}}; "-" = not sold for that currency; t=c = collector
(sold); any other t=... = not sold.
"""
```

- Purpose and the row format rules described in Key ideas.

### Lines 8–15 — imports

```python
from __future__ import annotations

import datetime
import json
import os
import re
import urllib.parse
import urllib.request
```

- `urllib` (stdlib) does the HTTP request, `json` decodes the API reply and writes the output, `re` for regexes, `datetime` for the "fetched" date.

### Lines 17–19 — paths and API

```python
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'server', 'data', 'shop_prices.json')
API = 'https://transformice.fandom.com/api.php'
```

- `ROOT` = repo root (parent of `tools/`), `OUT` = output file, `API` = the wiki's MediaWiki API endpoint.

### Lines 20–33 — pages to download

```python
PAGES = [
    'Shop/Fur',
    'Shop/Head',
    'Shop/Ears',
    'Shop/Eyes',
    'Shop/Mouth',
    'Shop/Neck',
    'Shop/Tail',
    'Shop/Hair style',
    'Shop/Contact lenses',
    'Shop/Tattoo',
    'Shop/Hands',
    'Shop/Shaman',
]
```

- One wiki page per shop tab: 11 clothing/fur tabs and the shaman skins page.

### Lines 34–36 — code tables

```python
CLOTHING_CODES = {'he': 0, 'ey': 1, 'ea': 2, 'm': 3, 'n': 4, 'hs': 5, 'ta': 6, 'co': 7, 'ha': 8, 'tt': 11, 'f': 22}
MIN_SOLD_ARGS = 5
SHAMAN_CODES = {'sb': 1, 'lb': 2, 'sp': 3, 'lp': 4, 'bl': 6, 'tr': 7, 'a': 10, 'ca': 17, 'bn': 28}
```

- `CLOTHING_CODES`: wiki slot code -> the server's clothing category number (see table above). Slots 9 and 10 are not in the wiki pages listed.
- `MIN_SOLD_ARGS`: a sold row must have at least 5 positional arguments (code, id, name, cheese, fraises).
- `SHAMAN_CODES`: wiki code -> shaman object type.

### Lines 39–45 — `wikitext`

```python
def wikitext(page: str) -> str:
    query = urllib.parse.urlencode(
        {'action': 'parse', 'page': page, 'prop': 'wikitext', 'format': 'json', 'formatversion': 2, 'redirects': 1}
    )
    request = urllib.request.Request(f'{API}?{query}', headers={'User-Agent': 'tfm-server/fetch_shop_prices'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['parse']['wikitext']
```

- Builds `api.php?action=parse&page=Shop/Head&prop=wikitext&format=json&formatversion=2&redirects=1`: "give me the raw source of this page as JSON". `formatversion=2` makes `wikitext` a plain string (version 1 nests it as `{'*': ...}`); `redirects=1` follows page renames. `urlencode` escapes spaces and `/`.
- A custom `User-Agent` identifies the script (wikis may block the default Python agent).
- 60 s timeout. Any HTTP/JSON error raises and stops the script before anything is written.

### Lines 48–62 — `ROW_TEMPLATE` and `template_end`

```python
ROW_TEMPLATE = '{{SR|'


def template_end(text: str, start: int) -> int:
    depth, end = 0, start
    while end < len(text):
        if text.startswith('{{', end):
            depth, end = depth + 1, end + 2
        elif text.startswith('}}', end):
            depth, end = depth - 1, end + 2
            if depth == 0:
                break
        else:
            end += 1
    return end
```

- `ROW_TEMPLATE`: the text that starts a price row.
- `template_end(text, start)`: given the index of a `{{`, find the index just **after** its matching `}}`. It counts depth: `+1` on `{{`, `-1` on `}}`, stops when back to 0. This handles nested templates like `{{Version|0.26}}` inside the row. If the template is never closed, it returns `len(text)`.

### Lines 65–70 — `row_templates`

```python
def row_templates(text: str):
    start = text.find(ROW_TEMPLATE)
    while start >= 0:
        end = template_end(text, start)
        yield text[start + len(ROW_TEMPLATE) : end - 2]
        start = text.find(ROW_TEMPLATE, end)
```

- Yields the inside of every `{{SR|...}}`: the text after `{{SR|` and before the final `}}`. Searches again from the end of the previous row.

### Lines 73–88 — `split_top_level`

```python
def split_top_level(body: str) -> list:
    args, current, depth = [], '', 0
    i = 0
    while i < len(body):
        pair = body[i : i + 2]
        if pair in ('{{', '[['):
            depth, current, i = depth + 1, current + pair, i + 2
        elif pair in ('}}', ']]'):
            depth, current, i = depth - 1, current + pair, i + 2
        elif body[i] == '|' and depth == 0:
            args.append(current)
            current, i = '', i + 1
        else:
            current, i = current + body[i], i + 1
    args.append(current)
    return args
```

- Splits a template body on `|`, but only `|` that are not inside a nested `{{...}}` or `[[...]]`. Example: `he|1|Hat\n|500|50|{{Version|0.26}}` -> `['he', '1', 'Hat\n', '500', '50', '{{Version|0.26}}']`.
- Line 74: `args` = finished arguments, `current` = argument being built, `depth` = nesting level.
- Lines 78–81: opening/closing pairs change depth and are copied into the argument.
- Lines 82–84: a top-level `|` ends the argument.
- Lines 85–86: any other character is copied.
- Line 87: the last argument (no `|` after it).

### Lines 91–100 — `split_args`

```python
def split_args(body: str):
    positional, named = [], {}
    for arg in split_top_level(body):
        arg = re.sub(r'<ref[^>]*/>|<ref[^>]*>.*?</ref>|<!--.*?-->', '', arg, flags=re.S).strip()
        match = re.fullmatch(r'([a-z]+)=(.*)', arg, flags=re.S)
        if match:
            named[match[1]] = match[2].strip()
        else:
            positional.append(arg)
    return positional, named
```

- Line 94: remove footnotes (`<ref .../>` and `<ref>...</ref>`) and HTML comments `<!-- -->`, then trim whitespace/newlines. `re.S` lets `.` match newlines too. The test's `Helmet<ref group="note">Free customization.</ref>` becomes `Helmet`.
- Lines 95–97: an argument like `t=c` (lowercase letters, `=`, value) is a named argument.
- Lines 98–99: everything else is positional, kept in order.

### Lines 103–105 — `price`

```python
def price(value: str) -> int:
    value = value.replace(',', '').strip()
    return int(value) if value.isdigit() else 0
```

- `"1,500"` -> `1500`; `"-"` or anything non-numeric -> `0` ("not sold for this currency").

### Lines 108–117 — `parse_row`

```python
def parse_row(body: str):
    positional, named = split_args(body)
    if len(positional) < 2 or not positional[1].isdigit():
        return None
    code, item = positional[0], int(positional[1])
    sold = 'a' not in named and named.get('t', '') in ('', 'c') and len(positional) >= MIN_SOLD_ARGS
    prices = [price(positional[3]), price(positional[4])] if sold else None
    if prices == [0, 0]:
        prices = None
    return code, item, prices
```

- Returns `(code, item id, prices or None)`, or `None` if the row is not a usable price row.
- Lines 110–111: needs a code and a numeric id.
- Line 113: sold only if: no named `a=` argument (the code treats its presence as "not sold"; what `a` means on the wiki is not documented here), `t` is absent or `c` (collector, still sold), and there are at least 5 positional arguments.
- Line 114: positions 3 and 4 are cheese and fraise prices.
- Lines 115–116: both prices 0 means not sold at all.

From the test page:

| Row | Result |
|---|---|
| `{{SR\|he\|1\|Propeller hat\|500\|50\|...}}` | `'0_1': [500, 50]` |
| `{{SR\|he\|3\|Helmet<ref...>\|20\|-\|...}}` | `'0_3': [20, 0]` (fraises not accepted) |
| `{{SR\|he\|40\|Party hat\|t=c\|1,500\|150\|...}}` | `'0_40': [1500, 150]` (named `t` is removed from positions) |
| `{{SR\|f\|1\|Default\|t=-\|...}}` | `'22_1': None` (not sold) |
| `{{SR\|sb\|1\|Heart\|1500\|50\|...}}` | shaman `'101': [1500, 50]` |

### Lines 120–121 — `shaman_item_id`

```python
def shaman_item_id(base: int, skin: int) -> int:
    return base * 10000 + skin + 10000 if skin > 99 else base * 100 + skin
```

- Packs object type + skin number into one id, the scheme the server uses for shaman items. Skins up to 99: `base * 100 + skin` (small box skin 1 -> `101`). Skins 100+: `base * 10000 + skin + 10000` (small box skin 120 -> `20120`). `server/shop/catalog.py` `split_clothing_id` reverses it: ids above 9999 -> `divmod(id - 10000, 10000)`, else `divmod(id, 100)`.

### Lines 124–136 — `collect`

```python
def collect(texts):
    clothing, shaman = {}, {}
    for text in texts:
        for body in row_templates(text):
            row = parse_row(body)
            if row is None:
                continue
            code, item, prices = row
            if code in CLOTHING_CODES:
                clothing[f'{CLOTHING_CODES[code]}_{item}'] = prices
            elif code in SHAMAN_CODES:
                shaman[str(shaman_item_id(SHAMAN_CODES[code], item))] = prices
    return clothing, shaman
```

- For every page text and every row: clothing goes into `{'<slot>_<id>': prices}`, shaman skins into `{'<packed id>': prices}`. Unknown codes are ignored. A later row for the same key overwrites the earlier one. `texts` can be any iterable (main passes a generator, so pages are downloaded one at a time as they are consumed).

### Lines 139–155 — `main`

```python
def main():
    clothing, shaman = collect(wikitext(page) for page in PAGES)
    data = {
        'source': 'https://transformice.fandom.com/wiki/Shop',
        'fetched': datetime.date.today().isoformat(),
        'note': '[cheese, fraises]; 0 = not sold for that currency; null = not sold in the shop',
        'clothing': clothing,
        'shaman': shaman,
    }
    with open(OUT, 'w') as file:
        json.dump(data, file, indent=0, sort_keys=True)
    sold_clothing = sum(prices is not None for prices in clothing.values())
    sold_shaman = sum(prices is not None for prices in shaman.values())
    print(
        f'{len(clothing)} clothing/fur items ({sold_clothing} sold), {len(shaman)} shaman skins ({sold_shaman} sold)'
        f' -> {OUT}'
    )
```

- Line 140: download and parse all pages.
- Lines 141–147: output document with source, today's date, a format note, and both tables.
- Lines 148–149: overwrite the file. `indent=0` puts every value on its own line (diff-friendly); `sort_keys=True` makes the order stable (string order, so `0_1`, `0_10`, `0_101`, ...).
- Lines 150–155: count sold entries and print a summary.

Example output file (shortened):

```json
{
"clothing": {
"0_1": [
500,
50
],
"22_1": null
},
"fetched": "2026-10-16",
"note": "[cheese, fraises]; 0 = not sold for that currency; null = not sold in the shop",
"shaman": {
"101": [
1500,
50
]
},
"source": "https://transformice.fandom.com/wiki/Shop"
}
```

### Lines 158–159 — entry point

```python
if __name__ == '__main__':
    main()
```

## How it behaves at runtime

1. You run `python3 tools/fetch_shop_prices.py`.
2. For each of the 12 pages, it calls the wiki API and gets the wikitext.
3. It walks every `{{SR|...}}` row, splits arguments safely, decides sold/not sold, reads prices.
4. It writes `server/data/shop_prices.json` and prints the summary; the committed file (fetched 2026-10-15) would print `1707 clothing/fur items (1641 sold), 674 shaman skins (674 sold) -> .../shop_prices.json`.
5. You run `python3 tools/build_shop_catalog.py` to rebuild `shop_catalog.json` with the new prices, then restart the server.

## Gotchas

- **Network + wiki format dependent**: if the wiki renames pages, changes the `SR` template's argument order, or the API is down, results break or the script fails. The output file is only written after all pages succeed.
- The named-argument regex only matches **lowercase letters** before `=`. A positional argument that happens to look like `abc=...` would be treated as named.
- A row with prices `- / -` is stored as `null` (not sold), same as `t=-`.
- The file is opened without `encoding=`; it only contains ASCII (numbers and keys) so this is safe in practice.
- Keys are strings (`"0_1"`, `"101"`), because JSON object keys must be strings; `build_shop_catalog.py` converts them back.
