"""Server-wide state: rooms, player ids, the accounts, tribes and the shop catalog."""
from __future__ import annotations

import asyncio
import itertools
from typing import TYPE_CHECKING, Dict, Iterator, Optional, Set

from catalog import Catalog
from room import Room
from accounts import Accounts
from fashion import Fashion
from gift_codes import GiftCodes
from maps import Maps
from social import Channels
from tribes import Tribes
from security import Throttle
from nicknames import name_key

if TYPE_CHECKING:
    from player import Player


class World:
    def __init__(self, accounts: Accounts, catalog: Catalog, maps: Optional[Maps] = None,
                 throttle: Optional[Throttle] = None):
        self.accounts, self.catalog = accounts, catalog
        self.throttle = throttle or Throttle()
        self.password_checks = asyncio.Semaphore(2)
        self.maps = maps or Maps()
        self.fashion = Fashion(accounts.path)
        self.gift_codes = GiftCodes(accounts.path)
        self.tribes = Tribes(accounts.path)
        self.rooms: Dict[str, Room] = {}
        self._player_ids = itertools.count(1)
        self.stopped = asyncio.Event()
        self.channels = Channels()
        self.proposals: Dict[str, str] = {}
        self.tribe_invites: Dict[str, Dict[str, int]] = {}  # invitee -> inviter -> tribe id
        self.house_invites: Dict[str, Set[int]] = {}  # guest -> tribe ids
        self.trade_requests: Dict[int, int] = {}
        self.shutdown_task: Optional[asyncio.Task] = None

    def next_player_id(self) -> int:
        return next(self._player_ids)

    def players(self) -> Iterator[Player]:
        for room in self.rooms.values():
            yield from room.players

    def online_names(self) -> Set[str]:
        return {player.name for player in self.players()}

    def is_online(self, name: str) -> bool:
        return self.find_player(name) is not None

    def find_player(self, name: str) -> Optional[Player]:
        name = name_key(name)
        return next((player for player in self.players() if name_key(player.name) == name), None)

    def room(self, name: str) -> Room:
        if name not in self.rooms:
            self.rooms[name] = Room(self, name)
        return self.rooms[name]
