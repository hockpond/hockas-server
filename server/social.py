"""Tribulle 2 (60,3): gender, friends, marriage, blacklist, whispers and chat channels (tribes: tribe.py)."""
from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Dict, List, Optional

from accounts import ContactInfo
from opcodes import Outgoing, Tribulle
from protocol import Packet, PacketReader
from nicknames import name_key

if TYPE_CHECKING:
    from player import Player
    from world import World

log = logging.getLogger(__name__)

COMMUNITIES = {'en': 1, 'fr': 2, 'ru': 3, 'br': 4, 'es': 5, 'cn': 6, 'tr': 7, 'vk': 8, 'pl': 9, 'hu': 10, 'nl': 11,
               'ro': 12, 'id': 13, 'de': 14, 'ar': 16, 'ph': 17, 'lt': 18, 'jp': 19, 'ch': 20, 'fi': 21, 'cz': 22,
               'hr': 23, 'sk': 24, 'bg': 25, 'lv': 26, 'he': 27, 'it': 28, 'ee': 29, 'az': 30, 'pt': 31}
OFFLINE, TRANSFORMICE = 1, 4
GENDERS = (0, 1, 2)
SILENCE_OFF, SILENCE_FRIENDS, SILENCE_EVERYONE = 1, 2, 3
FRIENDS, IGNORES = 'friends', 'ignores'
MAX_CONTACTS = 500
MAX_MESSAGE = 255
CHANNEL_NAME = re.compile(r'[A-Za-z0-9_\- ]{1,30}')


class Channels:
    def __init__(self):
        self.members: Dict[str, List[Player]] = {}

    def of(self, name: str) -> List[Player]:
        return self.members.get(name.lower(), [])

    def join(self, name: str, player: Player) -> None:
        members = self.members.setdefault(name.lower(), [])
        if player not in members:
            members.append(player)

    def leave(self, name: str, player: Player) -> bool:
        members = self.members.get(name.lower(), [])
        if player not in members:
            return False
        members.remove(player)
        if not members:
            del self.members[name.lower()]
        return True

    def joined_by(self, player: Player) -> List[str]:
        return [name for name, members in self.members.items() if player in members]


def tribulle(code: int) -> Packet:
    return Packet(Outgoing.TRIBULLE).short(code)


def result(player: Player, code: int, sequence: int, outcome: int = Tribulle.SUCCESS) -> None:
    player.send(tribulle(code).int(sequence).byte(outcome))


def community_code(player: Player) -> str:
    return player.community if player.community in COMMUNITIES else 'en'


def community(player: Player) -> int:
    return COMMUNITIES[community_code(player)]


def location(player: Player) -> str:
    if not player.room:
        return ''
    return player.room.name


def is_registered(player: Player) -> bool:
    return bool(player.name) and not player.is_guest


