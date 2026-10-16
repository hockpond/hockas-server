# tests/test_server.py

What this file does: end-to-end tests that start the real game server on a random local port and talk to it through real TCP sockets using the scripted fake client from `tests/support.py`. They cover the account life cycle: guest login, captcha-protected registration, password login, refusing a second login, staff tags, the order of login packets, the player list format, winning cheese and seeing it on the profile, starting money, buying and equipping clothes, gender changes over Tribulle, roles and playtime in the login packet, admin-only titles, and the `/temps`, `/mod`, `/mapcrew` chat commands.

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/app.py` (`start`), `server/game/player.py` (connection loop, dispatch), `server/accounts/login.py` (login, captcha, sign-up), `server/accounts/store.py` (`Accounts`), `server/game/world.py` (`World`), `server/game/room.py` (joining, new map), `server/game/gameplay.py` (cheese, hole), `server/progression/handlers.py` (profile, titles, skills, level), `server/shop/handlers.py` (shop), `server/social/friends.py` (gender), `server/commands/player.py` (`profil`, `titre`, `temps`, `mod`, `mapcrew`) |
| Direct imports | `server.accounts.roles.Role`, `server.accounts.store.Accounts`, `server.app.start`, `server.game.world.World`, `server.net.opcodes` (`Incoming`, `LoginResult`, `Outgoing`, `Tribulle`), `server.progression.rules.ADMIN_TITLES`, `server.shop.catalog.Catalog` |
| Test helpers | `tests/support.py`: `Client`, `block`, `client_hash`, `utf`, `temp_db_path`, `read_captcha` |
| How it is run | `python3 -m unittest discover -s tests -p test_server.py` (the `-s tests` puts `tests/` on `sys.path`, which is why `import support` works) |

```mermaid
flowchart LR
    T[tests/test_server.py] --> S[tests/support.py Client]
    S -- TCP 127.0.0.1 --> A[server/app.py start]
    A --> P[game/player.py Player.run]
    P --> D[net/dispatch ROUTES]
    D --> L[accounts/login.py]
    D --> G[game/gameplay.py]
    D --> C[commands/player.py]
    D --> SH[shop/handlers.py]
    D --> TR[social/handlers.py Tribulle]
    L --> DB[(temp SQLite file)]
```

## Key ideas

- **`unittest.IsolatedAsyncioTestCase`**: a test class whose `test_*` methods are `async def`. Each test runs in its own fresh asyncio event loop; `asyncSetUp`/`asyncTearDown` run before/after each test.
- **asyncio task**: a coroutine scheduled to run in the background on the event loop (`asyncio.create_task`). The server runs one task per connection and one round loop task per room.
- **Async context manager** (`async with Client(...) as client`): calls `__aenter__` (open the socket) at the start and `__aexit__` (close it) at the end, even if the test fails.
- **Fake client (`tests/support.py` `Client`)**: opens a real socket to the server, starts a background reader task that splits incoming bytes into packets (each is `varint length + packet`) and appends them to `client.received`. `send(code, body)` writes `varint length + 0x00 sequence byte + code + body`. `wait_for(code)` polls `received` every 10 ms (5 s timeout) for the first packet with that code, removes it, and returns a `PacketReader` positioned after the 2 code bytes. `settle()` just sleeps 150 ms so the server can finish replying.
- **Packet code**: a `(category, code)` byte pair. `Incoming.*` are client-to-server codes, `Outgoing.*` server-to-client.
- **Tribulle**: the game's social sub-protocol. All of it rides inside packet `(60, 3)`; the body starts with a 2-byte Tribulle code (e.g. `CHANGE_GENDER = 10`), then a 4-byte request sequence number chosen by the client, then fields. Answers echo the sequence number and a result byte (`SUCCESS = 1`, `IMPOSSIBLE = 4`).
- **Client password hash**: the real client never sends the plain password. `support.client_hash` reproduces what it sends: `base64(sha256(hex(sha256(password)) + fixed salt))`. The server then stretches this again with PBKDF2 before storing it.
- **Guest**: login with an empty password hash. The server prefixes the name with `*` and nothing is saved.
- **Tag**: `Name#0000`. `tests/support.py` replaces `store.random_tag` with `lambda: 1234`, so every account in tests is `#1234`. Staff roles show a fixed tag instead (admin `#0001`).
- **Cheese / hole / round code**: in a round a mouse grabs the cheese then enters the hole. Each round has a `round_code` (0–127) sent in `NEW_MAP`; gameplay packets must repeat it so packets from an old map are ignored.
- **Shaman**: the player who builds objects for others; earns XP and levels.

