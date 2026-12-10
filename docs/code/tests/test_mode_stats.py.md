# tests/test_mode_stats.py

What this file does: end-to-end tests for the per-game-mode statistics (racing, survivor, défilante, bootcamp). They start a real server with three small custom maps, connect scripted clients to rooms whose names select a mode (`racing1`, `survivor1`, `defilante1`, `bootcamp1`), play a round (grab cheese, enter the hole, die, collect bonuses) and then check the counters saved in the SQLite account database, the scores, the round timer, the "title unlocked" announcement and the profile packet that shows mode stats, badges and title stars.

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/game/room.py` (mode detection, `record_round_start`, `record_death`, `record_finish`, `end_round`, `end_game_round`, `collect_bonus`, `hurry`, `skip_to_map`), `server/game/gameplay.py` (`GOT_CHEESE`, `ENTERED_HOLE`, `DIED`, `DEFILANTE_BONUS` handlers), `server/progression/rewards.py` (`record_stats`, `add_first`, `gain_xp`, `announce_titles`), `server/progression/handlers.py` (`send_profile`), `server/accounts/store.py` (`add_mode_stats`, `get`) |
| Direct imports | `Accounts`, `start` (`server/app.py`), `CustomMap`/`Maps` (`server/game/maps.py`), `RACING_ROUNDS` (`server/game/room.py`), `World`, `Incoming`/`Outgoing`, `PacketReader`, `Catalog` |
| Test helpers | `tests/support.py`: `Client`, `block`, `client_hash`, `utf`, `temp_db_path` |
| How it is run | `python3 -m unittest discover -s tests -p test_mode_stats.py` |

```mermaid
flowchart LR
    T[tests/test_mode_stats.py] --> C[support.Client]
    C -- TCP --> P[game/player.py]
    P --> G[game/gameplay.py]
    G --> R[game/room.py]
    R --> RW[progression/rewards.py record_stats]
    RW --> DB[(accounts.add_mode_stats)]
    T -. direct calls .-> R
    T -. reads .-> DB
```

## Key ideas

- **Game modes by room name**: `Room.mode` looks for `bootcamp`, `vanilla`, `survivor`, `racing`, `defilante` in the room's short name (first match in that order); otherwise `normal`. So `racing1` is a racing room.
- **Room key**: rooms are stored as `<community>-<name>`; a player with the default community joining `racing1` ends up in `self.world.rooms['en-racing1']`.
- **Map category**: each custom map has a number telling its kind. Used here: `17` racing, `18` défilante, `3` bootcamp. A map code not in `Maps` (like `5`) is a built-in "vanilla" map (category `VANILLA = -1`) with one shaman.
- **Shaman / survivor**: in survivor mode the shaman tries to kill the other mice; mice that are still alive at round end "survive".
- **Défilante**: a scrolling race where mice collect bonus items for points. It is a "points game" like racing: 10 rounds (`RACING_ROUNDS`) form a game; the best total score at the end counts as a "first".
- **Bootcamp**: no shaman, mice respawn; finishing with cheese adds 1 bootcamp completion.
- **First**: entering the hole in first place (not in défilante, where only the game winner gets a first).
- **Mode stats**: columns like `racing_rounds`, `survivor_kills`, `defilante_points`, `bootcamp` in the `accounts` table; `Accounts.get(name).stats` returns them as a dict.
- **Legacy packet**: old text protocol packet `(1, 1)` with one string of `\x01`-separated fields; the first field is the 2-character legacy code (`\x08\x0e` = `LEGACY_TITLE_UNLOCKED (8, 14)`).
- **Fake client**: `support.Client` is a real socket client. A background task splits incoming bytes into packets into `client.received`; `send(code, body)` frames and writes a packet; `wait_for(code)` pops the first matching packet; `settle()` sleeps 150 ms.
- **Map XML**: Transformice maps are XML. In the test map, `<T>` is the hole, `<F>` the cheese, `<DS>` the mouse spawn point; `<P>`, `<S>`, `<O>` are empty settings, ground and objects sections.

## Walkthrough

### Lines 1–14 — imports

```python
import time
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import CustomMap, Maps
from server.game.room import RACING_ROUNDS
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, block, client_hash, utf
```

- Line 1: `time.monotonic()` is used to check the remaining round time.
- Line 2: test framework.
- Lines 4–11: the server pieces wired together in setup, plus `RACING_ROUNDS` (10) to jump to the last round of a game, and `PacketReader` to parse collected packets.
- Lines 13–14: test helpers (importing `support` also fixes every account tag to `#1234`).

