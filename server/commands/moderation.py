"""Staff commands: sanctions, player and room lookups."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Callable, Optional, Tuple

from server.accounts.roles import Role
from server.accounts.store import Sanction
from server.commands.player import online_names_with_role
from server.commands.registry import command
from server.commands.room import vote_ban
from server.game.messages import PINK, send_info_window, send_message, send_translated
from server.game.room import DEFAULT_ROOM
from server.net.opcodes import Outgoing
from server.net.protocol import legacy_packet

if TYPE_CHECKING:
    from server.game.player import Player

MODERATION = (Role.MODERATOR, Role.ARBITRE)
SECONDS_PER_HOUR = 3600
DATE_FORMAT = '%d/%m/%Y %H:%M:%S'


def parse_sanction(argument: str, with_hours: bool = True) -> Optional[Tuple[str, Optional[int], str]]:
    if not with_hours:
        name, _, reason = argument.partition(' ')
        return (name, None, reason) if name else None
    words = argument.split(' ', 2)
    if len(words) < 2 or not words[1].isdigit():
        return None
    return words[0], int(words[1]), words[2] if len(words) > 2 else ''


def account_name(player: Player, name: str) -> Optional[str]:
    account = player.world.accounts.get(name)
    return account.name if account else None


def announce(player: Player, target: Optional[Player], key: str, *args: object) -> None:
    """Pink sanction message for the target's room, and the moderator wherever they are."""
    listeners = [member for member in target.room.players if member is not target] if target and target.room else []
    if player not in listeners:
        listeners.append(player)
    for listener in listeners:
        send_translated(listener, key, *args, color=PINK)


def ban(player: Player, name: str, hours: Optional[int], reason: str) -> None:
    name = account_name(player, name)
    if not name:
        return
    target = player.world.find_player(name)
    player.world.accounts.add_sanction(name, 'ban', hours, reason, player.name, offline=target is None)
    if hours is None:
        announce(player, target, 'MessageBanDefSalon', name, reason)
        notice = legacy_packet(Outgoing.LEGACY_BANNED_AT_LOGIN, reason)
    else:
        announce(player, target, 'Message_Ban', name, hours, reason)
        notice = legacy_packet(Outgoing.LEGACY_BANNED, hours * SECONDS_PER_HOUR * 1000, reason)
    if target:
        target.send(notice)
        target.writer.close()


@command('ban')
def ban_command(player: Player, argument: str) -> None:
    if not player.has_role(*MODERATION):
        return vote_ban(player, argument)
    sanction = parse_sanction(argument)
    if sanction:
        ban(player, *sanction)


@command('bandef', roles=MODERATION)
def permanent_ban(player: Player, argument: str) -> None:
    sanction = parse_sanction(argument, with_hours=False)
    if sanction:
        ban(player, *sanction)


