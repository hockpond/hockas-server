# tests/test_social.py

What this file does: end-to-end tests for the social features carried by the Tribulle sub-protocol: the connection info sent at login, friends (add, mutual friendship, online status and room, remove), connect/disconnect notices, the blacklist (ignore list), whispers (private messages) with silence mode, blacklist and mute rules, chat channels, the "not in a tribe" case, and marriage (propose, accept, refuse, expire, divorce, soulmate on the profile). One plain test checks that married couples are listed first in a room's player list.

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/social/handlers.py` (`on_tribulle` routing, `on_login`, `on_room_changed`, `on_logout`), `server/social/friends.py` (friends, ignores, marriage, `friend_record`), `server/social/chat.py` (whispers, silence, channels), `server/social/tribulle.py` (`tribulle`, `result`, `names`, `location`, `community`, `is_muted`), `server/tribes/requests.py` (`info`, tribe message when not in a tribe), `server/accounts/store.py` (contacts, `contact_info`, `soulmate`, `marry`, `divorce`, `add_sanction`), `server/progression/handlers.py` (`send_profile` soulmate field), `server/game/room.py` (`soulmates_first`) |
| Direct imports | `Accounts`, `start`, `soulmates_first`, `World`, `Incoming`/`Outgoing`/`Tribulle`, `PacketReader`, `Catalog`, `SILENCE_FRIENDS` (`social/chat.py`), `FRIENDS`/`IGNORES` table names (`social/friends.py`) |
| Test helpers | `tests/support.py`: `Client`, `client_hash`, `utf`, `block`, `temp_db_path` |
| Related | `tests/test_tribulle_ids.py` checks the Tribulle ids used here against the client |
| How it is run | `python3 -m unittest discover -s tests -p test_social.py` |

```mermaid
flowchart LR
    T[tests/test_social.py] --> C[support.Client x N]
    C -- "TRIBULLE (60,3): code, sequence, fields" --> H[social/handlers.on_tribulle]
    H --> F[social/friends.py]
    H --> CH[social/chat.py]
    H --> TR[tribes/requests.py]
    F --> DB[(accounts: friends, ignores, soulmate)]
    CH --> W[World.channels]
    H -- replies + notices --> C
```

## Key ideas

- **Tribulle**: the game's social protocol. Requests and replies all use packet `(60, 3)`. A request body is: Tribulle code (2 bytes), a **sequence** number chosen by the client (4 bytes), then fields. A **result** reply is: result code, the same sequence number, an outcome byte (`SUCCESS = 1`, `IMPOSSIBLE = 4`, `UNKNOWN_PLAYER = 12`, ...). The sequence lets the client match a reply to its request. Besides results there are **notices** (`FRIEND_ADDED`, `WHISPER`, `MARRIED`, ...) without a sequence.
- **Friend record**: one friend entry (client class `TribulleFriend`): id, name, gender, avatar, mutual, online, service, location, last seen (minutes). Online state and room are only revealed if the friendship is **mutual** (they added you back) or you are married. Service `4` = Transformice, `1` = offline.
- **Connection info** (`CONNECTION_INFO = 3`): sent at login: gender, an int, the soulmate record (empty if none), the friend list, the ignore list, then the tribe part.
- **Blacklist / ignore list**: the server calls it "ignores", the client "blacklist". Stored in the `ignores` table; friends in `friends` (both `(owner, name)` rows).
- **Silence mode**: a player can refuse whispers from everyone or from non-friends, with a reason shown to the sender. Staff (players with roles) bypass it.
- **Channels**: named chat rooms outside the game room, joined by name (case-insensitive), kept in memory in `World.channels`.
- **Marriage**: a proposal is kept in `World.proposals` (proposer → target) until answered or until either player logs out. Married players are "soulmates"; the soulmate is shown first in friend lists, on the profile, and couples are placed together in the player list.
- **Tag**: every test account shows as `Name#1234` because `support` fixes the random tag.
- **Fake client**: `support.Client` is a real TCP client; incoming packets collect in `client.received`; `send()` frames a packet; `settle()` sleeps 150 ms. This file mostly inspects `received` directly instead of `wait_for`, so it can look at the *latest* Tribulle packet of a type.

