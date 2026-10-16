# server/game/communities.py

**What this file does.** Transformice splits its players into *communities*: one logical server per language (English players, Brazilian players, French players...). This file is the single list of languages the server offers on the login screen, plus the small helpers that turn a language code sent by the client (`'pt-BR'`, `'en'`, `'zh'`) into a `Language` record, give the flag shown next to a community, and build the internal room key (`'br-1'`) that keeps each community's rooms apart. It has no I/O and no state: only constants and pure functions.

## Where it fits

| Who | How it uses this file |
|---|---|
| `server/accounts/login.py` | `on_language` calls `find()` (falls back to `DEFAULT`) and stores `language.code` / `language.community` on the player; `on_language_list` sends every entry of `LANGUAGES`; `finish_login` calls `room_key()` before `may_enter()` |
| `server/game/player.py` | `Player.join_room()` turns the requested room name into a key with `room_key(name, self.community)` |
| `server/game/room.py` | `Room.__init__` splits its key back with `split_room()`; the joined-room packet uses `flag(self.community)` |
| `server/game/gameplay.py` | `on_join_room` uses `find()` on the language the client typed and `room_key()` |
| `server/game/room_list.py` | `room_entry()` uses `flag()` for each listed room |
| `tests/test_communities.py` | end-to-end checks of the language list, aliases, right-to-left, per-community rooms and `*` shared rooms |

Depends on: only the standard library (`re`, `typing`).

```mermaid
flowchart LR
    client[Client: language / room name] --> login[accounts/login.py]
    client --> gameplay[game/gameplay.py]
    login --> C[game/communities.py]
    gameplay --> C
    player[game/player.py] --> C
    room[game/room.py] --> C
    roomlist[game/room_list.py] --> C
```

## Key ideas

| Term | Meaning |
|---|---|
| Language code | What the client sends and what translation files are named after (`tfm-<code>.gz`), e.g. `en`, `br`, `tl`. |
| Community | The logical server a language belongs to. Usually equal to the code, but not always (`tl` -> `ph`, `et` -> `ee`, `no` -> `vk`, `cs` -> `sk`, `ja` -> `jp`). Two languages may share one community (`cs` and `sk` both play in `sk`). |
| Flag | Two-letter country code the client uses to draw a flag icon (`GB`, `BR`, `SA`). |
| Right-to-left (RTL) | Scripts written right to left (Arabic, Hebrew); the client mirrors its text layout when told so. |
| Room key | The server-side room name: `<community>-<short name>` such as `br-1`, or a name starting with `*`, which is shared by every community. |
| `NamedTuple` | A tuple whose fields also have names (`language.flag`). Immutable, cheap, and can have default values. |
| Regular expression (`re`) | A text pattern. `fullmatch` means the whole string must match, not just a part. `re.I` means case-insensitive. |

## Walkthrough

### Lines 1–6 — docstring and imports

```python
"""Languages offered on the login screen flag and the community (logical server) each one puts the player in."""

from __future__ import annotations

import re
from typing import Dict, NamedTuple, Optional, Tuple
```

- Line 1: module docstring; "login screen flag" is the language picker the client shows before login.
- Line 3: `from __future__ import annotations` makes type hints lazy strings; it lets hints like `Optional[Language]` be written without runtime cost.
- Line 5: `re` is needed for the room-name pattern on line 61.
- Line 6: typing helpers for the hints (`Dict`, `NamedTuple`, `Optional`, `Tuple`).

### Lines 9–14 — the `Language` record

```python
class Language(NamedTuple):
    code: str
    community: str
    label: str
    flag: str
    right_to_left: bool = False
```

- Line 9: a `NamedTuple` subclass: each language is an immutable tuple with named fields.
- Line 10: `code` — the language code the client sends and the translation file uses.
- Line 11: `community` — the community (logical server) players of that language play in.
- Line 12: `label` — the language name in its own script, shown in the picker.
- Line 13: `flag` — country code for the flag icon.
- Line 14: `right_to_left` — defaults to `False`, so only Arabic and Hebrew need to set it.

### Lines 17–46 — the list of languages

