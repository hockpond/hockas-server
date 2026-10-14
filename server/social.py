"""Legacy Tribulle (60,1): friends, blacklist, whispers and chat channels."""
from __future__ import annotations

import itertools
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional

from accounts import ContactInfo
from opcodes import Outgoing, Tribulle
from protocol import Packet, PacketReader

if TYPE_CHECKING:
    from player import Player
    from world import World

COMMUNITIES = {'en': 0, 'fr': 1, 'ru': 2, 'br': 3, 'es': 4, 'cn': 5, 'tr': 6, 'vk': 7, 'pl': 8, 'hu': 9, 'nl': 10,
               'ro': 11, 'id': 12, 'de': 13, 'e2': 14, 'ar': 15, 'ph': 16, 'lt': 17, 'jp': 18, 'fi': 20, 'sk': 21,
               'hr': 23, 'bg': 24, 'lv': 25, 'he': 26, 'it': 27, 'ee': 29, 'pt': 31}
OFFLINE, TRANSFORMICE = 1, 4
MUTUAL, FEMALE, MALE = 1, 4, 8
GENDER_MASKS = {1: FEMALE, 2: MALE}
SILENCE_OFF, SILENCE_FRIENDS, SILENCE_EVERYONE = 0, 1, 2
FRIENDS, IGNORES = 'friends', 'ignores'
MAX_CONTACTS = 500
MAX_MESSAGE = 255
IGNORE_NAME_BYTES = 20
CHANNEL_NAME = re.compile(r'[A-Za-z0-9_\- ]{1,30}')


@dataclass(eq=False)
class Channel:
    id: int
    name: str
    members: List[Player] = field(default_factory=list)


class Channels:
    def __init__(self):
        self.by_name: Dict[str, Channel] = {}
        self._ids = itertools.count(1)

    def get(self, channel_id: int) -> Optional[Channel]:
        return next((c for c in self.by_name.values() if c.id == channel_id), None)

    def join(self, name: str) -> Channel:
        if name.lower() not in self.by_name:
            self.by_name[name.lower()] = Channel(next(self._ids), name)
        return self.by_name[name.lower()]

    def leave(self, channel: Channel, player: Player) -> None:
        channel.members.remove(player)
        if not channel.members:
            self.by_name.pop(channel.name.lower(), None)


def tribulle(code: int) -> Packet:
    return Packet(Outgoing.TRIBULLE).short(code)


def result(player: Player, code: int, sequence: int, error: int = Tribulle.SUCCESS) -> None:
    player.send(tribulle(code).int(sequence).byte(error))


def community(player: Player) -> int:
    return COMMUNITIES.get(player.language, 0)


def location(player: Player) -> str:
    if not player.room:
        return ''
    name = player.room.name
    return name if name.startswith('*') else f'{player.language if player.language in COMMUNITIES else "en"}-{name}'


def is_registered(player: Player) -> bool:
    return bool(player.name) and not player.is_guest


