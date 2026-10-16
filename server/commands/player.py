"""Chat commands about players: profile, title, gift codes, ping, play time, online staff."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, List

from server.accounts.roles import Role
from server.commands.registry import command
from server.game.messages import send_message, send_translated
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader
from server.net.security import audit
from server.progression.handlers import choose_title, send_profile
from server.shop.catalog import CODE_REWARDS, REWARD_NAMES
from server.shop.gift_codes import normalize

if TYPE_CHECKING:
    from server.game.player import Player

SHOWCASE_CLOTHING = 0
SHOWCASE_SECONDS = 2.5


@command('profil', 'profile', 'perfil', 'profiel')
def profile(player: Player, argument: str) -> None:
    send_profile(player, argument or player.name)


@command('titre', 'title', 'titel', 'titulo')
def title(player: Player, argument: str) -> None:
    if argument.isdigit() and not player.is_guest:
        choose_title(player, int(argument))


def showcase_item(player: Player, item_id: int) -> None:
    if player.room:
        player.room.broadcast(Packet(Outgoing.SHOWCASE_ITEM).int(player.id).byte(SHOWCASE_CLOTHING).int(item_id))


@command('codecadeau')
def redeem_gift_code(player: Player, argument: str) -> None:
    if player.is_guest:
        return send_message(player, '<R>Create an account to use a code.')
    gift_codes = player.world.gift_codes
    code = gift_codes.get(argument)
    if not code or code.redeemed_by:
        audit('gift_code_refused', account=player.name, code=normalize(argument)[:32], used=bool(code))
        return send_message(player, '<R>Invalid code.' if not code else '<R>This code has already been used.')
    clothing = player.inventory.clothing
    new_items = [item_id for item_id in CODE_REWARDS[code.reward] if item_id not in clothing]
    if not new_items:
        return send_message(player, '<R>You already have every item of this code.')
    if not gift_codes.redeem(code.code, player.name):
        return send_message(player, '<R>This code has already been used.')
    for item_id in new_items:
        clothing[item_id] = None
    player.save_inventory()
    loop = asyncio.get_running_loop()
    for position, item_id in enumerate(new_items):
        loop.call_later(position * SHOWCASE_SECONDS, showcase_item, player, item_id)
    audit('gift_code_redeemed', account=player.name, code=code.code, reward=code.reward)
    send_message(player, f'<J>Code accepted! Your {REWARD_NAMES[code.reward]} items are in the shop.')


@command('ping')
def ping(player: Player, argument: str) -> None:
    player.ping_sequence = (player.ping_sequence + 1) % 128
    player.ping_sent_at = time.monotonic()
    player.send(Packet(Outgoing.PING).byte(player.ping_sequence).bool(True))


@handles(Incoming.PING_ECHO)
def on_ping_echo(player: Player, packet: PacketReader) -> None:
    if player.ping_sent_at is not None and packet.byte() == player.ping_sequence:
        milliseconds = round((time.monotonic() - player.ping_sent_at) * 1000)
        player.ping_sent_at = None
        send_message(player, f'<BL>Ping : <V>{milliseconds}</V> ms')


@command('time', 'temps')
def play_time(player: Player, argument: str) -> None:
    if player.is_guest:
        return
    minutes, seconds = divmod(player.playtime + player.session_seconds(), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    send_translated(player, 'TempsDeJeu', days, hours, minutes, seconds)


def online_names_with_role(player: Player, role: Role) -> List[str]:
    return sorted(online.name for online in player.world.players() if role in online.roles)


def list_online_staff(player: Player, role: Role, online_key: str, offline_key: str) -> None:
    names = online_names_with_role(player, role)
    if names:
        send_translated(player, online_key)
        send_message(player, '<BV>' + ', '.join(names))
    else:
        send_translated(player, offline_key)


@command('mod')
def online_moderators(player: Player, argument: str) -> None:
    list_online_staff(player, Role.MODERATOR, 'ModoEnLigne', 'ModoPasEnLigne')


@command('mapcrew')
def online_mapcrew(player: Player, argument: str) -> None:
    list_online_staff(player, Role.MAPCREW, 'MapcrewEnLigne', 'MapcrewPasEnLigne')
