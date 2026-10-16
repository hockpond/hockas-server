"""Consumables (the inventory bag): the item catalog from the wiki, each player's bag and quick bar, and trades."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional

from nicknames import name_key
from opcodes import Outgoing
from protocol import Packet

if TYPE_CHECKING:
    from player import Player

CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'consumables.json')
QUICK_BAR_SLOTS = 3
MAX_TRADE_ITEMS = 5
BULK_STEP = 10
THROW_COOLDOWN = 10
CHEESE_COIN, FRAISE_COIN = 800, 801
TOMBSTONE = 11
EFFECTS = frozenset({0, 2, 3, 4, 10, 14, 15, 16, 23, 2232, 2346, 2378, 2447})
# consumable id -> (shaman object type, collidable)
THROWN_OBJECTS = {1: (65, True), 5: (6, True), 6: (34, True), 8: (89, True), 11: (90, True), 20: (33, True),
                  24: (63, False), 25: (80, False), 26: (95, True), 2250: (97, True), 2578: (7, True),
                  2579: (2, False)}
GOLDEN_TICKET, SEASHELL = 2257, 2497
FORTUNE_COOKIE, CAMPFIRE, HOT_AIR_BALLOON, MICROPHONE, CHEESE_COUNTER, CARNIVAL_DANCE, PLAYTIME_COUNTER, PRESENT = (
    7, 28, 35, 2234, 2239, 2246, 2259, 2498)
CAMPFIRE_OBJECT = 86
EMOTES = {MICROPHONE: 20, CARNIVAL_DANCE: 24}
MISC = {FORTUNE_COOKIE, CAMPFIRE, HOT_AIR_BALLOON, MICROPHONE, CHEESE_COUNTER, CARNIVAL_DANCE, PLAYTIME_COUNTER,
        PRESENT}
USABLE_KINDS = {'costume', 'pet', 'paintbrush', 'wallpaper', 'selfie', 'letter', 'chest'}
USABLE = EFFECTS | set(THROWN_OBJECTS) | MISC | {CHEESE_COIN, FRAISE_COIN}
LETTERS = (29, 30, 2241, 2330, 2351, 2522, 2576, 2581, 2585, 2591, 2609, 2612)
COSTUME_SECONDS, PET_SECONDS = 20 * 60, 60 * 60
CHEST_FALLBACK_TICKETS = 40


class TradeError:
    BUSY, DECLINED, ENDED, OTHER_ROOM, DONE, SHAMAN, OFFLINE, INTERNAL = range(8)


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
    with open(path, encoding='utf-8') as f:
        return {item['id']: Item(**item) for item in json.load(f)['items']}


CATALOG = load_catalog()


def item_entry(packet: Packet, item: Item, quantity: int, slot: int) -> Packet:
    return (packet.short(item.id).short(quantity).short(0).byte(0).bool(False).bool(item.usable)
            .bool(item.usable).bool(item.tradable).byte(item.category)
            .byte(THROW_COOLDOWN if item.id in THROWN_OBJECTS else 0).bool(item.kind == 'coin')
            .bool(False).byte(slot))


def send_inventory(player: Player) -> None:
    owned = [(CATALOG[i], n) for i, n in sorted(player.consumables.items()) if n > 0 and i in CATALOG]
    packet = Packet(Outgoing.INVENTORY).short(len(owned))
    for item, quantity in owned:
        slot = player.quickbar.index(item.id) + 1 if item.id in player.quickbar else 0
        item_entry(packet, item, quantity, slot)
    player.send(packet)


def save_timed(player: Player) -> None:
    if not player.is_guest:
        player.world.accounts.save_timed(player.name, player.timed)


def active(player: Player, key: str) -> Optional[int]:
    value = player.timed.get(key)
    return value[0] if value and value[1] > time.time() else None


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
    had = player.consumables.get(item_id, 0)
    total = max(0, min(item.max, had + amount))
    set_quantity(player, item_id, total)
    return total - had


def set_quantity(player: Player, item_id: int, quantity: int) -> None:
    had = player.consumables.get(item_id, 0)
    if quantity > 0:
        player.consumables[item_id] = quantity
    else:
        player.consumables.pop(item_id, None)
        if item_id in player.quickbar:
            player.quickbar.remove(item_id)
    save(player)
    if had and quantity:
        player.send(Packet(Outgoing.CONSUMABLE_COUNT).short(item_id).short(quantity))
    elif had != quantity:
        send_inventory(player)


def set_equipped(player: Player, item_id: int, equipped: bool) -> None:
    if item_id in player.quickbar:
        player.quickbar.remove(item_id)
    item = CATALOG.get(item_id)
    if equipped and item and item.usable and player.consumables.get(item_id) and \
            len(player.quickbar) < QUICK_BAR_SLOTS:
        player.quickbar.append(item_id)
    save(player)


@dataclass
class Trade:
    players: List[Player]
    offers: Dict[int, Dict[int, int]] = field(default_factory=dict)
    ready: Dict[int, bool] = field(default_factory=dict)

    def partner(self, player: Player) -> Player:
        return self.players[1] if self.players[0] is player else self.players[0]

    def offer(self, player: Player) -> Dict[int, int]:
        return self.offers.setdefault(player.id, {})


def trade_error(player: Player, name: str, reason: int) -> None:
    player.send(Packet(Outgoing.TRADE_CANCELLED).utf(name).byte(reason))


def find_in_room(player: Player, name: str) -> Optional[Player]:
    key = name_key(name)
    room = player.room
    return next((p for p in room.players if key in (name_key(p.name), name_key(p.display_name))), None) \
        if room else None


def request_trade(player: Player, name: str) -> None:
    target = find_in_room(player, name)
    if not target:
        online = player.world.find_player(name)
        return trade_error(player, name, TradeError.OTHER_ROOM if online else TradeError.OFFLINE)
    if target is player:
        return
    if player.is_guest or target.is_guest:
        return trade_error(player, target.display_name, TradeError.INTERNAL)
    if target.is_shaman:
        return trade_error(player, target.display_name, TradeError.SHAMAN)
    if player.trade or target.trade:
        return trade_error(player, target.display_name, TradeError.BUSY)
    requests = player.world.trade_requests
    if requests.get(target.id) == player.id:
        del requests[target.id]
        requests.pop(player.id, None)
        trade = Trade([target, player])
        player.trade = target.trade = trade
        for me in trade.players:
            me.send(Packet(Outgoing.TRADE_STARTED).int(trade.partner(me).id))
        return
    requests[player.id] = target.id
    target.send(Packet(Outgoing.TRADE_INVITE).int(player.id))


def decline_trade(player: Player, name: str, silent: bool) -> None:
    trade = player.trade
    if trade and name_key(name) in (name_key(trade.partner(player).name), name_key(trade.partner(player).display_name)):
        return end_trade(player, TradeError.ENDED)
    requester = find_in_room(player, name) or player.world.find_player(name)
    if requester and player.world.trade_requests.get(requester.id) == player.id:
        del player.world.trade_requests[requester.id]
        trade_error(requester, player.display_name, TradeError.SHAMAN if silent else TradeError.DECLINED)


def end_trade(player: Player, reason: int) -> None:
    trade = player.trade
    if not trade:
        return
    for me in trade.players:
        me.trade = None
        trade_error(me, player.display_name, reason)


def forget(player: Player) -> None:
    end_trade(player, TradeError.ENDED)
    requests = player.world.trade_requests
    for requester in [r for r, target in requests.items() if player.id in (r, target)]:
        del requests[requester]


def send_ready(trade: Trade) -> None:
    for me in trade.players:
        partner = trade.partner(me)
        me.send(Packet(Outgoing.TRADE_READY).byte(1).bool(trade.ready.get(me.id, False)))
        me.send(Packet(Outgoing.TRADE_READY).byte(0).bool(trade.ready.get(partner.id, False)))


def change_offer(player: Player, item_id: int, add: bool, bulk: bool) -> None:
    trade, item = player.trade, CATALOG.get(item_id)
    if not trade or not item or not item.tradable:
        return
    partner, offer = trade.partner(player), trade.offer(player)
    offered = offer.get(item_id, 0)
    step = BULK_STEP if bulk else 1
    if add:
        room_left = item.max - partner.consumables.get(item_id, 0) - offered
        amount = min(step, player.consumables.get(item_id, 0) - offered, room_left)
        if not offered and len(offer) >= MAX_TRADE_ITEMS:
            amount = 0
    else:
        amount = min(step, offered)
    if amount <= 0:
        return
    offered += amount if add else -amount
    if offered:
        offer[item_id] = offered
    else:
        offer.pop(item_id, None)
    player.send(Packet(Outgoing.TRADE_ITEM).bool(True).short(item_id).bool(add).byte(amount).bool(False))
    partner.send(Packet(Outgoing.TRADE_ITEM).bool(False).short(item_id).bool(add).byte(amount).bool(False))
    trade.ready.clear()
    for me in trade.players:
        me.send(Packet(Outgoing.TRADE_READY).byte(2).bool(False))


def set_ready(player: Player, ready: bool) -> None:
    trade = player.trade
    if not trade:
        return
    trade.ready[player.id] = ready
    if all(trade.ready.get(me.id) for me in trade.players):
        return complete(trade)
    send_ready(trade)


def complete(trade: Trade) -> None:
    a, b = trade.players
    moves = [(a, b, trade.offer(a)), (b, a, trade.offer(b))]
    valid = all(giver.consumables.get(i, 0) >= n and CATALOG[i].tradable for giver, _, offer in moves
                for i, n in offer.items())
    after = {p.id: dict(p.consumables) for p in trade.players}
    for giver, taker, offer in moves:
        for i, n in offer.items():
            after[giver.id][i] = after[giver.id].get(i, 0) - n
            after[taker.id][i] = after[taker.id].get(i, 0) + n
    if not valid or any(n > CATALOG[i].max for counts in after.values() for i, n in counts.items()):
        return end_trade(a, TradeError.INTERNAL)
    for me in trade.players:
        me.trade = None
        me.consumables = {i: n for i, n in after[me.id].items() if n > 0}
        me.quickbar = [i for i in me.quickbar if i in me.consumables]
        save(me)
        me.send(Packet(Outgoing.TRADE_DONE))
        send_inventory(me)
