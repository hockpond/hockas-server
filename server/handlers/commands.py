"""Chat commands."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, Tuple

from dispatch import handles
from handlers.gameplay import kill
from handlers.progression import choose_title, send_profile
from messages import send_message, send_translated
from opcodes import Incoming
from protocol import PacketReader
from roles import Role

if TYPE_CHECKING:
    from player import Player


@dataclass(frozen=True)
class Command:
    action: Callable[[Player, str], None]
    roles: Tuple[Role, ...] = ()


COMMANDS: Dict[str, Command] = {}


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
    if map_code.isdigit() and player.room:
        player.room.skip_to_map(int(map_code))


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
