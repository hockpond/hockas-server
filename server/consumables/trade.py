"""Consumable trades between two players of the same room (31,5-9)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional

from server.accounts.nicknames import name_key
from server.consumables.items import CATALOG, save, send_inventory
from server.net.opcodes import Outgoing
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player

MAX_TRADE_ITEMS = 5
BULK_STEP = 10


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