### Lines 16–17 — constants

```python
PASSWORD = 'not-a-real-password'
XML = '<C><P /><Z><S /><D><T X="700" Y="360" /><F X="100" Y="360" /><DS X="400" Y="300" /></D><O /></Z></C>'
```

- Line 16: dummy password; only its client hash is sent.
- Line 17: the smallest useful map: hole at (700, 360), cheese at (100, 360), spawn at (400, 300). The server never simulates physics, so the content only matters to a real client; it is compressed and sent in `NEW_MAP`.

### Lines 20–21 — split a legacy packet

```python
def legacy_fields(packet: PacketReader):
    return packet.utf().split('\x01')
```

- Reads the single utf string of a legacy packet and returns its fields as a list of strings.

### Lines 24–37 — per-test server with three custom maps

```python
class ModeStatsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        maps = Maps(
            {
                1001: CustomMap(1001, XML, 'A', 17),
                1801: CustomMap(1801, XML, 'A', 18),
                1301: CustomMap(1301, XML, 'A', 3),
            }
        )
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, Catalog.load(), maps)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Line 24: `IsolatedAsyncioTestCase` runs each async test in a fresh event loop.
- Lines 26–32: an in-memory map set instead of the real maps database. `CustomMap(code, xml, author, category)`: 1001 is racing (17), 1801 défilante (18), 1301 bootcamp (3). Because these are the only maps of their category, each mode's rotation always picks them.
- Line 33: temp database file, deleted after the test.
- Line 34: world with those maps.
- Lines 35–36: listen on a random free port and remember it.
- Line 37: clients opened by `join`, closed in teardown.

### Lines 39–45 — teardown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Lines 40–41: clients were opened with `__aenter__()` directly (not `async with`), so they are closed by calling `__aexit__()` by hand.
- Lines 42–43: stop the listener.
- Lines 44–45: cancel each room's background round loop task so nothing is left running when the loop closes.

### Lines 47–54 — create an account and join a room

```python
    async def join(self, name: str, room: str) -> Client:
        self.accounts.create(name, '', client_hash(PASSWORD))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(room)))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client
```

- Line 48: registered account (mode stats are never saved for guests: `record_stats` returns early for them).
- Lines 49–50: open the socket and keep it for teardown.
- Line 51: the login form: name, ignored byte `0x2e`, password hash, loader URL (empty), start room. The last field puts the player straight into the wanted room.
- Lines 52–53: wait for the join and let follow-up packets arrive.
- Note: the first player in a room starts the round loop; later joiners arrive mid-round and spectate (`is_dead = True`) until the next round.

### Lines 56–62 — force a new round on a given map

```python
    async def new_round(self, room_name: str, map_code: int) -> int:
        room = self.world.rooms['en-' + room_name]
        room.skip_to_map(map_code)
        await self.clients[0].settle()
        for client in self.clients:
            client.received.clear()
        return room.round_code
```

- Line 57: look up the room directly in the world (`en-` = default community).
- Line 58: `skip_to_map` sets `forced_next_map` and the `round_over` event, so the round loop ends the current round (calls `end_round`, and `end_game_round` for points games) and starts the next one at once with no 3-second countdown.
- Line 59: give the loop time to run.
- Lines 60–61: drop everything received so far, so later checks only see packets from the new round.
- Line 62: the new round code, needed for gameplay packets.

### Lines 64–67 — finish a round

```python
    async def finish(self, client: Client, round_code: int) -> None:
        await client.send(Incoming.GOT_CHEESE, round_code.to_bytes(4, 'big'))
        await client.send(Incoming.ENTERED_HOLE, b'\x00' + round_code.to_bytes(4, 'big'))
        await client.settle()
```

- Line 65: "got the cheese" with the round code (4-byte int).
- Line 66: "entered the hole": hole type byte 0, round code.
- Line 67: wait for stats to be written.

### Lines 69–73 — small readers

```python
    def stats(self, name: str) -> dict:
        return self.accounts.get(name).stats

    def received(self, client: Client, code):
        return [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code]
