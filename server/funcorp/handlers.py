"""FunCorp commands and the meep / transformation packets they unlock."""
from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional

from server.accounts.nicknames import name_key
from server.accounts.roles import Role
from server.commands.registry import command
from server.funcorp.effects import link_packet, name_color_packet, size_packet, unlink_packet
from server.game.messages import broadcast_translated, send_message
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader

if TYPE_CHECKING:
    from server.game.player import Player

FUNCORP = (Role.FUNCORP,)
MIN_SIZE, MAX_SIZE = 0.1, 5.0
MEEP_POWER, SHAMAN_MEEP_POWER = 5, 10
HELP = ('<J>FunCorp commands:</J> <BL>/funcorp</BL>, /changesize <names|*> <size|off>, '
        '/colormouse <names|*> <hex|off>, /colornick <names|*> <hex|off>, /changenick <name> <nick|off>, '
        '/linkmice <name> <name>|off, /meep <names|*> [off], /transformation <names|*> [off]')


def targets(player: Player, names: List[str]) -> List[Player]:
    if '*' in names:
        return list(player.room.players)
    wanted = {name_key(name) for name in names}
    found = [p for p in player.room.players if name_key(p.name) in wanted]
    missing = wanted - {name_key(p.name) for p in found}
    if missing:
        send_message(player, '<R>Not in this room: ' + ', '.join(sorted(missing)))
    return found


def ready(player: Player) -> bool:
    if not player.room:
        return False
    if not player.room.funcorp.active:
        send_message(player, '<R>Turn on the FunCorp mode first with /funcorp.')
        return False
    return True


def changes_look(effects) -> bool:
    return bool(effects) and (bool(effects.nickname) or effects.fur_color is not None)


def names_of(players: List[Player]) -> str:
    return ', '.join(f'<V>{p.name}</V>' for p in players)


def parse_color(text: str) -> Optional[int]:
    try:
        color = int(text.lstrip('#'), 16)
    except ValueError:
        return None
    return color if 0 <= color <= 0xFFFFFF else None


@command('funcorp', roles=FUNCORP)
def toggle(player: Player, argument: str) -> None:
    room = player.room
    if not room:
        return
    if argument == 'help':
        return send_message(player, HELP)
    funcorp = room.funcorp
    funcorp.active = not funcorp.active
    if funcorp.active:
        organizers = ', '.join(p.name for p in room.players if p.has_role(*FUNCORP))
        broadcast_translated(room, 'FunCorpActiveAvecMembres', organizers)
        return
    respawn = [p for p in room.players if changes_look(funcorp.get(p))]
    for name, effects in funcorp.effects.items():
        target = next((p for p in room.players if p.name.lower() == name), None)
        if target:
            if effects.size != 1:
                room.broadcast(size_packet(target, 1))
            if effects.link:
                room.broadcast(unlink_packet(target))
            if effects.meep:
                target.send(Packet(Outgoing.MEEP).bool(False))
            if effects.transformation:
                target.send(Packet(Outgoing.TRANSFORMATIONS).bool(False))
            if effects.name_color is not None:
                room.broadcast(name_color_packet(target, 0))
    funcorp.clear()
    for target in respawn:
        room.respawn(target)
    broadcast_translated(room, 'FunCorpDesactive')


@command('changesize', roles=FUNCORP)
def change_size(player: Player, argument: str) -> None:
    words = argument.split()
    if not ready(player) or len(words) < 2:
        return send_message(player, '<R>/changesize <names|*> <size|off>') if player.room else None
    if words[-1] == 'off':
        size = 1.0
    else:
        try:
            size = min(MAX_SIZE, max(MIN_SIZE, float(words[-1])))
        except ValueError:
            return send_message(player, '<R>/changesize <names|*> <size|off>')
    chosen = targets(player, words[:-1])
    for target in chosen:
        player.room.funcorp.of(target).size = size
        player.room.broadcast(size_packet(target, size))
    if chosen:
        send_message(player, f'<J>Size of {names_of(chosen)} set to <BL>{size:g}</BL>.')


def color_command(player: Player, argument: str, usage: str, field: str) -> Optional[List[Player]]:
    words = argument.split()
    if not ready(player):
        return None
    color = None if words[-1:] == ['off'] else parse_color(words[-1]) if len(words) > 1 else None
    if len(words) < 2 or (color is None and words[-1] != 'off'):
        send_message(player, f'<R>{usage}')
        return None
    chosen = targets(player, words[:-1])
    for target in chosen:
        setattr(player.room.funcorp.of(target), field, color)
    return chosen