## Walkthrough

### Lines 1–17 — imports and constants

```python
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.room import soulmates_first
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing, Tribulle
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog
from server.social.chat import SILENCE_FRIENDS
from server.social.friends import FRIENDS, IGNORES

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
```

- Line 5: the player-list ordering function tested at the end.
- Line 10: `SILENCE_FRIENDS = 2` ("only friends may whisper me").
- Line 11: table names `'friends'` and `'ignores'`, used to seed contacts directly in the DB.
- Lines 16–17: catalog for `World`; a dummy password for all accounts.

### Lines 20–21 — login body

```python
def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))
```

- The `LOGIN` form for a registered account: name, ignored byte, password hash, empty loader URL, empty room (default room `1`), wrapped in a `block`.

### Lines 24–28 — build a Tribulle request

```python
def request(code: int, sequence: int, *fields) -> bytes:
    body = code.to_bytes(2, 'big') + sequence.to_bytes(4, 'big')
    for value in fields:
        body += utf(value) if isinstance(value, str) else value
    return body
```

- Line 25: 2-byte code and 4-byte sequence.
- Lines 26–27: each extra field is either a string (written as utf) or raw bytes (e.g. `b'\x01'` for a byte flag).

### Lines 31–42 — read one friend record

```python
def read_friend(packet: PacketReader) -> dict:
    return dict(
        id=packet.int(),
        name=packet.utf(),
        gender=packet.byte(),
        avatar=packet.int(),
        mutual=packet.byte(),
        online=packet.byte(),
        service=packet.int(),
        location=packet.utf(),
        last_seen=packet.int(),
    )
```

- Mirrors `friends.friend_record` field by field. Keyword arguments to `dict()` are evaluated in order, so the reads happen in wire order.

### Lines 45–46 — read a name list

```python
def read_names(packet: PacketReader) -> list:
    return [packet.utf() for _ in range(packet.short())]
```

- A short count, then that many utf strings (`tribulle.names` writes this).

### Lines 49–63 — setup and teardown

```python
class SocialTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Standard server-per-test setup on a random port with a temp DB; teardown closes clients, the server and room loops.

### Lines 65–74 — connect a registered player

```python
    async def connect(self, name: str) -> Client:
        if not self.accounts.get(name):
            self.accounts.create(name, '', client_hash(PASSWORD))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.HANDSHAKE, b'')
        await client.send(Incoming.LOGIN, login_body(name))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client
```

- Lines 66–67: create the account unless a test already did (so tests can seed contacts first).
- Line 70: the handshake makes the server send `TRIBULLE_VERSION`.
- Lines 71–73: log in, wait for the room, let login notices arrive.

### Lines 76–78 — send a Tribulle request

```python
    async def send(self, client: Client, code: int, sequence: int, *fields) -> None:
        await client.send(Incoming.TRIBULLE, request(code, sequence, *fields))
        await client.settle()
```

- Wraps the request in packet `(60, 3)` and waits for replies and notices to arrive (on all clients).

### Lines 80–97 — find Tribulle packets

```python
    def tribulle(self, client: Client, code: int):
        found = []
        for packet in client.received:
            if (packet[0], packet[1]) == Outgoing.TRIBULLE:
                reader = PacketReader(packet[2:])
                if reader.short() == code:
                    found.append(reader)
        return found

    def last(self, client: Client, code: int) -> PacketReader:
        packets = self.tribulle(client, code)
        self.assertTrue(packets, f'no tribulle {code}')
        return packets[-1]

    def outcome(self, client: Client, code: int) -> int:
        reply = self.last(client, code)
        reply.int()
        return reply.byte()
