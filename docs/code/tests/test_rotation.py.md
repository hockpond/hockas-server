# tests/test_rotation.py

What this file does: tests the map rotation rules — which map categories each room type plays, in what order, how many shamans each category has, and how long each round lasts. One plain unit test checks the rule functions in `server/game/maps.py` against values from the Transformice wiki. Five end-to-end tests start a real server with one custom map per category and check the normal-room rotation order, that mode rooms (bootcamp, survivor, défilante, vanilla) only use their own categories, the fall-back to built-in vanilla maps when a slot has no maps, the shaman count and timer per map, and bootcamp respawning.

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/game/maps.py` (`ROTATIONS`, `VANILLA`, `shamans`, `round_seconds`, `Maps.in_categories`), `server/game/room.py` (`pick_map`, `rotation_slot`, `pick_shamans`, `skip_to_map`, `SHAMAN_INFO` in `send_round_state`, `respawn_later`, `bring_back`, `end_round_if_everyone_done`, `VANILLA_MAPS`), `server/game/gameplay.py` (`DIED`, `JOIN_ROOM`) |
| Direct imports | `Accounts`, `start`, `ROTATIONS`, `VANILLA`, `CustomMap`, `Maps`, `round_seconds`, `shamans`, `VANILLA_MAPS`, `World`, `Incoming`, `Outgoing`, `PacketReader`, `Catalog` |
| Test helpers | `tests/support.py`: `Client`, `block`, `utf`, `temp_db_path` |
| How it is run | `python3 -m unittest discover -s tests -p test_rotation.py` |

```mermaid
flowchart LR
    T[tests/test_rotation.py] -->|RotationRulesTest| M[game/maps.py]
    T -->|RotationTest| C[support.Client]
    C -- TCP --> R[game/room.py]
    R --> M
    T -. calls pick_map / skip_to_map .-> R
```

## Key ideas

- **Map category**: a number saying what kind of map it is. Examples used here: `0`/`1` normal, `3`/`13` bootcamp, `4`, `5`, `6`, `7` (no shaman), `8` (two shamans), `9`, `10`/`11`/`24` survivor (`11` no shaman, `24` two shamans), `17` racing, `18` défilante, `66`. `VANILLA = -1` means "a built-in client map" (codes 0–210, `VANILLA_MAPS`).
- **Rotation**: `maps.ROTATIONS[mode]` is a tuple of slots; each slot is a tuple of allowed categories. `Room.pick_map` moves `rotation_slot` to the next slot (wrapping around) and picks a random custom map of those categories; if there is none, a random vanilla code. The normal rotation has 11 slots: `(0,1), V, 4, 9, 5, (0,1), V, 8, 6, 7, 66`.
- **Shaman count**: `shamans(category)` is 0 for `NO_SHAMAN` categories (3, 7, 11, 13, 18 and racing), 2 for `DUAL_SHAMAN` (8, 24), otherwise 1. The room also caps it at `players - 1`.
- **Round length**: `round_seconds(category)`: racing 60, bootcamp 360, survivor 90, everything else 120.
- **Bootcamp respawn**: in bootcamp a dead mouse comes back after `RESPAWN_SECONDS = 2`, and only the timer ends the round.
- **`SHAMAN_INFO (8, 11)`**: tells clients who the shamans are: two player ids (0 = none), then style fields.
- **Fake client**: `support.Client` is a real TCP client; incoming packets collect in `client.received`; `settle()` sleeps 150 ms.

## Walkthrough

### Lines 1–15 — imports

```python
import asyncio
import time
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import ROTATIONS, VANILLA, CustomMap, Maps, round_seconds, shamans
from server.game.room import VANILLA_MAPS
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, block, utf
```

- Line 1: `asyncio.sleep` to wait for the respawn.
- Line 2: `time.monotonic()` to read the remaining round time.
- Line 7: the rule tables/functions under test.
- Line 8: `range(0, 211)`, the built-in vanilla map codes.

### Lines 17–36 — one custom map per category

```python
CATALOG = Catalog.load()
XML = '<C><P /><Z><S /><D /><O /></Z></C>'
CATEGORY_OF = {
    1100: 0,
    1101: 1,
    1104: 4,
    1105: 5,
    1106: 6,
    1107: 7,
    1108: 8,
    1109: 9,
    1166: 66,
    1203: 3,
    1213: 13,
    1210: 10,
    1211: 11,
    1224: 24,
    1218: 18,
    1217: 17,
}
```

- Line 17: shop catalog for `World`.
- Line 18: an empty but valid map XML (settings, empty ground/decor/objects).
- Lines 19–36: map code → category. Codes are chosen so the category is readable from the code (`11xx` normal-room categories, `12xx` mode categories). Since none is in 0–210, any vanilla pick is easy to tell apart.

### Lines 39–47 — rule values from the wiki

```python
class RotationRulesTest(unittest.TestCase):
    def test_rules_from_the_wiki(self):
        self.assertEqual(
            [shamans(c) for c in (VANILLA, 0, 4, 7, 8, 10, 11, 24, 17, 3, 18)], [1, 1, 1, 0, 2, 1, 0, 2, 0, 0, 0]
        )
        self.assertEqual(
            [round_seconds(c) for c in (VANILLA, 5, 17, 3, 13, 10, 24, 18)], [120, 120, 60, 360, 360, 90, 90, 120]
        )
        self.assertEqual(len(ROTATIONS['normal']), 11)
