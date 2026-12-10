# server/game/room.py

## What this file does

`Room` is one game room and the engine of the game: it holds the list of mice in the room, runs the endless round loop (pick a map, pick shamans, send the map to everyone, wait until the round ends, award points, repeat), and decides the rules that differ per room mode (normal, vanilla, racing, bootcamp, survivor, défilante, tribe house). It also stores room-level settings changed by commands: password, forced or queued next map, next shaman, ban votes, and the "sync" player. A room deletes itself from `World.rooms` when its last player leaves. The module also has two helpers used when sending the player list: `soulmates_first` and `player_joined_packet`.

## Where it fits

| Direction | Files |
|---|---|
| Creates it | `server/game/world.py` (`World.room(name)`, called from `Player.join_room`) |
| Imports constants/types | `server/accounts/login.py` and `server/tribes/house.py` (`DEFAULT_ROOM`; house also uses `TRIBE_HOUSE_PREFIX`, `VANILLA_MAPS`), `server/commands/moderation.py`, `server/funcorp/effects.py`, `server/funcorp/handlers.py`, `server/game/messages.py`, `server/game/room_list.py`, `server/game/player.py`, `server/game/world.py`; tests `tests/test_racing.py` (`HURRY_SECONDS`, `RACING_ROUNDS`), `tests/test_mode_stats.py`, `tests/test_rotation.py`, `tests/test_social.py` |
| Calls its methods | `server/game/gameplay.py` (`hurry`, `respawn_later`, `end_round_if_everyone_done`, `record_death`, `record_finish`, `collect_bonus`, `hole_points`, `alive_count`, `finished_count`, `password`, `is_banned`, `creator`), `server/commands/room.py` (`skip_to_map`, `queued_map`, `next_shaman`, `set_sync`, `snow`, `password`, `ban_votes`, `ban`, `house_map`, `owner_name`, `is_official`), `server/game/room_list.py` (`password`, `owner_name`), `server/funcorp/handlers.py`, `server/commands/admin.py`, `server/consumables/handlers.py` (`respawn`), `server/tribes/requests.py` (`skip_to_map`) |
| Depends on | `server/accounts/nicknames.py`, `server/consumables/items.py` (`pet_packet`), `server/funcorp/effects.py` (`FunCorp`), `server/game/communities.py`, `server/game/maps.py`, `server/game/messages.py`, `server/net/opcodes.py`, `server/net/protocol.py`, `server/progression/rewards.py`, `server/progression/rules.py` |

```mermaid
flowchart TB
    W[World.room] -->|new Room| R[Room]
    R -->|asyncio task| L[run_rounds loop]
    L --> S[start_round: map, shamans, packets]
    L --> WT[wait_for_round_end]
    L --> E[end_round / end_game_round]
    G[gameplay.py: death, hole, cheese] -->|hurry, record_*, end_round_if_everyone_done| R
    C[commands/room.py: /np /npp /ch /sync /pw /ban] -->|settings| R
    R --> M[maps.py rules and library]
    R --> P[Player.send / player_info]
```

## Key ideas

| Term | Meaning |
|---|---|
| Round | One play of one map: mice spawn, try to bring the cheese to the hole, the timer runs out or everyone finishes. |
| Round code | A number 0–127 that changes every round. In-round packets carry it, so packets from the previous map can be ignored (`Player.room_in_round`). |
| Map code | The map's number. Vanilla codes 0–210 are built into the client; others are sent as XML (`server/game/maps.py`). |
| Shaman | A mouse with building powers who helps the others. A map may have 0, 1 or 2. |
| Cheese / hole | Mice take the cheese and enter the hole to finish. Finishing order gives points. |
| Room mode | Chosen from the room name: a name containing `racing`, `bootcamp`, `survivor`, `vanilla` or `defilante` plays that mode; a name starting with `*\x03` is a tribe house; anything else is `normal`. |
| Racing / défilante | "Points games" of 10 rounds; the best scorer is announced at the end. Défilante maps have bonuses to collect. |
| Bootcamp | Jump practice: no shaman, 6-minute rounds, mice respawn 2 seconds after dying. |
| Survivor | The shaman attacks; surviving mice get points. |
| Tribe house | A tribe's private room, named `*\x03<tribe name>`. It keeps its map until `/np`, and mice respawn. |
| Sync player | The one client whose physics the others follow for moving objects. The server only tells everyone who it is (`LEGACY_SYNC`). |
| Hurry | Cutting the remaining time to 20 seconds when the outcome is almost decided. |
| asyncio task | A coroutine running in the background on the event loop (`asyncio.create_task`). Each room has one: `round_task`. |
| asyncio.Event | A flag. `round_over.set()` wakes the round loop early; `.clear()` resets it. |
| `asyncio.wait_for(x, t)` | Waits for `x` at most `t` seconds, then raises `TimeoutError`. |
| `call_later` | Runs a plain function after N seconds. |
| Legacy packet | The old text protocol: packet (1,1) carrying `\x01`-separated fields (`legacy_packet` in `server/net/protocol.py`). |
| Regex `fullmatch` | Matches only if the whole string fits the pattern. |
| `math.inf` | Infinity; used as "this round never times out". |
| Soulmate | A player's married partner. |

## Walkthrough

### Lines 1–1 — module docstring

```python
"""A room and its round loop: map rotation, player list, shaman pick, countdown, round end."""
```

- Summary: a room and its round loop.

### Lines 3–3 — postponed annotations

```python
from __future__ import annotations
```

