"""Tribulle 2 (60,3) tribes: creation, invitations, members, ranks and rights, greeting, history, tribe chat,
plus the tribe house access rules."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, List, Optional, Tuple


import tribes
from messages import send_translated
from nicknames import name_key
from opcodes import Outgoing, Tribulle
from protocol import Packet, PacketReader, legacy_packet
from room import TRIBE_HOUSE_PREFIX as HOUSE_PREFIX, VANILLA_MAPS
from social import MAX_MESSAGE, OFFLINE, TRANSFORMICE, is_muted, is_registered, location, result, tribulle
from tribes import Member, Rank, Tribe, TribeNameTaken

if TYPE_CHECKING:
    from player import Player
    from room import Room
    from world import World

CREATION_COST = 500
MAX_MEMBERS = 2000
MAX_GREETING = 5000
MAX_RANK_NAME = 20
MAX_TRIBE_NAME = 50  # guess: no official limit found
MAX_RANKS = 30  # guess: no official limit found
MAP_NOT_FOUND = 16
FORBIDDEN_CHARACTERS = re.compile(r'[<>"\x00-\x1f]')


def membership(player: Player) -> Optional[Tuple[Tribe, Rank]]:
    return player.world.tribes.membership(player.name) if is_registered(player) else None


def online(world: World, name: str) -> Optional[Player]:
    player = world.find_player(name)
    return player if player and player.tribulle_online else None


def online_members(world: World, tribe: Tribe) -> List[Player]:
    names = {name_key(member.name) for member in world.tribes.members(tribe.id)}
    return [player for player in world.players() if player.tribulle_online and name_key(player.name) in names]


def find_member(world: World, tribe: Tribe, name: str) -> Optional[Member]:
    return next((m for m in world.tribes.members(tribe.id) if name_key(m.name) == name_key(name)), None)


def several_chiefs(world: World, tribe: Tribe) -> bool:
    return sum(tribe.rank(m.rank_id).is_chief for m in world.tribes.members(tribe.id)) > 1


def valid_name(name: str, limit: int) -> bool:
    return 0 < len(name) <= limit and not FORBIDDEN_CHARACTERS.search(name)


def info(packet: Packet, found: Optional[Tuple[Tribe, Rank]]) -> Packet:
    """Tribe part of the connection info (3) and of the tribe info (89)."""
    if not found:
        return packet.utf('').int(0).utf('').int(0).utf('').int(0)
    tribe, rank = found
    return packet.utf(tribe.name).int(tribe.id).utf(tribe.greeting).int(tribe.house_map).utf(rank.name).int(rank.rights)


def send_info(player: Player) -> None:
    player.send(info(tribulle(Tribulle.TRIBE_INFO), membership(player)))


def member_row(packet: Packet, world: World, tribe: Tribe, member: Member) -> Packet:
    player = online(world, member.name)
    packet.int(member.account_id).utf(member.name).byte(player.gender if player else member.gender).int(0)
    packet.int(0 if player else max(1, member.last_seen // 60)).byte(tribe.rank(member.rank_id).position)
    return packet.int(TRANSFORMICE if player else OFFLINE).utf(location(player) if player else '')


def tribe_packet(world: World, tribe: Tribe, everyone: bool) -> Packet:
    members = [m for m in world.tribes.members(tribe.id) if everyone or online(world, m.name)]
    packet = tribulle(Tribulle.TRIBE).int(tribe.id).utf(tribe.name).utf(tribe.greeting).int(tribe.house_map)
    packet.short(len(members))
    for member in members:
        member_row(packet, world, tribe, member)
    packet.short(len(tribe.ranks))
    for rank in tribe.ranks:
        packet.utf(rank.name).int(rank.rights)
    return packet


def refresh(world: World, tribe_id: int, ranks_changed_for: Tuple[str, ...] = ()) -> None:
    """Re-sends the tribe to members with the tribe window open (the client opens the window on 130, so never
    to the others); members whose own rank changed with the window closed get their rank via 89."""
    tribe = world.tribes.get(tribe_id)
    if not tribe:
        return
    changed = {name_key(name) for name in ranks_changed_for}
    for player in online_members(world, tribe):
        if player.tribe_window is not None:
            player.send(tribe_packet(world, tribe, player.tribe_window))
        elif name_key(player.name) in changed:
            send_info(player)


def broadcast(world: World, tribe: Tribe, packet: Packet) -> None:
    for player in online_members(world, tribe):
        player.send(packet)


def on_connected(player: Player) -> None:
    found = membership(player)
    if not found:
        return
    for member in online_members(player.world, found[0]):
        if member is not player:
            member.send(tribulle(Tribulle.TRIBE_MEMBER_CONNECTED).utf(player.name))
    refresh(player.world, found[0].id)


def on_disconnected(player: Player) -> None:
    me = name_key(player.name)
    player.world.tribe_invites.pop(me, None)
    for invites in player.world.tribe_invites.values():
        invites.pop(me, None)
    found = membership(player)
    if not found:
        return
    broadcast(player.world, found[0], tribulle(Tribulle.TRIBE_MEMBER_DISCONNECTED).utf(player.name))
    refresh(player.world, found[0].id)


def on_room_changed(player: Player) -> None:
    found = membership(player)
    if not found:
        return
    tribe = found[0]
    member = find_member(player.world, tribe, player.name)
    for other in online_members(player.world, tribe):
        if member and other.tribe_window is not None:
            other.send(member_row(tribulle(Tribulle.TRIBE_MEMBER_UPDATED), player.world, tribe, member))


def create(player: Player, sequence: int, name: str) -> None:
    name = name.strip()
    code = Tribulle.CREATE_TRIBE_RESULT
    if not is_registered(player):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    if membership(player):
        return result(player, code, sequence, Tribulle.ALREADY_IN_TRIBE)
    if not valid_name(name, MAX_TRIBE_NAME):
        return result(player, code, sequence, Tribulle.INVALID_NAME)
    if player.inventory.cheese < CREATION_COST:
        return result(player, code, sequence, Tribulle.NOT_ENOUGH_CHEESE)
    try:
        tribe = player.world.tribes.create(name, player.name)
    except TribeNameTaken:
        return result(player, code, sequence, Tribulle.NAME_TAKEN)
    player.inventory.cheese -= CREATION_COST
    player.save_inventory()
    player.send(Packet(Outgoing.SHOP_CURRENCY).int(player.inventory.cheese).int(player.inventory.strawberries))
    player.world.tribes.log(tribe, tribes.CREATED, auteur=player.name, tribu=tribe.name)
    send_info(player)
    result(player, code, sequence)


def invite(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.INVITE_TO_TRIBE_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if not rank.has(tribes.INVITE):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    target = online(player.world, name)
    if not target or not is_registered(target):
        return result(player, code, sequence, Tribulle.NOT_CONNECTED)
    if membership(target):
        return result(player, code, sequence, Tribulle.ALREADY_IN_TRIBE)
    if player.world.tribes.member_count(tribe.id) >= MAX_MEMBERS:
        return result(player, code, sequence, Tribulle.LIMIT_REACHED)
    invites = player.world.tribe_invites.setdefault(name_key(target.name), {})
    if tribe.id in invites.values():
        return result(player, code, sequence, Tribulle.PROPOSAL_PENDING)
    invites[name_key(player.name)] = tribe.id
    target.send(tribulle(Tribulle.TRIBE_INVITATION).utf(player.name).utf(tribe.name))
    result(player, code, sequence)


def answer_invite(player: Player, sequence: int, inviter_name: str, accepted: int) -> None:
    code = Tribulle.ANSWER_TRIBE_INVITE_RESULT
    world = player.world
    tribe_id = world.tribe_invites.get(name_key(player.name), {}).pop(name_key(inviter_name), None)
    tribe = world.tribes.get(tribe_id) if tribe_id is not None else None
    if not tribe:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    inviter = online(world, inviter_name)
    if not accepted:
        result(player, code, sequence)
        if inviter:
            inviter.send(tribulle(Tribulle.TRIBE_INVITE_ANSWERED).utf(player.name).byte(0))
        return
    if membership(player):
        return result(player, code, sequence, Tribulle.ALREADY_IN_TRIBE)
    if world.tribes.member_count(tribe.id) >= MAX_MEMBERS:
        return result(player, code, sequence, Tribulle.LIMIT_REACHED)
    world.tribes.add_member(tribe, player.name)
    world.tribe_invites.pop(name_key(player.name), None)
    world.tribes.log(tribe, tribes.JOINED, auteur=inviter.name if inviter else inviter_name, membreAjoute=player.name)
    result(player, code, sequence)
    send_info(player)
    broadcast(world, tribe, tribulle(Tribulle.TRIBE_MEMBER_JOINED).utf(player.name))
    if inviter:
        inviter.send(tribulle(Tribulle.TRIBE_INVITE_ANSWERED).utf(player.name).byte(1))
    refresh(world, tribe.id)


def leave(player: Player, sequence: int) -> None:
    code = Tribulle.LEAVE_TRIBE_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if rank.is_chief and not several_chiefs(player.world, tribe):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    members = online_members(player.world, tribe)
    player.world.tribes.remove_member(player.name)
    player.world.tribes.log(tribe, tribes.LEFT, membreParti=player.name)
    player.tribe_window = None
    for member in members:
        member.send(tribulle(Tribulle.TRIBE_MEMBER_LEFT).utf(player.name))
    result(player, code, sequence)
    refresh(player.world, tribe.id)


def kick(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.KICK_TRIBE_MEMBER_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    member = find_member(player.world, tribe, name)
    if not rank.has(tribes.KICK) or (member and tribe.rank(member.rank_id).position >= rank.position):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if not member:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    members = online_members(player.world, tribe)
    player.world.tribes.remove_member(member.name)
    player.world.tribes.log(tribe, tribes.KICKED, auteur=player.name, membreExclu=member.name)
    kicked = online(player.world, member.name)
    if kicked:
        kicked.tribe_window = None
    for other in members:
        other.send(tribulle(Tribulle.TRIBE_MEMBER_KICKED).utf(member.name).utf(player.name))
    result(player, code, sequence)
    refresh(player.world, tribe.id)


def change_greeting(player: Player, sequence: int, greeting: str) -> None:
    code = Tribulle.CHANGE_TRIBE_GREETING_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if not rank.has(tribes.GREETING):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if len(greeting) > MAX_GREETING:
        return result(player, code, sequence, Tribulle.TOO_LONG)
    player.world.tribes.set_greeting(tribe, greeting)
    player.world.tribes.log(tribe, tribes.GREETING_CHANGED, auteur=player.name)
    broadcast(player.world, tribe, tribulle(Tribulle.TRIBE_GREETING_CHANGED).utf(player.name).utf(greeting))
    refresh(player.world, tribe.id)
    result(player, code, sequence)


def is_house_map(world: World, code: int) -> bool:
    # official: only maps exported as tribe houses (P22); we have none, so any map the server can play
    return code in VANILLA_MAPS or world.maps.get(code) is not None


def change_house_map(player: Player, sequence: int, map_code: int) -> None:
    code = Tribulle.CHANGE_TRIBE_HOUSE_MAP_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if not rank.has(tribes.HOUSE_MAP):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if not is_house_map(player.world, map_code):
        player.send(legacy_packet(Outgoing.LEGACY_TRIBE_HOUSE_MAP_ERROR, MAP_NOT_FOUND))
        return result(player, code, sequence, Tribulle.NO_RIGHTS)  # the client stays silent on 16
    player.world.tribes.set_house_map(tribe, map_code)
    player.world.tribes.log(tribe, tribes.HOUSE_CHANGED, auteur=player.name, code=map_code)
    refresh(player.world, tribe.id)
    result(player, code, sequence)
    house = player.world.rooms.get(house_name(tribe))
    if house and house.players:
        house.skip_to_map(map_code)


def open_window(player: Player, sequence: int, everyone: int) -> None:
    found = membership(player)
    if not found:
        return result(player, Tribulle.OPEN_TRIBE_RESULT, sequence, Tribulle.NOT_IN_TRIBE)
    player.tribe_window = bool(everyone)
    player.send(tribe_packet(player.world, found[0], player.tribe_window))
    result(player, Tribulle.OPEN_TRIBE_RESULT, sequence)


def close_window(player: Player, sequence: int) -> None:
    player.tribe_window = None
    result(player, Tribulle.CLOSE_TRIBE_RESULT, sequence)


def tell_rank(player: Player, tribe: Tribe, member: Member, rank: Rank) -> None:
    player.world.tribes.set_rank(member.name, rank)
    player.world.tribes.log(tribe, tribes.RANK_CHANGED, auteur=player.name, cible=member.name, rang=rank.name)
    broadcast(player.world, tribe, tribulle(Tribulle.TRIBE_RANK_CHANGED).utf(player.name).utf(member.name)
              .utf(rank.name))


def assign_rank(player: Player, sequence: int, name: str, position: int) -> None:
    code = Tribulle.ASSIGN_TRIBE_RANK_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    member = find_member(player.world, tribe, name)
    if not member or not 0 <= position < len(tribe.ranks):
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    current, new = tribe.rank(member.rank_id), tribe.ranks[position]
    if name_key(member.name) == name_key(player.name):
        allowed = rank.is_chief and several_chiefs(player.world, tribe)  # official: chiefs of a multi-chief tribe
    else:
        allowed = rank.has(tribes.ASSIGN_RANKS) and current.position < rank.position and position < rank.position
    if not allowed:
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if new.id == current.id:
        return result(player, code, sequence, Tribulle.RANK_UNCHANGED)
    tell_rank(player, tribe, member, new)
    refresh(player.world, tribe.id, (member.name,))
    result(player, code, sequence)


def rank_to_edit(player: Player, sequence: int, code: int, position: int,
                 fixed_ends: bool = True) -> Optional[Tuple[Tribe, Rank, Rank]]:
    """The caller's tribe, own rank and the rank at `position`, when they may edit it (else answers `code`).
    The new member rank (0) and the chief rank (top) are fixed unless `fixed_ends` is False."""
    found = membership(player)
    if not found:
        result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
        return None
    tribe, rank = found
    if not rank.has(tribes.EDIT_RANKS):
        result(player, code, sequence, Tribulle.NO_RIGHTS)
        return None
    lowest, highest = (1, tribe.top - 1) if fixed_ends else (0, tribe.top)
    if not lowest <= position <= highest:
        result(player, code, sequence, Tribulle.IMPOSSIBLE)
        return None
    target = tribe.ranks[position]
    if target.position >= rank.position and not rank.is_chief:
        result(player, code, sequence, Tribulle.NO_RIGHTS)
        return None
    return tribe, rank, target


def change_right(player: Player, sequence: int, position: int, right: int, remove: int) -> None:
    code = Tribulle.CHANGE_RANK_PERMISSION_RESULT
    found = rank_to_edit(player, sequence, code, position)
    if not found:
        return
    tribe, rank, target = found
    if not tribes.CHIEF <= right <= tribes.FORUM or (right == tribes.CHIEF and not rank.is_chief):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    rights = target.rights & ~(1 << right) if remove else target.rights | 1 << right
    player.world.tribes.set_rights(target, rights)
    holders = tuple(m.name for m in player.world.tribes.members(tribe.id) if m.rank_id == target.id)
    refresh(player.world, tribe.id, holders)
    result(player, code, sequence)


def check_rank_name(tribe: Tribe, name: str, renamed: Optional[Rank] = None) -> int:
    if not valid_name(name, MAX_RANK_NAME):
        return Tribulle.INVALID_NAME
    if any(r.name.lower() == name.lower() and r is not renamed for r in tribe.ranks):
        return Tribulle.NAME_TAKEN
    return Tribulle.SUCCESS


def rename_rank(player: Player, sequence: int, position: int, name: str) -> None:
    code = Tribulle.RENAME_TRIBE_RANK_RESULT
    found = rank_to_edit(player, sequence, code, position, fixed_ends=False)
    if not found:
        return
    tribe, _, target = found
    name = name.strip()
    outcome = check_rank_name(tribe, name, target)
    if outcome != Tribulle.SUCCESS:
        return result(player, code, sequence, outcome)
    player.world.tribes.rename_rank(target, name)
    holders = tuple(m.name for m in player.world.tribes.members(tribe.id) if m.rank_id == target.id)
    refresh(player.world, tribe.id, holders)
    result(player, code, sequence)


def add_rank(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.ADD_TRIBE_RANK_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if not rank.has(tribes.EDIT_RANKS):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    name = name.strip()
    outcome = check_rank_name(tribe, name)
    if outcome == Tribulle.SUCCESS and len(tribe.ranks) >= MAX_RANKS:
        outcome = Tribulle.LIMIT_REACHED
    if outcome != Tribulle.SUCCESS:
        return result(player, code, sequence, outcome)
    player.world.tribes.add_rank(tribe, name)
    refresh(player.world, tribe.id)
    result(player, code, sequence)


def delete_rank(player: Player, sequence: int, position: int) -> None:
    code = Tribulle.DELETE_TRIBE_RANK_RESULT
    found = rank_to_edit(player, sequence, code, position)
    if not found:
        return
    tribe, _, target = found
    demoted = player.world.tribes.delete_rank(tribe, target)
    refresh(player.world, tribe.id, tuple(demoted))
    result(player, code, sequence)


def swap_ranks(player: Player, sequence: int, first: int, second: int) -> None:
    code = Tribulle.SWAP_TRIBE_RANKS_RESULT
    found = rank_to_edit(player, sequence, code, first)
    if not found:
        return
    if abs(first - second) != 1:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    other = rank_to_edit(player, sequence, code, second)
    if not other:
        return
    player.world.tribes.swap_ranks(found[2], other[2])
    refresh(player.world, found[0].id)
    result(player, code, sequence)


def designate_chief(player: Player, sequence: int, name: str) -> None:
    code = Tribulle.DESIGNATE_TRIBE_CHIEF_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if not rank.is_chief or several_chiefs(player.world, tribe):
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    member = find_member(player.world, tribe, name)
    me = find_member(player.world, tribe, player.name)
    if not member or not me or member == me:
        return result(player, code, sequence, Tribulle.IMPOSSIBLE)
    tell_rank(player, tribe, member, tribe.ranks[tribe.top])
    tell_rank(player, tribe, me, tribe.ranks[tribe.top - 1])
    refresh(player.world, tribe.id, (member.name, me.name))
    result(player, code, sequence)


def dissolve(player: Player, sequence: int) -> None:
    code = Tribulle.DISSOLVE_TRIBE_RESULT
    found = membership(player)
    if not found:
        return result(player, code, sequence, Tribulle.NOT_IN_TRIBE)
    tribe, rank = found
    if not rank.is_chief:
        return result(player, code, sequence, Tribulle.NO_RIGHTS)
    if several_chiefs(player.world, tribe):
        return result(player, code, sequence, Tribulle.SEVERAL_CHIEFS)
    members = online_members(player.world, tribe)
    player.world.tribes.dissolve(tribe)
    for member in members:
        member.tribe_window = None
        # "left the tribe" with their own name closes the tribe tab and window
        member.send(tribulle(Tribulle.TRIBE_MEMBER_LEFT).utf(member.name))
        send_info(member)
        if member is not player:
            send_translated(member, 'chat.tribu.signaleDissolutionTribu')
    result(player, code, sequence)


def history(player: Player, sequence: int, start: int, count: int) -> None:
    found = membership(player)
    entries, total = player.world.tribes.history(found[0], start, count) if found else ([], 0)
    packet = tribulle(Tribulle.TRIBE_HISTORY_RESULT).int(sequence).short(len(entries))
    for entry in entries:
        packet.int(entry.time // 60).int(entry.kind).utf(entry.payload)
    player.send(packet.int(total))


def message(player: Player, sequence: int, text: str) -> None:
    code = Tribulle.TRIBE_MESSAGE_RESULT
    found = membership(player)
    text = text.strip()
    outcome = (Tribulle.NOT_IN_TRIBE if not found else Tribulle.MUTED if is_muted(player) else
               Tribulle.TOO_LONG if len(text) > MAX_MESSAGE else Tribulle.SUCCESS)
    result(player, code, sequence, outcome)
    if found and outcome == Tribulle.SUCCESS and text:
        broadcast(player.world, found[0], tribulle(Tribulle.TRIBE_MESSAGE).utf(player.name).utf(text))


def house_name(tribe: Tribe) -> str:
    return HOUSE_PREFIX + tribe.name


def house_tribe(room: Room) -> Optional[Tribe]:
    return room.world.tribes.find(room.short_name[len(HOUSE_PREFIX):]) if room.is_tribe_house else None


def has_house_right(player: Player, right: int) -> bool:
    """Tribe members whose rank has `right`, in their own tribe house."""
    found = membership(player)
    tribe = house_tribe(player.room) if player.room else None
    return bool(found and tribe and found[0].id == tribe.id and found[1].has(right))


def may_enter(player: Player, room_key: str) -> bool:
    if not room_key.startswith(HOUSE_PREFIX):
        return True
    found = membership(player)
    if found and house_name(found[0]).lower() == room_key.lower():
        return True
    tribe = player.world.tribes.find(room_key[len(HOUSE_PREFIX):])
    return bool(tribe and tribe.id in player.world.house_invites.get(name_key(player.name), set()))


REQUESTS = {
    Tribulle.CREATE_TRIBE: lambda p, r: create(p, r.int(), r.utf()),
    Tribulle.INVITE_TO_TRIBE: lambda p, r: invite(p, r.int(), r.utf()),
    Tribulle.ANSWER_TRIBE_INVITE: lambda p, r: answer_invite(p, r.int(), r.utf(), r.byte()),
    Tribulle.LEAVE_TRIBE: lambda p, r: leave(p, r.int()),
    Tribulle.KICK_TRIBE_MEMBER: lambda p, r: kick(p, r.int(), r.utf()),
    Tribulle.CHANGE_TRIBE_GREETING: lambda p, r: change_greeting(p, r.int(), r.utf()),
    Tribulle.CHANGE_TRIBE_HOUSE_MAP: lambda p, r: change_house_map(p, r.int(), r.int()),
    Tribulle.OPEN_TRIBE: lambda p, r: open_window(p, r.int(), r.byte()),
    Tribulle.CLOSE_TRIBE: lambda p, r: close_window(p, r.int()),
    Tribulle.ASSIGN_TRIBE_RANK: lambda p, r: assign_rank(p, r.int(), r.utf(), r.byte()),
    Tribulle.CHANGE_RANK_PERMISSION: lambda p, r: change_right(p, r.int(), r.byte(), r.int(), r.byte()),
    Tribulle.RENAME_TRIBE_RANK: lambda p, r: rename_rank(p, r.int(), r.byte(), r.utf()),
    Tribulle.ADD_TRIBE_RANK: lambda p, r: add_rank(p, r.int(), r.utf()),
    Tribulle.DELETE_TRIBE_RANK: lambda p, r: delete_rank(p, r.int(), r.byte()),
    Tribulle.SWAP_TRIBE_RANKS: lambda p, r: swap_ranks(p, r.int(), r.byte(), r.byte()),
    Tribulle.DESIGNATE_TRIBE_CHIEF: lambda p, r: designate_chief(p, r.int(), r.utf()),
    Tribulle.DISSOLVE_TRIBE: lambda p, r: dissolve(p, r.int()),
    Tribulle.TRIBE_HISTORY: lambda p, r: history(p, r.int(), r.int(), r.int()),
    Tribulle.SEND_TRIBE_MESSAGE: lambda p, r: message(p, r.int(), r.utf()),
}


def handle(player: Player, code: int, packet: PacketReader) -> bool:
    request = REQUESTS.get(code)
    if request:
        request(player, packet)
    return request is not None
