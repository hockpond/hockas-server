from __future__ import annotations

from typing import TYPE_CHECKING

from server.game.translations import translate
from server.net.opcodes import Outgoing
from server.net.protocol import Packet

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room

PINK = 'ROSE'
DEFAULT_COLOR = 'BL'
INFO_WINDOW_LENGTH_BYTES = 3


def send_message(player: Player, text: str) -> None:
    player.send(Packet(Outgoing.MESSAGE).utf(text))


def send_translated(player: Player, key: str, *args: object, color: str = DEFAULT_COLOR) -> None:
    text = translate(player.language, key, *args, female=player.gender == 1)
    send_message(player, f'<{color}>{text}</{color}>')


def broadcast_translated(room: Room, key: str, *args: object, color: str = DEFAULT_COLOR) -> None:
    for player in room.players:
        send_translated(player, key, *args, color=color)


def send_info_window(player: Player, key: str, html: str) -> None:
    encoded = html.encode('utf-8')
    length = len(encoded).to_bytes(INFO_WINDOW_LENGTH_BYTES, 'big')
    player.send(Packet(Outgoing.INFO_WINDOW).byte(0).utf(key).raw(length + encoded))
