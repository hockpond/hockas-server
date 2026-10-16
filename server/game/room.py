"""A room and its round loop: map rotation, player list, shaman pick, countdown, round end."""

from __future__ import annotations

import asyncio
import math
import random
import re
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Set

from server.accounts.nicknames import name_key
from server.consumables.items import pet_packet
from server.funcorp.effects import FunCorp
from server.game import communities, maps
from server.game.maps import RACING, VANILLA, CustomMap
from server.game.messages import broadcast_translated
from server.net.opcodes import Outgoing
from server.net.protocol import Packet, legacy_packet
from server.progression.rewards import add_first, gain_xp, record_stats
from server.progression.rules import XP_PER_SURVIVAL

if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World

DEFAULT_ROOM = '1'
RACING_ROUNDS = 10
RACING_POINTS = {1: 4, 2: 3, 3: 2}
RACING_OTHER_POINTS = 1
HURRY_SECONDS = 20
HURRY_BELOW_ALIVE = 3
COUNTDOWN_SECONDS = 3
VANILLA_MAPS = range(0, 211)
OFFICIAL_ROOM = re.compile(r'(vanilla|survivor|racing|bootcamp|defilante|music|village)?\d+', re.I)
MODES = ('bootcamp', 'vanilla', 'survivor', 'racing', 'defilante')  # official priority when a name has several
BAN_VOTES = 8
INTERNATIONAL_FLAG = 'INT'
BAN_SECONDS = 3600
SNOW_SECONDS = 60
SURVIVOR_DEATH_POINTS = 1
SURVIVOR_ALIVE_POINTS = 10
TRIBE_HOUSE_PREFIX = '*\x03'
RESPAWN_SECONDS = 2
ROUND_CODES = 128


# soulmate maps link mice two by two in player-list order
def soulmates_first(players: List[Player]) -> List[Player]:
    by_name = {name_key(player.name): player for player in players}
    couples: List[Player] = []
    for player in players:
        mate = by_name.get(name_key(player.soulmate)) if player.soulmate else None
        if mate and mate is not player and player not in couples and mate not in couples:
            couples += [player, mate]
    return couples + [player for player in players if player not in couples]


def player_joined_packet(player: Player) -> Packet:
    return Packet(Outgoing.PLAYER_JOINED).raw(player.player_info()).bool(False).bool(True)


