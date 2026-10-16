"""Inventory bag (31,1-4), what each consumable does when used, letters (28,15), paintbrushes (100,40) and trades
(31,5-9)."""

from __future__ import annotations

import itertools
import random
import time
from typing import TYPE_CHECKING, Dict, Optional, Set, Tuple

from server.consumables.items import (
    CAMPFIRE,
    CAMPFIRE_OBJECT,
    CATALOG,
    CHEESE_COIN,
    CHEESE_COUNTER,
    CHEST_FALLBACK_TICKETS,
    COSTUME_SECONDS,
    EFFECTS,
    EMOTES,
    FISH,
    FRAISE_COIN,
    GOLDEN_TICKET,
    HOT_AIR_BALLOON,
    LETTERS,
    PET_SECONDS,
    PLAYTIME_COUNTER,
    PRESENT,
    SEASHELL,
    THROWN_OBJECTS,
    TOMBSTONE,
    give,
    notify_received,
    pet_packet,
    save_timed,
    send_inventory,
    set_equipped,
    set_quantity,
)
from server.consumables.trade import change_offer, decline_trade, request_trade, set_ready
from server.game.gameplay import kill
from server.game.messages import send_translated
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.progression.rewards import account_titles, announce_badge, announce_titles
from server.progression.rules import stat_badges
from server.shop.catalog import clothing_id

if TYPE_CHECKING:
    from server.game.player import Player

THROW_OFFSET_X = 28
THROW_SPEED_X, THROW_SPEED_Y = 10, -3
PAINT_INK = 2000
PAINT_START, PAINT_SEGMENT, PAINT_CLEAR, SHOW_CHEESE, SHOW_PLAYTIME = 1, 2, 3, 4, 5
SEGMENT_COORDINATES = 4
SELFIE_EMOTE = 12
PRESENT_REWARDS = ((CHEESE_COIN, 1, 2), (GOLDEN_TICKET, 1, 1), (SEASHELL, 1, 6))
USABLE_OUTSIDE_PLAY = ('coin', 'chest', 'wallpaper')
_object_ids = itertools.count(10_000_000)

ChestReward = Tuple[str, int]


@handles(Incoming.OPEN_INVENTORY)
def on_open_inventory(player: Player, packet: PacketReader) -> None:
    send_inventory(player)


@handles(Incoming.EQUIP_CONSUMABLE)
def on_equip(player: Player, packet: PacketReader) -> None:
    set_equipped(player, packet.short(), packet.bool())


@handles(Incoming.USE_CONSUMABLE)
def on_use(player: Player, packet: PacketReader) -> None:
    item_id = packet.short()
    item = CATALOG.get(item_id)
    if not item or not item.usable or not player.consumables.get(item_id) or not player.room or player.trade:
        return
    if item.kind not in USABLE_OUTSIDE_PLAY and not player.is_playing:
        return
    use_item = USES.get(item.kind)
    if use_item and use_item(player, item_id) is not False:
        set_quantity(player, item_id, player.consumables.get(item_id, 0) - 1)


def give_and_notify(player: Player, item_id: int, amount: int) -> None:
    give(player, item_id, amount)
    notify_received(player, item_id, amount)


def use_coin(player: Player, item_id: int) -> bool:
    if item_id == CHEESE_COIN:
        player.inventory.cheese += 1
    elif item_id == FRAISE_COIN:
        player.inventory.strawberries += 1
    else:
        return False
    player.save_inventory()
    player.send(Packet(Outgoing.CURRENCY_RECEIVED).byte(int(item_id == FRAISE_COIN)).int(1))
    return True


def use_effect(player: Player, item_id: int) -> None:
    player.room.broadcast(Packet(Outgoing.CONSUMABLE_USED).int(player.id).short(item_id))


def spawn(
    player: Player, object_type: int, x: int, y: int, speed_x: int = 0, speed_y: int = 0, collidable: bool = True
) -> None:
    player.room.broadcast(
        Packet(Outgoing.SHAMAN_SUMMON)
        .int(next(_object_ids))
        .varint(object_type)
        .varint(x)
        .varint(y)
        .varint(0)
        .varint(speed_x * 100)
        .varint(speed_y * 100)
        .bool(False)
        .byte(int(collidable))
        .byte(0)
    )