```

- Lines 80–87: all received Tribulle packets with a given Tribulle code, each as a reader positioned after the code. Nothing is removed from `received`.
- Lines 89–92: the newest one; fails with a clear message if there is none.
- Lines 94–97: for a result reply, skip the sequence and return the outcome byte. Because `last` is used, each check reads the most recent reply of that type.

### Lines 99–118 — connection info at login

```python
    async def test_tribulle_2_and_connection_info_at_login(self):
        self.accounts.create('Friend', '', client_hash(PASSWORD))
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.accounts.set_gender('Mouse', 1)
        self.accounts.add_contact(FRIENDS, 'Mouse', 'Friend')
        self.accounts.add_contact(IGNORES, 'Mouse', 'Other')
        self.accounts.create('Other', '', client_hash(PASSWORD))
        self.accounts.add_contact(IGNORES, 'Mouse', 'Other')
        mouse = await self.connect('Mouse')
```

- Lines 100–106: seed the DB: Mouse (gender 1) has friend Friend and ignores Other. The first ignore row is added before `Other` exists (no foreign key prevents it); the second is a duplicate and is ignored (`INSERT OR IGNORE`). The list is later built by joining with `accounts`, so the name must exist to show up.

```python
        self.assertIn(b'\x01', [p[2:] for p in mouse.received if (p[0], p[1]) == Outgoing.TRIBULLE_VERSION])
        info = self.last(mouse, Tribulle.CONNECTION_INFO)
        self.assertEqual((info.byte(), info.int()), (1, 0))
        self.assertEqual(read_friend(info)['name'], '')
        friends = [read_friend(info) for _ in range(info.short())]
        self.assertEqual([(f['name'], f['mutual'], f['online']) for f in friends], [('Friend#1234', 0, 0)])
        self.assertEqual(read_names(info), ['Other#1234'])
        self.assertEqual(
            (info.utf(), info.int(), info.utf(), info.int(), info.utf(), info.int()), ('', 0, '', 0, '', 0)
        )
        self.assertFalse(info.rest())
```

- Line 108: `TRIBULLE_VERSION (60, 4)` with body `\x01` (true): "this server speaks Tribulle 2".
- Line 110: gender 1, then an int 0.
- Line 111: the soulmate slot is an empty record (name `''`) since Mouse is not married.
- Lines 112–113: one friend, `Friend#1234`, not mutual (Friend never added Mouse) and offline.
- Line 114: ignore list.
- Lines 115–117: tribe part when not in a tribe: tribe name, id, greeting, house map, rank name, rank rights — all empty/zero.
- Line 118: nothing left over: the layout is fully accounted for.

### Lines 120–130 — adding friends

```python
    async def test_friends(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.ADD_FRIEND, 3, 'friend')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_FRIEND_RESULT), Tribulle.SUCCESS)
        added = read_friend(self.last(mouse, Tribulle.FRIEND_ADDED))
        self.assertEqual((added['name'], added['mutual'], added['online']), ('Friend#1234', 0, 0))
        await self.send(mouse, Tribulle.ADD_FRIEND, 4, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_FRIEND_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.ADD_FRIEND, 5, 'Nobody')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_FRIEND_RESULT), Tribulle.UNKNOWN_PLAYER)
```

- Lines 123–124: names are case-insensitive (`friend`).
- Lines 125–126: the new row says not mutual and offline, even though Friend is online: the online state is hidden until Friend adds Mouse back.
- Lines 127–128: adding an existing friend is `IMPOSSIBLE`.
- Lines 129–130: an unknown account is `UNKNOWN_PLAYER`.

### Lines 132–137 — friendship becomes mutual

```python
        await self.send(friend, Tribulle.ADD_FRIEND, 1, 'Mouse')
        updated = read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))
        self.assertEqual(
            (updated['name'], updated['mutual'], updated['online'], updated['service'], updated['location']),
            ('Friend#1234', 1, 1, 4, 'en-1'),
        )
```

- When Friend adds Mouse back, Mouse (online and already having Friend) gets an updated row: mutual, online, service 4 (Transformice), location = Friend's room key `en-1`.

### Lines 139–146 — open and close the friend list