- Type hints become strings, so `Player` and `World` can be named without importing them at runtime.

### Lines 5–10 — standard library imports

```python
import asyncio
import math
import random
import re
import time
from typing import TYPE_CHECKING, Dict, List, Optional, Set
```

- `asyncio`: the round task, `Event`, sleeps and timeouts. `math`: `inf`, `isinf`. `random`: map and shaman picks. `re`: room-name patterns. `time`: the monotonic clock for timers and bans. `typing`: hints.

### Lines 12–21 — project imports

```python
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
```

- `name_key`: compare names ignoring case and `#tag`.
- `pet_packet`: the packet that shows a player's active pet, or `None`.
- `FunCorp`: per-room FunCorp effects manager.
- `communities`: split `en-1` into community and short name; country flag of a community.
- `maps` (module) and `RACING`, `VANILLA`, `CustomMap` from it: map rules and records.
- `broadcast_translated`: send a translated message to everyone in a room.
- `Outgoing`: outgoing packet codes. `Packet`, `legacy_packet`: packet builders.
- `add_first`, `gain_xp`, `record_stats`: progression rewards (each skips guests). `XP_PER_SURVIVAL = 20`.

### Lines 23–25 — type-only imports

```python
if TYPE_CHECKING:
    from server.game.player import Player
    from server.game.world import World
```

- Avoids import cycles: `player.py` and `world.py` both import this module.

### Lines 27–30 — default room and racing scoring

```python
DEFAULT_ROOM = '1'
RACING_ROUNDS = 10
RACING_POINTS = {1: 4, 2: 3, 3: 2}
RACING_OTHER_POINTS = 1
```

- `DEFAULT_ROOM = '1'`: where players go after login when they asked for nothing else.
- `RACING_ROUNDS = 10`: a racing/défilante game lasts 10 rounds.
- `RACING_POINTS`: points for 1st, 2nd, 3rd place in points games (4, 3, 2); everyone else who finishes gets `RACING_OTHER_POINTS = 1`.

### Lines 31–34 — timing constants and vanilla codes

```python
HURRY_SECONDS = 20
HURRY_BELOW_ALIVE = 3
COUNTDOWN_SECONDS = 3
VANILLA_MAPS = range(0, 211)
```

- `HURRY_SECONDS = 20`: time left after a hurry.
- `HURRY_BELOW_ALIVE = 3`: in points games, hurry when fewer than 3 mice are still playing.
- `COUNTDOWN_SECONDS = 3`: the 3-2-1 countdown before a normal round starts.
- `VANILLA_MAPS = range(0, 211)`: vanilla map codes 0 to 210 inclusive.

### Lines 35–36 — room-name patterns and modes

```python
OFFICIAL_ROOM = re.compile(r'(vanilla|survivor|racing|bootcamp|defilante|music|village)?\d+', re.I)
MODES = ('bootcamp', 'vanilla', 'survivor', 'racing', 'defilante')  # official priority when a name has several
```

- `OFFICIAL_ROOM`: an optional mode word followed by digits, case-insensitive. `1`, `racing3`, `Vanilla12` are official; `racing`, `myroom` are not. Used by `is_official`.
- `MODES`: the mode words searched for in room names, in priority order (a name containing both `bootcamp` and `racing` is bootcamp).

### Lines 37–45 — other constants

```python
BAN_VOTES = 8
INTERNATIONAL_FLAG = 'INT'
BAN_SECONDS = 3600
SNOW_SECONDS = 60
SURVIVOR_DEATH_POINTS = 1
SURVIVOR_ALIVE_POINTS = 10
TRIBE_HOUSE_PREFIX = '*\x03'
RESPAWN_SECONDS = 2
ROUND_CODES = 128
```

| Name | Value | Use |
|---|---|---|
| `BAN_VOTES` | 8 | votes needed to ban someone from a room (`server/commands/room.py`) |
| `INTERNATIONAL_FLAG` | `'INT'` | flag shown for rooms without a community (`*` rooms) |
| `BAN_SECONDS` | 3600 | a room ban lasts one hour |
| `SNOW_SECONDS` | 60 | duration of the `/snow` effect |
| `SURVIVOR_DEATH_POINTS` | 1 | a survivor mouse that dies still gets 1 point |
| `SURVIVOR_ALIVE_POINTS` | 10 | points for surviving a survivor round |
| `TRIBE_HOUSE_PREFIX` | `'*\x03'` | tribe-house room names start with `*` + byte 3 |
| `RESPAWN_SECONDS` | 2 | bootcamp / tribe house respawn delay |
| `ROUND_CODES` | 128 | round codes cycle 0..127 |

### Lines 48–56 — soulmates_first(players)

```python
# soulmate maps link mice two by two in player-list order
def soulmates_first(players: List[Player]) -> List[Player]:
    by_name = {name_key(player.name): player for player in players}
    couples: List[Player] = []
    for player in players:
        mate = by_name.get(name_key(player.soulmate)) if player.soulmate else None
        if mate and mate is not player and player not in couples and mate not in couples:
            couples += [player, mate]
    return couples + [player for player in players if player not in couples]
```

- The comment explains why: on soulmate maps the client links mice two by two in list order, so married couples must be adjacent.
- Line 50 indexes players by name key.
- Lines 52–55: for each player whose soulmate is in the room (and is not themselves), and when neither is already placed, append the pair.
- Line 56: couples first, then everyone else in their original order. Every player appears exactly once.

### Lines 59–60 — player_joined_packet(player)