## Walkthrough

### Lines 1–14 — docstring and imports

```python
"""End to end over a real socket: registration, login, rewards, profile, shop persistence."""

import unittest

from server.accounts.roles import Role
from server.accounts.store import Accounts
from server.app import start
from server.game.world import World
from server.net.opcodes import Incoming, LoginResult, Outgoing, Tribulle
from server.progression.rules import ADMIN_TITLES
from server.shop.catalog import Catalog

import support
from support import Client, block, client_hash, utf
```

- Line 1: module docstring summarising scope.
- Line 3: stdlib test framework.
- Line 5: `Role` enum to give accounts staff roles.
- Line 6: `Accounts`, the SQLite account store; each test gets its own temp database file.
- Line 7: `start(world, host, port, tls)` opens the listening socket (`asyncio.start_server`) and creates a `Player` per connection.
- Line 8: `World`, the in-memory server state (rooms, online players, stores).
- Line 9: packet codes, login result codes and Tribulle codes.
- Line 10: the admin-only title ids.
- Line 11: shop catalog (reads `server/data/shop_catalog.json`).
- Line 13: importing `support` also runs its top-level code, which patches `store.random_tag` to return 1234.
- Line 14: the helpers used directly.

### Lines 16–17 — shared constants

```python
CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
```

- Line 16: load the shop catalog once for all tests (it is read-only).
- Line 17: a dummy password used for every test account. Only its client hash goes on the wire.

### Lines 20–21 — login packet body

```python
def login_body(name: str, password: str = '') -> bytes:
    return block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))
```

- Builds the body of `Incoming.LOGIN (26, 8)`. The real client wraps the form in a "block" (2-byte count of 4-byte words, padded with zeros), so `block()` pads and prefixes it.
- Fields, matching `login.on_login`: name (utf), one byte the server reads and ignores (`0x2e` here), password hash (utf; empty = guest), loader URL (utf, ignored), start room (utf; empty = `DEFAULT_ROOM`).

### Lines 24–25 — Tribulle "change gender" body

```python
def change_gender_body(sequence: int, gender: int) -> bytes:
    return Tribulle.CHANGE_GENDER.to_bytes(2, 'big') + sequence.to_bytes(4, 'big') + gender.to_bytes(1, 'big')
```

- 2-byte Tribulle code 10, 4-byte sequence number, 1-byte gender (0, 1 or 2 are valid per `social/friends.GENDERS`). `int.to_bytes(n, 'big')` writes a big-endian unsigned integer.

### Lines 28–32 — wait for one Tribulle answer

```python
async def next_tribulle(client: Client, code: int):
    while True:
        packet = await client.wait_for(Outgoing.TRIBULLE)
        if packet.short() == code:
            return packet
```

- Many different Tribulle messages share packet `(60, 3)`. This loops through them in arrival order, reading the 2-byte Tribulle code of each, and returns the first one with the wanted code (reader now positioned after that code). Non-matching Tribulle packets are consumed and dropped. If none arrives, `wait_for` raises after 5 s.

### Lines 35–40 — per-test server start

```python
class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
```

- Line 37: fresh database at a temporary path; `temp_db_path` registers a cleanup that deletes the file after the test.
- Line 38: new world with default `Throttle` (abuse limits) and default maps. The tribe, fashion and gift-code stores share the same file (`accounts.path`).
- Line 39: `port=0` asks the OS for any free port, so tests never clash. Host defaults to the app's `HOST` (loopback).
- Line 40: read back the actual port the OS chose.

### Lines 42–46 — per-test cleanup