```

- Lines 69–70: the saved mode-stat counters for one account.
- Lines 72–73: all packets with a code, as readers, without removing them (unlike `wait_for`).

### Lines 75–94 — racing

```python
    async def test_racing(self):
        clients = [await self.join(name, 'racing1') for name in ('Aa', 'Bb', 'Cc')]
        before = {name: self.stats(name) for name in ('Aa', 'Bb', 'Cc')}
        round_code = await self.new_round('racing1', 1001)
        await self.finish(clients[0], round_code)
        await self.finish(clients[1], round_code)
        delta = {
            name: {k: v - before[name][k] for k, v in self.stats(name).items() if k.startswith('racing')}
            for name in before
        }
        self.assertEqual(
            delta['Aa'], {'racing_rounds': 1, 'racing_finished': 1, 'racing_firsts': 1, 'racing_podiums': 1}
        )
        self.assertEqual(
            delta['Bb'], {'racing_rounds': 1, 'racing_finished': 1, 'racing_firsts': 0, 'racing_podiums': 1}
        )
        self.assertEqual(
            delta['Cc'], {'racing_rounds': 1, 'racing_finished': 0, 'racing_firsts': 0, 'racing_podiums': 0}
        )
        self.assertEqual(self.accounts.get('Aa').firsts, 1)
```

- Line 76: three players in the same racing room.
- Line 77: snapshot of stats. Taking it before `new_round` means the round start of the new round is counted in the delta; Aa's first-round start (alone) is not.
- Line 78: new round on the racing map.
- Lines 79–80: Aa finishes first, Bb second; Cc does nothing.
- Lines 81–84: for each player, the change in every `racing_*` counter.
- Lines 85–87: Aa: one round played, finished, first place, podium (top 3).
- Lines 88–90: Bb: same but not first.
- Lines 91–93: Cc: only the round counted.
- Line 94: in racing, first place also adds an account "first" (via `reward_cheese(first=True)`).

### Lines 96–124 — survivor

```python
    async def test_survivor(self):
        clients = [await self.join(name, 'survivor1') for name in ('Aa', 'Bb', 'Cc')]
        room = self.world.rooms['en-survivor1']
        round_code = await self.new_round('survivor1', 5)
        before = {name: self.stats(name) for name in ('Aa', 'Bb', 'Cc')}
        shaman = next(p for p in room.players if p.is_shaman)
        victim, survivor = [p for p in room.players if not p.is_shaman]
        xp_before = self.accounts.get(survivor.name).xp
        victim_client = clients[[p.name for p in room.players].index(victim.name)]
        await victim_client.send(Incoming.DIED, round_code.to_bytes(4, 'big') + b'\x00')
        await victim_client.settle()
        self.assertEqual(victim.score, 1)
        room.end_round()
        self.assertEqual(survivor.score, 10)
```

- Line 99: map 5 is not a custom map, so it is a vanilla map with one shaman (`maps.shamans(VANILLA) == 1`).
- Line 100: snapshot taken after the round started, so round-start counters are already included in `before`.
- Line 101: the server-side `Player` who is shaman. It is always Aa: in the first round Aa was alone (no shaman with one player), survived, and got 10 points at the round end triggered by `skip_to_map`; `pick_shamans` ranks by highest score.
- Line 102: the two other mice. Unpacking into exactly two names also asserts there is exactly one shaman.
- Line 103: survivor's XP before the round end.
- Line 104: find the client socket of the victim. `room.players` is in join order, same as `clients`.
- Line 105: `DIED` with round code and death type byte 0.
- Line 107: a dying survivor-mode mouse still gets `SURVIVOR_DEATH_POINTS = 1`.
- Line 108: end the round by calling the room method directly (no network); this is where survivors are rewarded.
- Line 109: the survivor gets `SURVIVOR_ALIVE_POINTS = 10`.

```python
        def delta(player):
            name = player.name.split('#')[0]
            return {
                k: v - before[name][k]
                for k, v in self.stats(name).items()
                if k in ('survivor_kills', 'survivor_survived')
            }

        self.assertEqual(delta(shaman), {'survivor_kills': 1, 'survivor_survived': 0})
        self.assertEqual(delta(victim), {'survivor_kills': 0, 'survivor_survived': 0})
        self.assertEqual(delta(survivor), {'survivor_kills': 0, 'survivor_survived': 1})
        self.assertEqual(before[shaman.name.split('#')[0]]['survivor_shaman'], 1)
        self.assertEqual([before[name]['survivor_rounds'] for name in ('Aa', 'Bb', 'Cc')], [2, 1, 1])
        self.assertEqual(self.accounts.get(survivor.name).xp - xp_before, 20)
