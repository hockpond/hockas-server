"""Per-room FunCorp effects; they last until changed, /funcorp is turned off or the player leaves."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, Optional

from server.net.opcodes import Outgoing
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room


@dataclass
class Effects:
    size: float = 1.0
    fur_color: Optional[int] = None
    name_color: Optional[int] = None
    nickname: str = ''
    meep: bool = False
    transformation: bool = False
    link: Optional[str] = None


class FunCorp:
    def __init__(self, room: Room):
        self.room = room
        self.active = False
        self.effects: Dict[str, Effects] = {}

    def of(self, player: Player) -> Effects:
        return self.effects.setdefault(player.name.lower(), Effects())

    def get(self, player: Player) -> Optional[Effects]:
        return self.effects.get(player.name.lower())

    def clear(self) -> None:
        self.effects.clear()

    def forget(self, player: Player) -> None:
        effects = self.effects.pop(player.name.lower(), None)
        if effects and effects.link:
            partner = self.effects.get(effects.link)
            if partner:
                partner.link = None
        for other in self.effects.values():
            if other.link == player.name.lower():
                other.link = None

    def apply(self, target: Optional[Player] = None) -> None:
        send = target.send if target else self.room.broadcast
        by_name = {p.name.lower(): p for p in self.room.players}
        for name, effects in self.effects.items():
            player = by_name.get(name)
            if not player:
                continue
            if effects.size != 1:
                send(size_packet(player, effects.size))
            if effects.name_color is not None:
                send(name_color_packet(player, effects.name_color))
            partner = by_name.get(effects.link or '')
            if partner and name < effects.link:
                send(link_packet(player, partner))
            if target is None or target is player:
                if effects.meep:
                    player.send(Packet(Outgoing.MEEP).bool(True))
                if effects.transformation:
                    player.send(Packet(Outgoing.TRANSFORMATIONS).bool(True))


def size_packet(player: Player, size: float) -> Packet:
    return Packet(Outgoing.PLAYER_SIZE).int(player.id).short(round(size * 100)).bool(False)


def name_color_packet(player: Player, color: int) -> Packet:
    return Packet(Outgoing.NAME_COLOR).int(player.id).int(color)


def link_packet(player: Player, partner: Player) -> Packet:
    return Packet(Outgoing.LINK_MICE).bool(True).int(player.id).int(partner.id)


def unlink_packet(player: Player) -> Packet:
    return Packet(Outgoing.LINK_MICE).bool(False).int(player.id)
