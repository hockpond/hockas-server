"""Fashion Squad menu (outfits, sales) and what they do in the shop: ready-made outfits and fraise discounts."""

from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional, Tuple

from server.accounts.roles import Role
from server.fashion.store import LIVE, SHAMAN_PREFIX, Outfit, Sale, discounted, parse_date, show_date
from server.game.messages import send_message
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.shop.catalog import FUR_CATEGORY, clothing_id
from server.shop.handlers import discounted_fraise_price, pay, promotion, send_look, send_shop
from server.shop.inventory import DEFAULT_FUR, Inventory

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World

FASHION_SQUAD = (Role.FASHION_SQUAD,)
OUTFIT_DISCOUNT = 20
MAX_NAME = 50
OWNED, FOR_SALE, FREE, NO_CUSTOMIZATION = 0, 1, 2, 3
OUTFIT_SLOT_PART = -1

Part = Tuple[int, Optional[List[int]]]
PricedPart = Tuple[int, Optional[List[int]], int]


def parse_colors(text: str) -> Optional[List[int]]:
    return [int(hex_color, 16) for hex_color in text.split('+')] if text else None


def fur_index(look: str) -> int:
    fur, _, _ = look.partition(';')
    return int(fur.split('_')[0])


def parse_look(look: str) -> Optional[List[Part]]:
    """Clothing ids (and colours) worn in a `fur;item,item_hex+hex,...` look; None if it isn't one."""
    _, _, items = look.partition(';')
    try:
        fur = fur_index(look)
        parts: List[Part] = [(clothing_id(FUR_CATEGORY, fur), None)] if fur != DEFAULT_FUR else []
        for category, entry in enumerate(items.split(',') if items else []):
            index, _, colors = entry.partition('_')
            if int(index):
                parts.append((clothing_id(category, int(index)), parse_colors(colors)))
    except ValueError:
        return None
    return parts


def is_fashion_squad(player: Player) -> bool:
    return player.has_role(*FASHION_SQUAD)


def send_outfits_window(player: Player) -> None:
    outfits = player.world.fashion.outfits()
    packet = Packet(Outgoing.FASHION_OUTFITS).int(len(outfits))
    for outfit in outfits:
        packet.int(outfit.id).utf(outfit.name).byte(outfit.background).utf(show_date(outfit.starts)).utf(outfit.look)
        packet.byte(outfit.status)
    player.send(packet)


def send_sales_window(player: Player) -> None:
    sales = player.world.fashion.sales()
    packet = Packet(Outgoing.FASHION_SALES).varint(len(sales))
    for sale in sales:
        packet.varint(sale.id).utf(sale.label).utf(show_date(sale.starts)).utf(show_date(sale.ends))
        packet.varint(sale.percent).varint(sale.status)
    player.send(packet)


def broadcast_promotion(world: World, sale: Sale, active: bool) -> None:
    for online in world.players():
        online.send(promotion(sale, active))


def outfit_parts(player: Player, outfit: Outfit) -> List[PricedPart]:
    """(item id, colours, fraise price) of each part the player doesn't own yet."""
    catalog, owned = player.world.catalog, player.inventory.clothing
    parts = []
    for item_id, colors in parse_look(outfit.look) or []:
        item = catalog.sold_clothing(item_id)
        if item and item_id not in owned:
            parts.append((item_id, colors, discounted_fraise_price(player, True, item_id, item.fraise_price)))
    return parts


def outfit_prices(parts: List[PricedPart]) -> Tuple[int, int]:
    full_price = sum(price for _, _, price in parts)
    return full_price, sum(discounted(price, OUTFIT_DISCOUNT) for _, _, price in parts)


def part_state(price: Optional[int]) -> int:
    if price is None:
        return OWNED
    return FOR_SALE if price else FREE


def wear_look(inventory: Inventory, look: str) -> None:
    fur = fur_index(look)
    if fur == DEFAULT_FUR or clothing_id(FUR_CATEGORY, fur) in inventory.clothing:
        inventory.fur = fur
    _, _, items = look.partition(';')
    worn = [int(entry.partition('_')[0]) for entry in items.split(',')] if items else []
    slots = len(inventory.worn)
    inventory.worn = (worn + [0] * slots)[:slots]


@handles(Incoming.FASHION_OUTFITS)
def on_fashion_outfits(player: Player, packet: PacketReader) -> None:
    if is_fashion_squad(player):
        send_outfits_window(player)


@handles(Incoming.ADD_FASHION_OUTFIT)
def on_add_fashion_outfit(player: Player, packet: PacketReader) -> None:
    name, background, date_text, look = packet.utf().strip(), packet.short(), packet.utf(), packet.utf().strip()
    if not is_fashion_squad(player):
        return
    starts = parse_date(date_text)
    parts = parse_look(look)
    unknown = [item_id for item_id, _ in parts or [] if not player.world.catalog.sold_clothing(item_id)]
    if not name or len(name) > MAX_NAME:
        send_message(player, '<R>Outfit name missing or too long.')
    elif starts is None:
        send_message(player, '<R>Unknown date. Use dd/mm/yyyy or dd/mm/yyyy hh:mm (empty = now).')
    elif parts is None or not 0 <= background <= 255:
        send_message(player, '<R>Invalid look or background.')
    elif unknown:
        send_message(player, '<R>Not in the shop: ' + ', '.join(map(str, unknown)))
    else:
        player.world.fashion.add_outfit(name, background, starts, look)
        send_message(player, f'<J>Outfit <V>{name}</V> added for {show_date(starts)}.')
    send_outfits_window(player)