@command('unban', roles=MODERATION)
def unban(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if name and player.world.accounts.revoke_sanction(name, 'ban', player.name):
        send_message(player, f'<V>{name}</V> unbanned.')


@command('mute', roles=MODERATION)
def mute(player: Player, argument: str) -> None:
    sanction = parse_sanction(argument)
    name = sanction and account_name(player, sanction[0])
    if not name:
        return
    _, hours, reason = sanction
    target = player.world.find_player(name)
    player.world.accounts.add_sanction(name, 'mute', hours, reason, player.name, offline=target is None)
    if target:
        send_translated(target, 'MuteInfo1', hours, reason, color=PINK)
    announce(player, target, 'MuteInfo2', name, hours, reason)


@command('unmute', roles=MODERATION)
def unmute(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if name and player.world.accounts.revoke_sanction(name, 'mute', player.name):
        target = player.world.find_player(name)
        if target:
            send_translated(target, 'MuteFini', color=PINK)
        send_message(player, f'<V>{name}</V> unmuted.')


@command('kick', roles=MODERATION)
def kick(player: Player, argument: str) -> None:
    target = player.world.find_player(argument)
    if target:
        target.writer.close()
        send_message(player, f'<V>{target.name}</V> kicked.')


@command('casier', roles=MODERATION)
def sanction_history(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if not name:
        return
    history = player.world.accounts.sanctions(name)
    running = [sanction for sanction in history if is_running(sanction)]
    lines = [f"<p align='center'><N>Sanction logs for <V>{name}</V></N></p>"]
    if running:
        lines += ['<N>Currently running sanctions:</N>', *map(sanction_line, running), '<br>']
    lines += [sanction_line(sanction) for sanction in history if not is_running(sanction)]
    if not history:
        lines.append('<N>No sanction.</N>')
    send_info_window(player, 'casier', "<p align='left'>" + '<br>'.join(lines) + '</p>')


def is_running(sanction: Sanction) -> bool:
    return not sanction.revoked and sanction.seconds_left() != 0


def format_time(timestamp: int) -> str:
    return time.strftime(DATE_FORMAT, time.localtime(timestamp))


def sanction_line(sanction: Sanction) -> str:
    duration = 'DEF' if sanction.until is None else f'{(sanction.until - sanction.created) // SECONDS_PER_HOUR}h'
    origin = ' (offline)' if sanction.offline else ''
    dates = format_time(sanction.created) + ('' if sanction.until is None else f' → {format_time(sanction.until)}')
    if sanction.revoked and sanction.revoked_at:
        dates += f'  |  {format_time(sanction.revoked_at)}'
    line = (
        f'- <b><V>{sanction.kind.upper()} {duration}</V></b>{origin} by <N>{sanction.author}</N> : '
        f'<BL>{sanction.reason}</BL>'
    )
    if sanction.revoked:
        cancelled = f'<br>    Cancelled by {sanction.revoked_by}' if sanction.revoked_by else ''
        return f"<G>{strip_tags(line)}{cancelled}<br>    <font size='10'>{dates}</font></G>"
    return f"{line}<br>    <font size='10'><N>{dates}</N></font>"


def strip_tags(text: str) -> str:
    return re.sub(r'</?(?:V|N|BL)>', '', text)


@command('chercher', 'find', roles=MODERATION)
def find(player: Player, argument: str) -> None:
    target = player.world.find_player(argument)
    if target and target.room:
        send_message(player, f'<V>{target.name}</V> : <J>{target.room.name}')


@command('join', roles=MODERATION)
def join(player: Player, argument: str) -> None:
    target = player.world.find_player(argument)
    if target and target.room and target.room is not player.room:
        player.join_room(target.room.name)


@command('ls', roles=MODERATION)
def list_rooms(player: Player, argument: str) -> None:
    rooms = sorted(player.world.rooms.values(), key=lambda room: -len(room.players))
    send_message(player, f'<J>{len(rooms)}</J> rooms, <J>{sum(len(room.players) for room in rooms)}</J> players')
    for room in rooms:
        send_message(player, f'<BL>{room.name}</BL> : {len(room.players)}')


@command('lsroom', roles=MODERATION)
def list_room_players(player: Player, argument: str) -> None:
    room = player.world.rooms.get(argument) if argument else player.room
    if room:
        send_message(player, f'<BL>{room.name}</BL> : ' + ', '.join(member.name for member in room.players))


@command('closeroom', roles=MODERATION)
def close_room(player: Player, argument: str) -> None:
    room = player.world.rooms.get(argument) if argument else player.room
    if room:
        for target in list(room.players):
            target.join_room(DEFAULT_ROOM)


def list_role(role: Role) -> Callable[[Player, str], None]:
    def list_online_members(player: Player, argument: str) -> None:
        names = online_names_with_role(player, role)
        send_message(player, f'<BL>{role.name.lower()}</BL> : ' + (', '.join(names) or '-'))

    return list_online_members


for list_name, listed_role in (
    ('lsmodo', Role.MODERATOR),
    ('lsarb', Role.ARBITRE),
    ('lsmc', Role.MAPCREW),
    ('lsfc', Role.FUNCORP),
    ('lslua', Role.LUATEAM),
    ('lsfs', Role.FASHION_SQUAD),
):
    command(list_name, roles=MODERATION)(list_role(listed_role))