```python
    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Lines 43–44: stop accepting connections and wait until the listener is fully closed.
- Lines 45–46: every room started a background round loop (`Room.__init__` creates `round_task`). Cancel them so no task outlives the test's event loop (which would print "Task was destroyed but it is pending" warnings). `list(...)` copies because cancelling could change the dict.

### Lines 48–53 — register helper

```python
    async def register(self, client: Client, name: str, answer=None) -> None:
        await client.send(Incoming.REQUEST_CAPTCHA)
        text = support.read_captcha(bytes((await client.wait_for(Outgoing.CAPTCHA)).rest()))
        await client.send(
            Incoming.CREATE_ACCOUNT, utf(name) + utf(client_hash(PASSWORD)) + utf('') + utf(answer or text)
        )
```

- Line 49: ask for a captcha image.
- Line 50: wait for it and decode the letters with `support.read_captcha`, which decompresses the image and matches each letter's pixels against the server's own font (`server/accounts/captcha.py`), "the way a person would".
- Lines 51–53: send `CREATE_ACCOUNT` with name, password hash, empty email and the captcha answer. If `answer` is given it is used instead (to test a wrong answer). The method returns without waiting; callers wait for the result they expect.

### Lines 55–64 — guests get a `*` name and no profile

```python
    async def test_guest_gets_prefixed_name_and_no_profile(self):
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse'))
            ok = await client.wait_for(Outgoing.LOGIN_OK)
            ok.int()
            self.assertEqual(ok.utf(), '*Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.COMMAND, utf('profil'))
            await client.settle()
            self.assertFalse([p for p in client.received if (p[0], p[1]) == Outgoing.PROFILE])
```

- Line 57: login with no password means guest.
- Lines 58–60: `LOGIN_OK` starts with the player id (int, skipped) then the name. Guests always get the `*` prefix (`login.guest_name`) so they cannot pose as a real account.
- Line 61: wait until the server put the player in a room.
- Line 62: chat command packet `(6, 26)` with text `profil` (no leading `/`).
- Lines 63–64: after a pause, no `PROFILE` packet arrived. `send_profile` returns silently when there is no account with that name.

### Lines 66–85 — register, then log in; wrong captcha, wrong password, double login

```python
    async def test_register_then_log_in(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse', answer='XXXX')
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.WRONG_CAPTCHA)
            await client.wait_for(Outgoing.CAPTCHA)
            await self.register(client, 'mOUSE')
            await client.wait_for(Outgoing.JOINED_ROOM)
        self.assertIsNotNone(self.accounts.get('Mouse'))

        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', 'wrong'))
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.WRONG_LOGIN)
            await client.send(Incoming.LOGIN, login_body('mouse', PASSWORD))
            ok = await client.wait_for(Outgoing.LOGIN_OK)
            ok.int()
            self.assertEqual(ok.utf(), 'Mouse#1234')
            async with Client(self.port) as second:
                await second.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
                result = await second.wait_for(Outgoing.LOGIN_RESULT)
                self.assertEqual(result.byte(), LoginResult.ALREADY_CONNECTED)
```

- Line 68: register with a wrong captcha answer `XXXX`.
- Line 69: result code `WRONG_CAPTCHA` (7).
- Line 70: after a wrong answer the server immediately sends a fresh captcha (one guess per image). The test consumes it so it does not confuse the next step.
- Line 71: register again with `mOUSE` and a correct answer (`register` asks for a new captcha first). The server normalises the capitalisation to `Mouse` (`login.normalize_name`).
- Line 72: successful sign-up logs the player straight in and joins a room.
- Line 73: after disconnecting, the account exists in the database as `Mouse`.
- Lines 76–77: second connection, wrong password → `WRONG_LOGIN` (2).
- Lines 78–81: correct password with lower-case `mouse` works (the `name` column is `COLLATE NOCASE`) and the displayed name is `Mouse#1234` (patched random tag).
- Lines 82–85: while the first client is still connected, a third connection with the same account gets `ALREADY_CONNECTED` (1).

### Lines 87–97 — staff tag replaces the account tag

```python
    async def test_staff_tag_replaces_the_account_tag(self):
        self.accounts.create('Boss', '', client_hash(PASSWORD))
        self.accounts.set_roles('Boss', [Role.MAPCREW, Role.ADMIN])
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Boss#0001', PASSWORD))
            ok = await client.wait_for(Outgoing.LOGIN_OK)
            ok.int()
            self.assertEqual(ok.utf(), 'Boss#0001')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.COMMAND, utf('profil boss#0001'))
            self.assertEqual((await client.wait_for(Outgoing.PROFILE)).utf(), 'Boss#0001')
```

