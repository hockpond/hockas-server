"""Tribulle 2 (60,3) contacts: gender, avatar, friend list, marriage and blacklist."""
from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional

from server.accounts.nicknames import name_key
from server.accounts.store import ContactInfo
from server.net.opcodes import Tribulle
from server.net.protocol import Packet
from server.social.tribulle import OFFLINE, TRANSFORMICE, is_registered, location, names, result, tribulle

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World

GENDERS = (0, 1, 2)
FRIENDS, IGNORES = 'friends', 'ignores'
MAX_CONTACTS = 500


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
}
