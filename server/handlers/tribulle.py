from __future__ import annotations

from typing import TYPE_CHECKING

import social
from dispatch import handles
from opcodes import Incoming
from protocol import PacketReader

if TYPE_CHECKING:
    from player import Player


@handles(Incoming.TRIBULLE)
def on_tribulle(player: Player, packet: PacketReader) -> None:
    social.handle(player, packet)