```

- Lines 41–43: shaman counts. Vanilla/0/4/10 → 1; 7, 11, 17 (racing), 3 (bootcamp), 18 (défilante) → 0; 8 and 24 → 2.
- Lines 44–46: round seconds. Note défilante (18) is not special-cased and gets the default 120.
- Line 47: the normal rotation has 11 slots.

### Lines 50–56 — server with all the maps

```python
class RotationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        maps = Maps({code: CustomMap(code, XML, 'A', category) for code, category in CATEGORY_OF.items()})
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG, maps)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Line 52: build the in-memory map set from `CATEGORY_OF`.
- Lines 53–55: world and server on a random port.

### Lines 58–64 — teardown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Close clients, stop the server, cancel room loops.

### Lines 66–73 — guest login then join a room

```python
    async def join(self, name: str, room: str) -> Client:
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf('') + utf('') + utf('')))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.send(Incoming.JOIN_ROOM, utf('') + utf(room) + utf(''))
        await client.settle()
        return client
```

- Line 69: guest login (empty password hash) into the default room.
- Line 71: move to the wanted room (`JOIN_ROOM`: language, room name, password).

### Lines 75–76 — category of a picked code

```python
    def category(self, room, code):
        return CATEGORY_OF.get(code, VANILLA)
```

- Any code not in the table is a built-in vanilla map. The `room` argument is unused.

### Lines 78–85 — normal rotation order

```python
    async def test_normal_rotation_order(self):
        await self.join('Mouse', 'rotation')
        room = self.world.rooms['en-rotation']
        room.rotation_slot = -1
        picked = [self.category(room, room.pick_map()) for _ in range(11)]
        self.assertIn(picked[0], (0, 1))
        self.assertEqual(picked[1:], [VANILLA, 4, 9, 5, picked[5], VANILLA, 8, 6, 7, 66])
        self.assertIn(picked[5], (0, 1))
```

- Line 79: room `rotation` has no mode keyword, so it uses the normal rotation.
- Line 81: reset the slot so the next pick is slot 0 (the first round already advanced it).
- Line 82: call `pick_map` 11 times (one full cycle) and turn each code into its category.
- Lines 83–85: slot 0 and slot 5 accept category 0 or 1 (random), so they are checked with `assertIn`; every other slot must give exactly its category, with the two vanilla slots giving built-in maps.

### Lines 87–93 — mode rooms only play their categories

```python
    async def test_modes_only_play_their_categories(self):
        expected = {'bootcamp1': {3, 13}, 'survivor1': {10, 11, 24}, 'defilante1': {18}, 'vanilla1': {VANILLA}}
        for name, categories in expected.items():
            await self.join(name.title(), name)
            room = self.world.rooms['en-' + name]
            room.map_code = 0
            self.assertEqual({self.category(room, room.pick_map()) for _ in range(20)}, categories, name)
```

- Line 88: room name → the set of categories it may use.
- Line 90: a guest per room (`Bootcamp1`, `Survivor1`, ...).
- Line 92: `pick_map` avoids the current map when there are alternatives. The test sets `map_code = 0` (not one of the custom maps) so all maps of the mode stay possible.
- Line 93: over 20 picks the set of categories seen must equal the expected set exactly — so the mode never strays outside its categories and (with very high probability) every allowed category shows up. The last argument is the failure message.