```

- Lines 111–117: helper giving the change in kills and survivals. `player.name` is `Aa#1234`, so the tag is cut off to index `before`.
- Line 119: every non-shaman death counts as a kill for each shaman (`record_death`).
- Line 120: the victim neither killed nor survived.
- Line 121: the living mouse survived once.
- Line 122: at the new round start the shaman's `survivor_shaman` counter was bumped (`record_round_start`).
- Line 123: Aa has played 2 survivor rounds (first one alone plus this one); Bb and Cc joined the first round mid-way and were not counted, so 1 each.
- Line 124: survivors also get `XP_PER_SURVIVAL = 20` XP.

### Lines 126–151 — défilante

```python
    async def test_defilante(self):
        clients = [await self.join(name, 'defilante1') for name in ('Aa', 'Bb', 'Cc')]
        room = self.world.rooms['en-defilante1']
        before = self.stats('Aa')
        round_code = await self.new_round('defilante1', 1801)
        for _ in range(2):
            await clients[0].send(Incoming.DEFILANTE_BONUS, (7).to_bytes(4, 'big'))
        await clients[0].settle()
        scores = self.received(clients[1], Outgoing.PLAYER_SCORE)
        self.assertEqual(len(scores), 1)
        self.assertEqual((scores[0].int(), scores[0].short()), (self.world.find_player('Aa').id, 1))
```

- Line 129: snapshot before the new round.
- Line 130: new round on the défilante map.
- Lines 131–132: Aa sends the same bonus id 7 twice.
- Lines 134–136: Bb sees only one `PLAYER_SCORE (8, 7)` update: Aa's id with score 1. `collect_bonus` remembers ids per round, so the same bonus cannot be counted twice.

```python
        await self.finish(clients[0], round_code)
        self.assertLessEqual(room.round_ends_at - time.monotonic(), 20)
        after = self.stats('Aa')
        self.assertEqual(
            (
                after['defilante_rounds'] - before['defilante_rounds'],
                after['defilante_finished'] - before['defilante_finished'],
                after['defilante_points'] - before['defilante_points'],
            ),
            (1, 1, 5),
        )
        self.assertEqual(self.accounts.get('Aa').firsts, 0)
        room.game_round = RACING_ROUNDS - 1
        room.end_game_round()
        self.assertEqual(self.accounts.get('Aa').firsts, 1)
```

- Line 137: Aa reaches the hole first.
- Line 138: once a défilante mouse reaches the hole, the round timer is cut to at most `HURRY_SECONDS = 20`.
- Lines 139–147: Aa gained 1 round, 1 finish and 5 points (1 bonus + 4 points for first place, `RACING_POINTS[1]`). `defilante_points` stores the round's points (`round_points`).
- Line 148: in défilante, first into the hole is not an account first.
- Lines 149–150: pretend this was round 9 of the 10-round game and end the game round directly. The leader by score (Aa, 5) is announced and gets a first (`add_first`).
- Line 151: now Aa has 1 first.

### Lines 153–159 — bootcamp counts even alone

```python
    async def test_bootcamp_counts_alone(self):
        client = await self.join('Aa', 'bootcamp1')
        round_code = await self.new_round('bootcamp1', 1301)
        await self.finish(client, round_code)
        self.assertEqual(self.stats('Aa')['bootcamp'], 1)
        unlocked = [legacy_fields(p) for p in self.received(client, Outgoing.LEGACY)]
        self.assertIn(['\x08\x0e', str(self.world.find_player('Aa').id), '256', '1', '0'], unlocked)
```

- Lines 154–156: one player in a bootcamp room finishes the bootcamp map with cheese.
- Line 157: one bootcamp completion saved, even with nobody else in the room.
- Line 158: all legacy packets received, split into fields.
- Line 159: one of them is "title unlocked" (`\x08\x0e`) with fields player id, title 256 (first bootcamp title), 1 star, gender 0. It is broadcast to the room by `rewards.announce`.

