"""Fashion Squad data: the shop's ready-made outfits and fraise sales, kept in the accounts database."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator, List, Optional

PAST, LIVE, SCHEDULED = 0, 1, 2
DATE_FORMATS = ('%d/%m/%Y %H:%M', '%d/%m/%Y', '%Y-%m-%d %H:%M', '%Y-%m-%d')
SHOWN_FORMAT = '%d/%m/%Y %H:%M'
MAX_SHOP_OUTFITS = 255
SHAMAN_PREFIX = 's'
LAST_TIMESTAMP = 2 ** 31 - 1  # the client reads times as 32-bit seconds


def parse_date(text: str) -> Optional[int]:
    text = text.strip()
    if not text:
        return int(time.time())
    if text.startswith('+') and text[1:].isdigit():
        timestamp = int(time.time()) + int(text[1:]) * 60
        return timestamp if timestamp <= LAST_TIMESTAMP else None
    for date_format in DATE_FORMATS:
        try:
            timestamp = int(datetime.strptime(text, date_format).timestamp())
        except (ValueError, OverflowError, OSError):
            continue
        return timestamp if timestamp <= LAST_TIMESTAMP else None
    return None


def show_date(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp).strftime(SHOWN_FORMAT)


def status(starts: int, ends: Optional[int] = None, now: Optional[int] = None) -> int:
    now = int(time.time()) if now is None else now
    if now < starts:
        return SCHEDULED
    return PAST if ends is not None and now >= ends else LIVE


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


class Fashion:
    def __init__(self, path: str):
        self.path = path
        with self._connect() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS fashion_outfits (id INTEGER PRIMARY KEY, name TEXT,'
                         ' background INTEGER, starts INTEGER, look TEXT)')
            conn.execute('CREATE TABLE IF NOT EXISTS fashion_sales (id INTEGER PRIMARY KEY, clothing INTEGER,'
                         ' item_id INTEGER, starts INTEGER, ends INTEGER, percent INTEGER)')

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def outfits(self) -> List[Outfit]:
        with self._connect() as conn:
            rows = conn.execute('SELECT id, name, background, starts, look FROM fashion_outfits'
                                ' ORDER BY starts DESC, id DESC').fetchall()
        return [Outfit(*row) for row in rows]

    def shop_outfits(self) -> List[Outfit]:
        return [outfit for outfit in self.outfits() if outfit.status == LIVE][:MAX_SHOP_OUTFITS]

    def outfit(self, outfit_id: int) -> Optional[Outfit]:
        return next((outfit for outfit in self.shop_outfits() if outfit.id == outfit_id), None)

    def add_outfit(self, name: str, background: int, starts: int, look: str) -> None:
        with self._connect() as conn:
            conn.execute('INSERT INTO fashion_outfits (name, background, starts, look) VALUES (?, ?, ?, ?)',
                         (name, background, starts, look))

    def remove_outfit(self, outfit_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute('DELETE FROM fashion_outfits WHERE id = ? AND starts > ?',
                                (outfit_id, int(time.time()))).rowcount > 0

    def sales(self) -> List[Sale]:
        with self._connect() as conn:
            rows = conn.execute('SELECT id, clothing, item_id, starts, ends, percent FROM fashion_sales'
                                ' ORDER BY starts DESC, id DESC').fetchall()
        return [Sale(row[0], bool(row[1]), *row[2:]) for row in rows]

    def active_sales(self) -> List[Sale]:
        return [sale for sale in self.sales() if sale.status == LIVE]

    def sale(self, sale_id: int) -> Optional[Sale]:
        return next((sale for sale in self.sales() if sale.id == sale_id), None)

    def add_sale(self, clothing: bool, item_id: int, starts: int, ends: int, percent: int) -> Sale:
        with self._connect() as conn:
            sale_id = conn.execute('INSERT INTO fashion_sales (clothing, item_id, starts, ends, percent)'
                                   ' VALUES (?, ?, ?, ?, ?)', (clothing, item_id, starts, ends, percent)).lastrowid
        return Sale(sale_id, clothing, item_id, starts, ends, percent)

    def remove_sale(self, sale_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute('DELETE FROM fashion_sales WHERE id = ? AND starts > ?',
                                (sale_id, int(time.time()))).rowcount > 0

    def discount(self, clothing: bool, item_id: int) -> int:
        return max((sale.percent for sale in self.active_sales()
                    if sale.clothing == clothing and sale.item_id == item_id), default=0)


def discounted(price: int, percent: int) -> int:
    """Same rounding as the shop card (ShopItemCard: price - int(price * percent / 100))."""
    return price - int(price * percent / 100)
