"""Tribulle 2 (60,3): routes every request to friends, chat or tribes, and tells them about login, room and logout."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from server.accounts.nicknames import name_key
from server.net.dispatch import handles
from server.net.opcodes import Incoming, Outgoing, Tribulle
from server.net.protocol import Packet, PacketReader
from server.social import chat, friends
from server.social.tribulle import is_registered, names, tribulle
from server.tribes import members as tribe_members
from server.tribes import requests as tribe_requests

if TYPE_CHECKING:
    from server.game.player import Player

log = logging.getLogger(__name__)

REQUESTS = {**friends.REQUESTS, **chat.REQUESTS, **tribe_requests.REQUESTS}


@handles(Incoming.TRIBULLE)
def on_tribulle(player: Player, packet: PacketReader) -> None:
    code = packet.short()
    request = REQUESTS.get(code)
    if request:
        request(player, packet)
    else:
        log.debug('   unhandled tribulle code %d', code)


def on_handshake(player: Player) -> None:
    player.send(Packet(Outgoing.TRIBULLE_VERSION).bool(True))


def on_login(player: Player) -> None:
    packet = tribulle(Tribulle.CONNECTION_INFO).byte(player.gender).int(0)
    friends.friend_list(packet, player)
    names(packet, friends.ignored_names(player))
    player.send(tribe_requests.info(packet, tribe_members.membership(player)))
    if is_registered(player):
        player.tribulle_online = True
        friends.tell_friends(player, Tribulle.FRIEND_CONNECTED)
        tribe_requests.on_connected(player)


def on_room_changed(player: Player) -> None:
    if player.tribulle_online:
        friends.tell_friends(player)
        tribe_requests.on_room_changed(player)


def on_logout(player: Player) -> None:
    player.world.house_invites.pop(name_key(player.name), None)
    for name in player.world.channels.joined_by(player):
        player.world.channels.leave(name, player)
    if not player.tribulle_online:
        return
    player.tribulle_online = False
    me = name_key(player.name)
    proposals = player.world.proposals
    for proposer in [proposer for proposer, target in proposals.items() if me in (proposer, target)]:
        del proposals[proposer]
    player.world.accounts.set_last_seen(player.name, int(time.time()))
    friends.tell_friends(player, Tribulle.FRIEND_DISCONNECTED)
    tribe_requests.on_disconnected(player)