def throw(player: Player, item_id: int) -> None:
    object_type, collidable = THROWN_OBJECTS[item_id]
    direction = 1 if player.facing_right else -1
    in_front_x = player.x + direction * THROW_OFFSET_X
    if item_id == TOMBSTONE:
        spawn(player, object_type, player.x, player.y, collidable=collidable)
        kill(player, player.room, 0)
    elif item_id == FISH:
        spawn(player, object_type, in_front_x, player.y, collidable=collidable)
    else:
        spawn(player, object_type, in_front_x, player.y, direction * THROW_SPEED_X, THROW_SPEED_Y, collidable)


def emote(player: Player, emote_id: int) -> None:
    player.room.broadcast(Packet(Outgoing.PLAYER_EMOTE).int(player.id).byte(emote_id).bool(False))


def use_costume(player: Player, item_id: int) -> None:
    player.timed['costume'] = [CATALOG[item_id].data['fur'], int(time.time()) + COSTUME_SECONDS]
    save_timed(player)
    player.room.respawn(player)


def use_pet(player: Player, item_id: int) -> None:
    player.timed['pet'] = [CATALOG[item_id].data['pet'], int(time.time()) + PET_SECONDS]
    save_timed(player)
    player.room.broadcast(pet_packet(player))


def use_paintbrush(player: Player, item_id: int) -> None:
    player.paint_color = CATALOG[item_id].data['color']
    player.send(Packet(Outgoing.PAINT).byte(PAINT_START).short(PAINT_INK).int(player.paint_color))


def use_wallpaper(player: Player, item_id: int) -> bool:
    player.send(Packet(Outgoing.WALLPAPER).utf(CATALOG[item_id].data['wallpaper']))
    return False


def use_selfie(player: Player, item_id: int) -> None:
    emote(player, SELFIE_EMOTE)


def owned_badges(player: Player) -> Set[int]:
    account = player.world.accounts.get(player.name)
    stats = account.stats if account else {}
    rewards = account.rewards.get('badges', []) if account else []
    fur_badges = player.inventory.badges(player.world.catalog.fur_badges)
    return set(fur_badges) | set(stat_badges(stats)) | set(rewards)


def chest_reward_pool(player: Player, chest_id: int) -> Set[ChestReward]:
    reward_lists = [CATALOG[chest_id].data.get('rewards', {})]
    if not any(reward_lists[0].values()):
        reward_lists = [item.data['rewards'] for item in CATALOG.values() if item.data.get('rewards')]
    titles = account_titles(player.world.accounts.get(player.name), player.roles)
    badges = owned_badges(player)
    pool = set()
    for rewards in reward_lists:
        pool |= {('title', title) for title in rewards['titles'] if title not in titles}
        pool |= {('badge', badge) for badge in rewards['badges'] if badge not in badges}
        reward_clothing = (clothing_id(category, index) for category, index in rewards['clothing'])
        pool |= {('clothing', item_id) for item_id in reward_clothing if item_id not in player.inventory.clothing}
    return pool


def use_chest(player: Player, item_id: int) -> bool:
    if player.is_guest:
        return False
    pool = chest_reward_pool(player, item_id)
    if not pool:
        give_and_notify(player, GOLDEN_TICKET, CHEST_FALLBACK_TICKETS)
        return True
    kind, value = random.choice(sorted(pool))
    if kind == 'clothing':
        player.inventory.clothing[value] = None
        player.save_inventory()
        player.room.broadcast(Packet(Outgoing.SHOWCASE_ITEM).int(player.id).byte(0).int(value))
        return True
    player.world.accounts.add_reward(player.name, kind + 's', value)
    if kind == 'title':
        announce_titles(player, {}, {value: 1})
    else:
        announce_badge(player, value)
    return True


def show_badge_balloon(player: Player) -> bool:
    badges = sorted(owned_badges(player))
    if not badges:
        return False
    player.room.broadcast(Packet(Outgoing.BADGE_BALLOON).int(player.id).short(random.choice(badges)))
    return True


