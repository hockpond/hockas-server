"""Maps with their own XML (extracted from the official game by tools/extract_maps.py), read from the maps folder."""
from __future__ import annotations

import json
import os
import re
import zlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional

DEFAULT_PATH = os.environ.get('TFM_MAPS') or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                          'maps')
VANILLA = -1
RACING_CATEGORIES = frozenset({17, 27, 37, 38})
RACING = 17
BOOTCAMP_CATEGORIES = frozenset({3, 13})
SURVIVOR_CATEGORIES = frozenset({10, 11, 24})
NO_SHAMAN = frozenset({3, 7, 11, 13, 18}) | RACING_CATEGORIES
DUAL_SHAMAN = frozenset({8, 24})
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
MAP_FILE = re.compile(r'@(\d+)\.xml')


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


class Maps:
    def __init__(self, maps: Optional[Dict[int, CustomMap]] = None):
        self.by_code: Dict[int, CustomMap] = maps or {}

    @classmethod
    def load(cls, path: str = DEFAULT_PATH) -> Maps:
        if not os.path.isdir(path):
            return cls()
        index = {}
        index_path = os.path.join(path, 'index.json')
        if os.path.exists(index_path):
            with open(index_path, encoding='utf-8') as f:
                index = json.load(f)
        maps = {}
        for name in os.listdir(path):
            match = MAP_FILE.fullmatch(name)
            if match:
                with open(os.path.join(path, name), encoding='utf-8') as f:
                    info = index.get(match[1], {})
                    code = int(match[1])
                    maps[code] = CustomMap(code, f.read(), info.get('author', ''), info.get('category', 0))
        return cls(maps)

    def get(self, code: int) -> Optional[CustomMap]:
        return self.by_code.get(code)

    def racing(self) -> List[CustomMap]:
        return [custom for custom in self.by_code.values() if custom.is_racing]

    def in_categories(self, categories) -> List[CustomMap]:
        return [custom for custom in self.by_code.values() if custom.category in categories]