class Room:
    def __init__(self, world: World, name: str):
        self.world, self.name = world, name
        self.community, self.short_name = communities.split_room(name)
        self.players: List[Player] = []
        self.round_code = 0
        self.map_code = 0
        self.custom_map: Optional[CustomMap] = None
        self.game_round = 0
        self.rotation_slot = -1
        self.forced_next_map: Optional[int] = None
        self.queued_map: Optional[int] = None
        self.next_shaman: Optional[str] = None
        self.sync_player: Optional[Player] = None
        self.password = ''
        self.creator: Optional[str] = None
        self.ban_votes: Dict[str, Set[str]] = {}
        self.banned_until: Dict[str, float] = {}
        self.round_started_at = time.monotonic()
        self.round_ends_at = self.round_started_at + maps.round_seconds(VANILLA)
        self.finished_count = 0
        self.round_over = asyncio.Event()
        self.funcorp = FunCorp(self)
        self.round_task = asyncio.create_task(self.run_rounds())

    @property
    def is_official(self) -> bool:
        return OFFICIAL_ROOM.fullmatch(self.short_name.lstrip('*')) is not None

    @property
    def is_tribe_house(self) -> bool:
        return self.short_name.startswith(TRIBE_HOUSE_PREFIX)

    def house_map(self) -> int:
        tribe = self.world.tribes.find(self.short_name[len(TRIBE_HOUSE_PREFIX) :])
        return tribe.house_map if tribe else maps.DEFAULT_TRIBE_HOUSE_MAP

    @property
    def mode(self) -> str:
        if self.is_tribe_house:
            return 'tribehouse'
        name = self.short_name.lower()
        return next((mode for mode in MODES if mode in name), 'normal')

    @property
    def is_racing(self) -> bool:
        return self.mode == 'racing'

    @property
    def is_bootcamp(self) -> bool:
        return self.mode == 'bootcamp'

    @property
    def is_survivor(self) -> bool:
        return self.mode == 'survivor'

    @property
    def is_defilante(self) -> bool:
        return self.mode == 'defilante'

    @property
    def is_points_game(self) -> bool:
        return self.is_racing or self.is_defilante

    @property
    def map_category(self) -> int:
        return self.custom_map.category if self.custom_map else VANILLA

    @property
    def round_seconds(self) -> int:
        return maps.round_seconds(self.map_category)

    def owner_name(self) -> Optional[str]:
        match = re.fullmatch(r'\*?strm_(.+)', self.short_name, re.I)
        return name_key(match[1]) if match else None

    def is_banned(self, name: str) -> bool:
        return self.banned_until.get(name_key(name), 0) > time.monotonic()

    def ban(self, name: str) -> None:
        key = name_key(name)
        self.banned_until[key] = time.monotonic() + BAN_SECONDS
        self.ban_votes.pop(key, None)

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
            await self.wait_for_round_end()
            self.end_round()
            if self.is_points_game:
                self.end_game_round()
            countdown = self.forced_next_map is None
        self.world.rooms.pop(self.name, None)

    async def wait_for_round_end(self) -> None:
        while not self.round_over.is_set():
            remaining = self.round_ends_at - time.monotonic()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self.round_over.wait(), min(remaining, 1))
            except asyncio.TimeoutError:
                pass

    def shamans(self) -> List[Player]:
        return [player for player in self.players if player.is_shaman]

    def points_leader(self) -> Optional[Player]:
        leader = max(self.players, key=lambda player: player.score, default=None)
        return leader if leader and leader.score > 0 else None

    def end_round(self) -> None:
        if not self.is_survivor:
            return
        survivors = [player for player in self.players if player.is_playing and not player.is_shaman]
        for player in survivors:
            player.score += SURVIVOR_ALIVE_POINTS
            record_stats(player, survivor_survived=1)
            gain_xp(player, XP_PER_SURVIVAL)
        if not survivors and any(not player.is_shaman for player in self.players):
            for shaman in self.shamans():
                gain_xp(shaman, XP_PER_SURVIVAL)

    def end_game_round(self) -> None:
        """Racing and défilante games are 10 rounds; the best score is announced after the last one
        (a défilante win counts as a first)."""
        self.game_round += 1
        if self.game_round >= RACING_ROUNDS:
            leader = self.points_leader()
            if leader:
                broadcast_translated(self, 'MeilleurJoueur', leader.name, color='N')
                if self.is_defilante:
                    add_first(leader)
            self.game_round = 0
            for player in self.players:
                player.score = 0

    def hole_points(self, place: int, normal_points: Dict[int, int], other_points: int) -> int:
        if self.is_points_game:
            return RACING_POINTS.get(place, RACING_OTHER_POINTS)
        return normal_points.get(place, other_points)

    def hurry(self) -> None:
        """At most 20 seconds remain once: racing/défilante have fewer than 3 mice playing, a défilante mouse
        reached the hole, or every survivor shaman is dead."""
        if self.should_hurry() and self.round_ends_at - time.monotonic() > HURRY_SECONDS:
            self.set_round_time(HURRY_SECONDS)

    def should_hurry(self) -> bool:
        if self.is_points_game:
            return self.alive_count() < HURRY_BELOW_ALIVE or (self.is_defilante and self.finished_count > 0)
        if self.is_survivor:
            shamans = self.shamans()
            return bool(shamans) and not any(shaman.is_playing for shaman in shamans)
        return False

    def record_round_start(self) -> None:
        for player in self.players:
            if self.is_survivor:
                record_stats(player, survivor_rounds=1, survivor_shaman=int(player.is_shaman))
            elif self.is_racing:
                record_stats(player, racing_rounds=1)
            elif self.is_defilante:
                record_stats(player, defilante_rounds=1)

    def record_death(self, player: Player) -> None:
        if self.is_survivor and not player.is_shaman:
            player.score += SURVIVOR_DEATH_POINTS
            for shaman in self.shamans():
                record_stats(shaman, survivor_kills=1)

    def record_finish(self, player: Player, place: int) -> None:
        if self.is_bootcamp and player.has_cheese:
            record_stats(player, bootcamp=1)
        elif self.is_racing:
            record_stats(player, racing_finished=1, racing_firsts=int(place == 1), racing_podiums=int(place <= 3))
        elif self.is_defilante:
            record_stats(player, defilante_finished=1, defilante_points=player.round_points)

    def collect_bonus(self, player: Player, bonus_id: int) -> None:
        if self.is_defilante and player.is_playing and bonus_id not in player.collected_bonuses:
            player.collected_bonuses.add(bonus_id)
            player.score += 1
            player.round_points += 1
            self.broadcast(Packet(Outgoing.PLAYER_SCORE).int(player.id).short(player.score))

    def pick_map(self) -> int:
        """Next slot of the mode's rotation; a slot with no extracted maps plays a vanilla map."""
        if self.is_tribe_house:
            return self.house_map()
        rotation = maps.ROTATIONS[self.mode]
        self.rotation_slot = (self.rotation_slot + 1) % len(rotation)
        codes = [custom_map.code for custom_map in self.world.maps.in_categories(rotation[self.rotation_slot])]
        if len(codes) > 1 and self.map_code in codes:
            codes.remove(self.map_code)
        return random.choice(codes) if codes else random.choice(VANILLA_MAPS)

    def pick_shamans(self, chosen: Optional[Player]) -> None:
        if self.is_tribe_house:  # only a /ch shaman there
            if chosen:
                chosen.is_shaman = True
            return
        count = min(maps.shamans(self.map_category), len(self.players) - 1)
        if count <= 0:
            return
        ranked = sorted(self.players, key=lambda player: (player is not chosen, -player.score, random.random()))
        for player in ranked[:count]:
            player.is_shaman = True

    def respawn_later(self, player: Player) -> None:
        """Bootcamp and tribe houses: mice come back at the start 2 seconds after dying or entering the hole."""
        if self.is_bootcamp or self.is_tribe_house:
            asyncio.get_running_loop().call_later(RESPAWN_SECONDS, self.bring_back, player, self.round_code)

    def bring_back(self, player: Player, round_code: int) -> None:
        if player.room is self and round_code == self.round_code and not player.is_playing:
            player.is_dead = player.has_finished = player.has_cheese = False
            self.broadcast(player_joined_packet(player))

    def set_round_time(self, seconds: int) -> None:
        self.round_ends_at = time.monotonic() + seconds
        self.broadcast(Packet(Outgoing.ROUND_TIME).short(seconds))

    def next_map_code(self) -> int:
        if self.forced_next_map is not None:
            return self.forced_next_map
        if self.queued_map is not None:
            return self.queued_map
        return self.pick_map()

    def take_next_shaman(self) -> Optional[Player]:
        wanted, self.next_shaman = self.next_shaman, None
        if not wanted:
            return None
        return next((player for player in self.players if name_key(player.name) == name_key(wanted)), None)

    def start_round(self, countdown: bool) -> None:
        self.round_code = (self.round_code + 1) % ROUND_CODES
        self.map_code = self.next_map_code()
        self.custom_map = self.world.maps.get(self.map_code)
        if self.is_tribe_house and self.map_code == maps.DEFAULT_TRIBE_HOUSE_MAP and not self.custom_map:
            self.custom_map = maps.default_tribe_house()
        self.forced_next_map = self.queued_map = None
        self.round_started_at = time.monotonic() + countdown * COUNTDOWN_SECONDS
        # a tribe house keeps its map until /np
        self.round_ends_at = math.inf if self.is_tribe_house else self.round_started_at + self.round_seconds
        self.finished_count = 0
        self.round_over.clear()
        for player in self.players:
            player.reset_round_state()
        self.pick_shamans(self.take_next_shaman())
        self.record_round_start()
        if self.sync_player not in self.players:
            self.sync_player = self.players[0] if self.players else None
        for player in self.players:
            self.send_round_state(player, countdown)
        self.send_sync()
        self.funcorp.apply()

    def set_sync(self, player: Player) -> None:
        self.sync_player = player
        self.send_sync()

    def send_sync(self) -> None:
        if self.sync_player:
            self.broadcast(legacy_packet(Outgoing.LEGACY_SYNC, self.sync_player.id))

    async def snow(self) -> None:
        self.broadcast(Packet(Outgoing.SNOW).byte(1).short(10))
        await asyncio.sleep(SNOW_SECONDS)
        self.broadcast(Packet(Outgoing.SNOW).byte(0).short(0))

    def skip_to_map(self, map_code: int) -> None:
        self.forced_next_map = map_code
        self.round_over.set()

    def new_map_packet(self) -> Packet:
        packet = Packet(Outgoing.NEW_MAP).int(self.map_code).short(len(self.players)).byte(self.round_code)
        if self.custom_map:
            category = RACING if self.custom_map.is_racing else max(self.custom_map.category, 0)
            packet.int(len(self.custom_map.compressed)).raw(self.custom_map.compressed)
            packet.utf(self.custom_map.author).byte(category)
        else:
            packet.int(0).utf('').byte(0)  # no XML: vanilla map built into the client
        return packet.bool(False).bool(False).bool(False).bool(False).int(0)

    def seconds_left(self) -> int:
        if math.isinf(self.round_ends_at):
            return 0
        return max(1, int(self.round_ends_at - time.monotonic()))

    def send_round_state(self, player: Player, countdown: bool = False) -> None:
        player.send(self.new_map_packet())
        player.send(
            Packet(Outgoing.PLAYER_LIST)
            .short(len(self.players))
            .raw(b''.join(other.player_info() for other in soulmates_first(self.players)))
        )
        for pet in filter(None, map(pet_packet, self.players)):
            player.send(pet)
        shaman_ids = [shaman.id for shaman in self.shamans()] + [0, 0]
        player.send(
            Packet(Outgoing.SHAMAN_INFO)
            .int(shaman_ids[0])
            .int(shaman_ids[1])
            .byte(0)
            .byte(0)
            .short(0)
            .short(0)
            .short(0)
            .short(0)
            .bool(False)
            .bool(False)
        )
        if self.is_points_game:
            leader = self.points_leader()
            player.send(Packet(Outgoing.ROUND_COUNTER).byte(self.game_round).int(leader.id if leader else 0))
        player.send(Packet(Outgoing.ROUND_TIME).short(self.seconds_left()))
        player.send(Packet(Outgoing.START_ROUND).bool(countdown))

    def add_player(self, player: Player) -> None:
        if self.creator is None:
            self.creator = name_key(player.name)
        self.players.append(player)
        player.room = self
        player.reset_round_state()
        # mid-round joiners spectate until the next round, except where mice respawn
        player.is_dead = len(self.players) > 1 and not self.is_tribe_house
        flag = communities.flag(self.community) if self.community else INTERNATIONAL_FLAG
        player.send(Packet(Outgoing.JOINED_ROOM).bool(self.is_official).utf(self.name).utf(flag))
        if len(self.players) == 1:
            if self.round_task.done():
                self.round_task = asyncio.create_task(self.run_rounds())
            return
        self.send_round_state(player)
        self.broadcast(player_joined_packet(player), except_player=player)
        self.broadcast_pet(player)
        self.funcorp.apply(player)

    def respawn(self, player: Player) -> None:
        """Recreates the mouse at the spawn point so look and name changes show at once."""
        if player.is_playing:
            self.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_LEFT, player.id))
            self.broadcast(player_joined_packet(player))
            self.broadcast_pet(player)

    def broadcast_pet(self, player: Player) -> None:
        pet = pet_packet(player)
        if pet:
            self.broadcast(pet)

    def remove_player(self, player: Player) -> None:
        self.players.remove(player)
        self.funcorp.forget(player)
        if not self.players:
            self.funcorp.active = False
        if self.sync_player is player:
            self.sync_player = self.players[0] if self.players else None
            self.send_sync()
        self.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_LEFT, player.id))
        self.end_round_if_everyone_done()

    def alive_count(self) -> int:
        return sum(player.is_playing for player in self.players)

    def end_round_if_everyone_done(self) -> None:
        """The round ends once no non-shaman mouse is still playing; a lone shaman never blocks it.
        Bootcamp mice respawn, so there only the timer ends the round; a tribe house only changes map on /np."""
        if (self.is_bootcamp or self.is_tribe_house) and self.players:
            return
        if not any(player.is_playing and not player.is_shaman for player in self.players):
            self.round_over.set()