- Lines 88–89: create the account directly in the store (no network) and give it map crew + admin roles.
- Line 91: the user may type the name with a tag; `on_login` strips it with `base_name` before checking the password.
- Line 94: admin wins over map crew, so the shown tag is `#0001`, not `#1234` or `#0020`.
- Lines 96–97: the profile command also accepts a lower-case tagged name, and the profile's first field (full name) shows the staff tag.

### Lines 99–104 — skills packet comes before the level packet

```python
    async def test_skills_arrive_before_level(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            codes = [(p[0], p[1]) for p in client.received]
            self.assertLess(codes.index(Outgoing.SKILLS), codes.index(Outgoing.LEVEL))
```

- Line 103: list the codes of all packets received so far, in arrival order (only `JOINED_ROOM` and the captcha were consumed).
- Line 104: `SKILLS (8, 22)` must come before `LEVEL (8, 8)`. `finish_login` sends them in that order; the docstring does not say why, but the test pins it, so presumably the client needs the skill list before it draws the level.

### Lines 106–113 — player list entries have no name colour

```python
    async def test_player_list_has_no_name_color(self):
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse'))
            players = await client.wait_for(Outgoing.PLAYER_LIST)
            players.short()
            players.utf(), players.int(), players.take(5), players.short(), players.take(2)
            players.utf(), players.utf(), players.take(1), players.int(), players.int(), players.int()
            self.assertEqual(players.int(), -1)
```

- Line 109: `PLAYER_LIST (144, 1)` describes everyone in the room.
- Line 110: player count (short).
- Lines 111–112 skip fields of the first entry in the order of `Player.player_info`: name, id, then 5 bytes (shaman bool, not-playing byte, score short, has-cheese byte), title (short), 2 bytes (title stars, gender), avatar (utf), look (utf), 1 byte (bool), fur colour, shaman colour, an unused 0 int.
- Line 113: the name colour int is `-1` (`NO_NAME_COLOR`). The source comment says 0 would paint the name black.

### Lines 115–119 — taken name

```python
    async def test_taken_name(self):
        self.accounts.create('Mouse', '', 'x')
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.NAME_TAKEN)
```

- Line 116: pre-create `Mouse` (the hash `'x'` does not matter).
- Lines 118–119: registering the same name gets `NAME_TAKEN` (3), raised by `Accounts.create` and translated in `login.sign_up`.

### Lines 121–134 — cheese is saved and shown on the profile

```python
    async def test_account_cheese_is_saved_and_shown_on_profile(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            round_code = (await client.wait_for(Outgoing.NEW_MAP)).take(7)[6]
            await client.send(Incoming.GOT_CHEESE, round_code.to_bytes(4, 'big'))
            await client.send(Incoming.ENTERED_HOLE, b'\x00' + round_code.to_bytes(4, 'big'))
            gain = await client.wait_for(Outgoing.CURRENCY_GAIN)
            self.assertEqual((gain.byte(), gain.byte()), (0, 1))
            await client.send(Incoming.COMMAND, utf('profil'))
            self.assertEqual((await client.wait_for(Outgoing.PROFILE)).utf(), 'Mouse#1234')
        account = self.accounts.get('Mouse')
        self.assertEqual((account.cheese, account.firsts, account.xp), (1, 1, 20))
        self.assertEqual(account.shop_cheese, 1)
```

- Line 125: `NEW_MAP` starts with map code (int, 4 bytes), player count (short, 2 bytes), round code (byte). `take(7)[6]` grabs the 7th byte = round code.
- Line 126: "I got the cheese" with the round code as an int.
- Line 127: "I entered the hole": hole type byte (0) then round code.
- Lines 128–129: `CURRENCY_GAIN (8, 2)` with currency 0 (cheese) and amount 1 (`CHEESE_PER_HOLE`).
- Lines 130–131: profile still works for the logged-in account.
- Lines 132–133: in the database: 1 cheese, 1 first (alone in the room → place 1), 20 XP (`XP_PER_CHEESE`).
- Line 134: shop money (`shop_cheese`) also went up by 1. Stats cheese and shop cheese are separate columns.

