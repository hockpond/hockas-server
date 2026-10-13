"""Rooms and the round loop: map rotation, player list, shaman pick, round end."""
import asyncio, random, time

from protocol import Packet, legacy_packet

ROUND_SECONDS = 120
COUNTDOWN_SECONDS = 3
VANILLA_MAPS = range(0, 211)  # ponytail: assumes every code in this range is a built-in map; prune if one fails to load

JOINED_ROOM = (5, 21)
NEW_MAP = (5, 2)
PLAYER_LIST = (144, 1)
PLAYER_JOINED = (144, 2)
SHAMAN_INFO = (8, 11)
ROUND_TIME = (5, 22)
START_ROUND = (5, 10)
LEGACY_PLAYER_LEFT = (8, 7)

rooms = {}


class Room:
    def __init__(self, name):
        self.name, self.players, self.round_code, self.forced_next_map = name, [], 0, None
        self.round_over = asyncio.Event()
        self.round_task = asyncio.create_task(self.run_rounds())

    def broadcast(self, packet, except_player=None):
        for player in self.players:
            if player is not except_player:
                player.send(packet)

    async def run_rounds(self):
        countdown = False
        while self.players:
            self.start_round(countdown)
            if countdown:
                await asyncio.sleep(COUNTDOWN_SECONDS)
                self.broadcast(Packet(START_ROUND).bool(False))
            try:
                await asyncio.wait_for(self.round_over.wait(), ROUND_SECONDS)
            except asyncio.TimeoutError:
                pass
            countdown = self.forced_next_map is None
        rooms.pop(self.name, None)

    def start_round(self, countdown):
        self.round_code = (self.round_code + 1) % 128
        self.map_code = self.forced_next_map if self.forced_next_map is not None else random.choice(VANILLA_MAPS)
        self.forced_next_map = None
        self.round_started_at, self.finished_count = time.monotonic() + countdown * COUNTDOWN_SECONDS, 0
        self.round_over.clear()
        for player in self.players:
            player.is_dead = player.has_finished = player.has_cheese = player.is_shaman = False
        if len(self.players) > 1:
            max(self.players, key=lambda p: (p.score, random.random())).is_shaman = True
        for player in self.players:
            self.send_round_state(player, countdown)

    def send_round_state(self, player, countdown=False):
        seconds_left = max(1, int(ROUND_SECONDS - (time.monotonic() - self.round_started_at)))
        player.send(Packet(NEW_MAP).int(self.map_code).short(len(self.players)).byte(self.round_code)
                    .int(0)            # map XML length: 0 = vanilla map built into the client
                    .utf('')           # map author
                    .byte(0)           # map category
                    .bool(False).bool(False).bool(False).bool(False).int(0))
        player.send(Packet(PLAYER_LIST).short(len(self.players)).raw(b''.join(p.player_info() for p in self.players)))
        shaman_id = next((p.id for p in self.players if p.is_shaman), 0)
        player.send(Packet(SHAMAN_INFO).int(shaman_id).int(0)  # second shaman id
                    .byte(0).byte(0).short(0).short(0).short(0).short(0).bool(False).bool(False))
        player.send(Packet(ROUND_TIME).short(seconds_left))
        player.send(Packet(START_ROUND).bool(countdown))

    def add_player(self, player):
        self.players.append(player)
        player.room = self
        player.is_dead = len(self.players) > 1  # ponytail: mid-round joiners spectate until next round
        player.has_finished = player.has_cheese = player.is_shaman = False
        player.send(Packet(JOINED_ROOM).bool(False).utf(self.name).utf(''))
        if len(self.players) == 1:
            if self.round_task.done():
                self.round_task = asyncio.create_task(self.run_rounds())
            return
        self.send_round_state(player)
        self.broadcast(Packet(PLAYER_JOINED).raw(player.player_info()).bool(False).bool(True), except_player=player)

    def remove_player(self, player):
        self.players.remove(player)
        self.broadcast(legacy_packet(LEGACY_PLAYER_LEFT, player.id))
        self.end_round_if_everyone_done()

    def end_round_if_everyone_done(self):
        # ponytail: round ends when no non-shaman mouse is still playing; shaman alone never blocks it
        if not any(not p.is_dead and not p.has_finished and not p.is_shaman for p in self.players):
            self.round_over.set()