```python
        await self.send(mouse, Tribulle.OPEN_FRIEND_LIST, 9)
        self.assertEqual(self.outcome(mouse, Tribulle.OPEN_FRIEND_LIST_RESULT), Tribulle.SUCCESS)
        listed = self.last(mouse, Tribulle.FRIEND_LIST)
        read_friend(listed)
        self.assertEqual(listed.short(), 1)
        self.assertEqual(read_friend(listed)['online'], 1)
        await self.send(mouse, Tribulle.CLOSE_FRIEND_LIST, 10)
        self.assertEqual(self.outcome(mouse, Tribulle.CLOSE_FRIEND_LIST_RESULT), Tribulle.SUCCESS)
```

- Lines 139–141: opening the friend window replies with a result and a `FRIEND_LIST`.
- Line 142: skip the (empty) soulmate record.
- Lines 143–144: one friend, online.
- Lines 145–146: closing just acknowledges.

### Lines 148–151 — room changes reach friends

```python
        await mouse.send(Incoming.JOIN_ROOM, utf('') + utf('cheese') + utf('') + b'\x00')
        await mouse.settle()
        await friend.settle()
        self.assertEqual(read_friend(self.last(friend, Tribulle.FRIEND_UPDATED))['location'], 'en-cheese')
```

- Line 148: Mouse moves to room `cheese` (language, room, password, plus an extra byte the handler does not read).
- Line 151: Friend's row for Mouse now shows `en-cheese` (`on_room_changed` → `tell_friends`).

### Lines 153–157 — removing a friend

```python
        await self.send(friend, Tribulle.REMOVE_FRIEND, 2, 'Mouse')
        self.assertEqual(self.outcome(friend, Tribulle.REMOVE_FRIEND_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(friend, Tribulle.FRIEND_REMOVED).int(), self.accounts.contact_info('Mouse').id)
        updated = read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))
        self.assertEqual((updated['mutual'], updated['online'], updated['location']), (0, 0, ''))
```

- Lines 153–155: Friend removes Mouse; `FRIEND_REMOVED` carries Mouse's account id (SQLite `rowid`).
- Lines 156–157: Mouse still lists Friend, but no longer mutually, so Friend now shows as offline with no location.

### Lines 159–172 — connect and disconnect notices

```python
    async def test_friend_connection_notices(self):
        mouse = await self.connect('Mouse')
        self.accounts.create('Friend', '', client_hash(PASSWORD))
        self.accounts.add_contact(FRIENDS, 'Mouse', 'Friend')
        self.accounts.add_contact(FRIENDS, 'Friend', 'Mouse')
        friend = await self.connect('Friend')
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_CONNECTED).utf(), 'Friend#1234')
        self.assertEqual(read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))['online'], 1)
        await friend.__aexit__()
        self.clients.remove(friend)
        await mouse.settle()
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_DISCONNECTED).utf(), 'Friend#1234')
        self.assertEqual(read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))['online'], 0)
        self.assertGreater(self.accounts.contact_info('Friend').last_seen, 0)
```

- Lines 161–163: make the friendship mutual directly in the DB.
- Lines 164–166: when Friend logs in, Mouse gets `FRIEND_CONNECTED` with the name and an updated row (online).
- Lines 167–168: Friend disconnects; remove it from the teardown list since it is already closed.
- Lines 170–171: Mouse gets `FRIEND_DISCONNECTED` and the row goes offline.
- Line 172: logout stored a "last seen" timestamp.

### Lines 174–188 — blacklist

```python
    async def test_blacklist(self):
        mouse = await self.connect('Mouse')
        self.accounts.create('Other', '', client_hash(PASSWORD))
        await self.send(mouse, Tribulle.ADD_IGNORE, 1, 'other')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_IGNORE_RESULT), Tribulle.SUCCESS)
        await self.send(mouse, Tribulle.ADD_IGNORE, 2, 'Mouse')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_IGNORE_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.ADD_IGNORE, 3, 'Nobody')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_IGNORE_RESULT), Tribulle.UNKNOWN_PLAYER)
        await self.send(mouse, Tribulle.REQUEST_IGNORE_LIST, 4)
        listed = self.last(mouse, Tribulle.IGNORE_LIST)
        self.assertEqual((listed.int(), read_names(listed)), (4, ['Other#1234']))
        await self.send(mouse, Tribulle.REMOVE_IGNORE, 5, 'Other')
        self.assertEqual(self.outcome(mouse, Tribulle.REMOVE_IGNORE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.accounts.contacts(IGNORES, 'Mouse'), [])
```

