"""Who belongs to which tribe, and which members are online."""

from __future__ import annotations

from typing import TYPE_CHECKING, List, Optional

from server.accounts.nicknames import name_key
from server.social.tribulle import is_registered
from server.tribes.store import Member, Membership, Tribe

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World


def membership(player: Player) -> Optional[Membership]:
    return player.world.tribes.membership(player.name) if is_registered(player) else None


def online(world: World, name: str) -> Optional[Player]:
    player = world.find_player(name)
    return player if player and player.tribulle_online else None


def online_members(world: World, tribe: Tribe) -> List[Player]:
    names = {name_key(member.name) for member in world.tribes.members(tribe.id)}
    return [player for player in world.players() if player.tribulle_online and name_key(player.name) in names]


def find_member(world: World, tribe: Tribe, name: str) -> Optional[Member]:
    key = name_key(name)
    return next((member for member in world.tribes.members(tribe.id) if name_key(member.name) == key), None)


def several_chiefs(world: World, tribe: Tribe) -> bool:
    return sum(tribe.rank(member.rank_id).is_chief for member in world.tribes.members(tribe.id)) > 1