```python
def player_joined_packet(player: Player) -> Packet:
    return Packet(Outgoing.PLAYER_JOINED).raw(player.player_info()).bool(False).bool(True)
```

- The packet that adds (or re-adds) one mouse on other clients: the `player_info` bytes plus two booleans (False, True). Their meaning is not documented in the code; they are what the client expects.

### Lines 63–67 — Room: identity and players

```python
class Room:
    def __init__(self, world: World, name: str):
        self.world, self.name = world, name
        self.community, self.short_name = communities.split_room(name)
        self.players: List[Player] = []
```

- `world`, `name`: back-reference and full key (e.g. `en-racing1`).
- Line 66: `split_room` gives `('en', 'racing1')`, or `(None, name)` for `*` rooms.
- `players`: mice in the room, in join order.

### Lines 68–76 — Room: current round and next-round settings

```python
        self.round_code = 0
        self.map_code = 0
        self.custom_map: Optional[CustomMap] = None
        self.game_round = 0
        self.rotation_slot = -1
        self.forced_next_map: Optional[int] = None
        self.queued_map: Optional[int] = None
        self.next_shaman: Optional[str] = None
        self.sync_player: Optional[Player] = None
```

- `round_code`: changes every round (see `start_round`).
- `map_code`: the map being played; `custom_map`: its `CustomMap`, or `None` for a built-in vanilla map.
- `game_round`: which round of the 10-round points game we are in.
- `rotation_slot`: position in the mode's rotation; -1 so the first pick moves to slot 0.
- `forced_next_map`: set by `/np` (via `skip_to_map`): play this now, without countdown.
- `queued_map`: set by `/npp`: play this next, after the current round.
- `next_shaman`: name chosen with `/ch` for the next round.
- `sync_player`: current sync player.

### Lines 77–80 — Room: access settings

```python
        self.password = ''
        self.creator: Optional[str] = None
        self.ban_votes: Dict[str, Set[str]] = {}
        self.banned_until: Dict[str, float] = {}
```

- `password`: set by `/pw`; empty means open.
- `creator`: name key of the first player who ever joined; may change the password and bypasses it.
- `ban_votes`: target name key -> set of voter keys.
- `banned_until`: name key -> monotonic time when the ban ends.

### Lines 81–86 — Room: timer, loop and FunCorp

```python
        self.round_started_at = time.monotonic()
        self.round_ends_at = self.round_started_at + maps.round_seconds(VANILLA)
        self.finished_count = 0
        self.round_over = asyncio.Event()
        self.funcorp = FunCorp(self)
        self.round_task = asyncio.create_task(self.run_rounds())
```

- `round_started_at` / `round_ends_at`: start and end of the current round on the monotonic clock. Initialised to a vanilla-length round so the values are valid before the first `start_round`.
- `finished_count`: how many mice entered the hole this round (gives the finishing place).
- `round_over`: the event that ends the round early.
- `funcorp`: this room's FunCorp effects.
- Line 86 starts the round loop immediately. This needs a running event loop.

### Lines 88–90 — is_official

```python
    @property
    def is_official(self) -> bool:
        return OFFICIAL_ROOM.fullmatch(self.short_name.lstrip('*')) is not None
```

- True when the short name (leading `*` removed) fully matches `OFFICIAL_ROOM`. Sent to the client on join, and official rooms cannot get a password.

### Lines 92–94 — is_tribe_house

```python
    @property
    def is_tribe_house(self) -> bool:
        return self.short_name.startswith(TRIBE_HOUSE_PREFIX)
```

- True when the short name starts with `*\x03`.

### Lines 96–98 — house_map()

```python
    def house_map(self) -> int:
        tribe = self.world.tribes.find(self.short_name[len(TRIBE_HOUSE_PREFIX) :])
        return tribe.house_map if tribe else maps.DEFAULT_TRIBE_HOUSE_MAP
```

- Looks up the tribe by the name after the prefix and returns its chosen house map, or the default house (0) if the tribe does not exist.

### Lines 100–105 — mode

```python
    @property
    def mode(self) -> str:
        if self.is_tribe_house:
            return 'tribehouse'
        name = self.short_name.lower()
        return next((mode for mode in MODES if mode in name), 'normal')
```

- Tribe houses are `tribehouse`. Otherwise the first word of `MODES` contained anywhere in the lower-cased name, or `normal`.
- Substring match: `myracingroom` is a racing room.

### Lines 107–125 — mode shortcuts

```python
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
```

- `is_racing`, `is_bootcamp`, `is_survivor`, `is_defilante`: compare `mode`.
- `is_points_game`: racing or défilante, the two 10-round scored modes.

### Lines 127–133 — map_category and round_seconds

```python
    @property
    def map_category(self) -> int:
        return self.custom_map.category if self.custom_map else VANILLA

    @property
    def round_seconds(self) -> int:
        return maps.round_seconds(self.map_category)
```

- `map_category`: the current map's category, or `VANILLA` (-1) for a built-in map.
- `round_seconds`: the round length for that category (`maps.round_seconds`). Note that the length depends on the *map*, not the room mode.

### Lines 135–137 — owner_name()

```python
    def owner_name(self) -> Optional[str]:
        match = re.fullmatch(r'\*?strm_(.+)', self.short_name, re.I)
        return name_key(match[1]) if match else None
```

- Rooms named `strm_<name>` (optionally with leading `*`) belong to `<name>`; returns its name key, else `None`. The owner bans with a single vote, and these rooms are hidden from the room list (`server/game/room_list.py`).

