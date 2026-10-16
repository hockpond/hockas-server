"""Consumable trades between two players of the same room (31,5-9)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from server.accounts.nicknames import name_key
from server.consumables.items import CATALOG, save, send_inventory
from server.net.opcodes import Outgoing
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player

MAX_TRADE_ITEMS = 5
BULK_STEP = 10

Transfer = Tuple['Player', 'Player', Dict[int, int]]


class TradeError:
    BUSY, DECLINED, ENDED, OTHER_ROOM, DONE, SHAMAN, OFFLINE, INTERNAL = range(8)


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


def answers_to(player: Player, key: str) -> bool:
    return key in (name_key(player.name), name_key(player.display_name))


def find_in_room(player: Player, name: str) -> Optional[Player]:
    if not player.room:
        return None
    key = name_key(name)
    return next((other for other in player.room.players if answers_to(other, key)), None)


def start_trade(player: Player, target: Player) -> None:
    trade = Trade([target, player])
    player.trade = target.trade = trade
    for trader in trade.players:
        trader.send(Packet(Outgoing.TRADE_STARTED).int(trade.partner(trader).id))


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
        return start_trade(player, target)
    requests[player.id] = target.id
    target.send(Packet(Outgoing.TRADE_INVITE).int(player.id))


def decline_trade(player: Player, name: str, silent: bool) -> None:
    trade = player.trade
    if trade and answers_to(trade.partner(player), name_key(name)):
        return end_trade(player, TradeError.ENDED)
    requester = find_in_room(player, name) or player.world.find_player(name)
    if requester and player.world.trade_requests.get(requester.id) == player.id:
        del player.world.trade_requests[requester.id]
        trade_error(requester, player.display_name, TradeError.SHAMAN if silent else TradeError.DECLINED)


def end_trade(player: Player, reason: int) -> None:
    trade = player.trade
    if not trade:
        return
    for trader in trade.players:
        trader.trade = None
        trade_error(trader, player.display_name, reason)


def forget(player: Player) -> None:
    end_trade(player, TradeError.ENDED)
    requests = player.world.trade_requests
    involved = [requester_id for requester_id, target_id in requests.items() if player.id in (requester_id, target_id)]
    for requester_id in involved:
        del requests[requester_id]


def send_ready(trade: Trade) -> None:
    for trader in trade.players:
        partner = trade.partner(trader)
        trader.send(Packet(Outgoing.TRADE_READY).byte(1).bool(trade.ready.get(trader.id, False)))
        trader.send(Packet(Outgoing.TRADE_READY).byte(0).bool(trade.ready.get(partner.id, False)))


def offer_change(player: Player, partner: Player, offer: Dict[int, int], item_id: int, add: bool, bulk: bool) -> int:
    offered = offer.get(item_id, 0)
    step = BULK_STEP if bulk else 1
    if not add:
        return min(step, offered)
    if not offered and len(offer) >= MAX_TRADE_ITEMS:
        return 0
    room_left = CATALOG[item_id].max - partner.consumables.get(item_id, 0) - offered
    return min(step, player.consumables.get(item_id, 0) - offered, room_left)


def change_offer(player: Player, item_id: int, add: bool, bulk: bool) -> None:
    trade, item = player.trade, CATALOG.get(item_id)
    if not trade or not item or not item.tradable:
        return
    partner, offer = trade.partner(player), trade.offer(player)
    amount = offer_change(player, partner, offer, item_id, add, bulk)
    if amount <= 0:
        return
    offered = offer.get(item_id, 0) + (amount if add else -amount)
    if offered:
        offer[item_id] = offered
    else:
        offer.pop(item_id, None)
    player.send(Packet(Outgoing.TRADE_ITEM).bool(True).short(item_id).bool(add).byte(amount).bool(False))
    partner.send(Packet(Outgoing.TRADE_ITEM).bool(False).short(item_id).bool(add).byte(amount).bool(False))
    trade.ready.clear()
    for trader in trade.players:
        trader.send(Packet(Outgoing.TRADE_READY).byte(2).bool(False))


def set_ready(player: Player, ready: bool) -> None:
    trade = player.trade
    if not trade:
        return
    trade.ready[player.id] = ready
    if all(trade.ready.get(trader.id) for trader in trade.players):
        return complete(trade)
    send_ready(trade)


def offers_valid(transfers: List[Transfer]) -> bool:
    return all(
        giver.consumables.get(item_id, 0) >= amount and CATALOG[item_id].tradable
        for giver, _, offer in transfers
        for item_id, amount in offer.items()
    )


def counts_after(trade: Trade, transfers: List[Transfer]) -> Dict[int, Dict[int, int]]:
    counts = {trader.id: dict(trader.consumables) for trader in trade.players}
    for giver, taker, offer in transfers:
        for item_id, amount in offer.items():
            counts[giver.id][item_id] = counts[giver.id].get(item_id, 0) - amount
            counts[taker.id][item_id] = counts[taker.id].get(item_id, 0) + amount
    return counts


def exceeds_max(counts: Dict[int, Dict[int, int]]) -> bool:
    return any(quantity > CATALOG[item_id].max for bag in counts.values() for item_id, quantity in bag.items())


def complete(trade: Trade) -> None:
    first, second = trade.players
    transfers = [(first, second, trade.offer(first)), (second, first, trade.offer(second))]
    counts = counts_after(trade, transfers)
    if not offers_valid(transfers) or exceeds_max(counts):
        return end_trade(first, TradeError.INTERNAL)
    for trader in trade.players:
        trader.trade = None
        trader.consumables = {item_id: quantity for item_id, quantity in counts[trader.id].items() if quantity > 0}
        trader.quickbar = [item_id for item_id in trader.quickbar if item_id in trader.consumables]
        save(trader)
        trader.send(Packet(Outgoing.TRADE_DONE))
        send_inventory(trader)
