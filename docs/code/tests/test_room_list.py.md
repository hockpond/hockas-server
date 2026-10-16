# tests/test_room_list.py

What this file does: one end-to-end test for the room list window (the list of open rooms per game mode that the player opens from the chat bar). It starts a real server, logs four guests into different rooms, then asks for the room list in three modes and checks the mode tabs, the selected tab, which rooms are listed with how many players, the order, and the "always show the first room of the mode" rule. Private rooms (`*strm_...`) must stay hidden.

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/game/room_list.py` (`MODE_IDS`, `listed`, `room_entry`, `send_room_list`, `on_room_list`), `server/game/room.py` (`mode`, `owner_name`, room cleanup when empty), `server/game/gameplay.py` (`on_join_room`), `server/game/communities.py` (room keys, flag) |
| Direct imports | `Accounts`, `start`, `World`, `Incoming`, `Outgoing`, `Catalog` |
| Test helpers | `tests/support.py`: `Client`, `block`, `utf`, `temp_db_path` |
| How it is run | `python3 -m unittest discover -s tests -p test_room_list.py` |

```mermaid
flowchart LR
    T[tests/test_room_list.py] --> C[support.Client]
    C -- "ROOM_LIST (26,35) mode byte" --> RL[game/room_list.py on_room_list]
    RL --> W[World.rooms]
    RL -- "ROOM_LIST reply" --> C
```

## Key ideas

- **Mode ids**: the client numbers game modes. `MODE_IDS = {1: 'normal', 3: 'vanilla', 8: 'survivor', 9: 'racing', 2: 'bootcamp', 10: 'defilante'}`; dict order is the tab order.
- **Room mode**: decided by the room name (`racing2` → racing, `5` → normal). See `Room.mode`.
- **Listed rooms**: same mode, at least one player, no password, not a private "strm" room (`owner_name()` is `None`), same community as the asker.
- **Default first room**: `1` for normal, `<mode>1` otherwise (`racing1`, `bootcamp1`). If it is not already in the list it is appended with 0 players, so there is always somewhere to go.
- **Sorting**: rooms are sorted by player count, most first.
- **Community**: a language region (`en`); the room list entry carries the community code and its flag (`GB` for `en`).
- **Fake client**: `support.Client` is a real TCP client; incoming packets pile up in `client.received`; `wait_for(code)` pops the first packet with that code; `settle()` sleeps 150 ms.

## Walkthrough

### Lines 1–12 — imports and catalog

```python
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.shop.catalog import Catalog

import support
from support import Client, block, utf

CATALOG = Catalog.load()
```

- Lines 3–7: what is needed to start a server (`Accounts` store, `start`, `World`, `Catalog`) and the packet codes.
- Lines 9–10: test helpers.
- Line 12: load the shop catalog once.

### Lines 15–20 — setup

```python
class RoomListTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Line 15: async test class; each test gets its own event loop.
- Lines 17–19: world with a temp database, server on a random free port.
- Line 20: opened clients, closed in teardown.

### Lines 22–28 — teardown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Close clients, stop the listener, cancel room round loops.

### Lines 30–37 — guest login and room change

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

- Line 33: guest login (empty password hash), lands in room `1`.
- Line 35: `JOIN_ROOM`: language (empty), room name, password (empty).
- Line 36: wait for the move. Room `1` becomes empty and its round loop removes it from `world.rooms`.

### Lines 39–50 — request and parse the room list

```python
    async def room_list(self, client: Client, mode: int):
        client.received.clear()
        await client.send(Incoming.ROOM_LIST, bytes([mode]))
        packet = await client.wait_for(Outgoing.ROOM_LIST)
        modes = [packet.byte() for _ in range(packet.byte())]
        selected, rooms = packet.byte(), []
        while packet.rest():
            self.assertEqual(packet.byte(), 0)
            community, flag, name = packet.utf(), packet.utf(), packet.utf()
            rooms.append((name, packet.short(), packet.byte(), packet.bool(), packet.bool()))
            self.assertEqual((community, flag), ('en', 'GB'))
        return modes, selected, rooms
```

- Line 40: drop old packets so the right reply is read.
- Line 41: `ROOM_LIST (26, 35)` with one byte: the wanted mode id.
- Line 43: tab list: a count byte then that many mode id bytes.
- Line 44: the selected tab id.
- Line 45: entries follow until the packet ends.
- Line 46: each entry starts with `ROOM_ENTRY = 0` (entry type byte).
- Line 47: community, flag, room short name.
- Line 48: player count (short), an unused byte, FunCorp active flag (bool), and another unused bool.
- Line 49: every room here is in the `en` community, shown with the `GB` flag.
- Line 50: return tabs, selected tab and the list of `(name, players, 0, funcorp, False)` tuples.

### Lines 52–65 — the test

```python
    async def test_lists_rooms_of_the_mode(self):
        racer = await self.join('Racer', 'racing2')
        await self.join('Other', 'racing2')
        await self.join('Mouse', '5')
        await self.join('Hidden', '*strm_hidden')
        modes, selected, rooms = await self.room_list(racer, 0)
        self.assertEqual(modes, [1, 3, 8, 9, 2, 10])
        self.assertEqual(selected, 9)
        self.assertEqual([room[:2] for room in rooms], [('racing2', 2), ('racing1', 0)])
```

- Lines 53–56: two players in `racing2`, one in normal room `5`, one in a private room `*strm_hidden` (rooms starting with `*` are not tied to a community, and `strm_<name>` rooms belong to that player).
- Line 57: ask with mode 0, which is not a known id. The server falls back to the asker's current room mode (racing).
- Line 58: tabs in the official order.
- Line 59: the selected tab is racing (9).
- Line 60: `racing2` with 2 players, then the default `racing1` with 0 (added because no `racing1` room exists).

```python
        _, selected, rooms = await self.room_list(racer, 1)
        self.assertEqual(selected, 1)
        self.assertEqual([room[:2] for room in rooms], [('5', 1), ('1', 0)])
        _, selected, rooms = await self.room_list(racer, 2)
        self.assertEqual((selected, [room[0] for room in rooms]), (2, ['bootcamp1']))
```

- Lines 61–63: normal tab: room `5` with 1 player, then default room `1` with 0. Room `1` was where everyone first landed; it no longer exists because it emptied, and `*strm_hidden` is not listed.
- Lines 64–65: bootcamp tab: no bootcamp room is open, so only the default `bootcamp1` is shown.

### Lines 68–69 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

1. The racer's client sends `ROOM_LIST` with mode byte `0`.
2. `on_room_list` sees 0 is unknown, looks at the player's room (`en-racing2`, mode `racing`) and picks id 9.
3. `send_room_list` filters `world.rooms` with `listed(...)`, sorts by player count, writes the tab list, the selected id, one entry per room, and appends `racing1` with 0 players since it is missing.
4. The test parses the reply.

## Gotchas

- An unknown mode id never errors; it silently means "my current mode".
- The default room is only appended if a room with that exact short name is not already listed; a password-protected `racing1` is filtered out, so the list would still show `racing1` with 0 players even though it has players.
- Room `1` disappears right after the guests leave it; if that cleanup were slower, `('1', 0)` would still be the result because the empty room is filtered out and the default is appended.
- The parser asserts the exact entry layout; adding a field in `room_entry` breaks this test on purpose.
