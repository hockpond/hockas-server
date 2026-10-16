# tests/test_racing.py

What this file does: tests racing rooms and custom (extracted) maps. One plain unit test checks that maps can be saved to and loaded from the SQLite `maps` table. Three end-to-end tests start a real server with a few in-memory racing maps, connect scripted guest clients, and check that a racing room only plays racing maps with no shaman and a 60-second timer, that finishing places award 4/3/2 points and cut the timer to 20 seconds when few mice are left, that the 10-round game ends with a winner announcement and a score reset, and that forcing a map (like the `/np` command does) works in any room and sends the map XML only for custom maps.

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/game/maps.py` (`CustomMap`, `Maps`, `save_maps`, `Maps.load`, `Maps.racing`, `round_seconds`, `shamans`), `server/game/room.py` (`mode`, `pick_map`, `skip_to_map`, `new_map_packet`, `hurry`, `hole_points`, `end_game_round`, `ROUND_COUNTER`), `server/game/gameplay.py` (`JOIN_ROOM`, `GOT_CHEESE`, `ENTERED_HOLE`), `server/accounts/login.py` (guest login) |
| Direct imports | `Accounts`, `start`, `CustomMap`, `Maps`, `save_maps`, `HURRY_SECONDS`, `RACING_ROUNDS`, `World`, `Incoming`, `Outgoing`, `PacketReader`, `Catalog` |
| Test helpers | `tests/support.py`: `Client`, `block`, `utf`, `temp_db_path` |
| Related tools | `save_maps`/`Maps.load` are also used by `tools/extract_maps.py`, `tools/maps_sync.py` and `server/app.py` (loads the maps DB at startup) |
| How it is run | `python3 -m unittest discover -s tests -p test_racing.py` |

```mermaid
flowchart LR
    T[tests/test_racing.py] -->|MapsTableTest| M[game/maps.py save_maps / Maps.load]
    M --> DB[(temp maps SQLite)]
    T -->|RacingTest| C[support.Client]
    C -- TCP --> P[game/player.py]
    P --> G[game/gameplay.py]
    G --> R[game/room.py]
    R --> M
```

## Key ideas

- **Custom map**: a map stored as XML with a code, an author and a category (`CustomMap(code, xml, author, category)`). The XML is zlib-compressed when the object is created and sent inside `NEW_MAP`. Map codes without a custom map are built-in "vanilla" maps the client already knows (no XML sent).
- **Racing categories**: `RACING_CATEGORIES = {17, 27, 37, 38}`. Racing rooms take any of them. In `NEW_MAP` the server always reports category 17 (`RACING`) for a racing map.
- **Racing rules**: no shaman, 60-second rounds, places 1/2/3 get 4/3/2 points and others 1 (`RACING_POINTS`). When fewer than 3 mice are still playing, the timer is cut to `HURRY_SECONDS = 20`. A game is 10 rounds (`RACING_ROUNDS`); after the last one the best scorer is announced and scores reset.
- **`skip_to_map(code)`**: sets `forced_next_map` and wakes the round loop, which starts that map at once without the countdown (what `/np` does).
- **zlib**: stdlib compression; `zlib.decompress` restores the XML.
- **Guest login**: an empty password hash logs in as a guest named `*Name`.
- **Fake client**: `support.Client` opens a real TCP socket, collects incoming packets in `client.received` from a background task, `send()` frames a packet, `wait_for()` pops the first packet with a code (5 s timeout), `settle()` sleeps 150 ms.
- **`unittest.TestCase` vs `IsolatedAsyncioTestCase`**: the first runs normal methods; the second runs `async def` tests each in its own event loop.

## Walkthrough

### Lines 1–15 — imports

```python
import time
import unittest
import zlib

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import CustomMap, Maps, save_maps
from server.game.room import HURRY_SECONDS, RACING_ROUNDS
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, block, utf
```

- Line 1: `time.monotonic()` to measure the remaining round time (a clock that never jumps backwards).
- Line 3: to decompress map XML from `NEW_MAP`.
- Line 7: map classes and the function that writes maps to SQLite.
- Line 8: hurry limit (20) and rounds per game (10).
- Lines 14–15: test helpers.

### Lines 17–23 — constants

```python
RACING_ROUND_SECONDS = 60

CATALOG = Catalog.load()
XML = (
    '<C><P /><Z><S><S L="800" H="40" X="400" Y="380" T="0" P="0,0,0.3,0.2,0,0,0,0" /></S><D><T X="700" Y="360" />'
    '<F X="100" Y="360" /><DS X="400" Y="300" /></D><O /></Z></C>'
)
```

- Line 17: the expected racing round length (matches `maps.round_seconds` for racing categories).
- Line 19: shop catalog, required by `World`.
- Lines 20–23: a small map: one ground (`<S L=800 H=40 ...>`, a wide floor with physics parameters in `P`), a hole `<T>`, a cheese `<F>`, a spawn `<DS>`. The server only stores and forwards it.

### Lines 26–30 — parse `NEW_MAP`

```python
def read_new_map(packet: PacketReader):
    code, _, round_code = packet.int(), packet.short(), packet.byte()
    length = packet.int()
    xml = zlib.decompress(bytes(packet.take(length))).decode() if length else ''
    return code, round_code, xml, packet.utf(), packet.byte()