- Lines 177–178: ignoring an existing account (case-insensitive) works; Other does not need to be online.
- Lines 179–180: you cannot ignore yourself.
- Lines 181–182: unknown accounts are refused.
- Lines 183–185: the list reply carries the request's sequence (4) then the names.
- Lines 186–188: removing works and the DB table is empty for Mouse.

### Lines 190–203 — whispers

```python
    async def test_whispers(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.SEND_WHISPER, 1, 'friend', 'hello')
        self.assertEqual(self.outcome(mouse, Tribulle.WHISPER_RESULT), Tribulle.SUCCESS)
        for client in (mouse, friend):
            whisper = self.last(client, Tribulle.WHISPER)
            self.assertEqual(
                (whisper.utf(), whisper.int(), whisper.utf(), whisper.utf()), ('Mouse#1234', 1, 'Friend#1234', 'hello')
            )

        self.accounts.create('Away', '', client_hash(PASSWORD))
        await self.send(mouse, Tribulle.SEND_WHISPER, 2, 'Away', 'hi')
        self.assertEqual(self.outcome(mouse, Tribulle.WHISPER_RESULT), Tribulle.UNKNOWN_PLAYER)
```

- Lines 193–194: whisper target name, then message.
- Lines 195–199: both the sender (as an echo) and the target receive `WHISPER`: sender name, sender community id (1 = `en`), target name, text.
- Lines 201–203: an account that exists but is offline counts as `UNKNOWN_PLAYER` (whispers need the target online).

### Lines 205–218 — silence mode

```python
        await self.send(friend, Tribulle.SET_SILENCE, 3, bytes([SILENCE_FRIENDS]), 'busy')
        self.assertEqual(self.outcome(friend, Tribulle.SILENCE_RESULT), Tribulle.SUCCESS)
        friend.received.clear()
        await self.send(mouse, Tribulle.SEND_WHISPER, 4, 'Friend', 'are you there')
        result = self.last(mouse, Tribulle.WHISPER_RESULT)
        self.assertEqual((result.int(), result.byte(), result.utf()), (4, Tribulle.SILENCED, 'busy'))
        self.assertFalse(self.tribulle(friend, Tribulle.WHISPER))
        await self.send(friend, Tribulle.ADD_FRIEND, 5, 'Mouse')
        await self.send(mouse, Tribulle.SEND_WHISPER, 6, 'Friend', 'friends can')
        whisper = self.last(friend, Tribulle.WHISPER)
        self.assertEqual(
            (whisper.utf(), whisper.int(), whisper.utf(), whisper.utf()),
            ('Mouse#1234', 1, 'Friend#1234', 'friends can'),
        )
```

- Lines 205–206: Friend accepts whispers only from friends, reason `busy`.
- Line 207: clear Friend's packets to check nothing new arrives.
- Lines 208–210: Mouse is not in Friend's friend list, so the whisper result is `SILENCED` with the reason text (whisper results carry an extra utf).
- Line 211: Friend received nothing.
- Lines 212–218: once Friend adds Mouse as a friend, Mouse's whisper goes through.

### Lines 220–229 — blacklist and mute

```python
        await self.send(friend, Tribulle.ADD_IGNORE, 7, 'Mouse')
        friend.received.clear()
        await self.send(mouse, Tribulle.SEND_WHISPER, 8, 'Friend', 'ignored')
        self.assertFalse(self.tribulle(friend, Tribulle.WHISPER))
        await self.send(friend, Tribulle.SEND_WHISPER, 9, 'Mouse', 'hi')
        self.assertEqual(self.outcome(friend, Tribulle.WHISPER_RESULT), Tribulle.BLACKLISTED)

        self.accounts.add_sanction('Mouse', 'mute', 1, 'flood', 'Modo')
        await self.send(mouse, Tribulle.SEND_WHISPER, 10, 'Friend', 'muted')
        self.assertEqual(self.outcome(mouse, Tribulle.WHISPER_RESULT), Tribulle.MUTED)
```