def friend_record(packet: Packet, world: World, owner: str, info: Optional[ContactInfo]) -> Packet:
    """One TribulleFriend; online state and room are only shown to friends who were added back."""
    if not info:
        return packet.int(0).utf('').byte(0).int(0).byte(0).byte(0).int(OFFLINE).utf('').int(0)
    mutual = (world.accounts.has_contact(FRIENDS, info.name, owner)
              or name_key(world.accounts.soulmate(owner) or '') == name_key(info.name))
    online = world.find_player(info.name) if mutual else None
    online = online if online and online.tribulle_online else None
    packet.int(info.id).utf(info.name).byte(online.gender if online else info.gender).int(0).byte(mutual)
    if online:
        packet.byte(1).int(TRANSFORMICE).utf(location(online))
    else:
        packet.byte(0).int(OFFLINE).utf('')
    return packet.int(info.last_seen // 60)


def friends_of(player: Player) -> List[ContactInfo]:
    accounts = player.world.accounts
    return [accounts.contact_info(name) for name in accounts.contacts(FRIENDS, player.name)] \
        if is_registered(player) else []


def soulmate_info(player: Player) -> Optional[ContactInfo]:
    return player.world.accounts.contact_info(player.soulmate) if player.soulmate else None


def friend_list(packet: Packet, player: Player) -> Packet:
    friend_record(packet, player.world, player.name, soulmate_info(player))
    friends = friends_of(player)
    packet.short(len(friends))
    for info in friends:
        friend_record(packet, player.world, player.name, info)
    return packet


def ignored_names(player: Player) -> List[str]:
    return player.world.accounts.contacts(IGNORES, player.name) if is_registered(player) else []


def names(packet: Packet, values: List[str]) -> Packet:
    packet.short(len(values))
    for value in values:
        packet.utf(value)
    return packet


def mutual_online_friends(player: Player) -> List[Player]:
    world = player.world
    friends = {name_key(name) for name in world.accounts.contacts(FRIENDS, player.name)}
    online = [world.find_player(name) for name in world.accounts.followers(player.name) if name_key(name) in friends]
    mate = world.find_player(player.soulmate) if player.soulmate else None
    if mate and mate not in online:
        online.append(mate)
    return [friend for friend in online if friend]


def tell_friends(player: Player, notice: Optional[int] = None) -> None:
    """Sends the player's updated friend row (and an optional connect/disconnect notice) to mutual friends."""
    info = player.world.accounts.contact_info(player.name)
    for friend in mutual_online_friends(player):
        if notice is not None:
            friend.send(tribulle(notice).utf(player.name))
        friend.send(friend_record(tribulle(Tribulle.FRIEND_UPDATED), player.world, friend.name, info))


def on_handshake(player: Player) -> None:
    player.send(Packet(Outgoing.TRIBULLE_VERSION).bool(True))


def on_login(player: Player) -> None:
    packet = tribulle(Tribulle.CONNECTION_INFO).byte(player.gender).int(0)
    friend_list(packet, player)
    names(packet, ignored_names(player))
    player.send(tribe.info(packet, tribe.membership(player)))
    if is_registered(player):
        player.tribulle_online = True
        tell_friends(player, Tribulle.FRIEND_CONNECTED)
        tribe.on_connected(player)


def on_room_changed(player: Player) -> None:
    if player.tribulle_online:
        tell_friends(player)
        tribe.on_room_changed(player)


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
    tell_friends(player, Tribulle.FRIEND_DISCONNECTED)
    tribe.on_disconnected(player)


def change_gender(player: Player, sequence: int, gender: int) -> None:
    if gender not in GENDERS:
        return result(player, Tribulle.CHANGE_GENDER_RESULT, sequence, Tribulle.IMPOSSIBLE)
    player.gender = gender
    if is_registered(player):
        player.world.accounts.set_gender(player.name, gender)
    result(player, Tribulle.CHANGE_GENDER_RESULT, sequence)
    player.send(tribulle(Tribulle.GENDER_CHANGED).byte(gender))
    if player.tribulle_online:
        tell_friends(player)


def change_avatar(player: Player, sequence: int, avatar: int) -> None:
    result(player, Tribulle.CHANGE_AVATAR_RESULT, sequence)
    player.send(tribulle(Tribulle.AVATAR_CHANGED).int(avatar))


def open_friend_list(player: Player, sequence: int) -> None:
    result(player, Tribulle.OPEN_FRIEND_LIST_RESULT, sequence)
    player.send(friend_list(tribulle(Tribulle.FRIEND_LIST), player))


def add_friend(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    outcome = (Tribulle.UNKNOWN_PLAYER if not info else
               Tribulle.IMPOSSIBLE if not is_registered(player) or name_key(info.name) == name_key(player.name)
               or accounts.has_contact(FRIENDS, player.name, info.name) else
               Tribulle.LIMIT_REACHED if len(accounts.contacts(FRIENDS, player.name)) >= MAX_CONTACTS else
               Tribulle.SUCCESS)
    result(player, Tribulle.ADD_FRIEND_RESULT, sequence, outcome)
    if outcome != Tribulle.SUCCESS:
        return
    accounts.add_contact(FRIENDS, player.name, info.name)
    accounts.remove_contact(IGNORES, player.name, info.name)
    player.send(friend_record(tribulle(Tribulle.FRIEND_ADDED), player.world, player.name, info))
    friend = player.world.find_player(info.name)
    if friend and accounts.has_contact(FRIENDS, info.name, player.name):
        me = accounts.contact_info(player.name)
        friend.send(friend_record(tribulle(Tribulle.FRIEND_UPDATED), player.world, friend.name, me))


def remove_friend(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    if not info or not is_registered(player) or not accounts.remove_contact(FRIENDS, player.name, info.name):
        return result(player, Tribulle.REMOVE_FRIEND_RESULT, sequence, Tribulle.IMPOSSIBLE)
    result(player, Tribulle.REMOVE_FRIEND_RESULT, sequence)
    player.send(tribulle(Tribulle.FRIEND_REMOVED).int(info.id))
    friend = player.world.find_player(info.name)
    if friend and accounts.has_contact(FRIENDS, info.name, player.name):
        me = accounts.contact_info(player.name)
        friend.send(friend_record(tribulle(Tribulle.FRIEND_UPDATED), player.world, friend.name, me))


def propose_marriage(player: Player, sequence: int, name: str) -> None:
    target = player.world.find_player(name)
    target = target if target and target.tribulle_online else None
    outcome = (Tribulle.IMPOSSIBLE if not is_registered(player) or player.soulmate
               or name_key(name) == name_key(player.name) else
               Tribulle.NOT_CONNECTED if not target else
               Tribulle.ALREADY_MARRIED if target.soulmate else
               Tribulle.PROPOSAL_PENDING if name_key(player.name) in player.world.proposals else
               Tribulle.SUCCESS)
    result(player, Tribulle.PROPOSE_MARRIAGE_RESULT, sequence, outcome)
    if outcome == Tribulle.SUCCESS:
        player.world.proposals[name_key(player.name)] = name_key(target.name)
        target.send(tribulle(Tribulle.MARRIAGE_PROPOSED).utf(player.name))


def answer_marriage(player: Player, sequence: int, name: str, accepted: int) -> None:
    proposer = player.world.find_player(name)
    if not proposer or player.world.proposals.get(name_key(proposer.name)) != name_key(player.name):
        return result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence, Tribulle.NOT_CONNECTED)
    del player.world.proposals[name_key(proposer.name)]
    if not accepted:
        result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence)
        return proposer.send(tribulle(Tribulle.MARRIAGE_REFUSED).utf(player.name))
    if not player.world.accounts.marry(player.name, proposer.name):
        return result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence, Tribulle.IMPOSSIBLE)
    result(player, Tribulle.ANSWER_MARRIAGE_RESULT, sequence)
    player.soulmate, proposer.soulmate = proposer.name, player.name
    for spouse, partner in ((player, proposer), (proposer, player)):
        spouse.send(friend_list(tribulle(Tribulle.FRIEND_LIST), spouse))
        spouse.send(tribulle(Tribulle.MARRIED).utf(partner.name))