### Lines 161–179 — profile shows mode stats, badges and title stars

```python
    async def test_profile_shows_mode_stats_badges_and_title_stars(self):
        client = await self.join('Aa', 'room2')
        self.accounts.add_mode_stats('Aa', {'racing_firsts': 10000, 'bootcamp': 1001, 'survivor_kills': 5})
        await client.send(Incoming.COMMAND, utf('profil'))
        profile = await client.wait_for(Outgoing.PROFILE)
        profile.utf(), profile.int(), profile.int(), profile.byte(), profile.byte(), profile.utf(), profile.utf()
        stats = [profile.int() for _ in range(10)]
        self.assertEqual(stats[5], 1001)
```

- Line 162: a normal room (`room2` has no mode keyword).
- Line 163: add stats straight in the DB. The profile reads them from the DB, so this works while online.
- Line 164: chat command `profil` (own profile).
- Line 166: skip name, an unused int, creation time, profile role byte, gender byte, tribe name, soulmate name.
- Line 167: the 10 stat ints in `ProfileWindow` order.
- Line 168: index 5 is the bootcamp count.

```python
        profile.short()
        titles = dict((profile.short(), profile.byte()) for _ in range(profile.short()))
        self.assertEqual((titles[256], titles[286]), (2, 1))
        profile.utf(), profile.short()
        badges = [profile.short() for _ in range(profile.short())][::2]
        self.assertIn(126, badges)
        self.assertNotIn(122, badges)
        entries = [(profile.byte(), profile.int(), profile.int(), profile.short()) for _ in range(profile.byte())]
        self.assertEqual([entry[0] for entry in entries], [30, 31, 32, 33, 26, 27, 28, 29, 42, 43, 44])
        self.assertIn((32, 10000, 10000, 126), entries)
        self.assertIn((28, 5, 20000, 122), entries)
```

- Line 169: skip the currently shown title.
- Line 170: title list as `{title: stars}`. `range(profile.short())` reads the count before the generator reads pairs.
- Line 171: with 1001 bootcamps, title 256 (needs 1) has 2 stars and title 286 (needs 1000) has 1.
- Line 172: skip look string and level.
- Line 173: the badge count is the number of shorts (2 per badge: id and a `1`), so `[::2]` keeps only the ids.
- Line 174: `racing_firsts` reached its 10000 goal → badge 126.
- Line 175: 5 survivor kills is far from 20000 → no badge 122.
- Line 176: mode stat entries: a byte count (`packet.byte(len(MODE_STATS))` on the server), then for each `(stat id byte, value int, goal int, badge short)`.
- Line 177: entries are in `MODE_STATS` order (racing 30–33, survivor 26–29, défilante 42–44).
- Lines 178–179: concrete rows: racing firsts 10000 of 10000 (badge 126); survivor kills 5 of 20000 (badge 122).

### Lines 182–183 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

Racing test, step by step:

```mermaid
sequenceDiagram
    participant A as Aa client
    participant B as Bb client
    participant R as Room en-racing1
    participant DB as Accounts
    Note over R: test calls skip_to_map(1001)
    R->>DB: racing_rounds +1 for Aa, Bb, Cc
    R-->>A: NEW_MAP (round code)
    A->>R: GOT_CHEESE, ENTERED_HOLE
    R->>DB: Aa finished+1, firsts+1, podiums+1, account cheese/firsts/xp
    B->>R: GOT_CHEESE, ENTERED_HOLE
    R->>DB: Bb finished+1, podiums+1
```

## Gotchas

- The survivor test depends on Aa being chosen shaman because of the 10 points earned in the first (solo) round; changing shaman selection or survivor scoring changes which player is the victim, but the test finds roles dynamically so only the `survivor_rounds == [2, 1, 1]` line pins join order.
- `before` is taken at different moments per test (before vs after `new_round`), which decides whether the new round's start counters are in the delta.
- `room.end_round()` and `room.end_game_round()` are called directly on the server object; they run synchronously and do not start a new round.
- Players joining mid-round are spectators (`is_dead`) and are not counted in that round's start stats.
- Guests never get mode stats; every test creates real accounts.
