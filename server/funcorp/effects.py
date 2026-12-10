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


def effects_key(player: Player) -> str:
    return player.name.lower()


class FunCorp:
    def __init__(self, room: Room):
        self.room = room
        self.active = False
        self.effects: Dict[str, Effects] = {}

    def of(self, player: Player) -> Effects:
        return self.effects.setdefault(effects_key(player), Effects())

    def get(self, player: Player) -> Optional[Effects]:
        return self.effects.get(effects_key(player))

    def clear(self) -> None:
        self.effects.clear()

    def unlink(self, player: Player) -> None:
        effects = self.of(player)
        partner = self.effects.get(effects.link or '')
        if partner:
            partner.link = None
        effects.link = None

    def forget(self, player: Player) -> None:
        key = effects_key(player)
        self.effects.pop(key, None)
        for other in self.effects.values():
            if other.link == key:
                other.link = None

    def apply(self, target: Optional[Player] = None) -> None:
        send = target.send if target else self.room.broadcast
        players_by_key = {effects_key(member): member for member in self.room.players}
        for key, effects in self.effects.items():
            player = players_by_key.get(key)
            if not player:
                continue
            if effects.size != 1:
                send(size_packet(player, effects.size))
            if effects.name_color is not None:
                send(name_color_packet(player, effects.name_color))
            partner = players_by_key.get(effects.link or '')
            if partner and key < effects_key(partner):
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