def divorced(player: Player, partner: str, author: bool) -> None:
    player.soulmate = ''
    player.send(tribulle(Tribulle.DIVORCED).utf(partner).byte(author))
    info = player.world.accounts.contact_info(partner)
    if not info:
        return
    player.send(tribulle(Tribulle.FRIEND_REMOVED).int(info.id))
    if player.world.accounts.has_contact(FRIENDS, player.name, partner):
        player.send(friend_record(tribulle(Tribulle.FRIEND_ADDED), player.world, player.name, info))


def divorce(player: Player, sequence: int) -> None:
    partner = player.world.accounts.divorce(player.name) if is_registered(player) else None
    if not partner:
        return result(player, Tribulle.DIVORCE_RESULT, sequence, Tribulle.IMPOSSIBLE)
    result(player, Tribulle.DIVORCE_RESULT, sequence)
    divorced(player, partner, True)
    ex = player.world.find_player(partner)
    if ex:
        divorced(ex, player.name, False)


def add_ignore(player: Player, sequence: int, name: str) -> None:
    accounts = player.world.accounts
    info = accounts.contact_info(name)
    outcome = (Tribulle.UNKNOWN_PLAYER if not info else
               Tribulle.IMPOSSIBLE if not is_registered(player) or name_key(info.name) == name_key(player.name)
               or accounts.has_contact(IGNORES, player.name, info.name) else
               Tribulle.LIMIT_REACHED if len(accounts.contacts(IGNORES, player.name)) >= MAX_CONTACTS else
               Tribulle.SUCCESS)
    if outcome == Tribulle.SUCCESS:
        accounts.add_contact(IGNORES, player.name, info.name)
    result(player, Tribulle.ADD_IGNORE_RESULT, sequence, outcome)


