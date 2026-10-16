"""Fashion Squad data: the shop's ready-made outfits and fraise sales, kept in the accounts database."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from server.db import transaction

PAST, LIVE, SCHEDULED = 0, 1, 2
DATE_FORMATS = ('%d/%m/%Y %H:%M', '%d/%m/%Y', '%Y-%m-%d %H:%M', '%Y-%m-%d')
SHOWN_FORMAT = '%d/%m/%Y %H:%M'
MAX_SHOP_OUTFITS = 255
SHAMAN_PREFIX = 's'
LAST_TIMESTAMP = 2**31 - 1  # the client reads times as 32-bit seconds


def parse_timestamp(text: str) -> Optional[int]:
    if text.startswith('+') and text[1:].isdigit():
        return int(time.time()) + int(text[1:]) * 60
    for date_format in DATE_FORMATS:
        try:
            return int(datetime.strptime(text, date_format).timestamp())
        except (ValueError, OverflowError, OSError):
            continue
    return None


def parse_date(text: str) -> Optional[int]:
    text = text.strip()
    if not text:
        return int(time.time())
    timestamp = parse_timestamp(text)
    if timestamp is None or timestamp > LAST_TIMESTAMP:
        return None
    return timestamp


def show_date(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp).strftime(SHOWN_FORMAT)


def status(starts: int, ends: Optional[int] = None, now: Optional[int] = None) -> int:
    now = int(time.time()) if now is None else now
    if now < starts:
        return SCHEDULED
    if ends is not None and now >= ends:
        return PAST
    return LIVE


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
        with transaction(self.path) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS fashion_outfits (id INTEGER PRIMARY KEY, name TEXT,'
                ' background INTEGER, starts INTEGER, look TEXT)'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS fashion_sales (id INTEGER PRIMARY KEY, clothing INTEGER,'
                ' item_id INTEGER, starts INTEGER, ends INTEGER, percent INTEGER)'
            )

    def outfits(self) -> List[Outfit]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                'SELECT id, name, background, starts, look FROM fashion_outfits ORDER BY starts DESC, id DESC'
            ).fetchall()
        return [Outfit(*row) for row in rows]

    def shop_outfits(self) -> List[Outfit]:
        return [outfit for outfit in self.outfits() if outfit.status == LIVE][:MAX_SHOP_OUTFITS]

    def outfit(self, outfit_id: int) -> Optional[Outfit]:
        return next((outfit for outfit in self.shop_outfits() if outfit.id == outfit_id), None)

    def add_outfit(self, name: str, background: int, starts: int, look: str) -> None:
        with transaction(self.path) as conn:
            conn.execute(
                'INSERT INTO fashion_outfits (name, background, starts, look) VALUES (?, ?, ?, ?)',
                (name, background, starts, look),
            )

    def remove_outfit(self, outfit_id: int) -> bool:
        with transaction(self.path) as conn:
            return conn.execute('DELETE FROM fashion_outfits WHERE id = ?', (outfit_id,)).rowcount > 0

    def sales(self) -> List[Sale]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                'SELECT id, clothing, item_id, starts, ends, percent FROM fashion_sales ORDER BY starts DESC, id DESC'
            ).fetchall()
        return [Sale(sale_id, bool(clothing), *rest) for sale_id, clothing, *rest in rows]

    def active_sales(self) -> List[Sale]:
        return [sale for sale in self.sales() if sale.status == LIVE]

    def sale(self, sale_id: int) -> Optional[Sale]:
        return next((sale for sale in self.sales() if sale.id == sale_id), None)

    def add_sale(self, clothing: bool, item_id: int, starts: int, ends: int, percent: int) -> Sale:
        with transaction(self.path) as conn:
            sale_id = conn.execute(
                'INSERT INTO fashion_sales (clothing, item_id, starts, ends, percent) VALUES (?, ?, ?, ?, ?)',
                (clothing, item_id, starts, ends, percent),
            ).lastrowid
        return Sale(sale_id, clothing, item_id, starts, ends, percent)

    def remove_sale(self, sale_id: int) -> Optional[Sale]:
        sale = self.sale(sale_id)
        if sale:
            with transaction(self.path) as conn:
                conn.execute('DELETE FROM fashion_sales WHERE id = ?', (sale_id,))
        return sale

    def discount(self, clothing: bool, item_id: int) -> int:
        return max(
            (sale.percent for sale in self.active_sales() if sale.clothing == clothing and sale.item_id == item_id),
            default=0,
        )


def discounted(price: int, percent: int) -> int:
    """Same rounding as the shop card (ShopItemCard: price - int(price * percent / 100))."""
    return price - int(price * percent / 100)
