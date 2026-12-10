"""Chat commands (/name argument): registration, permissions, completion and dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple

from server.accounts.roles import Role
from server.game.messages import send_message
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader

if TYPE_CHECKING:
    from server.game.player import Player


@dataclass(frozen=True)
class Command:
    action: Callable[[Player, str], None]
    roles: Tuple[Role, ...] = ()
    allowed: Optional[Callable[[Player], bool]] = None  # who may use it besides `roles`


COMMANDS: Dict[str, Command] = {}
CLIENT_COMMANDS = (
    'help',
    'code',
    'room',
    'salonauto',
    'roominfo',
    'version',
    'clavier',
    'fullscreen',
    'menu',
    'music',
    'nosouris',
    'w',
    'c',
    't',
    'tc',
    'silence',
    'silence*',
    'clear',
    'ignore',
    'chat',
    'friend',
    'who',
    'font',
    'fontsize',
)
MAX_LISTED_COMPLETIONS = 40
STAFF = (Role.MAPCREW, Role.MODERATOR)
MODERATORS = (Role.MODERATOR,)


def command(*names: str, roles: Tuple[Role, ...] = (), allowed: Optional[Callable[[Player], bool]] = None):
    def register(action: Callable[[Player, str], None]) -> Callable[[Player, str], None]:
        for name in names:
            if name in COMMANDS:
                raise ValueError(f'/{name} is already registered')
            COMMANDS[name] = Command(action, roles, allowed)
        return action

    return register


def can_use(player: Player, entry: Command) -> bool:
    return not entry.roles or player.has_role(*entry.roles) or bool(entry.allowed and entry.allowed(player))


def available_commands(player: Player) -> List[str]:
    return sorted({name for name, entry in COMMANDS.items() if can_use(player, entry)} | set(CLIENT_COMMANDS))


@handles(Incoming.COMPLETE_COMMAND)
def on_complete_command(player: Player, packet: PacketReader) -> None:
    prefix = packet.utf().strip().lstrip('/').lower()
    matches = [name for name in available_commands(player) if name.startswith(prefix)]
    if len(matches) == 1:
        player.send(Packet(Outgoing.COMPLETED_COMMAND).utf(matches[0]))
    elif matches:
        shown = '  '.join('/' + name for name in matches[:MAX_LISTED_COMPLETIONS])
        send_message(player, '<BL>' + shown + ('  ...' if len(matches) > MAX_LISTED_COMPLETIONS else ''))


@handles(Incoming.COMMAND)
def on_command(player: Player, packet: PacketReader) -> None:
    name, _, argument = packet.utf().strip().lstrip('/').partition(' ')
    entry = COMMANDS.get(name.lower())
    if entry and can_use(player, entry):
        entry.action(player, argument.strip())