### Lines 136–152 — new accounts start with 0, guests with 100

```python
    async def test_new_account_starts_broke_and_guest_with_100(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.OPEN_SHOP)
            shop = await client.wait_for(Outgoing.SHOP_DATA)
            self.assertEqual((shop.int(), shop.int()), (0, 0))
            item_id = next(iter(CATALOG.clothing))
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x00')
            await client.settle()
            self.assertFalse([p for p in client.received if (p[0], p[1]) == Outgoing.SHOP_ITEM_OWNED])
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Guest'))
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.OPEN_SHOP)
            shop = await client.wait_for(Outgoing.SHOP_DATA)
            self.assertEqual((shop.int(), shop.int()), (100, 100))
```

- Lines 140–142: `SHOP_DATA` begins with cheese then strawberries ("fraises", the premium currency). New accounts: `STARTING_CHEESE, STARTING_FRAISE = 0, 0`.
- Line 143: first clothing item id in the catalog.
- Line 144: buy it; the trailing byte selects the currency (`1` = strawberries, anything else = cheese; `shop/handlers.on_buy_clothing`), so `0x00` pays with cheese.
- Lines 145–146: no `SHOP_ITEM_OWNED`, so the purchase was refused for lack of money.
- Lines 148–152: a guest gets `GUEST_CHEESE, GUEST_FRAISE = 100, 100` to play with (never saved).

### Lines 154–170 — a bought item survives a reconnect

```python
    async def test_bought_item_survives_reconnect(self):
        item_id = next(iter(CATALOG.clothing))
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
        self.accounts.save_inventory('Mouse', 5000, 500, {})
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x00')
            await client.wait_for(Outgoing.SHOP_ITEM_OWNED)
            await client.send(Incoming.EQUIP_CLOTHING, item_id.to_bytes(4, 'big'))
            await client.wait_for(Outgoing.SHOP_LOOK)
        account = self.accounts.get('Mouse')
        self.assertIn(item_id, dict(account.items['clothing']))
        self.assertLess(account.shop_cheese, 5000)
        self.assertNotEqual(account.items['look'], '1;0,0,0,0,0,0,0,0,0,0,0,0')
```

- Lines 156–158: create the account and disconnect.
- Line 159: give it 5000 cheese and 500 strawberries directly in the DB, with an empty item dict. This must happen while offline, otherwise the online player's inventory would overwrite it.
- Lines 161–166: log in, buy (wait for `SHOP_ITEM_OWNED`), equip (wait for `SHOP_LOOK`, the new outfit).
- Line 168: the item is saved in the account's clothing (stored as pairs, hence `dict(...)`).
- Line 169: money was spent.
- Line 170: the saved look string is no longer the default "naked mouse" look (`fur 1; 12 empty slots`).

### Lines 172–189 — gender is saved and sent at login

```python
    async def test_gender_is_saved_and_sent_back_at_login(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.TRIBULLE, change_gender_body(7, 2))
            result = await next_tribulle(client, Tribulle.CHANGE_GENDER_RESULT)
            self.assertEqual((result.int(), result.byte()), (7, Tribulle.SUCCESS))
            self.assertEqual((await next_tribulle(client, Tribulle.GENDER_CHANGED)).byte(), 2)
        self.assertEqual(self.accounts.get('Mouse').gender, 2)

        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            self.assertEqual((await next_tribulle(client, Tribulle.CONNECTION_INFO)).byte(), 2)
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.COMMAND, utf('profil'))
            profile = await client.wait_for(Outgoing.PROFILE)
            profile.utf(), profile.take(9)
            self.assertEqual(profile.byte(), 2)
```

- Line 176: request sequence 7, gender 2.
- Lines 177–178: the result echoes sequence 7 and says `SUCCESS`.
- Line 179: a separate `GENDER_CHANGED` notice carries the new gender.
- Line 180: saved in the DB.
- Line 184: at the next login the Tribulle `CONNECTION_INFO` packet starts with the gender byte.
- Lines 186–189: profile layout: full name (utf), then 9 bytes (int 0, int creation time, byte profile role), then gender byte.

