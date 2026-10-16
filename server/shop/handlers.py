"""Shop packets: catalog and wardrobe sync, buying, equipping, colours, shaman skins, banners."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from server.consumables.items import save_timed
from server.fashion.store import LIVE, PAST, Sale, discounted
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.shop.catalog import BANNER_PRICE, CODE_ONLY_CLOTHING, FUR_CATEGORY, HIDDEN_UNLESS_OWNED, split_clothing_id
from server.shop.inventory import DEFAULT_FUR_COLOR

ENDED_SALES_SENT_FOR = 7 * 24 * 3600

if TYPE_CHECKING:
    from server.game.player import Player


def send_shop(player: Player) -> None:
    """Whole shop state (client: InShopData)."""
    inventory, catalog = player.inventory, player.world.catalog
    p = Packet(Outgoing.SHOP_DATA).int(inventory.cheese).int(inventory.strawberries).utf(inventory.look_string())
    p.varint(len(inventory.clothing))
    for item_id, colors in inventory.clothing.items():
        p.varint(item_id).bool(False).varint(-1 if colors is None else len(colors))
        for color in colors or []:
            p.varint(color)
    p.int(len(catalog.clothing))
    for item_id, item in catalog.clothing.items():
        kind = HIDDEN_UNLESS_OWNED if item_id in CODE_ONLY_CLOTHING else 0
        p.short(item.category).short(item.index).byte(item.color_slots).bool(False).byte(kind)
        p.int(item.cheese_price).int(item.fraise_price).bool(False)
    outfits = player.world.fashion.shop_outfits()
    p.byte(len(outfits))
    for outfit in outfits:
        p.short(outfit.id).utf(outfit.look).byte(outfit.background)
    p.short(0)  # saved outfits
    p.short(len(inventory.shaman_items))
    for item_id, colors in inventory.shaman_items.items():
        p.short(item_id).byte(int(item_id in inventory.equipped_shaman_items))
        p.byte(0 if colors is None else len(colors) + 1)
        for color in colors or []:
            p.int(color)
    p.short(len(catalog.shaman))
    for item_id, item in catalog.shaman.items():
        p.int(item_id).byte(item.color_slots).bool(False).byte(0).int(item.cheese_price).short(item.fraise_price)
    p.varint(0).varint(0)  # emoji catalog, owned emojis
    p.varint(len(catalog.banners))
    for banner in catalog.banners:
        p.varint(banner).varint(BANNER_PRICE[0]).varint(BANNER_PRICE[1]).bool(False)
    p.varint(len(inventory.banners))
    for banner in inventory.banners:
        p.varint(banner)
    p.varint(inventory.banner)
    player.send(p)


def send_look(player: Player) -> None:
    """Current outfit (client: InShopLookPreview)."""
    inventory = player.inventory
    p = Packet(Outgoing.SHOP_LOOK).short(inventory.fur)
    for category, index in enumerate(inventory.worn):
        colors = inventory.worn_colors(category, index) or []
        p.int(index).byte(len(colors))
        for color in colors:
            p.int(color)
    player.send(p.int(DEFAULT_FUR_COLOR))


def send_equipped_shaman_items(player: Player) -> None:
    equipped = player.inventory.equipped_shaman_items
    p = Packet(Outgoing.SHOP_EQUIPPED_SHAMAN_ITEMS).short(len(equipped))
    for item_id in equipped:
        p.short(item_id)
    player.send(p)


def send_fur_preload(player: Player) -> None:
    """Furs past the built-in ones are separate SWFs; shop grid icons stay blank unless they are preloaded."""
    furs = player.world.catalog.downloadable_furs()
    p = Packet(Outgoing.PRELOAD_FURS).varint(len(furs))
    for fur in furs:
        p.varint(fur)
    player.send(p)


def fraise_price(player: Player, clothing: bool, item_id: int, price: int) -> int:
    return discounted(price, player.world.fashion.discount(clothing, item_id))


def promotion(sale: Sale, active: bool) -> Packet:
    return (Packet(Outgoing.SHOP_PROMOTION).bool(True).bool(sale.clothing).int(sale.item_id).bool(active)
            .int(sale.ends).byte(sale.percent))


def send_promotions(player: Player) -> None:
    """Live sales, plus recently ended ones so the client drops their banner."""
    for sale in player.world.fashion.sales():
        if sale.status != PAST or sale.ends > time.time() - ENDED_SALES_SENT_FOR:
            player.send(promotion(sale, sale.status == LIVE))


def pay(player: Player, use_strawberries: bool, cheese_price: int, fraise_price: int) -> bool:
    inventory = player.inventory
    if not inventory.pay(use_strawberries, cheese_price, fraise_price):
        return False
    player.send(Packet(Outgoing.SHOP_CURRENCY).int(inventory.cheese).int(inventory.strawberries))
    return True


@handles(Incoming.OPEN_SHOP, saves_inventory=True)
def on_open_shop(player: Player, packet: PacketReader) -> None:
    send_promotions(player)
    send_shop(player)


@handles(Incoming.BUY_CLOTHING, saves_inventory=True)
def on_buy_clothing(player: Player, packet: PacketReader) -> None:
    item_id, use_strawberries = packet.int(), packet.byte() == 1
    item = player.world.catalog.sold_clothing(item_id)
    if not item or item_id in player.inventory.clothing or not pay(
            player, use_strawberries, item.cheese_price, fraise_price(player, True, item_id, item.fraise_price)):
        return
    # Refresh first (it re-shows the grid but rebuilds the preview mouse), then mark owned:
    # ShopWindow.markItemOwned plays the "holding up the item" animation only for a not-yet-owned item.
    send_shop(player)
    player.inventory.clothing[item_id] = None
    player.send(Packet(Outgoing.SHOP_ITEM_OWNED).int(item_id).byte(0))
    badge = player.world.catalog.fur_badge(item)
    if badge:
        badge_packet = Packet(Outgoing.BADGE_UNLOCKED).int(player.id).short(badge)
        if player.room:
            player.room.broadcast(badge_packet)
        else:
            player.send(badge_packet)
    send_equipped_shaman_items(player)  # makes the client refresh the grid: "Buy" becomes "Wear"


@handles(Incoming.EQUIP_CLOTHING, saves_inventory=True)
def on_equip_clothing(player: Player, packet: PacketReader) -> None:
    item_id = packet.int()
    if item_id in player.inventory.clothing:
        player.inventory.toggle_clothing(item_id)
        if split_clothing_id(item_id)[0] == FUR_CATEGORY and player.timed.pop('costume', None):
            save_timed(player)
        send_look(player)


@handles(Incoming.SET_CLOTHING_COLORS, saves_inventory=True)
def on_set_clothing_colors(player: Player, packet: PacketReader) -> None:
    item_id, count = packet.int(), packet.byte()
    if player.inventory.clothing.get(item_id) is not None:
        player.inventory.clothing[item_id] = [packet.int() for _ in range(count)]
        send_look(player)


@handles(Incoming.UNLOCK_CLOTHING_COLORS, saves_inventory=True)
def on_unlock_clothing_colors(player: Player, packet: PacketReader) -> None:
    item_id = packet.int()
    clothing = player.inventory.clothing
    if item_id in clothing and clothing[item_id] is None:
        clothing[item_id] = []  # colour customisation is free
        send_shop(player)


@handles(Incoming.BUY_SHAMAN_ITEM, saves_inventory=True)
def on_buy_shaman_item(player: Player, packet: PacketReader) -> None:
    item_id, use_strawberries = packet.short(), packet.byte() == 1
    item = player.world.catalog.shaman.get(item_id)
    if item and item_id not in player.inventory.shaman_items and pay(
            player, use_strawberries, item.cheese_price, fraise_price(player, False, item_id, item.fraise_price)):
        player.inventory.shaman_items[item_id] = None
        send_shop(player)


@handles(Incoming.EQUIP_SHAMAN_ITEM, saves_inventory=True)
def on_equip_shaman_item(player: Player, packet: PacketReader) -> None:
    item_id = packet.int()
    if item_id in player.inventory.shaman_items:
        player.inventory.toggle_shaman_item(item_id, player.world.catalog.shaman)
        send_equipped_shaman_items(player)


@handles(Incoming.SET_SHAMAN_ITEM_COLORS, saves_inventory=True)
def on_set_shaman_item_colors(player: Player, packet: PacketReader) -> None:
    item_id, count = packet.short(), packet.byte()
    if item_id in player.inventory.shaman_items:
        player.inventory.shaman_items[item_id] = [packet.int() for _ in range(count)]
        send_shop(player)


@handles(Incoming.BUY_BANNER, saves_inventory=True)
def on_buy_banner(player: Player, packet: PacketReader) -> None:
    banner, use_strawberries = packet.varint(), packet.varint() == 1
    if (banner in player.world.catalog.banners and banner not in player.inventory.banners
            and pay(player, use_strawberries, *BANNER_PRICE)):
        player.inventory.banners.append(banner)
        send_shop(player)


@handles(Incoming.EQUIP_BANNER, saves_inventory=True)
def on_equip_banner(player: Player, packet: PacketReader) -> None:
    banner = packet.varint()
    if banner in player.inventory.banners:
        player.inventory.toggle_banner(banner)
        send_shop(player)
