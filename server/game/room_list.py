"""Room list window (chat bar button): game mode tabs and the rooms open in each mode."""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict

from server.game import communities
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room

# client game mode ids (ModeJeuNom_<id>) for the modes the server plays, in the official tab order
MODE_IDS: Dict[int, str] = {1: 'normal', 3: 'vanilla', 8: 'survivor', 9: 'racing', 2: 'bootcamp', 10: 'defilante'}
DEFAULT_MODE = 1
ROOM_ENTRY = 0


def first_room(mode: str) -> str:
    return '1' if mode == 'normal' else f'{mode}1'


def listed(room: Room, mode: str, community: str) -> bool:
    return bool(
        room.mode == mode
        and room.players
        and not room.password
        and room.owner_name() is None
        and room.community == community
    )


def room_entry(community: str, name: str, players: int, funcorp: bool) -> bytes:
    return bytes(
        Packet()
        .byte(ROOM_ENTRY)
        .utf(community)
        .utf(communities.flag(community))
        .utf(name)
        .short(players)
        .byte(0)
        .bool(funcorp)
        .bool(False)
    )


def send_room_list(player: Player, mode_id: int) -> None:
    mode = MODE_IDS[mode_id]
    rooms = sorted(
        (room for room in player.world.rooms.values() if listed(room, mode, player.community)),
        key=lambda room: len(room.players),
        reverse=True,
    )
    packet = Packet(Outgoing.ROOM_LIST).byte(len(MODE_IDS))
    for tab_mode_id in MODE_IDS:
        packet.byte(tab_mode_id)
    packet.byte(mode_id)
    for room in rooms:
        packet.raw(room_entry(player.community, room.short_name, len(room.players), room.funcorp.active))
    default_room = first_room(mode)
    if not any(room.short_name == default_room for room in rooms):
        packet.raw(room_entry(player.community, default_room, 0, False))
    player.send(packet)


@handles(Incoming.ROOM_LIST)
def on_room_list(player: Player, packet: PacketReader) -> None:
    mode_id = packet.byte()
    if mode_id not in MODE_IDS:
        current_mode = player.room.mode if player.room else 'normal'
        mode_id = next((known_id for known_id, mode in MODE_IDS.items() if mode == current_mode), DEFAULT_MODE)
    send_room_list(player, mode_id)
