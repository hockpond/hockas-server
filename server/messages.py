from __future__ import annotations

from typing import TYPE_CHECKING

from opcodes import Outgoing
from protocol import Packet

if TYPE_CHECKING:
    from player import Player
    from room import Room


def send_message(player: Player, text: str) -> None:
    player.send(Packet(Outgoing.MESSAGE).utf(text))


def translated(key: str, *args: object) -> Packet:
    packet = Packet(Outgoing.TRANSLATED_MESSAGE).bool(False).utf('$' + key).byte(len(args))
    for arg in args:
        packet.utf(str(arg))
    return packet


def send_translated(player: Player, key: str, *args: object) -> None:
    player.send(translated(key, *args))


def broadcast_translated(room: Room, key: str, *args: object) -> None:
    room.broadcast(translated(key, *args))