```python
LANGUAGES = (
    Language('en', 'en', 'English', 'GB'),
    Language('fr', 'fr', 'Français', 'FR'),
    Language('br', 'br', 'Português (Brasil)', 'BR'),
    Language('pt', 'pt', 'Português', 'PT'),
    Language('es', 'es', 'Español', 'ES'),
    Language('de', 'de', 'Deutsch', 'DE'),
    Language('it', 'it', 'Italiano', 'IT'),
    Language('nl', 'nl', 'Nederlands', 'NL'),
    Language('pl', 'pl', 'Polski', 'PL'),
    Language('ru', 'ru', 'Русский', 'RU'),
    Language('tr', 'tr', 'Türkçe', 'TR'),
    Language('hu', 'hu', 'Magyar', 'HU'),
    Language('ro', 'ro', 'Română', 'RO'),
    Language('id', 'id', 'Bahasa Indonesia', 'ID'),
    Language('tl', 'ph', 'Filipino', 'PH'),
    Language('lt', 'lt', 'Lietuvių', 'LT'),
    Language('lv', 'lv', 'Latviešu', 'LV'),
    Language('et', 'ee', 'Eesti', 'EE'),
    Language('fi', 'fi', 'Suomi', 'FI'),
    Language('no', 'vk', 'Norsk', 'NO'),
    Language('cs', 'sk', 'Čeština', 'CZ'),
    Language('sk', 'sk', 'Slovenčina', 'SK'),
    Language('hr', 'hr', 'Hrvatski', 'HR'),
    Language('bg', 'bg', 'Български', 'BG'),
    Language('ar', 'ar', 'العربية', 'SA', right_to_left=True),
    Language('he', 'he', 'עברית', 'IL', right_to_left=True),
    Language('ja', 'jp', '日本語', 'JP'),
    Language('cn', 'cn', '中文', 'CN'),
)
```

- Line 17: `LANGUAGES` is a tuple (fixed, ordered). The order matters: it is the order of the picker sent by `on_language_list`, and line 47 takes the first one as the default.
- Lines 18–45: one `Language(code, community, label, flag)` per supported language, 28 in total. Most have code == community. The ones that differ:

| Code | Community | Label | Flag | Note |
|---|---|---|---|---|
| `tl` | `ph` | Filipino | PH | ISO code is `tl` (Tagalog), the game community is `ph` |
| `et` | `ee` | Eesti | EE | Estonian; community named after the country |
| `no` | `vk` | Norsk | NO | Norwegian players play in the `vk` community |
| `cs` | `sk` | Čeština | CZ | Czech players share the Slovak community |
| `sk` | `sk` | Slovenčina | SK | the second language in `sk` |
| `ja` | `jp` | 日本語 | JP | Japanese |
| `ar` | `ar` | العربية | SA | `right_to_left=True` |
| `he` | `he` | עברית | IL | `right_to_left=True` |

- Line 46: closes the tuple.

### Lines 47–49 — default and lookup tables

```python
DEFAULT = LANGUAGES[0]
BY_CODE: Dict[str, Language] = {language.code: language for language in LANGUAGES}
BY_COMMUNITY: Dict[str, Language] = {language.community: language for language in reversed(LANGUAGES)}
```

- Line 47: `DEFAULT` is English, used when nothing matches (`login.py` uses `communities.DEFAULT` on an unknown code; `flag()` uses it for an unknown community).
- Line 48: `BY_CODE` maps each language code to its record, e.g. `BY_CODE['br']`. Codes are unique, so nothing is overwritten.
- Line 49: `BY_COMMUNITY` maps a community to a language. It iterates `reversed(LANGUAGES)` on purpose: when two languages share a community, the later write wins, and in reversed order the *earlier* entry of `LANGUAGES` is written last. So `BY_COMMUNITY['sk']` is the Czech entry (`cs`, flag `CZ`), not the Slovak one.

### Lines 50–60 — aliases

```python
ALIASES = {
    'pt-br': 'br',
    'zh-cn': 'cn',
    'zh': 'cn',
    'jp': 'ja',
    'ph': 'tl',
    'ee': 'et',
    'nb': 'no',
    'nn': 'no',
    'vk': 'no',
}
```

- Line 50: `ALIASES` maps other spellings the client (or a user typing a room language) may use to a real code in `BY_CODE`.
- Line 51: `pt-br` (browser-style locale) -> `br`.
- Lines 52–53: `zh-cn` and `zh` (Chinese) -> `cn`.
- Line 54: `jp` (the community name) -> `ja` (the code).
- Lines 55–56: same trick for the Filipino and Estonian community names.
- Lines 57–59: Norwegian Bokmål (`nb`), Nynorsk (`nn`) and the community name `vk` -> `no`.
- Line 60: closes the dict.

### Line 61 — room key pattern

```python
COMMUNITY_ROOM = re.compile(r'([a-z]{2})-(.+)', re.I)
```

- Matches `<two letters>-<anything>`: group 1 is the two-letter prefix, group 2 the rest (at least one character). `re.I` accepts `BR-1` as well as `br-1`. The pattern alone does not prove the prefix is a community; `split_room` checks that too.

### Lines 64–66 — `find()`: client code to `Language`

```python
def find(code: str) -> Optional[Language]:
    code = code.strip().lower()
    return BY_CODE.get(ALIASES.get(code, code)) or BY_CODE.get(code.split('-')[0])
```

