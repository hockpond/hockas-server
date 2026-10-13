"""Server-wide state: rooms, player ids, the account store and the shop catalog."""
from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Dict, Iterator, Optional, Set

from catalog import Catalog
from room import Room
from store import AccountStore

if TYPE_CHECKING:
    from player import Player


class World:
    def __init__(self, store: AccountStore, catalog: Catalog):
        self.store, self.catalog = store, catalog
        self.rooms: Dict[str, Room] = {}
        self._player_ids = itertools.count(1)

    def next_player_id(self) -> int:
        return next(self._player_ids)

    def players(self) -> Iterator[Player]:
        for room in self.rooms.values():
            yield from room.players

    def online_names(self) -> Set[str]:
        return {player.name for player in self.players()}

    def find_player(self, name: str) -> Optional[Player]:
        return next((player for player in self.players() if player.name == name), None)

    def room(self, name: str) -> Room:
        if name not in self.rooms:
            self.rooms[name] = Room(self, name)
        return self.rooms[name]
