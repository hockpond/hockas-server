"""Consumables (the inventory bag): the item catalog from the wiki, each player's bag and quick bar."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, Optional

from server import DATA_DIR
from server.net.opcodes import Outgoing
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player

CATALOG_PATH = os.path.join(DATA_DIR, 'consumables.json')
QUICK_BAR_SLOTS = 3
THROW_COOLDOWN = 10
CHEESE_COIN, FRAISE_COIN = 800, 801
TOMBSTONE, FISH = 11, 24
EFFECTS = frozenset({0, 2, 3, 4, 10, 14, 15, 16, 23, 2232, 2346, 2378, 2447})
# consumable id -> (shaman object type, collidable)
THROWN_OBJECTS = {
    1: (65, True),
    5: (6, True),
    6: (34, True),
    8: (89, True),
    TOMBSTONE: (90, True),
    20: (33, True),
    FISH: (63, False),
    25: (80, False),
    26: (95, True),
    2250: (97, True),
    2578: (7, True),
    2579: (2, False),
}
GOLDEN_TICKET, SEASHELL = 2257, 2497
FORTUNE_COOKIE, CAMPFIRE, HOT_AIR_BALLOON, MICROPHONE, CHEESE_COUNTER, CARNIVAL_DANCE, PLAYTIME_COUNTER, PRESENT = (
    7,
    28,
    35,
    2234,
    2239,
    2246,
    2259,
    2498,
)
CAMPFIRE_OBJECT = 86
EMOTES = {MICROPHONE: 20, CARNIVAL_DANCE: 24}
MISC = {
    FORTUNE_COOKIE,
    CAMPFIRE,
    HOT_AIR_BALLOON,
    MICROPHONE,
    CHEESE_COUNTER,
    CARNIVAL_DANCE,
    PLAYTIME_COUNTER,
    PRESENT,
}
USABLE_KINDS = {'costume', 'pet', 'paintbrush', 'wallpaper', 'selfie', 'letter', 'chest'}
USABLE = EFFECTS | set(THROWN_OBJECTS) | MISC | {CHEESE_COIN, FRAISE_COIN}
LETTERS = (29, 30, 2241, 2330, 2351, 2522, 2576, 2581, 2585, 2591, 2609, 2612)
COSTUME_SECONDS, PET_SECONDS = 20 * 60, 60 * 60
CHEST_FALLBACK_TICKETS = 40


@dataclass
class Item:
    id: int
    name: str
    kind: str
    category: int
    max: int
    tradable: bool
    data: dict = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.id in USABLE or self.kind in USABLE_KINDS


def load_catalog(path: str = CATALOG_PATH) -> Dict[int, Item]:
    with open(path, encoding='utf-8') as file:
        return {item['id']: Item(**item) for item in json.load(file)['items']}


CATALOG = load_catalog()


def item_entry(packet: Packet, item: Item, quantity: int, slot: int) -> Packet:
    return (
        packet.short(item.id)
        .short(quantity)
        .short(0)
        .byte(0)
        .bool(False)
        .bool(item.usable)
        .bool(item.usable)
        .bool(item.tradable)
        .byte(item.category)
        .byte(THROW_COOLDOWN if item.id in THROWN_OBJECTS else 0)
        .bool(item.kind == 'coin')
        .bool(False)
        .byte(slot)
    )


def quick_bar_slot(player: Player, item_id: int) -> int:
    return player.quickbar.index(item_id) + 1 if item_id in player.quickbar else 0


def send_inventory(player: Player) -> None:
    owned = [
        (CATALOG[item_id], quantity)
        for item_id, quantity in sorted(player.consumables.items())
        if quantity > 0 and item_id in CATALOG
    ]
    packet = Packet(Outgoing.INVENTORY).short(len(owned))
    for item, quantity in owned:
        item_entry(packet, item, quantity, quick_bar_slot(player, item.id))
    player.send(packet)


def save_timed(player: Player) -> None:
    if not player.is_guest:
        player.world.accounts.save_timed(player.name, player.timed)


def active(player: Player, key: str) -> Optional[int]:
    entry = player.timed.get(key)
    if not entry:
        return None
    value, expires = entry
    return value if expires > time.time() else None


def pet_packet(player: Player) -> Optional[Packet]:
    pet = active(player, 'pet')
    return None if pet is None else Packet(Outgoing.PET).int(player.id).byte(pet)


def notify_received(player: Player, item_id: int, amount: int) -> None:
    player.send(Packet(Outgoing.ITEM_RECEIVED).byte(0).short(item_id).short(amount))


def save(player: Player) -> None:
    if not player.is_guest:
        player.world.accounts.save_consumables(player.name, player.consumables, player.quickbar)


def give(player: Player, item_id: int, amount: int) -> int:
    item = CATALOG[item_id]
    previous = player.consumables.get(item_id, 0)
    total = max(0, min(item.max, previous + amount))
    set_quantity(player, item_id, total)
    return total - previous


def set_quantity(player: Player, item_id: int, quantity: int) -> None:
    previous = player.consumables.get(item_id, 0)
    if quantity > 0:
        player.consumables[item_id] = quantity
    else:
        player.consumables.pop(item_id, None)
        if item_id in player.quickbar:
            player.quickbar.remove(item_id)
    save(player)
    if previous and quantity:
        player.send(Packet(Outgoing.CONSUMABLE_COUNT).short(item_id).short(quantity))
    elif previous != quantity:
        send_inventory(player)


def can_equip(player: Player, item_id: int) -> bool:
    item = CATALOG.get(item_id)
    return bool(item and item.usable and player.consumables.get(item_id) and len(player.quickbar) < QUICK_BAR_SLOTS)


def set_equipped(player: Player, item_id: int, equipped: bool) -> None:
    if item_id in player.quickbar:
        player.quickbar.remove(item_id)
    if equipped and can_equip(player, item_id):
        player.quickbar.append(item_id)
    save(player)
