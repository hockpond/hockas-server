"""Chat commands."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, Tuple

from dispatch import handles
from handlers.gameplay import kill
from handlers.login import DEFAULT_ROOM
from handlers.progression import choose_title, send_profile
from messages import send_message, send_translated
from opcodes import Incoming, Outgoing
from protocol import Packet, PacketReader
from roles import Role
from room import BAN_VOTES

if TYPE_CHECKING:
    from player import Player


@dataclass(frozen=True)
class Command:
    action: Callable[[Player, str], None]
    roles: Tuple[Role, ...] = ()


COMMANDS: Dict[str, Command] = {}
STAFF = (Role.MAPCREW, Role.MODERATOR)


def can_control_room(player: Player) -> bool:
    return player.room.owner_name() == player.name.lower() or player.has_role(*STAFF)


def command(*names: str, roles: Tuple[Role, ...] = ()):
    def register(action: Callable[[Player, str], None]) -> Callable[[Player, str], None]:
        for name in names:
            if name in COMMANDS:
                raise ValueError(f'/{name} is already registered')
            COMMANDS[name] = Command(action, roles)
        return action
    return register


@command('mort', 'kill', 'die')
def die(player: Player, argument: str) -> None:
    if player.room:
        kill(player, player.room, death_type=0)


@command('np')
def next_map(player: Player, argument: str) -> None:
    map_code = argument.lstrip('@')
    if map_code.isdigit() and player.room and can_control_room(player):
        player.room.skip_to_map(int(map_code))


@command('npp')
def queue_map(player: Player, argument: str) -> None:
    if not (player.room and can_control_room(player)):
        return
    map_code = argument.lstrip('@')
    player.room.queued_map = int(map_code) if map_code.isdigit() else None


@command('ch')
def choose_shaman(player: Player, argument: str) -> None:
    if player.room and argument and can_control_room(player):
        player.room.next_shaman = argument


@command('sy')
def choose_sync(player: Player, argument: str) -> None:
    room = player.room
    if not (room and can_control_room(player)):
        return
    target = next((p for p in room.players if p.name.lower() == argument.lower()), None)
    room.set_sync(target or room.players[0])
    send_translated(player, 'NouveauSync')
    send_message(player, '<BV>' + room.sync_player.name)


@command('sy?')
def show_sync(player: Player, argument: str) -> None:
    if player.room and player.room.sync_player:
        send_translated(player, 'SyncEnCours')
        send_message(player, '<BV>' + player.room.sync_player.name)


@command('neige')
def snow(player: Player, argument: str) -> None:
    if player.room and can_control_room(player):
        asyncio.create_task(player.room.snow())


@command('pw')
def room_password(player: Player, argument: str) -> None:
    room = player.room
    if room and not room.is_official and (room.creator == player.name.lower() or player.has_role(*STAFF)):
        room.password = argument


@command('info')
def map_info(player: Player, argument: str) -> None:
    if player.room:
        send_message(player, f'<V>Tigrounette<N> - <BL>{player.room.map_code}<N> - <V>Vanilla')


@command('ban')
def vote_ban(player: Player, argument: str) -> None:
    room = player.room
    target = room and next((p for p in room.players if p.name.lower() == argument.lower()), None)
    if not target or target is player or player.is_guest:
        return
    if room.owner_name() == player.name.lower():
        votes_needed = 1
    else:
        votes_needed = BAN_VOTES
    voters = room.ban_votes.setdefault(target.name.lower(), set())
    voters.add(player.name.lower())
    if len(voters) >= votes_needed:
        room.ban(target.name)
        room.broadcast(Packet(Outgoing.MESSAGE).utf(
            f'<font color="#009D9D">[•]</font> <font color="#6C77C1">{target.name} o/</font>'))
        target.join_room(DEFAULT_ROOM)


def go_to_mode(mode: str) -> Callable[[Player, str], None]:
    def go(player: Player, argument: str) -> None:
        player.join_room(f'{mode}1')
    go.__name__ = f'go_to_{mode}'
    return go


for mode in ('vanilla', 'survivor', 'racing', 'bootcamp', 'defilante'):
    command(mode)(go_to_mode(mode))


@command('profil', 'profile', 'perfil', 'profiel')
def profile(player: Player, argument: str) -> None:
    send_profile(player, argument or player.name)


@command('titre', 'title', 'titel', 'titulo')
def title(player: Player, argument: str) -> None:
    if argument.isdigit() and not player.is_guest:
        choose_title(player, int(argument))


@command('time', 'temps')
def play_time(player: Player, argument: str) -> None:
    if player.is_guest:
        return
    minutes, seconds = divmod(player.playtime + player.session_seconds(), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    send_translated(player, 'TempsDeJeu', days, hours, minutes, seconds)


def list_online_staff(player: Player, role: Role, online_key: str, offline_key: str) -> None:
    names = sorted(p.name for p in player.world.players() if role in p.roles)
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


@handles(Incoming.COMMAND)
def on_command(player: Player, packet: PacketReader) -> None:
    name, _, argument = packet.utf().strip().lstrip('/').partition(' ')
    entry = COMMANDS.get(name.lower())
    if entry and (not entry.roles or player.has_role(*entry.roles)):
        entry.action(player, argument.strip())