def remove_ignore(player: Player, sequence: int, name: str) -> None:
    if is_registered(player):
        player.world.accounts.remove_contact(IGNORES, player.name, name)
    result(player, Tribulle.REMOVE_IGNORE_RESULT, sequence)


def send_ignore_list(player: Player, sequence: int) -> None:
    player.send(names(tribulle(Tribulle.IGNORE_LIST).int(sequence), ignored_names(player)))


def is_muted(player: Player) -> bool:
    return is_registered(player) and player.world.accounts.active_sanction(player.name, 'mute') is not None


def whisper_result(player: Player, sequence: int, outcome: int = Tribulle.SUCCESS, info: str = '') -> None:
    player.send(tribulle(Tribulle.WHISPER_RESULT).int(sequence).byte(outcome).utf(info))


def whisper(player: Player, sequence: int, name: str, message: str) -> None:
    accounts = player.world.accounts
    message = message.strip()
    target = player.world.find_player(name)
    if is_muted(player):
        return whisper_result(player, sequence, Tribulle.MUTED)
    if not target or not message:
        return whisper_result(player, sequence, Tribulle.UNKNOWN_PLAYER)
    if len(message) > MAX_MESSAGE:
        return whisper_result(player, sequence, Tribulle.TOO_LONG)
    if is_registered(player) and accounts.has_contact(IGNORES, player.name, target.name):
        return whisper_result(player, sequence, Tribulle.BLACKLISTED)
    target_has_me = is_registered(target) and accounts.has_contact(FRIENDS, target.name, player.name)
    silenced = target.silence == SILENCE_EVERYONE or (target.silence == SILENCE_FRIENDS and not target_has_me)
    if silenced and not player.roles:
        return whisper_result(player, sequence, Tribulle.SILENCED, target.silence_reason)
    whisper_result(player, sequence)
    packet = tribulle(Tribulle.WHISPER).utf(player.name).int(community(player)).utf(target.name).utf(message)
    player.send(packet)
    if target is not player and not (is_registered(target) and accounts.has_contact(IGNORES, target.name, player.name)):
        target.send(packet)


def set_silence(player: Player, sequence: int, mode: int, reason: str) -> None:
    player.silence = mode if mode in (SILENCE_FRIENDS, SILENCE_EVERYONE) else SILENCE_OFF
    player.silence_reason = reason.strip()[:MAX_MESSAGE] if player.silence != SILENCE_OFF else ''
    result(player, Tribulle.SILENCE_RESULT, sequence)


def join_channel(player: Player, sequence: int, name: str, permanent: int) -> None:
    if not CHANNEL_NAME.fullmatch(name) or not is_registered(player):
        return result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence, Tribulle.INVALID_NAME)
    player.world.channels.join(name, player)
    result(player, Tribulle.JOIN_CHANNEL_RESULT, sequence)
    player.send(tribulle(Tribulle.CHANNEL_JOINED).utf(name))


