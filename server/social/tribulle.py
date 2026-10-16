"""Tribulle 2 (60,3) building blocks shared by friends, chat and tribes: packets, results and player checks."""

from __future__ import annotations

from typing import TYPE_CHECKING, List

from server.net.opcodes import Outgoing, Tribulle
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player

COMMUNITIES = {
    'en': 1,
    'fr': 2,
    'ru': 3,
    'br': 4,
    'es': 5,
    'cn': 6,
    'tr': 7,
    'vk': 8,
    'pl': 9,
    'hu': 10,
    'nl': 11,
    'ro': 12,
    'id': 13,
    'de': 14,
    'ar': 16,
    'ph': 17,
    'lt': 18,
    'jp': 19,
    'ch': 20,
    'fi': 21,
    'cz': 22,
    'hr': 23,
    'sk': 24,
    'bg': 25,
    'lv': 26,
    'he': 27,
    'it': 28,
    'ee': 29,
    'az': 30,
    'pt': 31,
}
OFFLINE, TRANSFORMICE = 1, 4
MAX_MESSAGE = 255


def tribulle(code: int) -> Packet:
    return Packet(Outgoing.TRIBULLE).short(code)


def result(player: Player, code: int, sequence: int, outcome: int = Tribulle.SUCCESS) -> None:
    player.send(tribulle(code).int(sequence).byte(outcome))


def names(packet: Packet, values: List[str]) -> Packet:
    packet.short(len(values))
    for value in values:
        packet.utf(value)
    return packet


def community(player: Player) -> int:
    return COMMUNITIES.get(player.community, COMMUNITIES['en'])


def location(player: Player) -> str:
    return player.room.name if player.room else ''


def is_registered(player: Player) -> bool:
    return bool(player.name) and not player.is_guest


def is_muted(player: Player) -> bool:
    return is_registered(player) and player.world.accounts.active_sanction(player.name, 'mute') is not None
