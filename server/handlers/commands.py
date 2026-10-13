"""Chat commands (`/room`, `/mort`, `/np`, `/profil`, `/titre`)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Dict

from dispatch import handles
from handlers.gameplay import MAX_ROOM_NAME, kill
from handlers.progression import choose_title, send_profile
from opcodes import Incoming
from protocol import PacketReader

if TYPE_CHECKING:
    from player import Player


def change_room(player: Player, argument: str) -> None:
    if argument:
        player.join_room(argument[:MAX_ROOM_NAME])


def die(player: Player, argument: str) -> None:
    if player.room:
        kill(player, player.room, death_type=0)


def next_map(player: Player, argument: str) -> None:
    map_code = argument.lstrip('@')
    if map_code.isdigit() and player.room:
        player.room.skip_to_map(int(map_code))


def profile(player: Player, argument: str) -> None:
    send_profile(player, argument or player.name)


def title(player: Player, argument: str) -> None:
    if argument.isdigit() and not player.is_guest:
        choose_title(player, int(argument))


COMMANDS: Dict[str, Callable[[Player, str], None]] = {
    'room': change_room, 'salon': change_room,
    'mort': die, 'kill': die, 'die': die,
    'np': next_map,
    'profil': profile,
    'titre': title,
}


@handles(Incoming.COMMAND)
def on_command(player: Player, packet: PacketReader) -> None:
    command, _, argument = packet.utf().strip().lstrip('/').partition(' ')
    action = COMMANDS.get(command.lower())
    if action:
        action(player, argument.strip())
