"""Tribe house: entering it, house invitations (/inv, /invkick) and /music."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional, Tuple

import tribe
import tribes
from dispatch import handles
from handlers.commands import command
from handlers.login import DEFAULT_ROOM
from messages import send_translated
from nicknames import name_key
from opcodes import Incoming, Outgoing
from protocol import Packet, PacketReader, legacy_packet
from tribes import Tribe

if TYPE_CHECKING:
    from player import Player


@handles(Incoming.ENTER_TRIBE_HOUSE)
def on_enter_tribe_house(player: Player, packet: PacketReader) -> None:
    found = tribe.membership(player)
    if found:
        player.join_room(tribe.house_name(found[0]))


@handles(Incoming.JOIN_TRIBE_HOUSE_INVITE)
def on_join_tribe_house_invite(player: Player, packet: PacketReader) -> None:
    inviter = player.world.find_player(packet.utf())
    found = tribe.membership(inviter) if inviter else None
    if not found or found[0].id not in player.world.house_invites.get(name_key(player.name), set()):
        return
    house = player.world.rooms.get(tribe.house_name(found[0]))
    if not house or not house.players:
        return send_translated(player, 'InvTribu_MaisonVide')
    player.join_room(house.name)


def house_guest(player: Player, argument: str) -> Optional[Tuple[Tribe, Player]]:
    """The caller's tribe and the online non-member named in `argument`, for /inv and /invkick."""
    found = tribe.membership(player)
    if not found or not found[1].has(tribes.LOAD_MAP):
        return None
    target = player.world.find_player(argument)
    if not target or tribe.find_member(player.world, found[0], target.name):
        send_translated(player, 'Joueur_Existe_Pas', color='R')
        return None
    return found[0], target


@command('inv')
def invite_to_house(player: Player, argument: str) -> None:
    guest = house_guest(player, argument)
    if not guest:
        return
    house_tribe, target = guest
    house = player.world.rooms.get(tribe.house_name(house_tribe))
    if not house or not house.players:
        return send_translated(player, 'InvTribu_MaisonVide', color='R')
    player.world.house_invites.setdefault(name_key(target.name), set()).add(house_tribe.id)
    target.send(Packet(Outgoing.TRIBE_HOUSE_INVITE).utf(player.name).utf(house_tribe.name))
    send_translated(player, 'InvTribu_InvitationEnvoyee', target.name)


@command('invkick')
def kick_from_house(player: Player, argument: str) -> None:
    guest = house_guest(player, argument)
    if not guest:
        return
    house_tribe, target = guest
    player.world.house_invites.get(name_key(target.name), set()).discard(house_tribe.id)
    send_translated(player, 'InvTribu_AnnulationEnvoyee', target.name)
    send_translated(target, 'InvTribu_AnnulationRecue', player.name)
    if target.room and target.room.name == tribe.house_name(house_tribe):
        target.join_room(DEFAULT_ROOM)


@command('music', 'musique')
def play_music(player: Player, argument: str) -> None:
    if player.room and tribe.has_house_right(player, tribes.MUSIC):
        player.room.broadcast(legacy_packet(Outgoing.LEGACY_MUSIC, *([argument] if argument else [])))