### Lines 139–145 — room bans

```python
    def is_banned(self, name: str) -> bool:
        return self.banned_until.get(name_key(name), 0) > time.monotonic()

    def ban(self, name: str) -> None:
        key = name_key(name)
        self.banned_until[key] = time.monotonic() + BAN_SECONDS
        self.ban_votes.pop(key, None)
```

- `is_banned`: true while the stored end time is in the future. Unknown names default to 0 (not banned).
- `ban`: one hour from now, and clears the vote set for that name so a new vote starts from zero.
- Bans are checked when joining (`server/game/gameplay.py`); they live only in this `Room` object.

### Lines 147–150 — broadcast(packet, except_player)

```python
    def broadcast(self, packet: Packet, except_player: Optional[Player] = None) -> None:
        for player in self.players:
            if player is not except_player:
                player.send(packet)
```

- Sends the packet to every player in the room, optionally skipping one (usually the sender). `is not` compares identity.

### Lines 152–157 — run_rounds() — loop start

```python
    async def run_rounds(self) -> None:
        """Round end (everyone done or timeout) loads the next map at once behind the 3 2 1 countdown;
        /np (forced_next_map) skips the countdown."""
        countdown = False
        while self.players:
            self.start_round(countdown)
```

- The round loop, running as `round_task`. The docstring: rounds end when everyone is done or time runs out; the next map loads at once behind a 3-2-1 countdown, while `/np` skips the countdown.
- `countdown` is False for the very first round of the room.
- The loop continues while the room has players.

### Lines 158–162 — run_rounds() — one round

```python
            if countdown:
                await asyncio.sleep(COUNTDOWN_SECONDS)
                self.broadcast(Packet(Outgoing.START_ROUND).bool(False))
            await self.wait_for_round_end()
            self.end_round()
```

- Line 159–160: with a countdown, wait 3 seconds, then send `START_ROUND(False)` to release the mice (the earlier `START_ROUND(True)` in `send_round_state` started the countdown on the client).
- Line 161: wait until the round ends (timer or event).
- Line 162: survivor end-of-round rewards.

### Lines 163–166 — run_rounds() — after the round

```python
            if self.is_points_game:
                self.end_game_round()
            countdown = self.forced_next_map is None
        self.world.rooms.pop(self.name, None)
```

- Lines 163–164: points games advance their 10-round counter.
- Line 165: next round gets a countdown unless `/np` forced a map.
- Line 166: when the room is empty, remove it from the world. `pop(..., None)` does not fail if it is already gone.

### Lines 168–176 — wait_for_round_end()

```python
    async def wait_for_round_end(self) -> None:
        while not self.round_over.is_set():
            remaining = self.round_ends_at - time.monotonic()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self.round_over.wait(), min(remaining, 1))
            except asyncio.TimeoutError:
                pass
```

- Loops until `round_over` is set or the timer expires.
- Each pass waits at most 1 second, then re-reads `round_ends_at`. That is how a hurry (which changes `round_ends_at`) takes effect without waking the loop explicitly.
- `TimeoutError` just means "the second passed"; the loop checks again.

### Lines 178–179 — shamans()

```python
    def shamans(self) -> List[Player]:
        return [player for player in self.players if player.is_shaman]
```

- The players who are shaman this round.

### Lines 181–183 — points_leader()

```python
    def points_leader(self) -> Optional[Player]:
        leader = max(self.players, key=lambda player: player.score, default=None)
        return leader if leader and leader.score > 0 else None
```

- The player with the highest score, but only if that score is positive. `default=None` handles an empty room. Ties go to whoever comes first in `players`.

### Lines 185–195 — end_round() — survivor rewards

```python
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
```

- Only survivor rooms do anything here.
- Survivors are non-shaman mice still playing: each gets 10 points, a `survivor_survived` stat and 20 XP.
- If nobody survived but there were non-shaman mice, the shaman(s) get 20 XP for winning.

### Lines 197–201 — end_game_round() — count rounds

```python
    def end_game_round(self) -> None:
        """Racing and défilante games are 10 rounds; the best score is announced after the last one
        (a défilante win counts as a first)."""
        self.game_round += 1
        if self.game_round >= RACING_ROUNDS:
```

- Called after every round of a points game. Increments `game_round`; after the 10th round the game ends.

### Lines 202–209 — end_game_round() — game over

```python
            leader = self.points_leader()
            if leader:
                broadcast_translated(self, 'MeilleurJoueur', leader.name, color='N')
                if self.is_defilante:
                    add_first(leader)
            self.game_round = 0
            for player in self.players:
                player.score = 0
```

- Announce the best player (translation key `MeilleurJoueur`, colour `N`).
- In défilante, the winner also gets a "first" (counts toward cheese/first titles).
- Reset the round counter and everyone's score for the next game.

### Lines 211–214 — hole_points(place, normal_points, other_points)

```python
    def hole_points(self, place: int, normal_points: Dict[int, int], other_points: int) -> int:
        if self.is_points_game:
            return RACING_POINTS.get(place, RACING_OTHER_POINTS)
        return normal_points.get(place, other_points)
```

- Points for finishing in `place`. Points games use the racing table (4/3/2/1). Other rooms use the table passed by the caller (`server/game/gameplay.py` passes 16/14/12, then 10).

### Lines 216–220 — hurry()

