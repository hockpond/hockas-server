"""Maps with their own XML (extracted from the official game by tools/extract_maps.py), kept in the `maps` table."""
from __future__ import annotations

import functools
import os
import sqlite3
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

VANILLA = -1
RACING_CATEGORIES = frozenset({17, 27, 37, 38})
RACING = 17
BOOTCAMP_CATEGORIES = frozenset({3, 13})
SURVIVOR_CATEGORIES = frozenset({10, 11, 24})
NO_SHAMAN = frozenset({3, 7, 11, 13, 18}) | RACING_CATEGORIES
DUAL_SHAMAN = frozenset({8, 24})
TRIBE_HOUSE = 22
DEFAULT_TRIBE_HOUSE_MAP = 0
# the default tribe house (map code 0 in a tribe house), as served by the NoFileFound/Transformice open server
DEFAULT_TRIBE_HOUSE_XML = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tribe_house.xml')
# map rotations from the Transformice wiki (Map, Normal and game mode pages); a slot lists the categories it takes
ROTATIONS = {
    'normal': ((0, 1), (VANILLA,), (4,), (9,), (5,), (0, 1), (VANILLA,), (8,), (6,), (7,), (66,)),
    'vanilla': ((VANILLA,),),
    'racing': (tuple(RACING_CATEGORIES),),
    'bootcamp': (tuple(BOOTCAMP_CATEGORIES),),
    'survivor': (tuple(SURVIVOR_CATEGORIES),),
    'defilante': ((18,),),
}


def shamans(category: int) -> int:
    return 0 if category in NO_SHAMAN else 2 if category in DUAL_SHAMAN else 1


def round_seconds(category: int) -> int:
    if category in RACING_CATEGORIES:
        return 60
    if category in BOOTCAMP_CATEGORIES:
        return 360
    if category in SURVIVOR_CATEGORIES:
        return 90
    return 120


@dataclass
class CustomMap:
    code: int
    xml: str
    author: str = ''
    category: int = 0
    compressed: bytes = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.compressed = zlib.compress(self.xml.encode('utf-8'))

    @property
    def is_racing(self) -> bool:
        return self.category in RACING_CATEGORIES


@functools.lru_cache(maxsize=None)
def default_tribe_house() -> CustomMap:
    with open(DEFAULT_TRIBE_HOUSE_XML, encoding='utf-8') as f:
        return CustomMap(0, f.read().strip(), '', TRIBE_HOUSE)


class Maps:
    def __init__(self, maps: Optional[Dict[int, CustomMap]] = None):
        self.by_code: Dict[int, CustomMap] = maps or {}

    @classmethod
    def load(cls, db_path: str) -> Maps:
        with closing(connect(db_path)) as conn:
            rows = conn.execute('SELECT code, xml, author, category FROM maps').fetchall()
        return cls({code: CustomMap(code, xml, author, category) for code, xml, author, category in rows})

    def get(self, code: int) -> Optional[CustomMap]:
        return self.by_code.get(code)

    def racing(self) -> List[CustomMap]:
        return [custom for custom in self.by_code.values() if custom.is_racing]

    def in_categories(self, categories) -> List[CustomMap]:
        return [custom for custom in self.by_code.values() if custom.category in categories]


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS maps (code INTEGER PRIMARY KEY, xml TEXT NOT NULL,"
                 " author TEXT NOT NULL DEFAULT '', category INTEGER NOT NULL DEFAULT 0)")
    return conn


def save_maps(db_path: str, maps: Iterable[CustomMap], keep_author: bool = True) -> List[int]:
    update = 'xml = excluded.xml, category = excluded.category' + ('' if keep_author else ', author = excluded.author')
    with closing(connect(db_path)) as conn, conn:
        known = {code for (code,) in conn.execute('SELECT code FROM maps')}
        conn.executemany('INSERT INTO maps (code, xml, author, category) VALUES (?, ?, ?, ?) ON CONFLICT (code)'
                         ' DO UPDATE SET ' + update,
                         [(m.code, m.xml, m.author, m.category) for m in maps])
        return sorted({code for (code,) in conn.execute('SELECT code FROM maps')} - known)
