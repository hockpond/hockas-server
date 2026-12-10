"""A player's wallet and wardrobe: currencies, owned items, outfit, shaman object skins, banners."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from server.shop.catalog import FUR_CATEGORY, CatalogItem, clothing_id, split_clothing_id

STARTING_CHEESE, STARTING_FRAISE = 0, 0
GUEST_CHEESE, GUEST_FRAISE = 100, 100
STARTING_CONSUMABLES = {0: 10}  # 10 untradable yellow fireworks, like new official accounts
CLOTHING_SLOTS = 12
DEFAULT_FUR = 1
DEFAULT_FUR_COLOR = 0x78583A

Colors = Optional[List[int]]


@dataclass
class Inventory:
    cheese: int = STARTING_CHEESE
    strawberries: int = STARTING_FRAISE
    fur: int = DEFAULT_FUR
    worn: List[int] = field(default_factory=lambda: [0] * CLOTHING_SLOTS)
    clothing: Dict[int, Colors] = field(default_factory=dict)
    shaman_items: Dict[int, Colors] = field(default_factory=dict)
    equipped_shaman_items: Set[int] = field(default_factory=set)
    banners: List[int] = field(default_factory=list)
    banner: int = 0

    def look_string(self) -> str:
        """`fur;item0,item1,...` with `_hex+hex` colours after an item (client: MouseLook.setFromLookString)."""
        slots = []
        for category, index in enumerate(self.worn):
            colors = self.worn_colors(category, index)
            hex_colors = '_' + '+'.join(f'{color:x}' for color in colors) if colors else ''
            slots.append(str(index) + hex_colors)
        return f'{self.fur};' + ','.join(slots)

    def worn_colors(self, category: int, index: int) -> Colors:
        return self.clothing.get(clothing_id(category, index)) if index else None

    def badges(self, fur_badges: Dict[int, int]) -> List[int]:
        owned = (split_clothing_id(item_id) for item_id in self.clothing)
        furs = (index for category, index in owned if category == FUR_CATEGORY)
        return sorted(fur_badges[fur] for fur in furs if fur in fur_badges)

    def pay(self, use_strawberries: bool, cheese_price: int, fraise_price: int) -> bool:
        # a price of 0 means the item isn't sold for that currency
        if use_strawberries and 0 < fraise_price <= self.strawberries:
            self.strawberries -= fraise_price
        elif not use_strawberries and 0 < cheese_price <= self.cheese:
            self.cheese -= cheese_price
        else:
            return False
        return True

    def toggle_clothing(self, item_id: int) -> None:
        category, index = split_clothing_id(item_id)
        if category == FUR_CATEGORY:
            self.fur = DEFAULT_FUR if self.fur == index else index
        elif category < CLOTHING_SLOTS:
            self.worn[category] = 0 if self.worn[category] == index else index

    def toggle_shaman_item(self, item_id: int, catalog: Dict[int, CatalogItem]) -> None:
        """One skin per shaman object: equipping a skin drops the others of the same base object."""
        if item_id in self.equipped_shaman_items:
            self.equipped_shaman_items.discard(item_id)
            return
        base = catalog[item_id].category
        other_objects = {equipped for equipped in self.equipped_shaman_items if catalog[equipped].category != base}
        self.equipped_shaman_items = other_objects | {item_id}

    def toggle_banner(self, banner: int) -> None:
        self.banner = 0 if self.banner == banner else banner

    def to_dict(self, fur_badges: Dict[int, int]) -> dict:
        """Saved form; `look` and `badges` are kept too so offline profiles don't need the catalog."""
        return {
            'fur': self.fur,
            'worn': self.worn,
            'look': self.look_string(),
            'clothing': list(self.clothing.items()),
            'shaman': list(self.shaman_items.items()),
            'equipped_shaman': sorted(self.equipped_shaman_items),
            'badges': self.badges(fur_badges),
            'banners': self.banners,
            'banner': self.banner,
        }

    @classmethod
    def from_saved(cls, cheese: int, strawberries: int, items: dict) -> Inventory:
        inventory = cls(cheese=cheese, strawberries=strawberries)
        inventory.fur = items.get('fur', DEFAULT_FUR)
        inventory.worn = items.get('worn', inventory.worn)
        inventory.clothing = dict(items.get('clothing', []))
        inventory.shaman_items = dict(items.get('shaman', []))
        inventory.equipped_shaman_items = set(items.get('equipped_shaman', []))
        inventory.banners = items.get('banners', [])
        inventory.banner = items.get('banner', 0)
        return inventory