### Lines 191–198 — invalid gender is refused

```python
    async def test_invalid_gender_is_refused(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.TRIBULLE, change_gender_body(1, 9))
            result = await next_tribulle(client, Tribulle.CHANGE_GENDER_RESULT)
            self.assertEqual((result.int(), result.byte()), (1, Tribulle.IMPOSSIBLE))
        self.assertEqual(self.accounts.get('Mouse').gender, 0)
```

- Gender 9 is not in `(0, 1, 2)`, so the answer is `IMPOSSIBLE` (4) and the DB value stays 0.

### Lines 200–208 — guest gender lasts the session only

```python
    async def test_guest_gender_lasts_the_session_only(self):
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse'))
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.TRIBULLE, change_gender_body(1, 1))
            result = await next_tribulle(client, Tribulle.CHANGE_GENDER_RESULT)
            self.assertEqual((result.int(), result.byte()), (1, Tribulle.SUCCESS))
            self.assertEqual(self.world.find_player('*Mouse').gender, 1)
        self.assertIsNone(self.accounts.get('*Mouse'))
```

- Guests can change gender (success, and the in-memory `Player` has gender 1), but nothing is written: there is still no `*Mouse` account.

### Lines 210–221 — roles and playtime in the login packet

```python
    async def test_roles_and_playtime_are_sent_at_login(self):
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.accounts.set_roles('Mouse', [Role.MODERATOR, Role.MAPCREW])
        self.accounts.add_playtime('Mouse', 3700)
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            ok = await client.wait_for(Outgoing.LOGIN_OK)
            ok.int(), ok.utf()
            self.assertEqual(ok.int(), 3700)
            ok.byte(), ok.int(), ok.bool()
            self.assertEqual([ok.byte() for _ in range(ok.byte())], [Role.MODERATOR, Role.MAPCREW])
        self.assertGreaterEqual(self.accounts.get('Mouse').playtime, 3700)
```

- Lines 211–213: account with two roles and 3700 s of saved playtime.
- `LOGIN_OK` layout (`login.send_login_ok`): id (int), name (utf), playtime (int), a 0 byte, id again (int), registered (bool), role count (byte), each role (byte), then a few unused fields.
- Line 218: playtime is sent in seconds.
- Line 220: `range(ok.byte())` reads the count first, then the list comprehension reads that many role bytes, in saved order.
- Line 221: on disconnect the session time is added (`Player.on_disconnected` → `add_playtime`), so it is at least 3700.

### Lines 223–248 — admin titles follow the admin role

```python
    async def test_admin_titles_follow_the_admin_role(self):
        self.accounts.create('Admin', '', client_hash(PASSWORD))
        self.accounts.set_roles('Admin', [Role.ADMIN])
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Admin', PASSWORD))
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.COMMAND, utf('titre 440'))
            changed = await client.wait_for(Outgoing.TITLE_CHANGED)
            self.assertEqual((changed.byte(), changed.short()), (0, 440))
            await client.send(Incoming.COMMAND, utf('profil'))
            profile = await client.wait_for(Outgoing.PROFILE)
            profile.utf(), profile.take(10), profile.utf(), profile.utf(), profile.take(40)
            self.assertEqual(profile.short(), 440)
            titles = [(profile.short(), profile.byte())[0] for _ in range(profile.short())]
            self.assertTrue(set(ADMIN_TITLES) <= set(titles))
        self.assertEqual(self.accounts.get('Admin').title, 440)
        self.accounts.set_roles('Admin', [])
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Admin', PASSWORD))
            await client.wait_for(Outgoing.JOINED_ROOM)
            self.assertEqual(self.world.find_player('Admin').title, 0)
            await client.send(Incoming.COMMAND, utf('profil'))
            profile = await client.wait_for(Outgoing.PROFILE)
            profile.utf(), profile.take(10), profile.utf(), profile.utf(), profile.take(40)
            self.assertEqual(profile.short(), 0)
            self.assertEqual([(profile.short(), profile.byte())[0] for _ in range(profile.short())], [0])
```