@command('colormouse', roles=FUNCORP)
def color_mouse(player: Player, argument: str) -> None:
    chosen = color_command(player, argument, '/colormouse <names|*> <hex|off>', 'fur_color')
    if chosen:
        for target in chosen:
            player.room.respawn(target)
        player.room.funcorp.apply()
        send_message(player, f'<J>Fur colour of {names_of(chosen)} changed.')


@command('colornick', roles=FUNCORP)
def color_nick(player: Player, argument: str) -> None:
    chosen = color_command(player, argument, '/colornick <names|*> <hex|off>', 'name_color')
    if chosen:
        for target in chosen:
            color = player.room.funcorp.of(target).name_color
            player.room.broadcast(name_color_packet(target, 0 if color is None else color))
        send_message(player, f'<J>Name colour of {names_of(chosen)} changed.')


@command('changenick', roles=FUNCORP)
def change_nick(player: Player, argument: str) -> None:
    words = argument.split(' ', 1)
    if not ready(player) or len(words) < 2 or not words[1].strip():
        return send_message(player, '<R>/changenick <name> <nick|off>') if player.room else None
    chosen = targets(player, words[:1])
    if chosen:
        nickname = '' if words[1].strip() == 'off' else words[1].strip()
        player.room.funcorp.of(chosen[0]).nickname = nickname
        player.room.respawn(chosen[0])
        player.room.funcorp.apply()
        send_message(player, f'<J>{names_of(chosen)} is now <BL>{nickname or chosen[0].name}</BL>.')


@command('linkmice', roles=FUNCORP)
def link_mice(player: Player, argument: str) -> None:
    words = argument.split()
    if not ready(player) or len(words) != 2:
        return send_message(player, '<R>/linkmice <name> <name> or /linkmice <name> off') if player.room else None
    funcorp = player.room.funcorp
    first = targets(player, words[:1])
    if not first:
        return
    previous = funcorp.of(first[0]).link
    if previous:
        funcorp.effects.get(previous).link = None
    funcorp.of(first[0]).link = None
    player.room.broadcast(unlink_packet(first[0]))
    if words[1] == 'off':
        return send_message(player, f'<J>{names_of(first)} unlinked.')
    second = targets(player, words[1:])
    if not second or second[0] is first[0]:
        return
    for one, other in ((first[0], second[0]), (second[0], first[0])):
        old = funcorp.of(one).link
        if old and old != other.name.lower() and old in funcorp.effects:
            funcorp.effects[old].link = None
        funcorp.of(one).link = other.name.lower()
    player.room.broadcast(unlink_packet(second[0]))
    player.room.broadcast(link_packet(first[0], second[0]))
    send_message(player, f'<J>{names_of(first + second)} linked.')


def toggle_power(player: Player, argument: str, usage: str, field: str, packet_code: tuple, label: str) -> None:
    words = argument.split()
    if not ready(player) or not words:
        return send_message(player, f'<R>{usage}') if player.room else None
    enabled = words[-1] != 'off'
    chosen = targets(player, words if enabled else words[:-1])
    for target in chosen:
        setattr(player.room.funcorp.of(target), field, enabled)
        target.send(Packet(packet_code).bool(enabled))
    if chosen:
        send_message(player, f'<J>{label} {"given to" if enabled else "taken from"} {names_of(chosen)}.')


@command('meep', roles=FUNCORP)
def meep(player: Player, argument: str) -> None:
    toggle_power(player, argument, '/meep <names|*> [off]', 'meep', Outgoing.MEEP, 'Meep')


@command('transformation', roles=FUNCORP)
def transformation(player: Player, argument: str) -> None:
    toggle_power(player, argument, '/transformation <names|*> [off]', 'transformation', Outgoing.TRANSFORMATIONS,
                 'Transformations')


@handles(Incoming.MEEP)
def on_meep(player: Player, packet: PacketReader) -> None:
    effects = player.room and player.room.funcorp.get(player)
    if effects and effects.meep and player.is_playing:
        x, y = packet.varint(), packet.varint()
        power = SHAMAN_MEEP_POWER if player.is_shaman else MEEP_POWER
        player.room.broadcast(Packet(Outgoing.MEEP_EXPLOSION).int(player.id).short(x).short(y).int(power))


@handles(Incoming.TRANSFORM)
def on_transform(player: Player, packet: PacketReader) -> None:
    effects = player.room and player.room.funcorp.get(player)
    if effects and effects.transformation and player.is_playing:
        player.room.broadcast(Packet(Outgoing.TRANSFORM).int(player.id).short(packet.short()))