- Lines 220–223: Friend ignores Mouse. Mouse's whisper is silently dropped: Mouse gets a normal echo and success (not checked here), Friend gets nothing. The sender is not told they are ignored.
- Lines 224–225: Friend cannot whisper someone Friend ignores: `BLACKLISTED`.
- Lines 227–229: a 1-hour mute sanction (`add_sanction(name, kind, hours, reason, author)`) stops Mouse whispering: `MUTED`.

### Lines 231–247 — channels

```python
    async def test_channels(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 1, 'Cheese', b'\x01')
        self.assertEqual(self.outcome(mouse, Tribulle.JOIN_CHANNEL_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.CHANNEL_JOINED).utf(), 'Cheese')
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 2, 'bad<name>', b'\x01')
        self.assertEqual(self.outcome(mouse, Tribulle.JOIN_CHANNEL_RESULT), Tribulle.INVALID_NAME)
        await self.send(friend, Tribulle.JOIN_CHANNEL, 1, 'cheese', b'\x01')

        await self.send(friend, Tribulle.SEND_CHANNEL_MESSAGE, 2, 'cheese', 'hi all')
        self.assertEqual(self.outcome(friend, Tribulle.CHANNEL_MESSAGE_RESULT), Tribulle.SUCCESS)
        for client in (mouse, friend):
            message = self.last(client, Tribulle.CHANNEL_MESSAGE)
            self.assertEqual(
                (message.utf(), message.int(), message.utf(), message.utf()), ('Friend#1234', 1, 'cheese', 'hi all')
            )
```

- Lines 234–236: join channel `Cheese` (trailing byte = "permanent" flag, read but unused); confirmed with `CHANNEL_JOINED`.
- Lines 237–238: names must match `[A-Za-z0-9_\- ]{1,30}`; `<` is refused with `INVALID_NAME`.
- Line 239: Friend joins `cheese`, the same channel (names are lower-cased internally).
- Lines 241–247: Friend's message reaches every member including the sender: sender name, community id, channel name as the sender typed it, text.

### Lines 249–263 — members, leaving, cleanup

```python
        await self.send(mouse, Tribulle.CHANNEL_MEMBERS, 3, 'Cheese')
        members = self.last(mouse, Tribulle.CHANNEL_MEMBERS_RESULT)
        self.assertEqual(
            (members.int(), members.byte(), read_names(members)), (3, Tribulle.SUCCESS, ['Mouse#1234', 'Friend#1234'])
        )

        await self.send(friend, Tribulle.LEAVE_CHANNEL, 4, 'cheese')
        self.assertEqual(self.last(friend, Tribulle.CHANNEL_LEFT).utf(), 'cheese')
        await self.send(friend, Tribulle.SEND_CHANNEL_MESSAGE, 5, 'cheese', 'still here?')
        self.assertEqual(self.outcome(friend, Tribulle.CHANNEL_MESSAGE_RESULT), Tribulle.IMPOSSIBLE)

        await mouse.__aexit__()
        self.clients.remove(mouse)
        await friend.settle()
        self.assertFalse(self.world.channels.members)
```

- Lines 249–253: the member list reply: sequence, outcome, names in join order.
- Lines 255–256: leaving is confirmed with `CHANNEL_LEFT`.
- Lines 257–258: non-members cannot post: `IMPOSSIBLE`.
- Lines 260–263: when the last member disconnects, logout leaves all their channels and empty channels are deleted, so no channel remains.

### Lines 265–268 — no tribe yet

```python
    async def test_no_tribe_yet(self):
        mouse = await self.connect('Mouse')
        await self.send(mouse, Tribulle.SEND_TRIBE_MESSAGE, 1, 'hi tribe')
        self.assertEqual(self.outcome(mouse, Tribulle.TRIBE_MESSAGE_RESULT), Tribulle.NOT_IN_TRIBE)
```

