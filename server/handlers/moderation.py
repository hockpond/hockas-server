"""Staff commands: sanctions, player and room lookups."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Optional, Tuple

from handlers.commands import command, vote_ban
from handlers.login import DEFAULT_ROOM
from messages import send_message, send_translated
from opcodes import Outgoing
from protocol import Packet, legacy_packet
from roles import Role

if TYPE_CHECKING:
    from player import Player

MODERATION = (Role.MODERATOR, Role.ARBITRE)


def parse_sanction(argument: str, with_hours: bool = True) -> Optional[Tuple[str, Optional[int], str]]:
    words = argument.split(' ', 2 if with_hours else 1)
    if with_hours:
        if len(words) < 2 or not words[1].isdigit():
            return None
        return words[0], int(words[1]), words[2] if len(words) > 2 else ''
    return (words[0], None, words[1] if len(words) > 1 else '') if words[0] else None


def account_name(player: Player, name: str) -> Optional[str]:
    account = player.world.accounts.get(name)
    return account.name if account else None


def translated_to_room(player: Player, key: str, *args: object) -> None:
    if player.room:
        packet = Packet(Outgoing.TRANSLATED_MESSAGE).bool(False).utf('$' + key).byte(len(args))
        for arg in args:
            packet.utf(str(arg))
        player.room.broadcast(packet)


def ban(player: Player, name: str, hours: Optional[int], reason: str) -> None:
    name = account_name(player, name)
    if not name:
        return
    player.world.accounts.add_sanction(name, 'ban', hours, reason, player.name)
    target = player.world.find_player(name)
    if target:
        if hours is None:
            translated_to_room(target, 'MessageBanDefSalon', name, reason)
            target.send(legacy_packet(Outgoing.LEGACY_BANNED_AT_LOGIN, reason))
        else:
            translated_to_room(target, 'Message_Ban', name, hours, reason)
            target.send(legacy_packet(Outgoing.LEGACY_BANNED, hours * 3600 * 1000, reason))
        target.writer.close()
    send_message(player, f'<V>{name}</V> banned ({"permanently" if hours is None else f"{hours}h"}).')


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
    if name and player.world.accounts.revoke_sanction(name, 'ban'):
        send_message(player, f'<V>{name}</V> unbanned.')


@command('mute', roles=MODERATION)
def mute(player: Player, argument: str) -> None:
    sanction = parse_sanction(argument)
    name = sanction and account_name(player, sanction[0])
    if not name:
        return
    _, hours, reason = sanction
    player.world.accounts.add_sanction(name, 'mute', hours, reason, player.name)
    target = player.world.find_player(name)
    if target:
        send_translated(target, 'MuteInfo1', hours, reason)
        translated_to_room(target, 'MuteInfo2', name, hours, reason)
    else:
        send_translated(player, 'MuteInfo2', name, hours, reason)


@command('unmute', roles=MODERATION)
def unmute(player: Player, argument: str) -> None:
    name = account_name(player, argument)
    if name and player.world.accounts.revoke_sanction(name, 'mute'):
        target = player.world.find_player(name)
        if target:
            send_translated(target, 'MuteFini')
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
    send_message(player, f'<V>{name}</V> : {len(history)}')
    for sanction in history:
        when = time.strftime('%Y-%m-%d %H:%M', time.localtime(sanction.created))
        duration = 'def' if sanction.until is None else f'{(sanction.until - sanction.created) // 3600}h'
        state = ' <R>(revoked)</R>' if sanction.revoked else ''
        send_message(player, f'<BL>{when}</BL> {sanction.kind} {duration} - {sanction.reason} '
                             f'(<V>{sanction.author}</V>){state}')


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
        send_message(player, f'<BL>{room.name}</BL> : ' + ', '.join(p.name for p in room.players))


@command('closeroom', roles=MODERATION)
def close_room(player: Player, argument: str) -> None:
    room = player.world.rooms.get(argument) if argument else player.room
    if room:
        for target in list(room.players):
            target.join_room(DEFAULT_ROOM)


def list_role(role: Role):
    def show(player: Player, argument: str) -> None:
        names = sorted(p.name for p in player.world.players() if role in p.roles)
        send_message(player, f'<BL>{role.name.lower()}</BL> : ' + (', '.join(names) or '-'))
    return show


for list_name, listed_role in (('lsmodo', Role.MODERATOR), ('lsarb', Role.ARBITRE), ('lsmc', Role.MAPCREW),
                               ('lsfc', Role.FUNCORP), ('lslua', Role.LUATEAM), ('lsfs', Role.FASHION_SQUAD)):
    command(list_name, roles=MODERATION)(list_role(listed_role))