```

- Line 27: map code (int), player count (short, ignored), round code (byte). Same order as `Room.new_map_packet`.
- Line 28: compressed XML length; 0 for a vanilla map.
- Line 29: decompress and decode the XML, or `''` when there is none.
- Line 30: return code, round code, XML, author (utf) and category (byte).

### Lines 33–41 — maps table round trip

```python
class MapsTableTest(unittest.TestCase):
    def test_load(self):
        db = support.temp_db_path(self)
        self.assertEqual(Maps.load(db).by_code, {})
        self.assertEqual(save_maps(db, [CustomMap(744038, XML, 'Kay#0095', 17), CustomMap(5, XML)]), [5, 744038])
        maps = Maps.load(db)
        self.assertEqual(sorted(maps.by_code), [5, 744038])
        self.assertEqual((maps.get(744038).author, maps.get(744038).category), ('Kay#0095', 17))
        self.assertEqual([custom.code for custom in maps.racing()], [744038])
```

- Line 35: fresh database path (file does not exist yet).
- Line 36: loading creates the `maps` table if needed (`maps.connect`) and returns an empty set.
- Line 37: `save_maps` inserts (or updates on code conflict) and returns the codes that were new, sorted. Map 5 uses default author `''` and category 0.
- Lines 38–39: reload from disk; both codes are present.
- Line 40: author and category survive the round trip.
- Line 41: `racing()` keeps only racing-category maps.

### Lines 44–55 — server with racing maps

```python
class RacingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        maps = Maps(
            {
                code: CustomMap(code, XML, f'Author{code}', category)
                for code, category in ((1001, 17), (1002, 27), (1003, 37), (2001, 0))
            }
        )
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG, maps)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Lines 46–51: three racing maps (categories 17, 27, 37) and one normal map 2001 (category 0), each with author `Author<code>` so the test can check the author field.
- Line 52: world with a temp account DB and these maps.
- Lines 53–54: listen on a random free port.
- Line 55: clients to close in teardown.

### Lines 57–63 — teardown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Close each client socket, stop the listener, cancel every room's round loop task.

### Lines 65–72 — log in as guest and move to a room

```python
    async def join(self, name: str, room: str = 'racing1') -> Client:
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf('') + utf('') + utf('')))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.send(Incoming.JOIN_ROOM, utf('') + utf(room) + utf(''))
        await client.settle()
        return client
```

