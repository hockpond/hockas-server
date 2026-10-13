"""A room and its round loop: map rotation, player list, shaman pick, countdown, round end."""
from __future__ import annotations

import asyncio
import random
import time
from typing import TYPE_CHECKING, List, Optional

from opcodes import Outgoing
from protocol import Packet, legacy_packet

if TYPE_CHECKING:
    from player import Player
    from world import World

ROUND_SECONDS = 120
COUNTDOWN_SECONDS = 3
VANILLA_MAPS = range(0, 211)


class Room:
    def __init__(self, world: World, name: str):
        self.world, self.name = world, name
        self.players: List[Player] = []
        self.round_code = 0
        self.map_code = 0
        self.forced_next_map: Optional[int] = None
        self.round_started_at = time.monotonic()
        self.finished_count = 0
        self.round_over = asyncio.Event()
        self.round_task = asyncio.create_task(self.run_rounds())

    def broadcast(self, packet: Packet, except_player: Optional[Player] = None) -> None:
        for player in self.players:
            if player is not except_player:
                player.send(packet)

    async def run_rounds(self) -> None:
        """Round end (everyone done or timeout) loads the next map at once behind the 3 2 1 countdown;
        /np (forced_next_map) skips the countdown."""
        countdown = False
        while self.players:
            self.start_round(countdown)
            if countdown:
                await asyncio.sleep(COUNTDOWN_SECONDS)
                self.broadcast(Packet(Outgoing.START_ROUND).bool(False))
            try:
                await asyncio.wait_for(self.round_over.wait(), ROUND_SECONDS)
            except asyncio.TimeoutError:
                pass
            countdown = self.forced_next_map is None
        self.world.rooms.pop(self.name, None)

    def start_round(self, countdown: bool) -> None:
        self.round_code = (self.round_code + 1) % 128
        self.map_code = self.forced_next_map if self.forced_next_map is not None else random.choice(VANILLA_MAPS)
        self.forced_next_map = None
        self.round_started_at = time.monotonic() + countdown * COUNTDOWN_SECONDS
        self.finished_count = 0
        self.round_over.clear()
        for player in self.players:
            player.reset_round_state()
        if len(self.players) > 1:
            max(self.players, key=lambda p: (p.score, random.random())).is_shaman = True
        for player in self.players:
            self.send_round_state(player, countdown)

    def skip_to_map(self, map_code: int) -> None:
        self.forced_next_map = map_code
        self.round_over.set()

    def send_round_state(self, player: Player, countdown: bool = False) -> None:
        seconds_left = max(1, int(ROUND_SECONDS - (time.monotonic() - self.round_started_at)))
        player.send(Packet(Outgoing.NEW_MAP).int(self.map_code).short(len(self.players)).byte(self.round_code)
                    .int(0)            # map XML length: 0 = vanilla map built into the client
                    .utf('')           # map author
                    .byte(0)           # map category
                    .bool(False).bool(False).bool(False).bool(False).int(0))
        player.send(Packet(Outgoing.PLAYER_LIST).short(len(self.players))
                    .raw(b''.join(p.player_info() for p in self.players)))
        shaman_id = next((p.id for p in self.players if p.is_shaman), 0)
        player.send(Packet(Outgoing.SHAMAN_INFO).int(shaman_id).int(0)  # second shaman id
                    .byte(0).byte(0).short(0).short(0).short(0).short(0).bool(False).bool(False))
        player.send(Packet(Outgoing.ROUND_TIME).short(seconds_left))
        player.send(Packet(Outgoing.START_ROUND).bool(countdown))

    def add_player(self, player: Player) -> None:
        self.players.append(player)
        player.room = self
        player.reset_round_state()
        player.is_dead = len(self.players) > 1  # mid-round joiners spectate until the next round
        player.send(Packet(Outgoing.JOINED_ROOM).bool(False).utf(self.name).utf(''))
        if len(self.players) == 1:
            if self.round_task.done():
                self.round_task = asyncio.create_task(self.run_rounds())
            return
        self.send_round_state(player)
        self.broadcast(Packet(Outgoing.PLAYER_JOINED).raw(player.player_info()).bool(False).bool(True),
                       except_player=player)

    def remove_player(self, player: Player) -> None:
        self.players.remove(player)
        self.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_LEFT, player.id))
        self.end_round_if_everyone_done()

    def alive_count(self) -> int:
        return sum(p.is_playing for p in self.players)

    def end_round_if_everyone_done(self) -> None:
        """The round ends once no non-shaman mouse is still playing; a lone shaman never blocks it."""
        if not any(p.is_playing and not p.is_shaman for p in self.players):
            self.round_over.set()