- Tribe chat without a tribe is refused with `NOT_IN_TRIBE`. (Tribes themselves are tested in `tests/test_tribes.py`.)

### Lines 270–281 — proposing marriage

```python
    async def test_marriage(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 1, 'Nobody')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.NOT_CONNECTED)
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 2, 'mouse')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 3, 'friend')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(friend, Tribulle.MARRIAGE_PROPOSED).utf(), 'Mouse#1234')
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 4, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.PROPOSAL_PENDING)
```

- Lines 273–274: the target must be online: `NOT_CONNECTED`.
- Lines 275–276: you cannot marry yourself (any capitalisation).
- Lines 277–279: a valid proposal; Friend is told who proposed.
- Lines 280–281: one open proposal at a time per proposer: `PROPOSAL_PENDING`.

### Lines 283–290 — accepting

```python
        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 1, 'Mouse#1234', b'\x01')
        await mouse.settle()
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.MARRIED).utf(), 'Friend#1234')
        self.assertEqual(self.last(friend, Tribulle.MARRIED).utf(), 'Mouse#1234')
        soulmate = read_friend(self.last(mouse, Tribulle.FRIEND_LIST))
        self.assertEqual((soulmate['name'], soulmate['mutual'], soulmate['online']), ('Friend#1234', 1, 1))
        self.assertEqual(self.accounts.soulmate('Friend'), 'Mouse#1234')
```

- Line 283: answer with the proposer's name (a tagged name works) and `1` = yes.
- Lines 285–287: both get `MARRIED` with the partner's name.
- Lines 288–289: both get a fresh `FRIEND_LIST`; its first record is now the soulmate, shown as mutual and online even though they never added each other as friends.
- Line 290: saved in the DB, returned as a tagged name.

### Lines 292–301 — after the wedding

```python
        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 2, 'Mouse', b'\x01')
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.NOT_CONNECTED)
        third = await self.connect('Third')
        await self.send(third, Tribulle.PROPOSE_MARRIAGE, 1, 'Mouse')
        self.assertEqual(self.outcome(third, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.ALREADY_MARRIED)

        await mouse.send(Incoming.COMMAND, utf('profil'))
        profile = await mouse.wait_for(Outgoing.PROFILE)
        profile.utf(), profile.int(), profile.int(), profile.byte(), profile.byte(), profile.utf()
        self.assertEqual(profile.utf(), 'Friend#1234')
```

- Lines 292–293: answering again finds no proposal; the server reuses `NOT_CONNECTED` for "no such proposal".
- Lines 294–296: married players cannot be proposed to.
- Lines 298–301: the profile shows the soulmate: skip name, an int, creation time, role byte, gender byte, tribe name; the next utf is the soulmate.

### Lines 303–308 — soulmate at the next login

```python
        await mouse.__aexit__()
        self.clients.remove(mouse)
        mouse = await self.connect('Mouse')
        info = self.last(mouse, Tribulle.CONNECTION_INFO)
        info.byte(), info.int()
        self.assertEqual(read_friend(info)['name'], 'Friend#1234')
```

- Reconnect Mouse; the soulmate slot in `CONNECTION_INFO` is now Friend.

### Lines 310–321 — divorce

```python
        friend_id = self.accounts.contact_info('Friend').id
        await self.send(mouse, Tribulle.REQUEST_DIVORCE, 5)
        await friend.settle()
        self.assertEqual(self.outcome(mouse, Tribulle.DIVORCE_RESULT), Tribulle.SUCCESS)
        notice = self.last(mouse, Tribulle.DIVORCED)
        self.assertEqual((notice.utf(), notice.byte()), ('Friend#1234', 1))
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_REMOVED).int(), friend_id)
        notice = self.last(friend, Tribulle.DIVORCED)
        self.assertEqual((notice.utf(), notice.byte()), ('Mouse#1234', 0))
        self.assertIsNone(self.accounts.soulmate('Friend'))
        await self.send(mouse, Tribulle.REQUEST_DIVORCE, 6)
        self.assertEqual(self.outcome(mouse, Tribulle.DIVORCE_RESULT), Tribulle.IMPOSSIBLE)
```