- Line 68: login form with an empty password hash → guest `*Name`, start room default `1`.
- Line 69: wait until placed in room `1`.
- Line 70: `JOIN_ROOM (5, 38)`: language (empty = keep the player's community), room name, password (empty).
- Line 71: let the join finish. The emptied room `1` closes its round loop on its own.

### Lines 74–80 — helpers

```python
    def last(self, client: Client, code):
        return [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code][-1]

    async def finish(self, client: Client, round_code: int) -> None:
        await client.send(Incoming.GOT_CHEESE, round_code.to_bytes(4, 'big'))
        await client.send(Incoming.ENTERED_HOLE, b'\x00' + round_code.to_bytes(4, 'big'))
        await client.settle()
```

- Lines 74–75: the most recent packet with a code, without removing it. Raises `IndexError` if none.
- Lines 77–80: grab the cheese and enter the hole in the given round.

### Lines 82–97 — racing rooms play racing maps with no shaman

```python
    async def test_racing_room_plays_racing_maps_without_shaman(self):
        first = await self.join('First')
        second = await self.join('Second')
        room = self.world.rooms['en-racing1']
        self.assertEqual(room.mode, 'racing')
        room.skip_to_map(room.pick_map())
        await first.settle()
        code, _, xml, author, category = read_new_map(self.last(second, Outgoing.NEW_MAP))
        self.assertIn(code, (1001, 1002, 1003))
        self.assertEqual((xml, author, category), (XML, f'Author{code}', 17))
        self.assertFalse(any(p.is_shaman for p in room.players))
        self.assertAlmostEqual(room.round_ends_at - time.monotonic(), RACING_ROUND_SECONDS, delta=2)
        counter = self.last(second, Outgoing.ROUND_COUNTER)
        self.assertEqual((counter.byte(), counter.int()), (room.game_round, 0))
        for _ in range(20):
            self.assertIn(room.pick_map(), (1001, 1002, 1003))
```

- Lines 83–85: two guests in `racing1`; the room is stored as `en-racing1`.
- Line 86: the name contains `racing`, so the mode is racing.
- Lines 87–88: ask the rotation for a map and start it right away, with both players in the round.
- Lines 89–91: the newest `NEW_MAP` seen by the second player is one of the racing maps, with the full XML, the right author, and category reported as 17 even for maps saved as 27 or 37.
- Line 92: racing maps never have a shaman.
- Line 93: about 60 seconds left (2 s tolerance).
- Lines 94–95: points games send `ROUND_COUNTER (5, 1)`: current round number of the game, and the leader's id (0, nobody scored yet).
- Lines 96–97: 20 more picks always stay inside the racing maps (the "avoid replaying the current map" rule never empties the list).

### Lines 99–121 — points, hurry and game end

```python
    async def test_points_hurry_and_game_end(self):
        clients = [await self.join(name) for name in ('Aa', 'Bb', 'Cc', 'Dd')]
        room = self.world.rooms['en-racing1']
        room.skip_to_map(1001)
        await clients[0].settle()
        for client in clients:
            client.received.clear()
        round_code = room.round_code
        await self.finish(clients[0], round_code)
        self.assertGreater(room.round_ends_at - time.monotonic(), HURRY_SECONDS + 5)
        await self.finish(clients[1], round_code)
        self.assertLessEqual(room.round_ends_at - time.monotonic(), HURRY_SECONDS)
        self.assertEqual(self.last(clients[3], Outgoing.ROUND_TIME).short(), HURRY_SECONDS)
        await self.finish(clients[2], round_code)
        players = {p.name: p.score for p in room.players}
        self.assertEqual((players['*Aa'], players['*Bb'], players['*Cc'], players['*Dd']), (4, 3, 2, 0))
```

- Lines 100–106: four guests, fresh round on map 1001, old packets cleared, round code saved.
- Lines 107–108: after the first finisher 3 mice still play, so no hurry: more than 25 s left.
- Lines 109–111: after the second finisher only 2 are playing (< 3), so the timer drops to 20 s and every player gets `ROUND_TIME (5, 22)` with 20.
- Lines 112–114: third finisher; scores are 4, 3, 2 for places 1–3 and 0 for Dd who never finished. Guest names have the `*` prefix.

```python
        room.game_round = RACING_ROUNDS - 1
        room.end_game_round()
        await clients[0].settle()
        messages = [PacketReader(p[2:]).utf() for p in clients[3].received if (p[0], p[1]) == Outgoing.MESSAGE]
        self.assertTrue(any('*Aa' in m and 'wins the game' in m for m in messages))
        self.assertEqual((room.game_round, [p.score for p in room.players]), (0, [0, 0, 0, 0]))
```

- Lines 116–117: jump to the last round of the game and end it directly (synchronous call on the room).
- Lines 119–120: everyone receives a translated message (`MeilleurJoueur` key) naming `*Aa` as the winner.
- Line 121: the game counter and all scores are reset to 0.

### Lines 123–133 — forcing a map works in any room

```python
    async def test_np_loads_an_extracted_map_anywhere(self):
        client = await self.join('Mouse', room='2')
        room = self.world.rooms['en-2']
        self.assertEqual(room.mode, 'normal')
        room.skip_to_map(2001)
        await client.settle()
        code, _, xml, author, category = read_new_map(self.last(client, Outgoing.NEW_MAP))
        self.assertEqual((code, xml, author, category), (2001, XML, 'Author2001', 0))
        room.skip_to_map(5)
        await client.settle()
        self.assertEqual(read_new_map(self.last(client, Outgoing.NEW_MAP))[2], '')
```

- Lines 124–126: room `2` has no mode keyword, so it is a normal room.
- Lines 127–130: forcing custom map 2001 sends its XML, author and category 0.
- Lines 131–133: forcing code 5 (no custom map) sends an empty XML: the client draws its built-in vanilla map 5.

### Lines 136–137 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

`test_points_hurry_and_game_end`:

```mermaid
sequenceDiagram
    participant A as *Aa
    participant B as *Bb
    participant R as Room en-racing1
    participant D as *Dd
    A->>R: GOT_CHEESE + ENTERED_HOLE
    R-->>D: PLAYER_FINISHED (place 1, score 4)
    Note over R: 3 still playing, no hurry
    B->>R: GOT_CHEESE + ENTERED_HOLE
    R-->>D: PLAYER_FINISHED (place 2, score 3)
    R-->>D: ROUND_TIME 20 (hurry: 2 playing)
    Note over R: test calls end_game_round() at round 10
    R-->>D: MESSAGE "*Aa wins the game"
```

## Gotchas

- In `NEW_MAP`, every racing category is reported as 17; the test expects that, not the stored category.
- `last()` reads the newest packet but leaves it in `received`; `wait_for()` would remove it.
- The hurry rule only shortens the timer; if less than 20 s are already left, nothing is sent.
- `end_game_round()` is called directly, so the winner message is checked without waiting 10 real rounds.
- Joining a room is a two-step process in these tests (login lands in room `1`, then `JOIN_ROOM`), so the start room briefly exists.
