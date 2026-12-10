"""Tribulle 2 (60,3) private chat: whispers, silence mode and chat channels."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Dict, List

from server.net.opcodes import Tribulle
from server.social.friends import FRIENDS, IGNORES
from server.social.tribulle import MAX_MESSAGE, community, is_muted, is_registered, names, result, tribulle

if TYPE_CHECKING:
    from server.game.player import Player

SILENCE_OFF, SILENCE_FRIENDS, SILENCE_EVERYONE = 1, 2, 3
CHANNEL_NAME = re.compile(r'[A-Za-z0-9_\- ]{1,30}')


class Channels:
    def __init__(self):
        self.members: Dict[str, List[Player]] = {}

    def of(self, name: str) -> List[Player]:
        return self.members.get(name.lower(), [])

    def join(self, name: str, player: Player) -> None:
        members = self.members.setdefault(name.lower(), [])
        if player not in members:
            members.append(player)

    def leave(self, name: str, player: Player) -> bool:
        members = self.members.get(name.lower(), [])
        if player not in members:
            return False
        members.remove(player)
        if not members:
            del self.members[name.lower()]
        return True

    def joined_by(self, player: Player) -> List[str]:
        return [name for name, members in self.members.items() if player in members]


def whisper_result(player: Player, sequence: int, outcome: int = Tribulle.SUCCESS, info: str = '') -> None:
    player.send(tribulle(Tribulle.WHISPER_RESULT).int(sequence).byte(outcome).utf(info))


def whisper(player: Player, sequence: int, name: str, message: str) -> None:
    accounts = player.world.accounts
    message = message.strip()
    target = player.world.find_player(name)
    if is_muted(player):
        return whisper_result(player, sequence, Tribulle.MUTED)
    if not target or not message:
        return whisper_result(player, sequence, Tribulle.UNKNOWN_PLAYER)
    if len(message) > MAX_MESSAGE:
        return whisper_result(player, sequence, Tribulle.TOO_LONG)
    if is_registered(player) and accounts.has_contact(IGNORES, player.name, target.name):
        return whisper_result(player, sequence, Tribulle.BLACKLISTED)
    target_has_me = is_registered(target) and accounts.has_contact(FRIENDS, target.name, player.name)
    silenced = target.silence == SILENCE_EVERYONE or (target.silence == SILENCE_FRIENDS and not target_has_me)
    if silenced and not player.roles:
        return whisper_result(player, sequence, Tribulle.SILENCED, target.silence_reason)
    whisper_result(player, sequence)
    packet = tribulle(Tribulle.WHISPER).utf(player.name).int(community(player)).utf(target.name).utf(message)
    player.send(packet)
    if target is not player and not (is_registered(target) and accounts.has_contact(IGNORES, target.name, player.name)):
        target.send(packet)


def set_silence(player: Player, sequence: int, mode: int, reason: str) -> None:
    player.silence = mode if mode in (SILENCE_FRIENDS, SILENCE_EVERYONE) else SILENCE_OFF
    player.silence_reason = reason.strip()[:MAX_MESSAGE] if player.silence != SILENCE_OFF else ''
    result(player, Tribulle.SILENCE_RESULT, sequence)


def join_channel(player: Player, sequence: int, name: str, permanent: int) -> None:
    if not CHANNEL_NAME.fullmatch(name) or not is_registered(player):
        return result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence, Tribulle.INVALID_NAME)
    player.world.channels.join(name, player)
    result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence)
    player.send(tribulle(Tribulle.CHANNEL_JOINED).utf(name))


def leave_channel(player: Player, sequence: int, name: str) -> None:
    player.world.channels.leave(name, player)
    result(player, Tribulle.LEAVE_CHANNEL_RESULT, sequence)
    player.send(tribulle(Tribulle.CHANNEL_LEFT).utf(name))


def channel_message(player: Player, sequence: int, name: str, message: str) -> None:
    code = Tribulle.CHANNEL_MESSAGE_RESULT
    members = player.world.channels.of(name)
    if player not in members:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    if is_muted(player):
        return result(player, code, sequence, Tribulle.MUTED)
    message = message.strip()
    if len(message) > MAX_MESSAGE:
        return result(player, code, sequence, Tribulle.TOO_LONG)
    result(player, code, sequence)
    if not message:
        return
    packet = tribulle(Tribulle.CHANNEL_MESSAGE).utf(player.name).int(community(player)).utf(name).utf(message)
    for member in members:
        member.send(packet)


def channel_members(player: Player, sequence: int, name: str) -> None:
    members = player.world.channels.of(name)
    packet = tribulle(Tribulle.CHANNEL_MEMBERS_RESULT).int(sequence).byte(Tribulle.SUCCESS)
    player.send(names(packet, [member.name for member in members]))


REQUESTS = {
    Tribulle.SEND_WHISPER: lambda player, packet: whisper(player, packet.int(), packet.utf(), packet.utf()),
    Tribulle.SET_SILENCE: lambda player, packet: set_silence(player, packet.int(), packet.byte(), packet.utf()),
    Tribulle.JOIN_CHANNEL: lambda player, packet: join_channel(player, packet.int(), packet.utf(), packet.byte()),
    Tribulle.LEAVE_CHANNEL: lambda player, packet: leave_channel(player, packet.int(), packet.utf()),
    Tribulle.SEND_CHANNEL_MESSAGE: lambda player, packet: channel_message(
        player, packet.int(), packet.utf(), packet.utf()
    ),
    Tribulle.CHANNEL_MEMBERS: lambda player, packet: channel_members(player, packet.int(), packet.utf()),
}