def friend_entry(packet: Packet, world: World, owner: str, info: ContactInfo) -> Packet:
    """One V_TT_Ami: location and online state are only shown for mutual friends."""
    mutual = world.accounts.has_contact(FRIENDS, info.name, owner)
    online = world.find_player(info.name) if mutual else None
    mask = (MUTUAL if mutual else 0) | GENDER_MASKS.get(online.gender if online else info.gender, 0)
    packet.int(info.id).int(0).utf(info.name).int(mask).int(info.last_seen // 60)
    if online:
        return packet.int(TRANSFORMICE).utf(location(online)).byte(1)
    return packet.int(OFFLINE).utf('').byte(0)


def mutual_online_friends(player: Player) -> List[Player]:
    world = player.world
    friends = {name.lower() for name in world.accounts.contacts(FRIENDS, player.name)}
    online = (world.find_player(name) for name in world.accounts.followers(player.name) if name.lower() in friends)
    return [friend for friend in online if friend]


def send_friend_list(player: Player, sequence: int = 0) -> None:
    packet = tribulle(Tribulle.FRIEND_LIST_RESULT).int(sequence)
    if not is_registered(player):
        return player.send(packet.short(0))
    infos = [player.world.accounts.contact_info(name) for name in player.world.accounts.contacts(FRIENDS, player.name)]
    packet.short(len(infos))
    for info in infos:
        friend_entry(packet, player.world, player.name, info)
    player.send(packet)


def send_ignore_list(player: Player, sequence: int = 0) -> None:
    names = player.world.accounts.contacts(IGNORES, player.name) if is_registered(player) else []
    packet = tribulle(Tribulle.IGNORE_LIST_RESULT).int(sequence).short(len(names))
    for name in names:
        packet.raw(name.encode('utf-8')[:IGNORE_NAME_BYTES].ljust(IGNORE_NAME_BYTES, b'\0'))
    player.send(packet)


def on_login(player: Player) -> None:
    send_friend_list(player)
    send_ignore_list(player)
    if not is_registered(player):
        return
    player.tribulle_online = True
    info = player.world.accounts.contact_info(player.name)
    for friend in mutual_online_friends(player):
        friend.send(friend_entry(tribulle(Tribulle.FRIEND_CONNECTED), player.world, friend.name, info))


def on_room_changed(player: Player) -> None:
    if not player.tribulle_online:
        return
    info = player.world.accounts.contact_info(player.name)
    for friend in mutual_online_friends(player):
        friend.send(tribulle(Tribulle.FRIEND_LOCATION).int(info.id).int(TRANSFORMICE).utf(location(player))
                    .byte(community(player)))


def on_logout(player: Player) -> None:
    for channel in [c for c in player.world.channels.by_name.values() if player in c.members]:
        leave_channel(player, channel)
    if not player.tribulle_online:
        return
    player.tribulle_online = False
    player.world.accounts.set_last_seen(player.name, int(time.time()))
    info = player.world.accounts.contact_info(player.name)
    for friend in mutual_online_friends(player):
        friend.send(tribulle(Tribulle.FRIEND_DISCONNECTED).int(TRANSFORMICE).int(info.id))


def add_friend(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    error = (Tribulle.FORBIDDEN if not is_registered(player) else
             Tribulle.INVALID_NAME if not info or info.name.lower() == player.name.lower() else
             Tribulle.ALREADY_FRIEND if accounts.has_contact(FRIENDS, player.name, info.name) else
             Tribulle.LIMIT_REACHED if len(accounts.contacts(FRIENDS, player.name)) >= MAX_CONTACTS else
             Tribulle.SUCCESS)
    result(player, Tribulle.ADD_FRIEND_RESULT, sequence, error)
    if error:
        return
    accounts.add_contact(FRIENDS, player.name, info.name)
    player.send(friend_entry(tribulle(Tribulle.FRIEND_ADDED), player.world, player.name, info))
    friend = player.world.find_player(info.name)
    if friend and accounts.has_contact(FRIENDS, info.name, player.name):
        me = accounts.contact_info(player.name)
        friend.send(friend_entry(tribulle(Tribulle.FRIEND_NOW_MUTUAL), player.world, friend.name, me))


def remove_friend(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    if not info or not is_registered(player) or not accounts.remove_contact(FRIENDS, player.name, info.name):
        return result(player, Tribulle.REMOVE_FRIEND_RESULT, sequence, Tribulle.NOT_FRIEND)
    result(player, Tribulle.REMOVE_FRIEND_RESULT, sequence)
    player.send(tribulle(Tribulle.FRIEND_REMOVED).utf(info.name))
    friend = player.world.find_player(info.name)
    if friend and accounts.has_contact(FRIENDS, info.name, player.name):
        friend.send(tribulle(Tribulle.FRIEND_NO_LONGER_MUTUAL).int(accounts.contact_info(player.name).id))


def add_ignore(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    error = (Tribulle.FORBIDDEN if not is_registered(player) else
             Tribulle.INVALID_NAME if not info or info.name.lower() == player.name.lower() else
             Tribulle.ALREADY_IGNORED if accounts.has_contact(IGNORES, player.name, info.name) else
             Tribulle.LIMIT_REACHED if len(accounts.contacts(IGNORES, player.name)) >= MAX_CONTACTS else
             Tribulle.SUCCESS)
    result(player, Tribulle.ADD_IGNORE_RESULT, sequence, error)
    if not error:
        accounts.add_contact(IGNORES, player.name, info.name)
        player.send(tribulle(Tribulle.IGNORE_ADDED).utf(info.name))


def remove_ignore(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    if not info or not is_registered(player) or not accounts.remove_contact(IGNORES, player.name, info.name):
        return result(player, Tribulle.REMOVE_IGNORE_RESULT, sequence, Tribulle.NOT_IGNORED)
    result(player, Tribulle.REMOVE_IGNORE_RESULT, sequence)
    player.send(tribulle(Tribulle.IGNORE_REMOVED).utf(info.name))


def is_muted(player: Player) -> bool:
    return is_registered(player) and player.world.accounts.active_sanction(player.name, 'mute') is not None


def system_whisper(player: Player, recipient: str, text: str) -> None:
    player.send(tribulle(Tribulle.SYSTEM_WHISPER).utf(recipient).utf(text))


def whisper(player: Player, sequence: int, name: str, message: str) -> None:
    accounts = player.world.accounts
    message = message.strip()[:MAX_MESSAGE]
    target = player.world.find_player(name)
    if not is_registered(player):
        return result(player, Tribulle.WHISPER_RESULT, sequence, Tribulle.FORBIDDEN)
    if is_muted(player):
        return result(player, Tribulle.WHISPER_RESULT, sequence, Tribulle.MUTED)
    if not target:
        error = Tribulle.NOT_CONNECTED if accounts.get(name) else Tribulle.INVALID_RECIPIENT
        return result(player, Tribulle.WHISPER_RESULT, sequence, error)
    result(player, Tribulle.WHISPER_RESULT, sequence)
    if not message:
        return
    is_friend = is_registered(target) and accounts.has_contact(FRIENDS, player.name, target.name)
    if player.silence == SILENCE_EVERYONE or (player.silence == SILENCE_FRIENDS and not is_friend):
        key = 'ChuchoImpossibleSilenceEtoile' if player.silence == SILENCE_EVERYONE else 'ChuchoImpossibleSilence'
        return system_whisper(player, target.name, '${trad#' + key + '}')
    target_has_me = is_registered(target) and accounts.has_contact(FRIENDS, target.name, player.name)
    staff = bool(player.roles)
    if not staff and (target.silence == SILENCE_EVERYONE or (target.silence == SILENCE_FRIENDS and not target_has_me)):
        reason = f' : {target.silence_reason}' if target.silence_reason else ''
        return system_whisper(player, target.name, '${trad#erreur.tribulle.23}' + reason)
    player.send(tribulle(Tribulle.WHISPER).utf(target.name).utf(message).byte(community(player)).byte(1))
    if not (is_registered(target) and accounts.has_contact(IGNORES, target.name, player.name)):
        target.send(tribulle(Tribulle.WHISPER).utf(player.name).utf(message).byte(community(player)).byte(0))


def set_silence(player: Player, sequence: int, mode: int, reason: str) -> None:
    player.silence = mode if mode in (SILENCE_OFF, SILENCE_FRIENDS, SILENCE_EVERYONE) else SILENCE_OFF
    player.silence_reason = reason.strip()[:MAX_MESSAGE] if player.silence else ''
    result(player, Tribulle.SILENCE_RESULT, sequence)


def join_channel(player: Player, sequence: int, name: str) -> None:
    name = name[1:] if name.startswith('#') else name
    channels = player.world.channels
    if not CHANNEL_NAME.fullmatch(name):
        return result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence, Tribulle.INVALID_CHANNEL)
    if not is_registered(player):
        return result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence, Tribulle.FORBIDDEN_CHANNEL)
    existing = channels.by_name.get(name.lower())
    if existing and player in existing.members:
        return result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence, Tribulle.ALREADY_IN_CHANNEL)
    channel = channels.join(name)
    for member in channel.members:
        member.send(tribulle(Tribulle.CHANNEL_MEMBER_JOINED).int(channel.id).int(player.id).utf(player.name))
    channel.members.append(player)
    result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence)
    packet = tribulle(Tribulle.CHANNEL_JOINED).int(channel.id).utf('#' + channel.name).byte(1)
    player.send(members(packet, channel))


def members(packet: Packet, channel: Channel) -> Packet:
    packet.short(len(channel.members))
    for member in channel.members:
        packet.int(member.id)
    packet.short(len(channel.members))
    for member in channel.members:
        packet.utf(member.name)
    return packet


def leave_channel(player: Player, channel: Channel) -> None:
    player.world.channels.leave(channel, player)
    player.send(tribulle(Tribulle.CHANNEL_LEFT).int(channel.id))
    for member in channel.members:
        member.send(tribulle(Tribulle.CHANNEL_MEMBER_LEFT).int(channel.id).int(player.id))


def channel_of(player: Player, channel_id: int) -> Optional[Channel]:
    channel = player.world.channels.get(channel_id)
    return channel if channel and player in channel.members else None


def on_leave_channel(player: Player, sequence: int, channel_id: int) -> None:
    channel = channel_of(player, channel_id)
    if not channel:
        return result(player, Tribulle.LEAVE_CHANNEL_RESULT, sequence, Tribulle.INVALID_CHANNEL)
    result(player, Tribulle.LEAVE_CHANNEL_RESULT, sequence)
    leave_channel(player, channel)


def channel_message(player: Player, sequence: int, channel_id: int, message: str) -> None:
    channel = channel_of(player, channel_id)
    message = message.strip()[:MAX_MESSAGE]
    error = (Tribulle.INVALID_CHANNEL if not channel else Tribulle.MUTED if is_muted(player) else Tribulle.SUCCESS)
    result(player, Tribulle.CHANNEL_MESSAGE_RESULT, sequence, error)
    if error or not message:
        return
    for member in channel.members:
        member.send(tribulle(Tribulle.CHANNEL_MESSAGE).int(channel.id).utf(player.name).utf(message)
                    .byte(community(player)))


def channel_members(player: Player, sequence: int, channel_id: int) -> None:
    channel = channel_of(player, channel_id)
    packet = tribulle(Tribulle.CHANNEL_MEMBERS_RESULT).int(sequence)
    player.send(members(packet, channel) if channel else packet.short(0).short(0))


def handle(player: Player, code: int, packet: PacketReader) -> bool:
    handler = REQUESTS.get(code)
    if not handler:
        return False
    handler(player, packet)
    return True


REQUESTS = {
    Tribulle.FRIEND_LIST: lambda p, r: send_friend_list(p, r.int()),
    Tribulle.IGNORE_LIST: lambda p, r: send_ignore_list(p, r.int()),
    Tribulle.ADD_FRIEND: lambda p, r: add_friend(p, r.int(), r.utf()),
    Tribulle.REMOVE_FRIEND: lambda p, r: remove_friend(p, r.int(), r.utf()),
    Tribulle.ADD_IGNORE: lambda p, r: add_ignore(p, r.int(), r.utf()),
    Tribulle.REMOVE_IGNORE: lambda p, r: remove_ignore(p, r.int(), r.utf()),
    Tribulle.SEND_WHISPER: lambda p, r: whisper(p, r.int(), r.utf(), r.utf()),
    Tribulle.SET_SILENCE: lambda p, r: set_silence(p, r.int(), r.byte(), r.utf()),
    Tribulle.JOIN_CHANNEL: lambda p, r: join_channel(p, r.int(), r.utf()),
    Tribulle.LEAVE_CHANNEL: lambda p, r: on_leave_channel(p, r.int(), r.int()),
    Tribulle.SEND_CHANNEL_MESSAGE: lambda p, r: channel_message(p, r.int(), r.int(), r.utf()),
    Tribulle.CHANNEL_MEMBERS: lambda p, r: channel_members(p, r.int(), r.int()),
}