```python
    def hurry(self) -> None:
        """At most 20 seconds remain once: racing/défilante have fewer than 3 mice playing, a défilante mouse
        reached the hole, or every survivor shaman is dead."""
        if self.should_hurry() and self.round_ends_at - time.monotonic() > HURRY_SECONDS:
            self.set_round_time(HURRY_SECONDS)
```

- If the hurry conditions hold and more than 20 seconds remain, cut the timer to 20 seconds. Never extends time, and calling it again does nothing once 20 or fewer remain.
- Called by `server/game/gameplay.py` whenever a mouse dies or finishes.

### Lines 222–228 — should_hurry()

```python
    def should_hurry(self) -> bool:
        if self.is_points_game:
            return self.alive_count() < HURRY_BELOW_ALIVE or (self.is_defilante and self.finished_count > 0)
        if self.is_survivor:
            shamans = self.shamans()
            return bool(shamans) and not any(shaman.is_playing for shaman in shamans)
        return False
```

- Points games: fewer than 3 mice still playing, or in défilante as soon as one mouse has finished.
- Survivor: every shaman is dead (and there was at least one shaman).
- Other modes never hurry.

### Lines 230–237 — record_round_start()

```python
    def record_round_start(self) -> None:
        for player in self.players:
            if self.is_survivor:
                record_stats(player, survivor_rounds=1, survivor_shaman=int(player.is_shaman))
            elif self.is_racing:
                record_stats(player, racing_rounds=1)
            elif self.is_defilante:
                record_stats(player, defilante_rounds=1)
```

- At the start of each round, add to each player's mode statistics: survivor rounds (and survivor-as-shaman), racing rounds, or défilante rounds. Guests are skipped inside `record_stats`.

### Lines 239–243 — record_death(player)

```python
    def record_death(self, player: Player) -> None:
        if self.is_survivor and not player.is_shaman:
            player.score += SURVIVOR_DEATH_POINTS
            for shaman in self.shamans():
                record_stats(shaman, survivor_kills=1)
```

- Survivor only: a dying non-shaman gets 1 point, and each shaman gets a `survivor_kills` stat.

### Lines 245–251 — record_finish(player, place)

```python
    def record_finish(self, player: Player, place: int) -> None:
        if self.is_bootcamp and player.has_cheese:
            record_stats(player, bootcamp=1)
        elif self.is_racing:
            record_stats(player, racing_finished=1, racing_firsts=int(place == 1), racing_podiums=int(place <= 3))
        elif self.is_defilante:
            record_stats(player, defilante_finished=1, defilante_points=player.round_points)
```

- Bootcamp: count a bootcamp completion if the mouse carried cheese.
- Racing: count finished, a first if place 1, a podium if place 1–3 (`int(True)` is 1).
- Défilante: count finished and add the round's bonus points.

### Lines 253–258 — collect_bonus(player, bonus_id)

```python
    def collect_bonus(self, player: Player, bonus_id: int) -> None:
        if self.is_defilante and player.is_playing and bonus_id not in player.collected_bonuses:
            player.collected_bonuses.add(bonus_id)
            player.score += 1
            player.round_points += 1
            self.broadcast(Packet(Outgoing.PLAYER_SCORE).int(player.id).short(player.score))
```

- Défilante only, while the mouse is playing, once per bonus id per round: +1 score, +1 round point, and broadcast the new score.

### Lines 260–265 — pick_map() — rotation slot

```python
    def pick_map(self) -> int:
        """Next slot of the mode's rotation; a slot with no extracted maps plays a vanilla map."""
        if self.is_tribe_house:
            return self.house_map()
        rotation = maps.ROTATIONS[self.mode]
        self.rotation_slot = (self.rotation_slot + 1) % len(rotation)
```

- Tribe houses always play their house map.
- Otherwise move to the next slot of `maps.ROTATIONS[mode]`, wrapping with `%`.

### Lines 266–269 — pick_map() — choose a code

```python
        codes = [custom_map.code for custom_map in self.world.maps.in_categories(rotation[self.rotation_slot])]
        if len(codes) > 1 and self.map_code in codes:
            codes.remove(self.map_code)
        return random.choice(codes) if codes else random.choice(VANILLA_MAPS)
```

- All stored maps whose category is in the slot.
- Avoid repeating the map just played when there is another option.
- Pick randomly; if the slot has no stored maps, pick a random vanilla code 0–210.

### Lines 271–275 — pick_shamans() — tribe house

```python
    def pick_shamans(self, chosen: Optional[Player]) -> None:
        if self.is_tribe_house:  # only a /ch shaman there
            if chosen:
                chosen.is_shaman = True
            return
```

- In tribe houses only a `/ch`-chosen player becomes shaman; otherwise nobody.

### Lines 276–281 — pick_shamans() — everywhere else

```python
        count = min(maps.shamans(self.map_category), len(self.players) - 1)
        if count <= 0:
            return
        ranked = sorted(self.players, key=lambda player: (player is not chosen, -player.score, random.random()))
        for player in ranked[:count]:
            player.is_shaman = True
```

- Number of shamans: what the map category allows (0, 1 or 2), capped at players minus one, so a lone player is never shaman and at least one mouse is not.
- Sort key: the chosen player first (`False` sorts before `True`), then highest score, then random to break ties.
- The top `count` players become shaman.

### Lines 283–286 — respawn_later(player)

```python
    def respawn_later(self, player: Player) -> None:
        """Bootcamp and tribe houses: mice come back at the start 2 seconds after dying or entering the hole."""
        if self.is_bootcamp or self.is_tribe_house:
            asyncio.get_running_loop().call_later(RESPAWN_SECONDS, self.bring_back, player, self.round_code)
```