- Lines 224–228: log in as an admin.
- Lines 229–231: `/titre 440` picks admin title 440; `TITLE_CHANGED` sends gender byte (0) then the title.
- Line 234: skip profile fields: name, 10 bytes (int, int, role byte, gender byte), tribe name, soulmate name, 40 bytes (10 stat ints).
- Line 235: the shown title is 440.
- Line 236: read the title list: count (short), then for each `(title short, stars byte)` keep just the title. The tuple trick reads both fields in order and keeps item 0.
- Line 237: all admin titles are in the list (`<=` on sets means "is a subset of").
- Line 238: the choice was saved.
- Line 239: remove the admin role while offline.
- Lines 241–243: on next login `load_account` notices 440 is no longer unlocked and resets the in-memory title to 0. The DB still holds 440; it is just not shown.
- Lines 244–248: the profile shows title 0 and only title 0 unlocked.

### Lines 250–269 — `/temps`, `/mod`, `/mapcrew`

```python
    async def test_time_mod_and_mapcrew_commands(self):
        self.accounts.create('Modo', '', client_hash(PASSWORD))
        self.accounts.set_roles('Modo', [Role.MODERATOR])
        self.accounts.add_playtime('Modo', 90061)
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Modo', PASSWORD))
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.COMMAND, utf('temps'))
            self.assertTrue(
                (await client.wait_for(Outgoing.MESSAGE))
                .utf()
                .startswith('<BL>You have played for 1 days, 1 hours, 1 minutes')
            )
            await client.send(Incoming.COMMAND, utf('mod'))
            self.assertEqual((await client.wait_for(Outgoing.MESSAGE)).utf(), '<BL>Online mods:</BL>')
            self.assertIn('Modo', (await client.wait_for(Outgoing.MESSAGE)).utf())
            await client.send(Incoming.COMMAND, utf('mapcrew'))
            self.assertEqual(
                (await client.wait_for(Outgoing.MESSAGE)).utf(), "<BL>There aren't any Map Crew online.</BL>"
            )
```

- Lines 251–253: a moderator with 90061 s played = 1 day + 1 hour + 1 minute + 1 second.
- Lines 257–262: `/temps` sends a translated `MESSAGE (6, 9)`. `startswith` is used because the seconds part also includes the current session's seconds, which may vary.
- Lines 263–265: `/mod` sends a header line, then a second message with the comma-separated names of online moderators, which includes `Modo`.
- Lines 266–269: no map crew online, so the "offline" message is sent. `<BL>` is a Transformice colour tag used in chat HTML.

### Lines 272–273 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows `cd tests && python3 test_server.py` (from the repo root `import support` would fail unless `tests/` is on the path).

## How it behaves at runtime

Registration flow in `test_register_then_log_in`:

```mermaid
sequenceDiagram
    participant T as Test (Client)
    participant P as Player (server)
    participant DB as Accounts (temp SQLite)
    T->>P: REQUEST_CAPTCHA (26,20)
    P-->>T: CAPTCHA image
    T->>P: CREATE_ACCOUNT name, hash, email, "XXXX"
    P-->>T: LOGIN_RESULT WRONG_CAPTCHA + new CAPTCHA
    T->>P: REQUEST_CAPTCHA
    P-->>T: CAPTCHA image (decoded by read_captcha)
    T->>P: CREATE_ACCOUNT "mOUSE", hash, "", answer
    P->>DB: create("Mouse") in a worker thread (PBKDF2)
    P-->>T: LOGIN_OK, skills, level, ..., JOINED_ROOM
    T->>T: close socket
    P->>DB: add_playtime on disconnect
```

## Gotchas

- `wait_for` consumes packets; checking for absence (`self.assertFalse([...received...])`) needs `settle()` first so the server had time to answer.
- Tribulle answers all share `(60, 3)`; `next_tribulle` drops non-matching ones, so do not expect to find them later.
- All accounts get tag `#1234` because `support` patches `store.random_tag` at import time.
- Account changes made directly through `self.accounts` while the player is online can be overwritten by the server's in-memory state (that is why line 159 runs between connections).
- Password checks run in a thread pool (`asyncio.to_thread`) limited to 2 at once; login replies are therefore not instant, and tests always `wait_for` them.
- The `round_task` cancel in teardown matters: forgetting it leaves pending tasks when the test loop closes.
