# tests/test_communities.py

## What this file does

End-to-end tests for **communities** (the game's per-language "logical servers"). A real server is started on a random
port and fake clients log in as guests. The tests prove that the language list and language choice packets are right
(including right-to-left languages and unknown codes), that players of different communities get different rooms with
the same short name, that the room list only shows your own community, and that a player can still join another
community's room by typing its prefix (`br-1`) or a shared `*` room.

## Where it fits

- Tests: `server/accounts/login.py` (`on_language`, `on_language_list`, `on_login`), `server/game/communities.py`
  (`LANGUAGES`, `find`, `room_key`, `flag`), `server/game/room_list.py` (`send_room_list`, `room_entry`),
  `server/game/gameplay.py` (`on_join_room`), `server/game/room.py` (`JOINED_ROOM` packet).
- Setup: `server/app.py` (`start`), `server/game/world.py` (`World`), `server/accounts/store.py` (`Accounts`),
  `server/shop/catalog.py` (`Catalog.load()`), `tests/support.py` (`Client`, `block`, `utf`, `temp_db_path`).

```mermaid
flowchart LR
    T[tests/test_communities.py] -->|Client over TCP| SRV[server.app.start]
    SRV --> LOGIN[accounts/login.py]
    SRV --> GP[game/gameplay.py JOIN_ROOM]
    SRV --> RL[game/room_list.py]
    LOGIN --> COM[game/communities.py]
    GP --> COM
    RL --> COM
```

## Key ideas

| Term | Meaning |
|---|---|
| Community | A group of players by language (`en`, `br`, `fr`, ...). Rooms are separate per community: room `1` for an English player is `en-1`, for a Brazilian player `br-1`. |
| Language code vs community | Usually the same, but not always: language `tl` (Filipino) plays in community `ph`, `cs` (Czech) in `sk`. |
| Flag | A two-letter country code the client shows (`GB` for `en`, `BR` for `br`, `SA` for Arabic). |
| Right-to-left | Arabic and Hebrew are written right to left; `LANGUAGE_OK` carries a bool for it. |
| `*` rooms | Rooms whose name starts with `*` are shared by every community (no prefix added). |
| Guest login | The login packet with an empty password hash: the player gets a `*Name` guest name. |
| `IsolatedAsyncioTestCase` | `unittest` class whose tests are `async def`; each test gets its own event loop and runs `asyncSetUp`/`asyncTearDown`. |
| `round_task` | Every room runs its rounds in an asyncio task; tests cancel them so nothing keeps running after the test. |

## Walkthrough

### Lines 1–11 — imports

```python
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game import communities
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.shop.catalog import Catalog

import support
from support import Client, block, utf
```

- `Accounts`, `World`, `Catalog` build the server state; `start` opens the TCP listener.
- `communities` is imported to compare with `LANGUAGES`.
- `Incoming`/`Outgoing` name the packet codes.
- `support` gives the temp database; `Client`, `block`, `utf` build and send packets.

### Line 13 — shop catalog loaded once

```python
CATALOG = Catalog.load()
```

- `Catalog.load()` reads `server/data/shop_catalog.json`; loading once per module keeps the tests fast.

### Lines 16–21 — asyncSetUp: a fresh server per test

```python
class CommunityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- A world with an empty temporary database.
- `start(self.world, port=0)`: port 0 lets the OS pick a free port; line 20 reads which one it picked.
- `self.clients` remembers every client to close it later.

### Lines 23–29 — asyncTearDown: stop everything

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Disconnects every client, closes the listener and waits until it is closed.
- Cancels every room's round loop task, otherwise those tasks would outlive the test's event loop.

### Lines 31–38 — connect: log in as a guest in a given language

```python
    async def connect(self, name: str, language: str, room: str = '1') -> Client:
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LANGUAGE, utf(language))
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf('') + utf('') + utf(room)))
        client.joined = await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client
```

- Opens a client and keeps it in `self.clients`.
- Line 34: sends `LANGUAGE` with the language code first, as the real client does on the login screen.
- Line 35: sends the `LOGIN` form inside a block: name, one byte `0x2e` (read and ignored by the server), an empty password hash (so: guest), an empty loader URL and the room name.
- Line 36: waits for `JOINED_ROOM` and keeps the reader on the client object (`client.joined`) for later checks.
- Line 37: lets the remaining login packets arrive.

### Lines 40–47 — test_language_list_and_choice: the list

```python
    async def test_language_list_and_choice(self):
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LANGUAGE_LIST)
        listed = await client.wait_for(Outgoing.LANGUAGE_LIST)
        entries = [(listed.utf(), listed.utf(), listed.utf()) for _ in range(listed.short())]
        self.assertEqual(len(entries), len(communities.LANGUAGES))
        self.assertIn(('br', 'Português (Brasil)', 'BR'), entries)
