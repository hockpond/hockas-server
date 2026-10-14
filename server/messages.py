from __future__ import annotations

from typing import TYPE_CHECKING

from opcodes import Outgoing
from protocol import Packet

if TYPE_CHECKING:
    from player import Player


def send_message(player: Player, text: str) -> None:
    player.send(Packet(Outgoing.MESSAGE).utf(text))


def send_translated(player: Player, key: str, *args: object) -> None:
    packet = Packet(Outgoing.TRANSLATED_MESSAGE).bool(False).utf('$' + key).byte(len(args))
    for arg in args:
        packet.utf(str(arg))
    player.send(packet)