- Line 64: returns a `Language` or `None` when nothing matches.
- Line 65: normalises the input: removes spaces and lowercases (`' pt-BR '` -> `'pt-br'`).
- Line 66: two attempts, joined with `or`:
  1. `ALIASES.get(code, code)` swaps an alias for the real code (or keeps the code), then looks it up in `BY_CODE`. `'pt-br'` -> `'br'` -> Português (Brasil).
  2. If that fails, it keeps only the part before the first `-` and tries again: `'en-us'` -> `'en'`.
  - Anything else (`'klingon'`, `''`) gives `None`. Note the second attempt does not go through `ALIASES`, so `'zh-tw'` returns `None` (it becomes `'zh'`, which is only an alias).

### Lines 69–70 — `flag()`

```python
def flag(community: str) -> str:
    return BY_COMMUNITY.get(community, DEFAULT).flag
```

- Returns the flag for a community. Unknown community (or `None`) falls back to `DEFAULT`, i.e. `'GB'`. Because of line 49, `flag('sk')` is `'CZ'`.

### Lines 73–78 — `room_key()`: what the player typed to the internal room name

```python
# rooms are per community (`br-1`); `*` rooms are shared by all, and a typed `xx-` prefix picks another one
def room_key(name: str, community: str) -> str:
    if name.startswith('*'):
        return name
    typed_community, short_name = split_room(name)
    return f'{typed_community or community}-{short_name}'
```

- Line 73: the comment states the rule: rooms belong to a community, `*` rooms belong to everyone, and typing `xx-` in front of a name targets the community `xx`.
- Lines 75–76: a name starting with `*` (for example `*shared`, or a tribe house, whose prefix is `'*\x03'` in `room.py`) is returned unchanged: one room for all communities.
- Line 77: asks `split_room` whether the name already carries a valid community prefix.
- Line 78: uses the typed community if there was one, else the player's own. Examples with `community='en'`: `'1'` -> `'en-1'`, `'BR-1'` -> `'br-1'`, `'zz-foo'` -> `'en-zz-foo'` (`zz` is not a community, so it stays part of the name).
- The function is idempotent (applying it twice gives the same key). That matters because `gameplay.on_join_room` builds a key and then `Player.join_room` calls `room_key` again on it.

### Lines 81–87 — `split_room()`: room key back to (community, short name)

```python
def split_room(key: str) -> Tuple[Optional[str], str]:
    if key.startswith('*'):
        return None, key
    match = COMMUNITY_ROOM.fullmatch(key)
    if not match or match[1].lower() not in BY_COMMUNITY:
        return None, key
    return match[1].lower(), match[2]
```

- Line 81: returns a pair: the community (or `None`) and the short name shown to players.
- Lines 82–83: `*` rooms have no community; the whole key is the short name.
- Line 84: tries the `xx-rest` pattern on the full key.
- Lines 85–86: no match, or the two letters are not a known community -> no community, keep the key as is.
- Line 87: returns the lowercased community and the remainder (`'br-1'` -> `('br', '1')`). `Room.__init__` stores these as `room.community` and `room.short_name`.

## How it behaves at runtime

A Brazilian player opens the game and joins room `1`, then a shared room:

```mermaid
sequenceDiagram
    participant C as Client
    participant L as accounts/login.py
    participant K as communities
    participant P as Player / World
    C->>L: LANGUAGE "pt-BR"
    L->>K: find("pt-BR")
    K-->>L: Language(br, br, Português (Brasil), BR)
    L-->>C: LANGUAGE_OK "br", "BR", rtl=False
    C->>L: LOGIN ... room "1"
    L->>P: join_room("1")
    P->>K: room_key("1", "br")
    K-->>P: "br-1"
    P->>P: world.room("br-1") then Room splits it: ("br", "1")
    C->>P: JOIN_ROOM lang "br", name "*shared"
    P->>K: room_key("*shared", "br")
    K-->>P: "*shared" (same room for every community)
```

## Gotchas

- Code is not community. Translations are looked up by `player.language` (the code), rooms by `player.community`. Mixing them up breaks Filipino, Estonian, Norwegian, Czech and Japanese.
- `BY_COMMUNITY` keeps the *first* language of a shared community (line 49 uses `reversed`). Reordering `LANGUAGES` changes the flag of the `sk` community.
- Reordering `LANGUAGES` also changes the default (`LANGUAGES[0]`) and the order in the client picker.
- A room typed as `xx-name` where `xx` happens to be a community (including odd ones like `vk`, `ee`, `ph`) is sent to that community. Room names with a two-letter prefix and a dash cannot be created inside your own community.
- `find()` returns `None`; callers must handle it (`login.py` uses `or communities.DEFAULT`, `gameplay.py` falls back to `player.community`).
- `'*'` rooms have `community = None`, so `room_list.listed()` never shows them.