```

- A client that has not logged in asks for the language list.
- The answer is a short count followed by `(code, label, flag)` strings for each language.
- It must have one entry per language in `communities.LANGUAGES`, including `('br', 'Português (Brasil)', 'BR')`.

### Lines 48–55 — test_language_list_and_choice: choosing

```python
        await client.send(Incoming.LANGUAGE, utf('pt-BR'))
        chosen = await client.wait_for(Outgoing.LANGUAGE_OK)
        self.assertEqual((chosen.utf(), chosen.utf(), chosen.bool()), ('br', 'BR', False))
        await client.send(Incoming.LANGUAGE, utf('ar'))
        chosen = await client.wait_for(Outgoing.LANGUAGE_OK)
        self.assertEqual((chosen.utf(), chosen.utf(), chosen.bool()), ('ar', 'SA', True))
        await client.send(Incoming.LANGUAGE, utf('klingon'))
        self.assertEqual((await client.wait_for(Outgoing.LANGUAGE_OK)).utf(), 'en')
```

- `pt-BR` is an alias of `br`: the answer is code `br`, flag `BR`, not right-to-left.
- `ar` (Arabic) answers flag `SA` and right-to-left `True`.
- An unknown code `klingon` falls back to the default language, `en`.
- Only the first fields of `LANGUAGE_OK` are read; the server also sends `bool(True)` and an empty string after them.

### Lines 57–63 — test_communities_have_their_own_rooms: separate rooms

```python
    async def test_communities_have_their_own_rooms(self):
        english = await self.connect('Anglo', 'en')
        brazilian = await self.connect('Brasileiro', 'br')
        self.assertIsNot(self.world.find_player('*Anglo').room, self.world.find_player('*Brasileiro').room)
        packet = (await self.connect('Outro', 'br')).joined
        self.assertEqual((packet.bool(), packet.utf(), packet.utf()), (True, 'br-1', 'BR'))
        self.assertIs(self.world.find_player('*Outro').room, self.world.find_player('*Brasileiro').room)
```

- An English guest and a Brazilian guest both ask for room `1`.
- Guest names get a `*` prefix, so the world is searched for `*Anglo` and `*Brasileiro`; their rooms are different objects.
- A second Brazilian guest gets `JOINED_ROOM` with `(official=True, 'br-1', 'BR')` and lands in the same room as the first Brazilian. Room `1` counts as an official room.

### Lines 65–73 — test_communities_have_their_own_rooms: the room list

```python
        await english.send(Incoming.ROOM_LIST, bytes([1]))
        listing = await english.wait_for(Outgoing.ROOM_LIST)
        listing.take(listing.byte() + 1)
        rooms = []
        while listing.rest():
            listing.byte()
            rooms.append((listing.utf(), listing.utf(), listing.utf()))
            listing.take(5)
        self.assertEqual(rooms, [('en', 'GB', '1')])
```

- The English client asks for the room list of mode id 1.
- Line 67: skips the header: a byte with the number of mode tabs, those tab bytes, and the selected mode byte (`byte() + 1` bytes in total).
- Lines 69–72: each room entry is a type byte, then community, flag and name strings, then 5 bytes (short player count, a byte, two bools) that are skipped.
- Only `('en', 'GB', '1')` is listed: the Brazilian room is hidden from English players.

### Lines 75–81 — test_communities_have_their_own_rooms: crossing over

```python
        await english.send(Incoming.JOIN_ROOM, utf('') + utf('br-1') + utf(''))
        await english.settle()
        self.assertEqual(self.world.find_player('*Anglo').room.name, 'br-1')
        await brazilian.send(Incoming.JOIN_ROOM, utf('br') + utf('*shared') + utf(''))
        await english.send(Incoming.JOIN_ROOM, utf('en') + utf('*shared') + utf(''))
        await english.settle()
        self.assertIs(self.world.find_player('*Anglo').room, self.world.find_player('*Brasileiro').room)
```

- The English player joins `br-1` by typing the prefix: `room_key` keeps a valid typed community prefix, so he ends up in `br-1`.
- Then both players join `*shared` (with their own language in the first field): `*` rooms are not prefixed, so they meet in the same room.

### Lines 84–85 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant A as Anglo (en)
    participant S as server
    participant B as Brasileiro (br)
    A->>S: LANGUAGE "en"
    A->>S: LOGIN guest, room "1"
    S->>A: JOINED_ROOM (true, "en-1", "GB")
    B->>S: LANGUAGE "br"
    B->>S: LOGIN guest, room "1"
    S->>B: JOINED_ROOM (true, "br-1", "BR")
    A->>S: ROOM_LIST mode 1
    S->>A: only en rooms: ("en","GB","1")
    A->>S: JOIN_ROOM "", "br-1", ""
    Note over S: room_key("br-1","en") = "br-1"
    A->>S: JOIN_ROOM "en", "*shared", ""
    B->>S: JOIN_ROOM "br", "*shared", ""
    Note over S: both in "*shared"
```

## Gotchas

- The language must be sent **before** login; the community is fixed from `player.community` when the room key is built.
- `communities.find` also accepts the first part of a code (`pt-PT` → `pt`) and has aliases (`pt-br`, `zh`, `jp`, ...).
- A room name that looks like `xx-name` is only treated as a community prefix when `xx` is a known community;
  otherwise the whole text is the short name.
- The room list always appends the mode's default room (here `1`) if it is not already listed, even with 0 players.
- The test reads `listing.byte()` (signed) for the tab count; fine while there are fewer than 128 tabs.
