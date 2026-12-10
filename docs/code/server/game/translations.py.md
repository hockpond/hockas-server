# server/game/translations.py

**What this file does.** Loads the game's official texts so the server can speak the player's language. The real Transformice client ships one compressed language file per language (`tfm-en.gz`, `tfm-br.gz`...), mapping keys such as `chat.message.erreurMute` to sentences. This module reads those files from a local copy of the game assets (the `tfm-assets` checkout), caches each one in memory, and offers `translate()`: pick the sentence for a key, choose the masculine or feminine form, and fill in `%1`, `%2`... placeholders.

## Where it fits

| Who | How |
|---|---|
| `server/game/messages.py` | `send_translated` calls `translate(player.language, key, *args, female=...)`; every other module reaches translations through `messages.py` |
| `tests/test_commands.py` | imports `translate` to build the expected text of translated replies |

Depends on: `server/__init__.py` (`PACKAGE_DIR`, the absolute path of the `server/` folder) and the standard library (`functools`, `os`, `re`, `zlib`). Data comes from `<repo>/../tfm-assets/assets/www.transformice.com/langues/tfm-<code>.gz`, or from the folder in the `TFM_ASSETS` environment variable.

```mermaid
flowchart LR
    callers[commands, tribes, room, gameplay ...] --> M[game/messages.py]
    M --> T[game/translations.py]
    T -->|read once per language| F[(tfm-assets/.../langues/tfm-xx.gz)]
```

## Key ideas

| Term | Meaning |
|---|---|
| `zlib` | A standard compression format (the one inside `.gz`/PNG). `zlib.decompress` turns the file bytes back into text. The `.gz` files here are raw zlib streams, not gzip archives (gzip has an extra header that `zlib.decompress` would reject). |
| Language file format | After decompression: UTF-8 text made of entries `key=value`, separated by a line with a single `-` (`"\n-\n"`). |
| `functools.lru_cache` | A decorator that remembers a function's results per argument. With `maxsize=None` it never forgets, so each language file is read and parsed once per process. |
| Gender variant | Text like `CATCH (HIM\|HER)!` or `Shaman Prince(\|ss)`: inside the brackets, the part before `\|` is the masculine form and the part after is the feminine form. |
| Placeholders | `%1`, `%2`... in a sentence, replaced by the arguments in order. |
| Environment variable | A setting passed from the shell (`TFM_ASSETS=/path python -m server`). `os.environ.get(name, default)` reads it. |

## Walkthrough

### Lines 1–11 — docstring and imports

```python
"""The game's own texts, from the language files in tfm-assets (the client's $Key translations)."""

from __future__ import annotations

import functools
import os
import re
import zlib
from typing import Dict

from server import PACKAGE_DIR
```

- Line 1: explains the source: the same files the client uses for its `$Key` translations.
- Line 3: lazy annotations.
- Lines 5–9: `functools` for the cache, `os` for paths and the environment, `re` for the gender pattern, `zlib` to decompress, `Dict` for hints.
- Line 11: `PACKAGE_DIR` is defined in `server/__init__.py` as the absolute path of the `server/` directory.

### Lines 13–16 — paths and constants

```python
ASSETS_DIR = os.environ.get('TFM_ASSETS', os.path.join(PACKAGE_DIR, '..', '..', 'tfm-assets', 'assets'))
LANGUAGES_DIR = os.path.join(ASSETS_DIR, 'www.transformice.com', 'langues')
DEFAULT_LANGUAGE = 'en'
GENDER_VARIANT = re.compile(r'\(([^()|]*)\|([^()|]*)\)')
```

