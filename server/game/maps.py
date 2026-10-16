"""Maps with their own XML (extracted from the official game by tools/extract_maps.py), kept in the `maps` table."""
from __future__ import annotations

import functools
import os
import sqlite3
import zlib
from contextlib import closing
from dataclasses import dataclass, field
from typing import Container, Dict, Iterable, List, Optional, Set

from server import DATA_DIR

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
DEFAULT_TRIBE_HOUSE_XML = os.path.join(DATA_DIR, 'tribe_house.xml')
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
    if category in NO_SHAMAN:
        return 0
    if category in DUAL_SHAMAN:
        return 2
    return 1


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
    with open(DEFAULT_TRIBE_HOUSE_XML, encoding='utf-8') as xml_file:
        return CustomMap(DEFAULT_TRIBE_HOUSE_MAP, xml_file.read().strip(), '', TRIBE_HOUSE)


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
        return [custom_map for custom_map in self.by_code.values() if custom_map.is_racing]

    def in_categories(self, categories: Container[int]) -> List[CustomMap]:
        return [custom_map for custom_map in self.by_code.values() if custom_map.category in categories]


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE IF NOT EXISTS maps (code INTEGER PRIMARY KEY, xml TEXT NOT NULL,"
                 " author TEXT NOT NULL DEFAULT '', category INTEGER NOT NULL DEFAULT 0)")
    return conn


def save_maps(db_path: str, maps: Iterable[CustomMap], keep_author: bool = True) -> List[int]:
    updated_columns = 'xml = excluded.xml, category = excluded.category'
    if not keep_author:
        updated_columns += ', author = excluded.author'
    with closing(connect(db_path)) as conn, conn:
        known_codes = stored_codes(conn)
        conn.executemany('INSERT INTO maps (code, xml, author, category) VALUES (?, ?, ?, ?) ON CONFLICT (code)'
                         ' DO UPDATE SET ' + updated_columns,
                         [(custom_map.code, custom_map.xml, custom_map.author, custom_map.category)
                          for custom_map in maps])
        return sorted(stored_codes(conn) - known_codes)


def stored_codes(conn: sqlite3.Connection) -> Set[int]:
    return {code for (code,) in conn.execute('SELECT code FROM maps')}
