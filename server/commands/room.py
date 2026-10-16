"""Chat commands about the current room: map, shaman, sync, snow, password, ban votes, mode shortcuts."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Callable, Optional

from server.accounts.nicknames import name_key
from server.commands.registry import MODERATORS, STAFF, command
from server.game.gameplay import kill
from server.game.messages import broadcast_translated, send_message, send_translated
from server.game.room import BAN_VOTES, DEFAULT_ROOM
from server.net.opcodes import Outgoing
from server.net.protocol import Packet
from server.tribes.house import has_house_right
from server.tribes.store import Right

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room


def player_in_room(room: Room, name: str) -> Optional[Player]:
    return next((member for member in room.players if name_key(member.name) == name_key(name)), None)


@command('mort', 'kill', 'die')
def die(player: Player, argument: str) -> None:
    if player.room:
        kill(player, player.room, death_type=0)


def loads_house_maps(player: Player) -> bool:
    return has_house_right(player, Right.LOAD_MAP)


@command('np', roles=STAFF, allowed=loads_house_maps)
def next_map(player: Player, argument: str) -> None:
    map_code = argument.lstrip('@')
    if not player.room:
        return
    if not map_code and player.room.is_tribe_house:
        map_code = str(player.room.house_map())
    if not map_code.isdigit():
        return send_message(player, '<R>/np @code')
    player.room.skip_to_map(int(map_code))
    send_message(player, f'<J>Map changed to <BL>@{map_code}</BL>.')


@command('npp', roles=STAFF, allowed=loads_house_maps)
def queue_map(player: Player, argument: str) -> None:
    if not player.room:
        return
    map_code = argument.lstrip('@')
    player.room.queued_map = int(map_code) if map_code.isdigit() else None
    if player.room.queued_map is None:
        broadcast_translated(player.room, 'ProchaineCarteAleatoire')
    else:
        broadcast_translated(player.room, 'ProchaineCarteAvecInfo', f'@{map_code}')


@command('ch', roles=MODERATORS, allowed=loads_house_maps)
def choose_shaman(player: Player, argument: str) -> None:
    room = player.room
    if not (room and argument):
        return
    target = player_in_room(room, argument)
    if not target:
        return send_message(player, f'<R>{argument} is not in this room.')
    if room.next_shaman == target.name:
        room.next_shaman = None
        broadcast_translated(room, 'PasProchaineChamane', target.name)
    else:
        room.next_shaman = target.name
        broadcast_translated(room, 'ProchaineChamane', target.name)


@command('sy', roles=MODERATORS, allowed=loads_house_maps)
def choose_sync(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    room.set_sync(player_in_room(room, argument) or room.players[0])
    send_translated(player, 'NouveauSync')
    send_message(player, '<BV>' + room.sync_player.name)


@command('sy?', roles=MODERATORS, allowed=loads_house_maps)
def show_sync(player: Player, argument: str) -> None:
    if player.room and player.room.sync_player:
        send_translated(player, 'SyncEnCours')
        send_message(player, '<BV>' + player.room.sync_player.name)


@command('neige', roles=MODERATORS, allowed=loads_house_maps)
def snow(player: Player, argument: str) -> None:
    if player.room:
        asyncio.create_task(player.room.snow())
        send_message(player, '<J>Snow for 1 minute.')


@command('pw')
def room_password(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    if room.is_official or not (room.creator == name_key(player.name) or player.has_role(*STAFF)):
        return send_message(player, "<R>You can't set a password on this room.")
    room.password = argument
    send_message(player, '<J>Room password set.' if argument else '<J>Room password removed.')


@command('info')
def map_info(player: Player, argument: str) -> None:
    if player.room:
        send_message(player, f'<V>Tigrounette<N> - <BL>{player.room.map_code}<N> - <V>Vanilla')


def vote_ban(player: Player, argument: str) -> None:
    room = player.room
    target = room and player_in_room(room, argument)
    if not target or target is player or player.is_guest:
        return
    votes_needed = 1 if room.owner_name() == name_key(player.name) else BAN_VOTES
    voters = room.ban_votes.setdefault(name_key(target.name), set())
    voters.add(player.name.lower())
    if len(voters) < votes_needed:
        send_message(player, f'<J>Vote to ban <V>{target.name}</V>: {len(voters)}/{votes_needed}.')
    else:
        room.ban(target.name)
        room.broadcast(
            Packet(Outgoing.MESSAGE).utf(
                f'<font color="#009D9D">[•]</font> <font color="#6C77C1">{target.name} o/</font>'
            )
        )
        target.join_room(DEFAULT_ROOM)


def go_to_mode(mode: str) -> Callable[[Player, str], None]:
    def go(player: Player, argument: str) -> None:
        player.join_room(f'{mode}1')

    go.__name__ = f'go_to_{mode}'
    return go


for mode in ('vanilla', 'survivor', 'racing', 'bootcamp', 'defilante'):
    command(mode)(go_to_mode(mode))