### Lines 95–99 — empty slot falls back to vanilla

```python
    async def test_empty_slot_falls_back_to_vanilla(self):
        self.world.maps = Maps({})
        await self.join('Mouse', 'empty')
        room = self.world.rooms['en-empty']
        self.assertTrue(all(room.pick_map() in VANILLA_MAPS for _ in range(11)))
```

- Line 96: replace the world's maps with none. Rooms read `world.maps` at pick time, so the change takes effect.
- Line 99: a full normal cycle of picks all return built-in vanilla codes (0–210).

### Lines 101–111 — shamans and round time follow the map

```python
    async def test_shamans_and_round_time_follow_the_map(self):
        clients = [await self.join(name, 'shamans') for name in ('Aa', 'Bb', 'Cc')]
        room = self.world.rooms['en-shamans']
        for code, count, seconds in ((1108, 2, 120), (1107, 0, 120), (1104, 1, 120)):
            room.skip_to_map(code)
            await clients[0].settle()
            self.assertEqual(sum(p.is_shaman for p in room.players), count, code)
            self.assertAlmostEqual(room.round_ends_at - time.monotonic(), seconds, delta=2)
            info = [PacketReader(p[2:]) for p in clients[2].received if (p[0], p[1]) == Outgoing.SHAMAN_INFO][-1]
            ids = {info.int(), info.int()} - {0}
            self.assertEqual(ids, {p.id for p in room.players if p.is_shaman})
```

- Line 102: three players, so up to 2 shamans are possible.
- Line 104: map 1108 (category 8) → 2 shamans; 1107 (category 7) → 0; 1104 (category 4) → 1. All 120 s rounds.
- Lines 105–106: force the map and let the round start.
- Line 107: count server-side shamans (`True` counts as 1 in `sum`).
- Line 108: remaining time is about 120 s.
- Line 109: newest `SHAMAN_INFO` seen by the third client.
- Lines 110–111: the two ids in it, minus the 0 placeholder, are exactly the shamans' ids.

### Lines 113–127 — bootcamp respawns and never ends early

```python
    async def test_bootcamp_respawns_and_never_ends_early(self):
        client = await self.join('Mouse', 'bootcamp1')
        room = self.world.rooms['en-bootcamp1']
        room.skip_to_map(1203)
        await client.settle()
        self.assertAlmostEqual(room.round_ends_at - time.monotonic(), 360, delta=2)
        player = room.players[0]
        client.received.clear()
        await client.send(Incoming.DIED, room.round_code.to_bytes(4, 'big') + b'\x00')
        await client.settle()
        self.assertTrue(player.is_dead)
        self.assertFalse(room.round_over.is_set())
        await asyncio.sleep(2.3)
        self.assertTrue(player.is_playing)
        self.assertIn(Outgoing.PLAYER_JOINED, [(p[0], p[1]) for p in client.received])
```

- Lines 116–118: bootcamp map 1203 → a 360-second round.
- Line 119: the server-side player object.
- Line 121: the only mouse dies (round code + death type 0).
- Line 123: the server marks it dead.
- Line 124: in other modes the round would end when nobody is left playing; bootcamp skips that (`end_round_if_everyone_done` returns early).
- Lines 125–126: after a bit more than 2 s the mouse is back (`bring_back` reset `is_dead`).
- Line 127: the respawn is shown to the room as a `PLAYER_JOINED (144, 2)` packet.

### Lines 130–131 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

How `pick_map` works for the normal room in `test_normal_rotation_order`:

1. `rotation_slot` goes from -1 to 0; slot 0 is `(0, 1)`.
2. `world.maps.in_categories((0, 1))` returns maps 1100 and 1101.
3. If the room's current map is in that list and there are alternatives, it is removed.
4. A random code is returned; the test maps it to its category.
5. Slot 1 is `(VANILLA,)`; no custom map has category -1, so a random code from 0–210 is returned.

## Gotchas

- `pick_map` does not change `room.map_code`; only `start_round` does. That is why `test_modes_only_play_their_categories` can call it 20 times in a row.
- The shaman count is capped at `players - 1`; with fewer than 3 players the 2-shaman check would fail.
- `test_bootcamp_respawns_and_never_ends_early` really waits 2.3 seconds; it depends on `RESPAWN_SECONDS = 2`.
- Set-equality over 20 random picks could, in theory, miss a category (probability about 2 × 0.5^20 for bootcamp); in practice it never does.