def leave_channel(player: Player, sequence: int, name: str) -> None:
    player.world.channels.leave(name, player)
    result(player, Tribulle.LEAVE_CHANNEL_RESULT, sequence)
    player.send(tribulle(Tribulle.CHANNEL_LEFT).utf(name))


def channel_message(player: Player, sequence: int, name: str, message: str) -> None:
    members = player.world.channels.of(name)
    message = message.strip()
    outcome = (Tribulle.IMPOSSIBLE if player not in members else Tribulle.MUTED if is_muted(player) else
               Tribulle.TOO_LONG if len(message) > MAX_MESSAGE else Tribulle.SUCCESS)
    result(player, Tribulle.CHANNEL_MESSAGE_RESULT, sequence, outcome)
    if outcome != Tribulle.SUCCESS or not message:
        return
    packet = tribulle(Tribulle.CHANNEL_MESSAGE).utf(player.name).int(community(player)).utf(name).utf(message)
    for member in members:
        member.send(packet)


def channel_members(player: Player, sequence: int, name: str) -> None:
    members = player.world.channels.of(name)
    packet = tribulle(Tribulle.CHANNEL_MEMBERS_RESULT).int(sequence).byte(Tribulle.SUCCESS)
    player.send(names(packet, [member.name for member in members]))


REQUESTS = {
    Tribulle.CHANGE_GENDER: lambda p, r: change_gender(p, r.int(), r.byte()),
    Tribulle.CHANGE_AVATAR: lambda p, r: change_avatar(p, r.int(), r.int()),
    Tribulle.OPEN_FRIEND_LIST: lambda p, r: open_friend_list(p, r.int()),
    Tribulle.CLOSE_FRIEND_LIST: lambda p, r: result(p, Tribulle.CLOSE_FRIEND_LIST_RESULT, r.int()),
    Tribulle.ADD_FRIEND: lambda p, r: add_friend(p, r.int(), r.utf()),
    Tribulle.REMOVE_FRIEND: lambda p, r: remove_friend(p, r.int(), r.utf()),
    Tribulle.PROPOSE_MARRIAGE: lambda p, r: propose_marriage(p, r.int(), r.utf()),
    Tribulle.ANSWER_MARRIAGE: lambda p, r: answer_marriage(p, r.int(), r.utf(), r.byte()),
    Tribulle.REQUEST_DIVORCE: lambda p, r: divorce(p, r.int()),
    Tribulle.ADD_IGNORE: lambda p, r: add_ignore(p, r.int(), r.utf()),
    Tribulle.REMOVE_IGNORE: lambda p, r: remove_ignore(p, r.int(), r.utf()),
    Tribulle.REQUEST_IGNORE_LIST: lambda p, r: send_ignore_list(p, r.int()),
    Tribulle.SEND_WHISPER: lambda p, r: whisper(p, r.int(), r.utf(), r.utf()),
    Tribulle.SET_SILENCE: lambda p, r: set_silence(p, r.int(), r.byte(), r.utf()),
    Tribulle.JOIN_CHANNEL: lambda p, r: join_channel(p, r.int(), r.utf(), r.byte()),
    Tribulle.LEAVE_CHANNEL: lambda p, r: leave_channel(p, r.int(), r.utf()),
    Tribulle.SEND_CHANNEL_MESSAGE: lambda p, r: channel_message(p, r.int(), r.utf(), r.utf()),
    Tribulle.CHANNEL_MEMBERS: lambda p, r: channel_members(p, r.int(), r.utf()),
}


def handle(player: Player, packet: PacketReader) -> None:
    code = packet.short()
    request = REQUESTS.get(code)
    if request:
        request(player, packet)
    elif not tribe.handle(player, code, packet):
        log.debug('   unhandled tribulle code %d', code)


import tribe  # noqa: E402  (last: tribe imports the helpers above)