- Line 13: `ASSETS_DIR` is `$TFM_ASSETS` if set; otherwise `server/../../tfm-assets/assets`, i.e. a `tfm-assets` checkout next to the `tfm-server` repo.
- Line 14: language files live in `<assets>/www.transformice.com/langues` ("langues" is French for languages).
- Line 15: English is the fallback language.
- Line 16: the gender pattern. `\(` ... `\)` are literal brackets; `([^()|]*)` captures "any run of characters that are not brackets or `|`" (group 1 = masculine); `\|` is the literal bar; group 2 = feminine. It only matches one level of brackets with exactly one `|`.

### Lines 19–26 — `table()`: load one language file

```python
@functools.lru_cache(maxsize=None)
def table(language: str) -> Dict[str, str]:
    path = os.path.join(LANGUAGES_DIR, f'tfm-{language}.gz')
    if not os.path.isfile(path):
        return {}
    with open(path, 'rb') as language_file:
        entries = zlib.decompress(language_file.read()).decode('utf-8', errors='replace').split('\n-\n')
    return dict(entry.split('=', 1) for entry in entries if '=' in entry)
```

- Line 19: cache forever, keyed by the `language` argument. Note that a missing file is cached too (as `{}`), so adding the file later needs a restart.
- Line 20: returns a plain `dict` key -> text.
- Line 21: builds the path, e.g. `.../langues/tfm-br.gz`.
- Lines 22–23: no file (unknown code or assets not installed) -> empty table; `translate()` then falls back to English or to the key.
- Line 24: opens the file in binary mode; the `with` block (a *context manager*) closes it automatically.
- Line 25: decompresses, decodes as UTF-8 (invalid bytes become the replacement character `\ufffd` instead of raising), and splits on `\n-\n` into entries.
- Line 26: keeps entries that contain `=`, splits each on the *first* `=` only (values may contain `=`), and builds the dict. Real size: the English table has about 2 500 keys.

### Lines 29–34 — `translate()`

```python
def translate(language: str, key: str, *args: object, female: bool = False) -> str:
    text = table(language.lower()).get(key) or table(DEFAULT_LANGUAGE).get(key) or key
    text = GENDER_VARIANT.sub(r'\2' if female else r'\1', text)
    for number, arg in enumerate(args, 1):
        text = text.replace(f'%{number}', str(arg))
    return text
```

- Line 29: `*args` are the placeholder values; `female` is keyword-only.
- Line 30: three-step fallback: the player's language (lowercased so `'BR'` works), then English, then the key itself. `or` also skips empty strings, so a key with an empty value falls through to English.
- Line 31: replaces every `(a|b)` with `a` (male) or `b` (female). `r'\1'`/`r'\2'` are back-references to the captured groups.
- Lines 32–33: replaces `%1` with the first argument, `%2` with the second, and so on (`enumerate(args, 1)` starts counting at 1). Each argument is converted with `str()`.
- Line 34: returns the final string (without colour tags; `messages.py` adds those).

## How it behaves at runtime

`translate('en', 'Message_Voleuse', 'Mouse#0042', female=True)`:

1. `table('en')` is read from disk on first use and cached; it contains `Message_Voleuse = '%1 just stole the cheese! CATCH (HIM|HER)!'`.
2. The gender regex turns `(HIM|HER)` into `HER`.
3. `%1` becomes `Mouse#0042`.
4. Result: `'Mouse#0042 just stole the cheese! CATCH HER!'`.

If the assets folder is missing, every table is `{}` and the result is just the key (`'Message_Voleuse'`); the server keeps working, only the texts look raw.

## Gotchas

- Placeholder replacement is plain string replace in increasing order: with 10 or more arguments, replacing `%1` first would also hit the start of `%10`. Current callers pass few arguments.
- The gender regex runs on every sentence. Any text in brackets that contains exactly one `|` is treated as a gender choice, even if it was meant literally.
- The cache never expires: edits to the language files need a server restart. A language requested before the assets were installed stays empty until restart.
- `language` must be a language *code* (`player.language`, e.g. `tl`), not a community (`ph`). See `communities.py`.
- Tests that compare translated text depend on the assets being present; without them the expected text is the key.
