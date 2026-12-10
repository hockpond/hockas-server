"""Shop catalog (server/data/shop_catalog.json, built by tools/build_shop_catalog.py) and fur badges."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from server import DATA_DIR

log = logging.getLogger(__name__)

FUR_CATEGORY = 22
LAST_BUILT_IN_FUR = 217
BANNER_PRICE = (500, 50)
HIDDEN_UNLESS_OWNED = 10


@dataclass(frozen=True)
class CatalogItem:
    """A clothing item (category, index) or a shaman object skin (base object, skin)."""

    category: int
    index: int
    color_slots: int
    cheese_price: int
    fraise_price: int


def clothing_id(category: int, index: int) -> int:
    """client: ClothingItemDef.computeShopItemId"""
    return category * 10000 + index + 10000 if index > 99 else category * 100 + index


CODE_REWARDS = {'japan_expo': (clothing_id(1, 16), clothing_id(3, 32))}
REWARD_NAMES = {'japan_expo': 'Japan Expo'}
CODE_ONLY_CLOTHING = frozenset(item_id for reward_items in CODE_REWARDS.values() for item_id in reward_items)


def split_clothing_id(item_id: int) -> Tuple[int, int]:
    if item_id > 9999:
        return divmod(item_id - 10000, 10000)
    return divmod(item_id, 100)


def shaman_item_id(base: int, skin: int) -> int:
    """client: ShamanObjectSkins.composeObjectCode"""
    return base if skin == 0 else clothing_id(base, skin)


@dataclass
class Catalog:
    clothing: Dict[int, CatalogItem] = field(default_factory=dict)
    shaman: Dict[int, CatalogItem] = field(default_factory=dict)
    banners: List[int] = field(default_factory=list)
    fur_badges: Dict[int, int] = field(default_factory=dict)

    @classmethod
    def load(cls, data_dir: str = DATA_DIR) -> Catalog:
        with open(os.path.join(data_dir, 'fur_badges.json')) as file:
            fur_badges = {int(fur): badge for fur, badge in json.load(file).items()}
        path = os.path.join(data_dir, 'shop_catalog.json')
        if not os.path.isfile(path):
            log.warning('no %s: shop is empty (run tools/build_shop_catalog.py)', path)
            return cls(fur_badges=fur_badges)
        with open(path) as file:
            data = json.load(file)
        return cls(
            clothing={clothing_id(entry[0], entry[1]): CatalogItem(*entry) for entry in data['clothing']},
            shaman={shaman_item_id(entry[0], entry[1]): CatalogItem(*entry) for entry in data['shaman']},
            banners=data.get('banners', []),
            fur_badges=fur_badges,
        )

    def sold_clothing(self, item_id: int) -> Optional[CatalogItem]:
        return None if item_id in CODE_ONLY_CLOTHING else self.clothing.get(item_id)

    def fur_badge(self, item: CatalogItem) -> Optional[int]:
        return self.fur_badges.get(item.index) if item.category == FUR_CATEGORY else None

    def downloadable_furs(self) -> List[int]:
        """Furs past the ones built into the client; each is a separate SWF the client must preload."""
        return [
            item.index
            for item in self.clothing.values()
            if item.category == FUR_CATEGORY and item.index > LAST_BUILT_IN_FUR
        ]
