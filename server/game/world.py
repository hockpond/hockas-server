"""Server-wide state: rooms, player ids, the accounts, tribes and the shop catalog."""
from __future__ import annotations

import asyncio
import itertools
from typing import TYPE_CHECKING, Dict, Iterator, Optional, Set

from server.accounts.nicknames import name_key
from server.accounts.store import Accounts
from server.fashion.store import Fashion
from server.game.maps import Maps
from server.game.room import Room
from server.net.security import Throttle
from server.shop.catalog import Catalog
from server.shop.gift_codes import GiftCodes
from server.social.chat import Channels
from server.tribes.store import Tribes

if TYPE_CHECKING:
    from server.game.player import Player

CONCURRENT_PASSWORD_CHECKS = 2


class World:
    def __init__(self, accounts: Accounts, catalog: Catalog, maps: Optional[Maps] = None,
                 throttle: Optional[Throttle] = None):
        self.accounts, self.catalog = accounts, catalog
        self.throttle = throttle or Throttle()
        self.password_checks = asyncio.Semaphore(CONCURRENT_PASSWORD_CHECKS)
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
        key = name_key(name)
        return next((player for player in self.players() if name_key(player.name) == key), None)

    def room(self, name: str) -> Room:
        if name not in self.rooms:
            self.rooms[name] = Room(self, name)
        return self.rooms[name]