@handles(Incoming.REMOVE_FASHION_OUTFIT)
def on_remove_fashion_outfit(player: Player, packet: PacketReader) -> None:
    outfit_id = packet.int()
    if not is_fashion_squad(player):
        return
    if player.world.fashion.remove_outfit(outfit_id):
        send_message(player, f'<J>Outfit {outfit_id} removed.')
    send_outfits_window(player)


@handles(Incoming.FASHION_SALES)
def on_fashion_sales(player: Player, packet: PacketReader) -> None:
    if is_fashion_squad(player):
        send_sales_window(player)


@handles(Incoming.ADD_FASHION_SALE)
def on_add_fashion_sale(player: Player, packet: PacketReader) -> None:
    item_text, start_text, end_text, percent = packet.utf().strip().lower(), packet.utf(), packet.utf(), packet.byte()
    if not is_fashion_squad(player):
        return
    shaman = item_text.startswith(SHAMAN_PREFIX)
    number = item_text[len(SHAMAN_PREFIX) :] if shaman else item_text
    item_id = int(number) if number.isdigit() else -1
    catalog = player.world.catalog
    clothing = not shaman and catalog.sold_clothing(item_id) is not None
    starts, ends = parse_date(start_text), parse_date(end_text)
    if not clothing and item_id not in catalog.shaman:
        send_message(player, f'<R>Unknown item "{item_text}" (clothing id, or s + shaman item id).')
    elif starts is None or ends is None or ends <= starts:
        send_message(player, '<R>Dates: dd/mm/yyyy or dd/mm/yyyy hh:mm, end after start (empty start = now).')
    elif not 0 < percent < 100:
        send_message(player, '<R>Sale amount must be 1 to 99 (%).')
    else:
        sale = player.world.fashion.add_sale(clothing, item_id, starts, ends, percent)
        if sale.status == LIVE:
            broadcast_promotion(player.world, sale, True)
        send_message(player, f'<J>Sale <V>{sale.label}</V> -{percent}% from {show_date(starts)} to {show_date(ends)}.')
    send_sales_window(player)


@handles(Incoming.REMOVE_FASHION_SALE)
def on_remove_fashion_sale(player: Player, packet: PacketReader) -> None:
    sale_id = packet.int()
    if not is_fashion_squad(player):
        return
    sale = player.world.fashion.remove_sale(sale_id)
    if sale:
        if sale.status == LIVE:
            broadcast_promotion(player.world, sale, False)
        send_message(player, f'<J>Sale <V>{sale.label}</V> removed.')
    send_sales_window(player)


@handles(Incoming.OUTFIT_DETAILS)
def on_outfit_details(player: Player, packet: PacketReader) -> None:
    outfit = player.world.fashion.outfit(packet.short())
    if not outfit:
        return
    parts = outfit_parts(player, outfit)
    missing_prices = {item_id: price for item_id, _, price in parts}
    worn = [item_id for item_id, _ in parse_look(outfit.look) or [] if item_id in player.world.catalog.clothing]
    details = Packet(Outgoing.OUTFIT_DETAILS).short(outfit.id).byte(0).utf(outfit.look).byte(len(worn) + 1)
    details.int(OUTFIT_SLOT_PART).byte(OWNED).short(0).short(0).byte(NO_CUSTOMIZATION).short(0).short(0)
    for item_id in worn:
        price = missing_prices.get(item_id)
        full_price = price or 0
        details.int(item_id).byte(part_state(price)).short(full_price).short(discounted(full_price, OUTFIT_DISCOUNT))
        details.byte(NO_CUSTOMIZATION).short(0).short(0)
    full_price, outfit_price = outfit_prices(parts)
    player.send(details.short(full_price).short(outfit_price))


@handles(Incoming.BUY_OUTFIT, saves_inventory=True)
def on_buy_outfit(player: Player, packet: PacketReader) -> None:
    outfit = player.world.fashion.outfit(packet.short())
    if not outfit or player.is_guest:
        return
    parts = outfit_parts(player, outfit)
    _, outfit_price = outfit_prices(parts)
    if outfit_price and not pay(player, True, 0, outfit_price):
        return
    inventory = player.inventory
    for item_id, colors, _ in parts:
        inventory.clothing[item_id] = colors
    for item_id, colors in parse_look(outfit.look) or []:
        if colors and item_id in inventory.clothing:
            inventory.clothing[item_id] = colors
    wear_look(inventory, outfit.look)
    send_shop(player)
    send_look(player)
    send_message(player, f'<J>You bought the outfit <V>{outfit.name}</V>.')