- Bootcamp and tribe houses only: 2 seconds after a mouse dies or finishes, call `bring_back`. The current round code is captured so a respawn scheduled in one round cannot affect the next.

### Lines 288–291 — bring_back(player, round_code)

```python
    def bring_back(self, player: Player, round_code: int) -> None:
        if player.room is self and round_code == self.round_code and not player.is_playing:
            player.is_dead = player.has_finished = player.has_cheese = False
            self.broadcast(player_joined_packet(player))
```

- Only if the player is still in this room, the round has not changed, and the mouse is not already playing: clear its flags and re-add it on every client with `player_joined_packet` (the mouse reappears at the spawn).

### Lines 293–295 — set_round_time(seconds)

```python
    def set_round_time(self, seconds: int) -> None:
        self.round_ends_at = time.monotonic() + seconds
        self.broadcast(Packet(Outgoing.ROUND_TIME).short(seconds))
```

- Move the end of the round to now + `seconds` and tell every client the new remaining time.

### Lines 297–302 — next_map_code()

```python
    def next_map_code(self) -> int:
        if self.forced_next_map is not None:
            return self.forced_next_map
        if self.queued_map is not None:
            return self.queued_map
        return self.pick_map()
```

- Priority: `/np` forced map, then `/npp` queued map, then the rotation.

### Lines 304–308 — take_next_shaman()

```python
    def take_next_shaman(self) -> Optional[Player]:
        wanted, self.next_shaman = self.next_shaman, None
        if not wanted:
            return None
        return next((player for player in self.players if name_key(player.name) == name_key(wanted)), None)
```

- Reads and clears `next_shaman` in one line (the `/ch` choice is used once).
- Returns that player if they are still in the room, else `None`.

### Lines 310–316 — start_round() — new map

```python
    def start_round(self, countdown: bool) -> None:
        self.round_code = (self.round_code + 1) % ROUND_CODES
        self.map_code = self.next_map_code()
        self.custom_map = self.world.maps.get(self.map_code)
        if self.is_tribe_house and self.map_code == maps.DEFAULT_TRIBE_HOUSE_MAP and not self.custom_map:
            self.custom_map = maps.default_tribe_house()
        self.forced_next_map = self.queued_map = None
```

- Line 311: next round code, wrapping at 128 so it fits one byte on the wire.
- Lines 312–313: choose the map and look up its stored XML (`None` for vanilla codes).
- Lines 314–315: a tribe house on map 0 without a stored map 0 uses the bundled default house XML.
- Line 316: forced and queued maps are used once.

### Lines 317–321 — start_round() — timer and flags

```python
        self.round_started_at = time.monotonic() + countdown * COUNTDOWN_SECONDS
        # a tribe house keeps its map until /np
        self.round_ends_at = math.inf if self.is_tribe_house else self.round_started_at + self.round_seconds
        self.finished_count = 0
        self.round_over.clear()
```

- Line 317: with a countdown, the round officially starts 3 seconds from now (`True * 3 == 3`, `False * 3 == 0`).
- Line 319: tribe houses never time out (`math.inf`); otherwise end = start + round length for the map.
- Lines 320–321: nobody has finished; clear the early-end event.

### Lines 322–327 — start_round() — players

```python
        for player in self.players:
            player.reset_round_state()
        self.pick_shamans(self.take_next_shaman())
        self.record_round_start()
        if self.sync_player not in self.players:
            self.sync_player = self.players[0] if self.players else None
```

- Reset every player's round flags.
- Pick shamans (giving priority to a `/ch` choice).
- Record round-start stats.
- Keep the current sync player if still present; otherwise the first player (or `None`).

### Lines 328–331 — start_round() — send everything

```python
        for player in self.players:
            self.send_round_state(player, countdown)
        self.send_sync()
        self.funcorp.apply()
```

- Send the full round state to each player, then announce the sync player, then re-apply FunCorp effects (size, colours...) to everyone, since a new map recreates all mice.

### Lines 333–339 — sync player

```python
    def set_sync(self, player: Player) -> None:
        self.sync_player = player
        self.send_sync()

    def send_sync(self) -> None:
        if self.sync_player:
            self.broadcast(legacy_packet(Outgoing.LEGACY_SYNC, self.sync_player.id))
```

- `set_sync`: used by `/sync`; change and announce.
- `send_sync`: broadcast a legacy `LEGACY_SYNC` packet carrying the sync player's id.

### Lines 341–344 — snow()

```python
    async def snow(self) -> None:
        self.broadcast(Packet(Outgoing.SNOW).byte(1).short(10))
        await asyncio.sleep(SNOW_SECONDS)
        self.broadcast(Packet(Outgoing.SNOW).byte(0).short(0))
```

- Turn snow on for everyone (byte 1, short 10: on, with strength/parameter 10), wait 60 seconds, turn it off. A coroutine: `/snow` runs it with `asyncio.create_task`.

### Lines 346–348 — skip_to_map(map_code)

```python
    def skip_to_map(self, map_code: int) -> None:
        self.forced_next_map = map_code
        self.round_over.set()
```

- Used by `/np` and tribe-house map changes: force the next map and end the current round now. The round loop then starts that map without a countdown.

### Lines 350–351 — new_map_packet() — header

```python
    def new_map_packet(self) -> Packet:
        packet = Packet(Outgoing.NEW_MAP).int(self.map_code).short(len(self.players)).byte(self.round_code)
```

