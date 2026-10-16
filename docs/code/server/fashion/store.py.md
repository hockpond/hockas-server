# server/fashion/store.py

**What this file does.** This module is the storage and time logic for the Fashion Squad, the staff role that curates the shop. It keeps two SQLite tables in `accounts.db`: *outfits* (ready-made looks shown in the shop's outfits tab, each starting at a date) and *sales* (a percentage off the strawberry price of one clothing item or shaman skin, between two dates). It also parses the dates staff type in the Fashion Squad window, decides whether something is scheduled, live or past, and holds the discount rounding shared with the shop.

## Where it fits

| Direction | File | What it uses |
|---|---|---|
| Depends on | `server/db.py` | `transaction(path)` |
| Used by | `server/game/world.py` | `self.fashion = Fashion(accounts.path)` |
| Used by | `server/fashion/handlers.py` | `LIVE`, `SHAMAN_PREFIX`, `Outfit`, `Sale`, `discounted`, `parse_date`, `show_date`, and `world.fashion` methods |
| Used by | `server/shop/handlers.py` | `LIVE`, `PAST`, `Sale`, `discounted`; `world.fashion.shop_outfits()`, `.sales()`, `.discount()` |
| Tested by | `tests/test_fashion.py` | `LIVE`, `PAST`, `SCHEDULED`, `discounted`, `show_date`, `parse_date` (relative dates) and full server scenarios |

```mermaid
flowchart LR
    fh[fashion/handlers.py<br/>staff window, outfit buying] --> F[Fashion]
    sh[shop/handlers.py<br/>shop packet, prices, ribbons] --> F
    F --> db[(accounts.db<br/>fashion_outfits<br/>fashion_sales)]
    world[game/world.py] -- creates --> F
```

## Key ideas

| Term | Meaning |
|---|---|
| Fashion Squad | A staff role (`Role.FASHION_SQUAD`) allowed to add outfits and sales. Admins can too. |
| Outfit | A named look string (`fur;item,item,...`) with a background number, shown in the shop from its start date on. Players can buy all missing parts at once. |
| Sale | A discount in percent on the fraise (strawberry) price of one item, live from `starts` (inclusive) to `ends` (exclusive). |
| Unix timestamp | Seconds since 1970-01-01 UTC, an `int`. All dates are stored like this. |
| Status | `PAST = 0`, `LIVE = 1`, `SCHEDULED = 2`. The numbers are sent to the client as-is, so they match what its windows expect. |
| `@property` | Makes a method readable like an attribute: `sale.status` instead of `sale.status()`. Recomputed on every read. |
| `transaction(path)` | Context manager from `server/db.py`: opens a connection, commits on success, rolls back on error, closes. |
| `strptime` / `strftime` | Parse text into a `datetime` with a format (`%d` day, `%m` month, `%Y` 4-digit year, `%H:%M` hours:minutes) / format a `datetime` back to text. |

## Walkthrough

### Lines 1–1 — module docstring
```python
"""Fashion Squad data: the shop's ready-made outfits and fraise sales, kept in the accounts database."""
```
- Two kinds of data, both in the accounts database.

### Lines 3–10 — imports
```python
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from server.db import transaction
```
- `time` for "now", `datetime` for parsing and formatting dates.
- `dataclass` for `Outfit` and `Sale`; `List`, `Optional` for hints.
- `transaction` for every SQL access.

### Lines 12–17 — constants
```python
PAST, LIVE, SCHEDULED = 0, 1, 2
DATE_FORMATS = ('%d/%m/%Y %H:%M', '%d/%m/%Y', '%Y-%m-%d %H:%M', '%Y-%m-%d')
SHOWN_FORMAT = '%d/%m/%Y %H:%M'
MAX_SHOP_OUTFITS = 255
SHAMAN_PREFIX = 's'
LAST_TIMESTAMP = 2**31 - 1  # the client reads times as 32-bit seconds
```
- Line 12: the three statuses (values the client understands).
- Line 13: accepted date formats, tried in order: `16/10/2026 18:30`, `16/10/2026`, `2026-10-16 18:30`, `2026-10-16`. A date without a time means midnight.
- Line 14: how dates are displayed back.
- Line 15: at most 255 live outfits in the shop, because `send_shop` writes the count as one byte.
- Line 16: sales on shaman skins are written `s143` in the staff window, clothing just `143`.
- Line 17: the largest signed 32-bit number (`2147483647`, year 2038). The client reads times as 32-bit seconds, so later dates are refused.

### Lines 20–28 — `parse_timestamp`
```python
def parse_timestamp(text: str) -> Optional[int]:
    if text.startswith('+') and text[1:].isdigit():
        return int(time.time()) + int(text[1:]) * 60
    for date_format in DATE_FORMATS:
        try:
            return int(datetime.strptime(text, date_format).timestamp())
        except (ValueError, OverflowError, OSError):
            continue
    return None
```
- `+N` (digits only) means "N minutes from now". Example: `+90` = in an hour and a half.
- Otherwise try each format. `datetime.strptime` returns a naive (no time zone) `datetime`, and `.timestamp()` interprets it in the *server's local time zone*.
- `ValueError` = text did not match; `OverflowError` / `OSError` = valid text but a date the platform cannot convert. Any of them: try the next format.
- Nothing matched: `None`.

### Lines 31–38 — `parse_date`
```python
def parse_date(text: str) -> Optional[int]:
    text = text.strip()
    if not text:
        return int(time.time())
    timestamp = parse_timestamp(text)
    if timestamp is None or timestamp > LAST_TIMESTAMP:
        return None
    return timestamp
```
- Public entry point for typed dates. Trims spaces; empty text means "now" (staff can leave the start empty).
- Returns `None` for unparseable text or a date past 2038; callers turn `None` into an error message.

### Lines 41–42 — `show_date`
```python
def show_date(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp).strftime(SHOWN_FORMAT)
```
- Timestamp -> `dd/mm/yyyy hh:mm` in the server's local time, for windows and chat messages.

### Lines 45–51 — `status`
```python
def status(starts: int, ends: Optional[int] = None, now: Optional[int] = None) -> int:
    now = int(time.time()) if now is None else now
    if now < starts:
        return SCHEDULED
    if ends is not None and now >= ends:
        return PAST
    return LIVE
```
- `now` can be injected (useful for tests); otherwise the current time.
- Before `starts`: scheduled. At or after `ends` (when there is an end): past. Otherwise live.
- With no `ends` (outfits), something is live forever once started.

### Lines 54–64 — `Outfit`
```python
@dataclass
class Outfit:
    id: int
    name: str
    background: int
    starts: int
    look: str

    @property
    def status(self) -> int:
        return status(self.starts)
```
- One row of `fashion_outfits`: database id, display name, background number (0–255, the shop card background), start timestamp, look string.
- `status` is computed from `starts` only, so an outfit is either scheduled or live, never past. Removing it is the only way to end it.

### Lines 67–82 — `Sale`
```python
@dataclass
class Sale:
    id: int
    clothing: bool
    item_id: int
    starts: int
    ends: int
    percent: int

    @property
    def status(self) -> int:
        return status(self.starts, self.ends)

    @property
    def label(self) -> str:
        return str(self.item_id) if self.clothing else SHAMAN_PREFIX + str(self.item_id)
```
- One row of `fashion_sales`: id, `clothing` (`True` for a clothing id, `False` for a shaman skin id), the item id, start, end, percent.
- `status` uses both start and end.
- `label` is how staff see/type it: `'143'` for clothing, `'s143'` for a shaman skin. Needed because the two id spaces overlap.

### Lines 85–96 — `Fashion.__init__`
```python
class Fashion:
    def __init__(self, path: str):
        self.path = path
        with transaction(self.path) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS fashion_outfits (id INTEGER PRIMARY KEY, name TEXT,'
                ' background INTEGER, starts INTEGER, look TEXT)'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS fashion_sales (id INTEGER PRIMARY KEY, clothing INTEGER,'
                ' item_id INTEGER, starts INTEGER, ends INTEGER, percent INTEGER)'
            )
```
- Keeps the database path and creates both tables on first run. `id INTEGER PRIMARY KEY` means SQLite assigns increasing ids automatically. `clothing` is stored as an integer 0/1 (SQLite has no boolean type).

### Lines 98–103 — `outfits`
```python
    def outfits(self) -> List[Outfit]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                'SELECT id, name, background, starts, look FROM fashion_outfits ORDER BY starts DESC, id DESC'
            ).fetchall()
        return [Outfit(*row) for row in rows]
```
- All outfits, newest start first (then newest id), as `Outfit` objects. Used by the staff window, which also shows scheduled ones.

### Lines 105–106 — `shop_outfits`
```python
    def shop_outfits(self) -> List[Outfit]:
        return [outfit for outfit in self.outfits() if outfit.status == LIVE][:MAX_SHOP_OUTFITS]
```
- Only live outfits, capped at 255, in the same newest-first order. This is what the shop shows.

### Lines 108–109 — `outfit`
```python
    def outfit(self, outfit_id: int) -> Optional[Outfit]:
        return next((outfit for outfit in self.shop_outfits() if outfit.id == outfit_id), None)
```
- Finds a *live* outfit by id, or `None`. `next(generator, None)` returns the first match or the default. Used by the outfit details and buy handlers, so players cannot see or buy a scheduled outfit by guessing its id.

### Lines 111–116 — `add_outfit`
```python
    def add_outfit(self, name: str, background: int, starts: int, look: str) -> None:
        with transaction(self.path) as conn:
            conn.execute(
                'INSERT INTO fashion_outfits (name, background, starts, look) VALUES (?, ?, ?, ?)',
                (name, background, starts, look),
            )
```
- Inserts a row; validation is done by the caller (`on_add_fashion_outfit`). Values go through `?` placeholders, never string formatting.

### Lines 118–120 — `remove_outfit`
```python
    def remove_outfit(self, outfit_id: int) -> bool:
        with transaction(self.path) as conn:
            return conn.execute('DELETE FROM fashion_outfits WHERE id = ?', (outfit_id,)).rowcount > 0
```
- Deletes by id; returns whether a row was actually deleted.

### Lines 122–127 — `sales`
```python
    def sales(self) -> List[Sale]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                'SELECT id, clothing, item_id, starts, ends, percent FROM fashion_sales ORDER BY starts DESC, id DESC'
            ).fetchall()
        return [Sale(sale_id, bool(clothing), *rest) for sale_id, clothing, *rest in rows]
```
- All sales, newest first. Line 127 unpacks each row: the second column is converted from SQLite's `0`/`1` to a real `bool`, the rest (`item_id, starts, ends, percent`) is passed through with `*rest`.

### Lines 129–130 — `active_sales`
```python
    def active_sales(self) -> List[Sale]:
        return [sale for sale in self.sales() if sale.status == LIVE]
```
- Only live sales.

### Lines 132–133 — `sale`
```python
    def sale(self, sale_id: int) -> Optional[Sale]:
        return next((sale for sale in self.sales() if sale.id == sale_id), None)
```
- Finds any sale (any status) by id, or `None`.

### Lines 135–141 — `add_sale`
```python
    def add_sale(self, clothing: bool, item_id: int, starts: int, ends: int, percent: int) -> Sale:
        with transaction(self.path) as conn:
            sale_id = conn.execute(
                'INSERT INTO fashion_sales (clothing, item_id, starts, ends, percent) VALUES (?, ?, ?, ?, ?)',
                (clothing, item_id, starts, ends, percent),
            ).lastrowid
        return Sale(sale_id, clothing, item_id, starts, ends, percent)
```
- Inserts a sale and returns it as a `Sale`, using `lastrowid` (the id SQLite just assigned) so the caller can check its status and broadcast it.

### Lines 143–148 — `remove_sale`
```python
    def remove_sale(self, sale_id: int) -> Optional[Sale]:
        sale = self.sale(sale_id)
        if sale:
            with transaction(self.path) as conn:
                conn.execute('DELETE FROM fashion_sales WHERE id = ?', (sale_id,))
        return sale
```
- Reads the sale first (so the caller knows what was removed and whether it was live, to tell clients to drop the ribbon), then deletes it. Returns the removed sale or `None`.

### Lines 150–154 — `discount`
```python
    def discount(self, clothing: bool, item_id: int) -> int:
        return max(
            (sale.percent for sale in self.active_sales() if sale.clothing == clothing and sale.item_id == item_id),
            default=0,
        )
```
- The percent to apply to an item right now: the highest percent among live sales for that exact `(clothing, item_id)`; `0` if none (`default=0` keeps `max` from failing on an empty sequence). Overlapping sales do not add up.

### Lines 157–159 — `discounted`
```python
def discounted(price: int, percent: int) -> int:
    """Same rounding as the shop card (ShopItemCard: price - int(price * percent / 100))."""
    return price - int(price * percent / 100)
```
- Applies a percent with the same rounding as the client's shop card: the discount amount is truncated with `int(...)`, then subtracted. Example: `discounted(50, 25) = 50 - int(12.5) = 38`. Matching the client exactly keeps the price shown equal to the price charged.

## How it behaves at runtime

A Fashion Squad member schedules a sale:

1. In the staff window they enter item `s143`, start empty, end `+60`, 30%.
2. `server/fashion/handlers.py` calls `parse_date('')` -> now, `parse_date('+60')` -> now + 3600.
3. `add_sale(False, 143, now, now + 3600, 30)` inserts the row and returns a `Sale`; its `status` is `LIVE`, so every online player receives a promotion packet.
4. A player buys shaman skin 143 (50 strawberries): `discount(False, 143)` = 30, `discounted(50, 30)` = 35 strawberries.
5. An hour later the sale's status becomes `PAST` on its own (status is computed from the clock). The next `send_promotions` (login or shop open) sends it with `active=False` for one more week.

## Gotchas

- Dates are parsed and shown in the server machine's local time zone, but stored as UTC timestamps. Changing the server time zone changes how stored dates are displayed, not when they happen.
- Nothing is cached: every `discount()` / `shop_outfits()` call queries the database. Fine at this scale; add a cache only if it shows up in profiles.
- Status is never stored; it is always computed from the clock, so there is no job that "starts" or "ends" a sale.
- Outfits never expire. Sales can overlap; the best one wins.
- `remove_sale` reads and deletes in two transactions. Safe because the server is a single asyncio event loop, but not atomic.
- `parse_timestamp` accepts `+0` (now) and rejects negative or non-numeric offsets like `+-5` or `+1h`.
- Dates beyond `2**31 - 1` are refused because the client stores times as 32-bit integers.