def show_playtime(player: Player) -> None:
    hours = (player.playtime + player.session_seconds()) // 3600
    player.room.broadcast(Packet(Outgoing.PAINT).byte(SHOW_PLAYTIME).int(player.id).short(hours // 24).byte(hours % 24))


def open_present(player: Player) -> None:
    reward, low, high = random.choice(PRESENT_REWARDS)
    give_and_notify(player, reward, random.randint(low, high))


def use_misc(player: Player, item_id: int) -> bool:
    if item_id in EFFECTS:
        use_effect(player, item_id)
    elif item_id in EMOTES:
        emote(player, EMOTES[item_id])
    elif item_id == CAMPFIRE:
        spawn(player, CAMPFIRE_OBJECT, player.x, player.y)
    elif item_id == HOT_AIR_BALLOON:
        return show_badge_balloon(player)
    elif item_id == CHEESE_COUNTER:
        player.room.broadcast(Packet(Outgoing.PAINT).byte(SHOW_CHEESE).int(player.id).int(player.inventory.cheese))
    elif item_id == PLAYTIME_COUNTER:
        show_playtime(player)
    elif item_id == PRESENT:
        open_present(player)
    return True


USES = {
    'coin': use_coin,
    'firework': use_effect,
    'tag': use_effect,
    'throwable': throw,
    'costume': use_costume,
    'pet': use_pet,
    'paintbrush': use_paintbrush,
    'wallpaper': use_wallpaper,
    'selfie': use_selfie,
    'chest': use_chest,
    'misc': use_misc,
}


@handles(Incoming.PAINT)
def on_paint(player: Player, packet: PacketReader) -> None:
    action, room = packet.byte(), player.room
    if not room or player.paint_color is None:
        return
    if action == PAINT_SEGMENT:
        segment = Packet(Outgoing.PAINT).byte(PAINT_SEGMENT).int(player.id).int(player.paint_color)
        for _ in range(SEGMENT_COORDINATES):
            segment.int(packet.int())
        room.broadcast(segment, except_player=player)
    elif action == PAINT_CLEAR and packet.utf().lower() in (player.name.lower(), player.display_name.lower()):
        room.broadcast(Packet(Outgoing.PAINT).byte(PAINT_CLEAR).utf(player.display_name))


def read_gifts(packet: PacketReader) -> Dict[int, int]:
    gifts: Dict[int, int] = {}
    for _ in range(packet.byte()):
        item_id, amount = packet.int(), packet.short()
        if amount > 0:
            gifts[item_id] = gifts.get(item_id, 0) + amount
    return gifts


def can_send_gifts(player: Player, letter_id: int, gifts: Dict[int, int]) -> bool:
    owned = dict(player.consumables)
    owned[letter_id] -= 1
    return all(
        item_id in CATALOG and CATALOG[item_id].tradable and owned.get(item_id, 0) >= amount
        for item_id, amount in gifts.items()
    )


def owned_letter_id(player: Player, paper: int) -> Optional[int]:
    if not 0 <= paper < len(LETTERS) or player.is_guest or not player.consumables.get(LETTERS[paper]):
        return None
    return LETTERS[paper]


@handles(Incoming.SEND_LETTER)
def on_send_letter(player: Player, packet: PacketReader) -> None:
    name, paper = packet.utf(), packet.byte()
    gifts = read_gifts(packet)
    strokes = packet.rest()
    letter_id = owned_letter_id(player, paper)
    if letter_id is None:
        return
    target = player.world.find_player(name)
    if not target or target.is_guest or target is player:
        return send_translated(player, 'erreur.tribulle2.joueurNonConnecte', name)
    if not can_send_gifts(player, letter_id, gifts):
        return
    set_quantity(player, letter_id, player.consumables[letter_id] - 1)
    letter = Packet(Outgoing.LETTER).utf(player.display_name).utf(player.look_string()).byte(paper).byte(len(gifts))
    for item_id, amount in gifts.items():
        set_quantity(player, item_id, player.consumables[item_id] - amount)
        give(target, item_id, amount)
        letter.int(item_id).short(amount)
    target.send(letter.raw(strokes))


@handles(Incoming.TRADE_REQUEST)
def on_trade_request(player: Player, packet: PacketReader) -> None:
    request_trade(player, packet.utf())


@handles(Incoming.TRADE_DECLINE)
def on_trade_decline(player: Player, packet: PacketReader) -> None:
    decline_trade(player, packet.utf(), packet.bool())


@handles(Incoming.TRADE_CHANGE_ITEM)
def on_trade_change_item(player: Player, packet: PacketReader) -> None:
    change_offer(player, packet.short(), packet.bool(), packet.bool())


@handles(Incoming.TRADE_READY)
def on_trade_ready(player: Player, packet: PacketReader) -> None:
    set_ready(player, packet.bool())