- `NEW_MAP` starts with map code (int), number of players (short) and round code (byte).

### Lines 352–355 — new_map_packet() — custom map

```python
        if self.custom_map:
            category = RACING if self.custom_map.is_racing else max(self.custom_map.category, 0)
            packet.int(len(self.custom_map.compressed)).raw(self.custom_map.compressed)
            packet.utf(self.custom_map.author).byte(category)
```

- Racing maps are always reported as category 17; other categories are sent as-is, but never below 0.
- Then the compressed XML length (int) and bytes, the author (utf) and the category (byte).

### Lines 356–358 — new_map_packet() — vanilla and tail

```python
        else:
            packet.int(0).utf('').byte(0)  # no XML: vanilla map built into the client
        return packet.bool(False).bool(False).bool(False).bool(False).int(0)
```

- For a vanilla map: length 0, empty author, category 0. The client draws the map from its own built-in data.
- Four `False` flags and an int 0 close the packet; their meaning is not documented in the code.

### Lines 360–363 — seconds_left()

```python
    def seconds_left(self) -> int:
        if math.isinf(self.round_ends_at):
            return 0
        return max(1, int(self.round_ends_at - time.monotonic()))
```

- 0 for a round without a time limit (tribe house), otherwise the remaining whole seconds, but never less than 1 (so the client never shows 0 while the round is still running).

### Lines 365–371 — send_round_state() — map and player list

```python
    def send_round_state(self, player: Player, countdown: bool = False) -> None:
        player.send(self.new_map_packet())
        player.send(
            Packet(Outgoing.PLAYER_LIST)
            .short(len(self.players))
            .raw(b''.join(other.player_info() for other in soulmates_first(self.players)))
        )
```

- Send the map, then the player list: count (short) followed by every `player_info` entry, couples first.

### Lines 372–373 — send_round_state() — pets

```python
        for pet in filter(None, map(pet_packet, self.players)):
            player.send(pet)
```

- `map(pet_packet, players)` builds a pet packet per player; `filter(None, ...)` drops the `None`s (players without a pet).

### Lines 374–387 — send_round_state() — shaman info

```python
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
```

- Up to two shaman ids, padded with zeros (`+ [0, 0]` guarantees indexes 0 and 1 exist).
- The remaining bytes/shorts/bools are zeros/False, values the client requires but this server does not use (likely shaman levels and badges; not documented in the code).

### Lines 388–390 — send_round_state() — points games

```python
        if self.is_points_game:
            leader = self.points_leader()
            player.send(Packet(Outgoing.ROUND_COUNTER).byte(self.game_round).int(leader.id if leader else 0))
```

- Racing/défilante: current round number and the leader's id (0 when there is none), shown by the client as the round counter.

### Lines 391–392 — send_round_state() — timer and start

```python
        player.send(Packet(Outgoing.ROUND_TIME).short(self.seconds_left()))
        player.send(Packet(Outgoing.START_ROUND).bool(countdown))
```

- Remaining time, then `START_ROUND(countdown)`. With `countdown=True` the client runs the 3-2-1 countdown; `run_rounds` sends `START_ROUND(False)` when it ends.

### Lines 394–399 — add_player() — register

```python
    def add_player(self, player: Player) -> None:
        if self.creator is None:
            self.creator = name_key(player.name)
        self.players.append(player)
        player.room = self
        player.reset_round_state()
```

- The first player ever to join becomes `creator`.
- Append to the list, link the player to the room, reset their round flags.

### Lines 400–403 — add_player() — spectate and join message

```python
        # mid-round joiners spectate until the next round, except where mice respawn
        player.is_dead = len(self.players) > 1 and not self.is_tribe_house
        flag = communities.flag(self.community) if self.community else INTERNATIONAL_FLAG
        player.send(Packet(Outgoing.JOINED_ROOM).bool(self.is_official).utf(self.name).utf(flag))
```

- A player who joins while others are already in the room is marked dead: they watch until the next round. Exception: tribe houses (respawning rooms), where they play at once. (The comment says "where mice respawn", but bootcamp joiners are also marked dead; only tribe houses are excepted.)
- `JOINED_ROOM` tells the client: is it official, the room name, and the country flag (`INT` for `*` rooms).

### Lines 404–407 — add_player() — first player

```python
        if len(self.players) == 1:
            if self.round_task.done():
                self.round_task = asyncio.create_task(self.run_rounds())
            return
```

- For the first player, the round loop sends the state itself. If the room's loop has already finished (a room object reused after it emptied), start a new loop.

### Lines 408–411 — add_player() — later players

```python
        self.send_round_state(player)
        self.broadcast(player_joined_packet(player), except_player=player)
        self.broadcast_pet(player)
        self.funcorp.apply(player)
```

- Send the newcomer the current round; show the newcomer to the others; show their pet; apply FunCorp effects to the newcomer only.

### Lines 413–418 — respawn(player)

```python
    def respawn(self, player: Player) -> None:
        """Recreates the mouse at the spawn point so look and name changes show at once."""
        if player.is_playing:
            self.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_LEFT, player.id))
            self.broadcast(player_joined_packet(player))
            self.broadcast_pet(player)
```

- Used after look, name or FunCorp changes: remove the mouse on every client and add it again at the spawn, with its pet. Only while the mouse is playing.

### Lines 420–423 — broadcast_pet(player)

```python
    def broadcast_pet(self, player: Player) -> None:
        pet = pet_packet(player)
        if pet:
            self.broadcast(pet)
```