- Line 311: the divorce request has no fields beyond the sequence.
- Lines 314–315: Mouse gets `DIVORCED` with the ex's name and `1` = "you asked for it".
- Line 316: the soulmate row is removed from Mouse's list (`FRIEND_REMOVED` with Friend's id). Since Mouse never added Friend as a normal friend, it is not re-added.
- Lines 317–318: Friend is told too, with `0` = "your partner asked".
- Line 319: cleared in the DB.
- Lines 320–321: a second divorce is impossible.

### Lines 323–340 — refused and expired proposals

```python
    async def test_marriage_refused_and_expired(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 1, 'Friend')
        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 1, 'Mouse', b'\x00')
        await mouse.settle()
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.MARRIAGE_REFUSED).utf(), 'Friend#1234')
        self.assertIsNone(self.accounts.soulmate('Mouse'))

        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 2, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.SUCCESS)
        await mouse.__aexit__()
        self.clients.remove(mouse)
        await friend.settle()
        self.assertFalse(self.world.proposals)
        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 2, 'Mouse', b'\x01')
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.NOT_CONNECTED)
```

- Lines 326–331: answering `0` refuses: the answer itself succeeds, the proposer gets `MARRIAGE_REFUSED`, nobody is married.
- Lines 333–334: a refused proposal is gone, so a new one can be made.
- Lines 335–338: when the proposer logs out, their open proposals are deleted.
- Lines 339–340: accepting afterwards fails.

### Lines 342–349 — soulmates first in the player list

```python
    def test_soulmates_come_first_in_player_list(self):
        class Mouse:
            def __init__(self, name, soulmate=''):
                self.name, self.soulmate = name, soulmate

        a, b, c, d = Mouse('A#1'), Mouse('B#1', 'D#1'), Mouse('C#1'), Mouse('D#1', 'B#1')
        self.assertEqual(soulmates_first([a, b, c, d]), [b, d, a, c])
        self.assertEqual(soulmates_first([a, b, c]), [a, b, c])
```

- A plain (non-async) test inside the async class; it still gets a server from `asyncSetUp` but does not use it.
- Lines 343–345: a stand-in with only `name` and `soulmate`, which is all `soulmates_first` reads.
- Line 348: B and D are married, so they move to the front as a pair (in list order); the rest keep their order. The source comment says soulmate maps link mice two by two in player-list order.
- Line 349: if the partner is not in the room, nothing moves.

### Lines 352–353 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

`test_friends`, the mutual-friend step:

```mermaid
sequenceDiagram
    participant M as Mouse client
    participant S as Server (social/friends.py)
    participant F as Friend client
    M->>S: TRIBULLE ADD_FRIEND seq=3 "friend"
    S-->>M: ADD_FRIEND_RESULT seq=3 SUCCESS
    S-->>M: FRIEND_ADDED (Friend, mutual 0, offline)
    F->>S: TRIBULLE ADD_FRIEND seq=1 "Mouse"
    S-->>F: ADD_FRIEND_RESULT seq=1 SUCCESS
    S-->>F: FRIEND_ADDED (Mouse, mutual 1, online, en-1)
    S-->>M: FRIEND_UPDATED (Friend, mutual 1, online, en-1)
```

## Gotchas

- Most checks use `last(...)`, the newest packet of a type; older ones stay in `received`. Clearing `received` before a step (lines 207, 221) is how the tests check that *nothing* arrived.
- `NOT_CONNECTED` is used both for "target offline" and for "no pending proposal".
- An ignored sender is never told: their whisper looks successful.
- Online status is hidden for one-way friendships; this is a privacy rule, not a bug.
- Whisper result packets have an extra utf (the silence reason) after the outcome byte; other results do not.
- The proposal store is in memory (`World.proposals`), so a server restart also forgets proposals.
