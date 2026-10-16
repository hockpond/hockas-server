"""Tribe house: access rules, entering it, house invitations (/inv, /invkick) and /music."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional, Tuple

from server.accounts.nicknames import name_key
from server.commands.registry import command
from server.game.messages import send_translated
from server.game.room import DEFAULT_ROOM, TRIBE_HOUSE_PREFIX, VANILLA_MAPS
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader, legacy_packet
from server.tribes.members import find_member, membership
from server.tribes.store import Right, Tribe

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room
    from server.game.world import World


def is_house_map(world: World, code: int) -> bool:
    # official: only maps exported as tribe houses (P22); we have none, so any map the server can play
    return code in VANILLA_MAPS or world.maps.get(code) is not None


def house_name(tribe: Tribe) -> str:
    return TRIBE_HOUSE_PREFIX + tribe.name


def house_tribe(room: Room) -> Optional[Tribe]:
    return room.world.tribes.find(room.short_name[len(TRIBE_HOUSE_PREFIX):]) if room.is_tribe_house else None


def has_house_right(player: Player, right: int) -> bool:
    """Tribe members whose rank has `right`, in their own tribe house."""
    found = membership(player)
    tribe = house_tribe(player.room) if player.room else None
    return bool(found and tribe and found[0].id == tribe.id and found[1].has(right))


def may_enter(player: Player, room_key: str) -> bool:
    if not room_key.startswith(TRIBE_HOUSE_PREFIX):
        return True
    found = membership(player)
    if found and house_name(found[0]).lower() == room_key.lower():
        return True
    tribe = player.world.tribes.find(room_key[len(TRIBE_HOUSE_PREFIX):])
    return bool(tribe and tribe.id in player.world.house_invites.get(name_key(player.name), set()))


@handles(Incoming.ENTER_TRIBE_HOUSE)
def on_enter_tribe_house(player: Player, packet: PacketReader) -> None:
    found = membership(player)
    if found:
        player.join_room(house_name(found[0]))


@handles(Incoming.JOIN_TRIBE_HOUSE_INVITE)
def on_join_tribe_house_invite(player: Player, packet: PacketReader) -> None:
    inviter = player.world.find_player(packet.utf())
    found = membership(inviter) if inviter else None
    if not found or found[0].id not in player.world.house_invites.get(name_key(player.name), set()):
        return
    house = player.world.rooms.get(house_name(found[0]))
    if not house or not house.players:
        return send_translated(player, 'InvTribu_MaisonVide')
    player.join_room(house.name)


def house_guest(player: Player, argument: str) -> Optional[Tuple[Tribe, Player]]:
    """The caller's tribe and the online non-member named in `argument`, for /inv and /invkick."""
    found = membership(player)
    if not found or not found[1].has(Right.LOAD_MAP):
        return None
    target = player.world.find_player(argument)
    if not target or find_member(player.world, found[0], target.name):
        send_translated(player, 'Joueur_Existe_Pas', color='R')
        return None
    return found[0], target


@command('inv')
def invite_to_house(player: Player, argument: str) -> None:
    guest = house_guest(player, argument)
    if not guest:
        return
    house_tribe, target = guest
    house = player.world.rooms.get(house_name(house_tribe))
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
    if target.room and target.room.name == house_name(house_tribe):
        target.join_room(DEFAULT_ROOM)


@command('music', 'musique')
def play_music(player: Player, argument: str) -> None:
    if player.room and has_house_right(player, Right.MUSIC):
        player.room.broadcast(legacy_packet(Outgoing.LEGACY_MUSIC, *([argument] if argument else [])))