- Broadcast the player's pet packet if they have an active pet.

### Lines 425–429 — remove_player() — list and FunCorp

```python
    def remove_player(self, player: Player) -> None:
        self.players.remove(player)
        self.funcorp.forget(player)
        if not self.players:
            self.funcorp.active = False
```

- Remove from the list (raises `ValueError` if the player is not in it) and drop their FunCorp effects. An empty room switches FunCorp mode off.

### Lines 430–434 — remove_player() — sync and notices

```python
        if self.sync_player is player:
            self.sync_player = self.players[0] if self.players else None
            self.send_sync()
        self.broadcast(legacy_packet(Outgoing.LEGACY_PLAYER_LEFT, player.id))
        self.end_round_if_everyone_done()
```

- If the sync player left, pick the first remaining player and announce it.
- Tell everyone the mouse left (legacy `LEGACY_PLAYER_LEFT`).
- Check whether the round can end now (the leaver might have been the last one still playing).

### Lines 436–437 — alive_count()

```python
    def alive_count(self) -> int:
        return sum(player.is_playing for player in self.players)
```

- Number of mice still playing. Summing booleans counts the `True`s.

### Lines 439–445 — end_round_if_everyone_done()

```python
    def end_round_if_everyone_done(self) -> None:
        """The round ends once no non-shaman mouse is still playing; a lone shaman never blocks it.
        Bootcamp mice respawn, so there only the timer ends the round; a tribe house only changes map on /np."""
        if (self.is_bootcamp or self.is_tribe_house) and self.players:
            return
        if not any(player.is_playing and not player.is_shaman for player in self.players):
            self.round_over.set()
```

- In bootcamp and tribe houses (while not empty) only the timer or `/np` end the round.
- Elsewhere, the round ends once no non-shaman mouse is still playing. A shaman alone never keeps the round going.
- In an empty room the event is set as well, so the loop wakes up, finishes and removes the room.

## How it behaves at runtime

Two mice play a normal room `en-1`:

1. Alice logs in. `Player.join_room('1')` -> `World.room('en-1')` creates the `Room`; its `round_task` is scheduled. `add_player` sends `JOINED_ROOM` and returns early (first player).
2. The task runs `start_round(countdown=False)`: round code 1, `pick_map` takes slot 0 of `ROTATIONS['normal']` (categories 0/1) or a vanilla code; one shaman allowed but capped at `1 - 1 = 0`. Alice gets the map, player list, timer, `START_ROUND(False)`.
3. Bob joins mid-round: he is marked dead (spectator), gets the round state, and Alice sees him appear.
4. Alice takes the cheese and enters the hole. `server/game/gameplay.py` marks her finished, calls `record_finish`, `hurry` (no effect in normal mode), `end_round_if_everyone_done`: no non-shaman mouse is playing (Bob is dead), so `round_over` is set.
5. The loop wakes, runs `end_round` (nothing outside survivor), and since `/np` was not used, starts the next round with a countdown: both get the new map with `START_ROUND(True)`; one of them may now be shaman. After 3 seconds, `START_ROUND(False)` releases them.
6. Both leave. The last `remove_player` sets `round_over`; the loop exits `while self.players` and removes `en-1` from `World.rooms`.

```mermaid
sequenceDiagram
    participant L as run_rounds
    participant R as Room
    participant C as Clients
    loop while players
        L->>R: start_round(countdown)
        R->>C: NEW_MAP, PLAYER_LIST, pets, SHAMAN_INFO, ROUND_TIME, START_ROUND(countdown)
        opt countdown
            L->>L: sleep 3 s
            L->>C: START_ROUND(False)
        end
        L->>L: wait_for_round_end (1 s polls or round_over)
        L->>R: end_round, end_game_round (points games)
    end
    L->>R: world.rooms.pop(name)
```

## Gotchas

- **Creating a `Room` starts a task** (`asyncio.create_task` in `__init__`), so it needs a running event loop. Tests cancel `room.round_task` in cleanup to avoid warnings.
- **Mode comes from a substring of the room name**, with `MODES` priority. Renaming a room can change its rules. `MODES` is `bootcamp, vanilla, survivor, racing, defilante`, so `vanillaracing1` is a **vanilla** room, not a racing one.
- **Round length follows the map category, not the room mode.** A racing map loaded with `/np` in a normal room gets a 60-second timer.
- **Hurry works through polling.** `wait_for_round_end` re-reads `round_ends_at` every second; if you change the timer, it takes effect within a second without setting `round_over`.
- **Round codes wrap at 128.** A packet or respawn from exactly 128 rounds earlier would match the current code again; in practice this cannot happen with a 2-second respawn delay.
- **Mid-round joiners spectate**, including in bootcamp (only tribe houses let them play at once), despite the comment mentioning respawning rooms.
- **A lone player is never shaman** (`count` is capped at players minus one), and a room with only shamans still playing ends its round immediately.
- **Bootcamp and tribe-house rounds never end early**; only the timer (bootcamp) or `/np` (tribe house, infinite timer) moves on.
- **Scores reset only in points games** (after 10 rounds). In normal rooms the score keeps growing for the whole session in that room.
- **Room bans, votes, password and creator are in memory**; they disappear when the room empties and is deleted.
- **`remove_player` assumes membership** and raises `ValueError` if called twice for the same player.
- **Packet layouts (`new_map_packet`, `SHAMAN_INFO`, `player_joined_packet`) are fixed by the client.** Several fields are constant placeholders whose meaning the code does not document; do not remove them.
