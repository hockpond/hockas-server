"""In-round packets: movement, death, cheese, hole, shaman objects, chat, emotes, room changes."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from server.accounts.nicknames import name_key
from server.game import communities
from server.game.messages import PINK, send_translated
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import Packet, PacketReader, legacy_packet
from server.progression.handlers import CHEESE_PER_HOLE, reward_cheese
from server.tribes.house import may_enter

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.room import Room

HOLE_POINTS = {1: 16, 2: 14, 3: 12}
OTHER_PLACE_POINTS = 10
MAX_CHAT_LENGTH = 255
MAX_ROOM_NAME = 30
FLAG_EMOTE = 10
PIXELS_PER_UNIT = 30
MAX_FINISH_CENTISECONDS = 65535


def leave_round(player: Player, room: Room) -> None:
    room.hurry()
    room.respawn_later(player)
    room.end_round_if_everyone_done()


def kill(player: Player, room: Room, death_type: int) -> None:
    if not player.is_playing:
        return
    player.is_dead = True
    room.record_death(player)
    room.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_DIED, player.id, room.alive_count(), player.score, death_type))
    leave_round(player, room)


def track_position(player: Player, movement: PacketReader) -> None:
    moving_right, moving_left = movement.bool(), movement.bool()
    player.x = movement.varint() * PIXELS_PER_UNIT // 100
    player.y = movement.varint() * PIXELS_PER_UNIT // 100
    if moving_right != moving_left:
        player.facing_right = moving_right


@handles(Incoming.MOVEMENT)
def on_movement(player: Player, packet: PacketReader) -> None:
    room = player.room_in_round(packet.varint())
    if room:
        track_position(player, PacketReader(packet.rest()))
        # same fields the client sent (direction, position, speed...), prefixed with who moved
        room.broadcast(Packet(Outgoing.PLAYER_MOVEMENT).varint(player.id).raw(packet.rest()), except_player=player)


@handles(Incoming.DIED)
def on_died(player: Player, packet: PacketReader) -> None:
    room = player.room_in_round(packet.int())
    if room and player.is_playing:
        kill(player, room, packet.byte())


@handles(Incoming.DEFILANTE_BONUS)
def on_defilante_bonus(player: Player, packet: PacketReader) -> None:
    if player.room:
        player.room.collect_bonus(player, packet.int())


@handles(Incoming.GOT_CHEESE)
def on_got_cheese(player: Player, packet: PacketReader) -> None:
    room = player.room_in_round(packet.int())
    if room and not player.has_cheese:
        player.has_cheese = True
        room.broadcast(Packet(Outgoing.PLAYER_GOT_CHEESE).int(player.id).byte(1))


def bank_hole_cheese(player: Player, room: Room, place: int) -> None:
    player.inventory.cheese += CHEESE_PER_HOLE
    player.save_inventory()
    player.send(Packet(Outgoing.CURRENCY_GAIN).byte(0).byte(CHEESE_PER_HOLE))
    if not player.is_guest:
        reward_cheese(player, first=place == 1 and not room.is_defilante)


@handles(Incoming.ENTERED_HOLE)
def on_entered_hole(player: Player, packet: PacketReader) -> None:
    hole_type = packet.byte()
    room = player.room_in_round(packet.int())
    if not (room and (player.has_cheese or player.is_shaman) and player.is_playing):
        return
    player.has_finished = True
    room.finished_count += 1
    place = room.finished_count
    if player.has_cheese and not room.is_tribe_house:  # official: nothing counts in tribe houses
        bank_hole_cheese(player, room, place)
    points = room.hole_points(place, HOLE_POINTS, OTHER_PLACE_POINTS)
    player.score += points
    if room.is_defilante:
        player.round_points += points
    room.record_finish(player, place)
    centiseconds = int((time.monotonic() - room.round_started_at) * 100)
    room.broadcast(
        Packet(Outgoing.PLAYER_FINISHED)
        .byte(hole_type)
        .int(player.id)
        .short(player.score)
        .byte(place)
        .short(min(centiseconds, MAX_FINISH_CENTISECONDS))
    )
    leave_round(player, room)


@handles(Incoming.SHAMAN_SUMMON)
def on_shaman_summon(player: Player, packet: PacketReader) -> None:
    summon = packet.block()
    if not player.room or summon.byte() != player.room.round_code:
        return
    object_id, object_type, x, y = summon.varint(), summon.varint(), summon.varint(), summon.varint()
    angle, speed_x, speed_y, is_ghost = summon.varint(), summon.varint(), summon.varint(), summon.bool()
    player.room.broadcast(
        Packet(Outgoing.SHAMAN_SUMMON)
        .int(object_id)
        .varint(object_type)
        .varint(x)
        .varint(y)
        .varint(angle * 100)
        .varint(speed_x * 100)
        .varint(speed_y * 100)
        .bool(False)
        .byte(int(is_ghost))
        .byte(0),
        except_player=player,
    )


@handles(Incoming.CHAT)
def on_chat(player: Player, packet: PacketReader) -> None:
    message = packet.utf().strip()[:MAX_CHAT_LENGTH]
    if not player.is_guest and player.world.accounts.active_sanction(player.name, 'mute'):
        send_translated(player, 'chat.message.erreurMute', color=PINK)
        return
    if message and player.room:
        player.room.broadcast(Packet(Outgoing.CHAT_MESSAGE).utf(player.display_name).utf(message).bool(False))


@handles(Incoming.JOIN_ROOM)
def on_join_room(player: Player, packet: PacketReader) -> None:
    language = communities.find(packet.utf())
    room_name, password = packet.utf().strip()[:MAX_ROOM_NAME], packet.utf()
    if not room_name:
        return
    room_name = communities.room_key(room_name, language.community if language else player.community)
    if not may_enter(player, room_name):
        return
    room = player.world.rooms.get(room_name)
    if room and room.is_banned(player.name):
        return
    if room and room.password and password != room.password and room.creator != name_key(player.name):
        player.send(Packet(Outgoing.ROOM_PASSWORD).utf(room_name))
        return
    player.join_room(room_name)


@handles(Incoming.EMOTE)
def on_emote(player: Player, packet: PacketReader) -> None:
    emote, _, argument = packet.byte(), packet.int(), packet.utf()
    if player.room:
        reply = Packet(Outgoing.PLAYER_EMOTE).int(player.id).byte(emote)
        if emote == FLAG_EMOTE:
            reply.utf(argument)
        player.room.broadcast(reply.bool(False), except_player=player)


@handles(Incoming.CROUCH)
def on_crouch(player: Player, packet: PacketReader) -> None:
    if player.room:
        player.room.broadcast(
            Packet(Outgoing.PLAYER_CROUCH).int(player.id).byte(packet.byte()).byte(0), except_player=player
        )
