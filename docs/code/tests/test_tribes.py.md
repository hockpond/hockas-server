# tests/test_tribes.py

What this file does: end-to-end tests for tribes (the game's guilds/clans), all driven through the Tribulle social protocol plus a few chat commands. Scripted clients log into a real server and exercise: creating a tribe (cost, name rules, uniqueness), inviting and joining, tribe chat, the tribe window and member list, online/offline/room updates, ranks and their rights (assign, edit rights, add, rename, swap, delete), handing over leadership, leaving, kicking, the history log, dissolving, the greeting (message of the day), the "several chiefs" rule, and the tribe house (entering, guest invitations, map commands, changing the house map).

## Where it fits

| Item | Detail |
|---|---|
| Server code exercised | `server/tribes/requests.py` (every tribe Tribulle request, `CREATION_COST`), `server/tribes/store.py` (`Tribes` SQLite store, `Right`, `History`, `ALL_RIGHTS`, default ranks), `server/tribes/members.py` (`membership`, `online_members`, `several_chiefs`), `server/tribes/house.py` (`ENTER_TRIBE_HOUSE`, `JOIN_TRIBE_HOUSE_INVITE`, `/inv`, `/invkick`, `may_enter`), `server/commands/room.py` (`/np`), `server/social/handlers.py` (routing, login/logout notices), `server/game/room.py` (tribe house rooms), `server/progression/handlers.py` (tribe on the profile) |
| Direct imports | `Accounts`, `start`, `TRIBE_HOUSE`/`CustomMap` (`server/game/maps.py`), `World`, `Incoming`/`Outgoing`/`Tribulle`, `PacketReader`, `Catalog`, `CREATION_COST`, `ALL_RIGHTS`/`History`/`Right` |
| Test helpers | `tests/support.py`: `Client`, `client_hash`, `utf`, `block`, `temp_db_path` |
| How it is run | `python3 -m unittest discover -s tests -p test_tribes.py` |

```mermaid
flowchart LR
    T[tests/test_tribes.py] --> C[support.Client x N]
    C -- "TRIBULLE (60,3)" --> H[social/handlers.on_tribulle]
    H --> R[tribes/requests.py]
    R --> S[(tribes/store.py: tribes, tribe_ranks, tribe_members, tribe_history)]
    C -- "COMMAND /inv /invkick /np" --> HO[tribes/house.py, commands/room.py]
    C -- "ENTER_TRIBE_HOUSE (16,1)" --> HO
    HO --> RM[game/room.py tribe house room]
```

## Key ideas

- **Tribe**: a named group with ordered **ranks**. A new tribe gets 11 ranks (`DEFAULT_RANKS`), lowest first: position 0 "new member" (`${trad#tribu.nouv}`), positions 1–9 `${trad#TG_0}`..`${trad#TG_8}`, position 10 the chief `${trad#TG_9}`. The `${trad#...}` strings are client translation keys the client turns into text.
- **Rights**: each rank has a **bit mask** (an integer where each bit is a yes/no flag). `Right` is an `IntEnum` of bit numbers: `CHIEF=1, GREETING=2, EDIT_RANKS=3, ASSIGN_RANKS=4, INVITE=5, KICK=6, MUSIC=7, HOUSE_MAP=8, LOAD_MAP=9, FORUM=10`. A rank has right *r* if bit `1 << r` is set; the chief bit implies all others. `ALL_RIGHTS = 2046` (bits 1–10).
- **Default rank rights** (checked by the test): positions 0–4: 0; 5 (Recruiter): INVITE = 32; 6: INVITE+MUSIC = 160; 7: +HOUSE_MAP = 416; 8: GREETING+INVITE+MUSIC+HOUSE_MAP+LOAD_MAP = 932; 9 (Tribe's Shaman): everything but chief = 2044; 10 (chief): 2046.
- **Rank rules**: you can only assign ranks below your own, only edit ranks below yours (unless chief), the new-member and chief ranks cannot have their rights edited, removed or swapped, a sole chief cannot leave, and with more than one chief-rank member the tribe cannot be dissolved or handed over.
- **Tribe window**: the client's tribe panel. Opening it with `everyone=1` lists all members, `0` only online ones. While it is open the server keeps pushing the full `TRIBE` packet on changes; when closed, a member whose own rank changed gets `TRIBE_INFO` instead.
- **Tribe house**: a private room named `*\x03<tribe name>` (`TRIBE_HOUSE_PREFIX`). Members may enter; others need an invitation (`/inv`). Its round never times out (`ROUND_TIME` 0) and keeps its map until `/np`.
- **History**: a log of events (`History`: CREATED, JOINED, KICKED, LEFT, RANK_CHANGED, ...), each with a compact JSON payload using French keys the client expects (`auteur` = author, `membreExclu` = kicked member, `tribu` = tribe).
- **Tribulle request format**: 2-byte code, 4-byte sequence, fields. Results echo the sequence and an outcome byte (`SUCCESS`, `NO_RIGHTS`, `NOT_IN_TRIBE`, ...).
- **Fake client**: `support.Client` is a real TCP client collecting packets in `received`; the test helpers look at the most recent Tribulle packet of a type.

## Walkthrough

### Lines 1–18 — imports and constants

```python
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import TRIBE_HOUSE, CustomMap
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing, Tribulle
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog
from server.tribes.requests import CREATION_COST
from server.tribes.store import ALL_RIGHTS, History, Right

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
CHIEF_RANK = '${trad#TG_9}'
```

- Line 5: `TRIBE_HOUSE = 22` (map category of a tribe house map) and `CustomMap` to add a house map later.
- Line 10: `CREATION_COST = 500` cheese.
- Line 11: rights and history enums.
- Line 18: the chief rank's name key.

### Lines 21–37 — packet building helpers

```python
def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))


def request(code: int, sequence: int, *fields) -> bytes:
    body = code.to_bytes(2, 'big') + sequence.to_bytes(4, 'big')
    for value in fields:
        body += utf(value) if isinstance(value, str) else value
    return body


def byte(value: int) -> bytes:
    return value.to_bytes(1, 'big')


def integer(value: int) -> bytes:
    return value.to_bytes(4, 'big', signed=True)
```

- Lines 21–22: login form (name, ignored byte, password hash, loader URL, room).
- Lines 25–29: a Tribulle request: code, sequence, then strings as utf and bytes as-is.
- Lines 32–37: encode a 1-byte value and a 4-byte signed int field.

### Lines 40–49 — read the tribe part of info packets

```python
def read_info(packet: PacketReader) -> tuple:
    return packet.utf(), packet.int(), packet.utf(), packet.int(), packet.utf(), packet.int()


def read_connection_tribe(packet: PacketReader) -> tuple:
    packet.byte(), packet.int()
    packet.int(), packet.utf(), packet.byte(), packet.int(), packet.byte(), packet.byte(), packet.int(), packet.utf()
    packet.int()
    assert (packet.short(), packet.short()) == (0, 0)
    return read_info(packet)
```

- Lines 40–41: tribe info fields (`requests.info`): tribe name, tribe id, greeting, house map, own rank name, own rank rights.
- Lines 44–49: skip the start of `CONNECTION_INFO` to reach its tribe part: gender byte and an int (line 45); the 9-field empty soulmate record (lines 46–47); then the friend count and ignore count, which must both be 0 for these test accounts (line 48); then the tribe info.

### Lines 52–69 — read the full tribe packet

```python
def read_tribe(packet: PacketReader) -> dict:
    tribe = dict(id=packet.int(), name=packet.utf(), greeting=packet.utf(), house=packet.int())
    tribe['members'] = [
        dict(
            id=packet.int(),
            name=packet.utf(),
            gender=packet.byte(),
            avatar=packet.int(),
            last=packet.int(),
            rank=packet.byte(),
            service=packet.int(),
            room=packet.utf(),
        )
        for _ in range(packet.short())
    ]
    tribe['ranks'] = [(packet.utf(), packet.int()) for _ in range(packet.short())]
    assert not packet.rest()
    return tribe
```

- Line 53: tribe id, name, greeting, house map.
- Lines 54–66: member rows (`requests.member_row`): account id, name, gender, avatar (0), last seen in minutes (0 when online), rank *position*, service (4 online / 1 offline), room key.
- Line 67: ranks in position order: `(name, rights)`.
- Line 68: nothing left over.

### Lines 72–98 — setup, teardown, connect

```python
class TribeTest(unittest.IsolatedAsyncioTestCase):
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

    async def connect(self, name: str, cheese: int = 0) -> Client:
        if not self.accounts.get(name):
            self.accounts.create(name, '', client_hash(PASSWORD))
        self.accounts.save_inventory(name, cheese, 0, {})
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.HANDSHAKE, b'')
        await client.send(Incoming.LOGIN, login_body(name))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client
```

- Lines 73–86: server per test on a random port, temp DB; teardown closes everything.
- Lines 88–91: create the account if needed and set its shop cheese (default 0) before login, so tests control whether a tribe is affordable. Note this also resets items on every connect.
- Lines 92–98: open the socket, handshake, log in, wait for the room.

### Lines 100–128 — request and inspection helpers

```python
    async def send(self, client: Client, code: int, sequence: int, *fields) -> None:
        await client.send(Incoming.TRIBULLE, request(code, sequence, *fields))
        await client.settle()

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

    def messages(self, client: Client) -> list:
        return [PacketReader(p[2:]).utf() for p in client.received if (p[0], p[1]) == Outgoing.MESSAGE]

    async def command(self, client: Client, text: str) -> None:
        await client.send(Incoming.COMMAND, utf(text))
        await client.settle()
```

- Lines 100–102: send a Tribulle request and wait 150 ms.
- Lines 104–111: all Tribulle packets of a code, as readers after the code.
- Lines 113–116: the newest one (fails clearly if none).
- Lines 118–121: outcome byte of the newest result (skip sequence).
- Lines 123–124: all chat `MESSAGE` texts.
- Lines 126–128: send a chat command (no `/`).

### Lines 130–136 — shared fixture: a tribe with one member

```python
    async def tribe_with_member(self):
        chief = await self.connect('Chief', cheese=CREATION_COST)
        await self.send(chief, Tribulle.CREATE_TRIBE, 1, 'Cheesers')
        mouse = await self.connect('Mouse')
        await self.send(chief, Tribulle.INVITE_TO_TRIBE, 2, 'Mouse')
        await self.send(mouse, Tribulle.ANSWER_TRIBE_INVITE, 3, 'Chief#1234', byte(1))
        return chief, mouse
```

- Chief (500 cheese) creates "Cheesers"; Mouse is invited and accepts (`1`), joining at the new-member rank.

### Lines 138–157 — creating a tribe

```python
    async def test_create(self):
        poor = await self.connect('Poor', cheese=CREATION_COST - 1)
        await self.send(poor, Tribulle.CREATE_TRIBE, 1, 'Cheesers')
        self.assertEqual(self.outcome(poor, Tribulle.CREATE_TRIBE_RESULT), Tribulle.NOT_ENOUGH_CHEESE)

        chief = await self.connect('Chief', cheese=CREATION_COST + 3)
        await self.send(chief, Tribulle.CREATE_TRIBE, 1, '<b>')
        self.assertEqual(self.outcome(chief, Tribulle.CREATE_TRIBE_RESULT), Tribulle.INVALID_NAME)
        await self.send(chief, Tribulle.CREATE_TRIBE, 2, ' Cheesers ')
        self.assertEqual(self.outcome(chief, Tribulle.CREATE_TRIBE_RESULT), Tribulle.SUCCESS)
        name, tribe_id, greeting, house, rank, rights = read_info(self.last(chief, Tribulle.TRIBE_INFO))
        self.assertEqual((name, greeting, house, rank, rights), ('Cheesers', '', 0, CHIEF_RANK, ALL_RIGHTS))
        self.assertEqual((await chief.wait_for(Outgoing.SHOP_CURRENCY)).int(), 3)
        self.assertEqual(self.accounts.get('Chief').shop_cheese, 3)
        await self.send(chief, Tribulle.CREATE_TRIBE, 3, 'Other')
        self.assertEqual(self.outcome(chief, Tribulle.CREATE_TRIBE_RESULT), Tribulle.ALREADY_IN_TRIBE)

        rich = await self.connect('Rich', cheese=CREATION_COST)
        await self.send(rich, Tribulle.CREATE_TRIBE, 1, 'cheesers')
        self.assertEqual(self.outcome(rich, Tribulle.CREATE_TRIBE_RESULT), Tribulle.NAME_TAKEN)
```

- Lines 139–141: 499 cheese is not enough.
- Lines 143–145: `<`, `>`, `"` and control characters are forbidden in names.
- Lines 146–147: surrounding spaces are trimmed; success.
- Lines 148–149: the creator's `TRIBE_INFO`: no greeting, house map 0, chief rank with all rights.
- Lines 150–151: 500 cheese was taken: `SHOP_CURRENCY (20, 15)` shows 3 left, and it is saved.
- Lines 152–153: one tribe per player.
- Lines 155–157: names are unique ignoring case.

### Lines 159–168 — tribe at the next login and on the profile

```python
        await chief.__aexit__()
        self.clients.remove(chief)
        await rich.settle()
        again = await self.connect('Chief')
        self.assertEqual(read_connection_tribe(self.last(again, Tribulle.CONNECTION_INFO))[:2], ('Cheesers', tribe_id))

        await again.send(Incoming.COMMAND, utf('profil Chief'))
        profile = await again.wait_for(Outgoing.PROFILE)
        profile.utf(), profile.int(), profile.int(), profile.byte(), profile.byte()
        self.assertEqual(profile.utf(), 'Cheesers')
```

- Lines 159–163: reconnecting, the login `CONNECTION_INFO` carries the tribe name and id.
- Lines 165–168: the profile's tribe field (after name, two ints, role byte, gender byte) is the tribe name.

### Lines 170–177 — invitation and joining

```python
    async def test_invite_join_chat_and_window(self):
        chief, mouse = await self.tribe_with_member()
        self.assertEqual(self.last(mouse, Tribulle.TRIBE_INVITATION).utf(), 'Chief#1234')
        self.assertEqual(self.outcome(mouse, Tribulle.ANSWER_TRIBE_INVITE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4], '${trad#tribu.nouv}')
        self.assertEqual(self.last(chief, Tribulle.TRIBE_MEMBER_JOINED).utf(), 'Mouse#1234')
        answered = self.last(chief, Tribulle.TRIBE_INVITE_ANSWERED)
        self.assertEqual((answered.utf(), answered.byte()), ('Mouse#1234', 1))
```

- Line 172: Mouse was told who invited.
- Lines 173–174: joining succeeded; Mouse's rank is "new member".
- Line 175: members are told someone joined.
- Lines 176–177: the inviter learns the answer (1 = accepted).

### Lines 179–198 — chat, outsiders, invitation rules

```python
        await self.send(chief, Tribulle.SEND_TRIBE_MESSAGE, 4, 'hello')
        self.assertEqual(self.outcome(chief, Tribulle.TRIBE_MESSAGE_RESULT), Tribulle.SUCCESS)
        said = self.last(mouse, Tribulle.TRIBE_MESSAGE)
        self.assertEqual((said.utf(), said.utf()), ('Chief#1234', 'hello'))

        outsider = await self.connect('Outsider')
        await self.send(outsider, Tribulle.SEND_TRIBE_MESSAGE, 1, 'hi')
        self.assertEqual(self.outcome(outsider, Tribulle.TRIBE_MESSAGE_RESULT), Tribulle.NOT_IN_TRIBE)
        await self.send(outsider, Tribulle.OPEN_TRIBE, 2, byte(1))
        self.assertEqual(self.outcome(outsider, Tribulle.OPEN_TRIBE_RESULT), Tribulle.NOT_IN_TRIBE)
        await self.send(mouse, Tribulle.INVITE_TO_TRIBE, 5, 'Outsider')
        self.assertEqual(self.outcome(mouse, Tribulle.INVITE_TO_TRIBE_RESULT), Tribulle.NO_RIGHTS)
        await self.send(chief, Tribulle.INVITE_TO_TRIBE, 6, 'Outsider')
        await self.send(chief, Tribulle.INVITE_TO_TRIBE, 7, 'Outsider')
        self.assertEqual(self.outcome(chief, Tribulle.INVITE_TO_TRIBE_RESULT), Tribulle.PROPOSAL_PENDING)
        await self.send(outsider, Tribulle.ANSWER_TRIBE_INVITE, 3, 'Chief#1234', byte(0))
        answered = self.last(chief, Tribulle.TRIBE_INVITE_ANSWERED)
        self.assertEqual((answered.utf(), answered.byte()), ('Outsider#1234', 0))
        await self.send(outsider, Tribulle.ANSWER_TRIBE_INVITE, 4, 'Chief#1234', byte(1))
        self.assertEqual(self.outcome(outsider, Tribulle.ANSWER_TRIBE_INVITE_RESULT), Tribulle.IMPOSSIBLE)
```

- Lines 179–182: tribe chat reaches members: sender name, text.
- Lines 184–188: non-members cannot chat or open the window.
- Lines 189–190: a new member has no INVITE right.
- Lines 191–193: a second invite to the same person while one is open: `PROPOSAL_PENDING`.
- Lines 194–196: refusing (0) tells the inviter.
- Lines 197–198: the invitation is used up, so accepting afterwards is `IMPOSSIBLE`.

### Lines 200–211 — the tribe window

```python
        await self.send(chief, Tribulle.OPEN_TRIBE, 8, byte(0))
        self.assertEqual(self.outcome(chief, Tribulle.OPEN_TRIBE_RESULT), Tribulle.SUCCESS)
        tribe = read_tribe(self.last(chief, Tribulle.TRIBE))
        self.assertEqual(tribe['name'], 'Cheesers')
        self.assertEqual(len(tribe['ranks']), 11)
        self.assertEqual([rights for _, rights in tribe['ranks']], [0, 0, 0, 0, 0, 32, 160, 416, 932, 2044, 2046])
        self.assertEqual(tribe['ranks'][0][0], '${trad#tribu.nouv}')
        self.assertEqual(tribe['ranks'][-1], (CHIEF_RANK, ALL_RIGHTS))
        self.assertEqual(
            {(m['name'], m['rank'], m['last'], m['service'], m['room']) for m in tribe['members']},
            {('Chief#1234', 10, 0, 4, 'en-1'), ('Mouse#1234', 0, 0, 4, 'en-1')},
        )
```

- Line 200: open with `everyone=0` (online members only).
- Lines 204–207: the 11 default ranks with the rights listed in Key ideas.
- Lines 208–211: two online members (compared as a set, order-free): chief at position 10, Mouse at 0, both online in room `en-1`.

### Lines 213–217 — room changes reach open windows

```python
        await mouse.send(Incoming.JOIN_ROOM, utf('') + utf('cheese') + utf('') + b'\x00')
        await chief.settle()
        updated = self.last(chief, Tribulle.TRIBE_MEMBER_UPDATED)
        updated.int()
        self.assertEqual(updated.utf(), 'Mouse#1234')
```

- Mouse changes room; the chief (window open) gets a `TRIBE_MEMBER_UPDATED` row for Mouse (id, then name).

### Lines 219–233 — disconnect and reconnect

```python
        await mouse.__aexit__()
        self.clients.remove(mouse)
        await chief.settle()
        self.assertEqual(self.last(chief, Tribulle.TRIBE_MEMBER_DISCONNECTED).utf(), 'Mouse#1234')
        self.assertEqual(len(read_tribe(self.last(chief, Tribulle.TRIBE))['members']), 1)
        await self.send(chief, Tribulle.OPEN_TRIBE, 9, byte(1))
        offline = [m for m in read_tribe(self.last(chief, Tribulle.TRIBE))['members'] if m['name'] == 'Mouse#1234']
        self.assertEqual((offline[0]['service'], offline[0]['room']), (1, ''))
        self.assertGreater(offline[0]['last'], 0)
        mouse = await self.connect('Mouse')
        self.assertEqual(self.last(chief, Tribulle.TRIBE_MEMBER_CONNECTED).utf(), 'Mouse#1234')
        self.assertEqual(
            read_connection_tribe(self.last(mouse, Tribulle.CONNECTION_INFO))[:5],
            ('Cheesers', tribe['id'], '', 0, '${trad#tribu.nouv}'),
        )
```

- Lines 219–222: Mouse logs out; online members are told.
- Line 223: the chief's open window ("online only") is refreshed with just one member.
- Lines 224–227: reopening with `everyone=1` lists Mouse as offline (service 1, no room) with a last-seen time of at least 1 minute (`max(1, ...)`).
- Lines 228–233: when Mouse logs back in, the chief gets `TRIBE_MEMBER_CONNECTED`, and Mouse's login info carries tribe name, id, empty greeting, house map 0 and rank.

### Lines 235–243 — assigning ranks

```python
    async def test_ranks_and_rights(self):
        chief, mouse = await self.tribe_with_member()
        await self.send(mouse, Tribulle.ASSIGN_TRIBE_RANK, 1, 'Chief#1234', byte(0))
        self.assertEqual(self.outcome(mouse, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.NO_RIGHTS)
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 4, 'Mouse#1234', byte(4))
        self.assertEqual(self.outcome(chief, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        changed = self.last(mouse, Tribulle.TRIBE_RANK_CHANGED)
        self.assertEqual((changed.utf(), changed.utf(), changed.utf()), ('Chief#1234', 'Mouse#1234', '${trad#TG_3}'))
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4:], ('${trad#TG_3}', 0))
```

- Lines 237–238: a new member cannot assign ranks (no ASSIGN_RANKS right; also the target is above them).
- Lines 239–242: the chief moves Mouse to position 4 (`TG_3`, Treasurer); all members get `TRIBE_RANK_CHANGED`: who, whom, new rank name.
- Line 243: Mouse's window is closed, so Mouse gets a `TRIBE_INFO` with its new rank name and rights 0.

### Lines 244–247 — unchanged and too-high ranks

```python
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 5, 'Mouse#1234', byte(4))
        self.assertEqual(self.outcome(chief, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.RANK_UNCHANGED)
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 6, 'Mouse#1234', byte(10))
        self.assertEqual(self.outcome(chief, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.NO_RIGHTS)
```

- Lines 244–245: assigning the same rank again: `RANK_UNCHANGED`.
- Lines 246–247: you cannot give someone your own (or a higher) position: `NO_RIGHTS`.

### Lines 249–258 — editing rights

```python
        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 7, byte(4), integer(Right.INVITE), byte(0))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_RANK_PERMISSION_RESULT), Tribulle.SUCCESS)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[5], 1 << Right.INVITE)
        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 8, byte(10), integer(Right.INVITE), byte(1))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_RANK_PERMISSION_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 9, byte(0), integer(Right.INVITE), byte(0))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_RANK_PERMISSION_RESULT), Tribulle.IMPOSSIBLE)
        await self.connect('Friend')
        await self.send(mouse, Tribulle.INVITE_TO_TRIBE, 2, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.INVITE_TO_TRIBE_RESULT), Tribulle.SUCCESS)
```

- Fields: rank position (byte), right number (int), remove flag (byte; 0 = grant, 1 = remove).
- Lines 249–251: grant INVITE to position 4; Mouse (holder of that rank) gets updated rights `1 << 5 = 32`.
- Lines 252–255: the chief rank (position 10) and new-member rank (position 0) cannot be edited: `IMPOSSIBLE`.
- Lines 256–258: Mouse can now invite.

### Lines 260–274 — add, rename, swap ranks

```python
        await self.send(chief, Tribulle.OPEN_TRIBE, 10, byte(1))
        await self.send(chief, Tribulle.ADD_TRIBE_RANK, 11, 'Elder')
        self.assertEqual(self.outcome(chief, Tribulle.ADD_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        ranks = read_tribe(self.last(chief, Tribulle.TRIBE))['ranks']
        self.assertEqual((len(ranks), ranks[1]), (12, ('Elder', 0)))
        await self.send(chief, Tribulle.ADD_TRIBE_RANK, 12, 'elder')
        self.assertEqual(self.outcome(chief, Tribulle.ADD_TRIBE_RANK_RESULT), Tribulle.NAME_TAKEN)
        await self.send(chief, Tribulle.RENAME_TRIBE_RANK, 13, byte(1), 'Wise')
        self.assertEqual(self.outcome(chief, Tribulle.RENAME_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        await self.send(chief, Tribulle.SWAP_TRIBE_RANKS, 14, byte(1), byte(2))
        self.assertEqual(self.outcome(chief, Tribulle.SWAP_TRIBE_RANKS_RESULT), Tribulle.SUCCESS)
        ranks = read_tribe(self.last(chief, Tribulle.TRIBE))['ranks']
        self.assertEqual([r[0] for r in ranks[:3]], ['${trad#tribu.nouv}', '${trad#TG_0}', 'Wise'])
        await self.send(chief, Tribulle.SWAP_TRIBE_RANKS, 15, byte(10), byte(11))
        self.assertEqual(self.outcome(chief, Tribulle.SWAP_TRIBE_RANKS_RESULT), Tribulle.IMPOSSIBLE)
```

- Line 260: open the window so refreshed `TRIBE` packets arrive.
- Lines 261–264: a new rank is inserted at position 1 (just above new member) with no rights; now 12 ranks.
- Lines 265–266: rank names are unique ignoring case.
- Lines 267–268: rename position 1 to "Wise".
- Lines 269–272: swap positions 1 and 2 (they must be neighbours): Wise moves above `TG_0`.
- Lines 273–274: position 11 is now the chief rank, which cannot move.

### Lines 276–288 — deleting a rank demotes its holders

```python
        tribe = read_tribe(self.last(chief, Tribulle.TRIBE))
        position = next(m['rank'] for m in tribe['members'] if m['name'] == 'Mouse#1234')
        self.assertEqual(tribe['ranks'][position][0], '${trad#TG_3}')
        await self.send(chief, Tribulle.DELETE_TRIBE_RANK, 16, byte(position))
        self.assertEqual(self.outcome(chief, Tribulle.DELETE_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        tribe = read_tribe(self.last(chief, Tribulle.TRIBE))
        self.assertEqual(len(tribe['ranks']), 11)
        self.assertEqual(next(m['rank'] for m in tribe['members'] if m['name'] == 'Mouse#1234'), position - 1)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4], '${trad#TG_2}')

        await self.send(mouse, Tribulle.LEAVE_TRIBE, 3)
        await self.send(chief, Tribulle.DESIGNATE_TRIBE_CHIEF, 17, 'Nobody')
        self.assertEqual(self.outcome(chief, Tribulle.DESIGNATE_TRIBE_CHIEF_RESULT), Tribulle.IMPOSSIBLE)
```

- Lines 276–278: Mouse's rank (`TG_3`) moved up one position (to 5) when "Elder" was inserted.
- Lines 279–283: deleting it moves its holders to the rank just below and closes the gap: 11 ranks, Mouse at `position - 1`.
- Line 284: Mouse is told its new rank `TG_2`.
- Lines 286–288: after Mouse leaves, handing the chief role to a non-member is `IMPOSSIBLE`.

### Lines 290–304 — designate chief, then leave

```python
    async def test_designate_chief_leave_kick_dissolve(self):
        chief, mouse = await self.tribe_with_member()
        await self.send(chief, Tribulle.LEAVE_TRIBE, 4)
        self.assertEqual(self.outcome(chief, Tribulle.LEAVE_TRIBE_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.KICK_TRIBE_MEMBER, 1, 'Chief#1234')
        self.assertEqual(self.outcome(mouse, Tribulle.KICK_TRIBE_MEMBER_RESULT), Tribulle.NO_RIGHTS)
        await self.send(chief, Tribulle.DESIGNATE_TRIBE_CHIEF, 5, 'Mouse#1234')
        self.assertEqual(self.outcome(chief, Tribulle.DESIGNATE_TRIBE_CHIEF_RESULT), Tribulle.SUCCESS)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4], CHIEF_RANK)
        self.assertEqual(read_info(self.last(chief, Tribulle.TRIBE_INFO))[4], '${trad#TG_8}')

        await self.send(chief, Tribulle.LEAVE_TRIBE, 6)
        self.assertEqual(self.outcome(chief, Tribulle.LEAVE_TRIBE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.TRIBE_MEMBER_LEFT).utf(), 'Chief#1234')
        self.assertIsNone(self.world.tribes.membership('Chief'))
```

- Lines 292–293: the only chief cannot leave.
- Lines 294–295: a new member cannot kick (and never someone higher).
- Lines 296–299: handing over: Mouse becomes chief, the old chief drops to the rank just below (`TG_8`).
- Lines 301–304: now the old chief can leave; members are told; the DB has no membership.

### Lines 306–311 — rejoin and kick

```python
        await self.send(mouse, Tribulle.INVITE_TO_TRIBE, 2, 'Chief')
        await self.send(chief, Tribulle.ANSWER_TRIBE_INVITE, 7, 'Mouse#1234', byte(1))
        await self.send(mouse, Tribulle.KICK_TRIBE_MEMBER, 3, 'Chief#1234')
        self.assertEqual(self.outcome(mouse, Tribulle.KICK_TRIBE_MEMBER_RESULT), Tribulle.SUCCESS)
        kicked = self.last(chief, Tribulle.TRIBE_MEMBER_KICKED)
        self.assertEqual((kicked.utf(), kicked.utf()), ('Chief#1234', 'Mouse#1234'))
```

- The old chief rejoins as a new member, then the new chief kicks them. The kicked player also receives `TRIBE_MEMBER_KICKED` (kicked name, kicker name) because the notice goes to the members online *before* removal.

### Lines 313–331 — history

```python
        await self.send(mouse, Tribulle.TRIBE_HISTORY, 4, integer(0), integer(22))
        history = self.last(mouse, Tribulle.TRIBE_HISTORY_RESULT)
        self.assertEqual(history.int(), 4)
        entries = [(history.int(), history.int(), history.utf()) for _ in range(history.short())]
        self.assertEqual(history.int(), len(entries))
        self.assertEqual(
            [kind for _, kind, _ in entries],
            [
                History.KICKED,
                History.JOINED,
                History.LEFT,
                History.RANK_CHANGED,
                History.RANK_CHANGED,
                History.JOINED,
                History.CREATED,
            ],
        )
        self.assertEqual(entries[0][2], '{"auteur":"Mouse#1234","membreExclu":"Chief#1234"}')
        self.assertEqual(entries[-1][2], '{"auteur":"Chief#1234","tribu":"Cheesers"}')
```

- Line 313: request a page: start 0, count 22.
- Lines 314–317: reply: sequence, entry count (short), entries (time in minutes, kind, JSON payload), then the total number of entries (all fit, so equal to the count).
- Lines 318–329: newest first: kick, rejoin, leave, the two rank changes from handing over (new chief, old chief), Mouse joining, creation.
- Lines 330–331: payloads are compact JSON (no spaces) with the client's French keys.

### Lines 333–337 — dissolving

```python
        await self.send(mouse, Tribulle.DISSOLVE_TRIBE, 5)
        self.assertEqual(self.outcome(mouse, Tribulle.DISSOLVE_TRIBE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.TRIBE_MEMBER_LEFT).utf(), 'Mouse#1234')
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO)), ('', 0, '', 0, '', 0))
        self.assertIsNone(self.world.tribes.find('Cheesers'))
```

- The chief dissolves; each online member gets "left the tribe" with *their own* name (the source comment: this makes the client close the tribe tab) and an empty `TRIBE_INFO`. The tribe no longer exists.

### Lines 339–355 — greeting and several chiefs

```python
    async def test_greeting_and_several_chiefs(self):
        chief, mouse = await self.tribe_with_member()
        await self.send(chief, Tribulle.CHANGE_TRIBE_GREETING, 4, 'Welcome!')
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_GREETING_RESULT), Tribulle.SUCCESS)
        changed = self.last(mouse, Tribulle.TRIBE_GREETING_CHANGED)
        self.assertEqual((changed.utf(), changed.utf()), ('Chief#1234', 'Welcome!'))
        await self.send(chief, Tribulle.CHANGE_TRIBE_GREETING, 5, 'x' * 5001)
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_GREETING_RESULT), Tribulle.TOO_LONG)
        await self.send(mouse, Tribulle.CHANGE_TRIBE_GREETING, 1, 'mine')
        self.assertEqual(self.outcome(mouse, Tribulle.CHANGE_TRIBE_GREETING_RESULT), Tribulle.NO_RIGHTS)

        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 6, byte(5), integer(Right.CHIEF), byte(0))
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 7, 'Mouse#1234', byte(5))
        await self.send(chief, Tribulle.DISSOLVE_TRIBE, 8)
        self.assertEqual(self.outcome(chief, Tribulle.DISSOLVE_TRIBE_RESULT), Tribulle.SEVERAL_CHIEFS)
        await self.send(chief, Tribulle.LEAVE_TRIBE, 9)
        self.assertEqual(self.outcome(chief, Tribulle.LEAVE_TRIBE_RESULT), Tribulle.SUCCESS)
```

- Lines 341–344: new greeting, broadcast with author and text.
- Lines 345–346: limit is 5000 characters.
- Lines 347–348: a new member has no GREETING right.
- Lines 350–351: give rank position 5 the CHIEF right (only a chief may grant it) and put Mouse there: now two members hold chief-level ranks.
- Lines 352–353: dissolving is refused with `SEVERAL_CHIEFS`.
- Lines 354–355: but a chief may now leave, because another chief remains.

### Lines 357–370 — entering the tribe house

```python
    async def test_tribe_house(self):
        chief, mouse = await self.tribe_with_member()
        chief.received.clear()
        await chief.send(Incoming.ENTER_TRIBE_HOUSE)
        joined = await chief.wait_for(Outgoing.JOINED_ROOM)
        joined.bool()
        self.assertEqual(joined.utf(), '*\x03Cheesers')
        new_map = await chief.wait_for(Outgoing.NEW_MAP)
        self.assertEqual(new_map.int(), 0)
        new_map.short(), new_map.byte()
        self.assertGreater(len(new_map.take(new_map.int())), 0)
        new_map.utf()
        self.assertEqual(new_map.byte(), TRIBE_HOUSE)
        self.assertEqual((await chief.wait_for(Outgoing.ROUND_TIME)).short(), 0)
```

- Line 360: `ENTER_TRIBE_HOUSE (16, 1)` with no body.
- Lines 361–363: the room name is `*\x03Cheesers` (skip the "official" bool first).
- Lines 364–369: `NEW_MAP` for map code 0 (default house), with non-empty compressed XML (the bundled `tribe_house.xml`), an author, and category 22 (`TRIBE_HOUSE`).
- Line 370: round time 0 means "no timer".

### Lines 372–389 — guests: blocked, invited, kicked

```python
        stranger = await self.connect('Stranger')
        await stranger.send(Incoming.JOIN_ROOM, utf('') + utf('*\x03Cheesers') + utf('') + b'\x00')
        await stranger.settle()
        self.assertNotIn(self.world.find_player('Stranger'), self.world.rooms['*\x03Cheesers'].players)

        await self.command(mouse, 'inv Stranger')
        self.assertFalse([p for p in stranger.received if (p[0], p[1]) == Outgoing.TRIBE_HOUSE_INVITE])
        await self.command(chief, 'inv Stranger')
        invite = await stranger.wait_for(Outgoing.TRIBE_HOUSE_INVITE)
        self.assertEqual((invite.utf(), invite.utf()), ('Chief#1234', 'Cheesers'))
        self.assertIn('Stranger#1234', ''.join(self.messages(chief)))
        await stranger.send(Incoming.JOIN_TRIBE_HOUSE_INVITE, utf('Chief#1234'))
        self.assertEqual((await stranger.wait_for(Outgoing.JOINED_ROOM)).bool(), False)
        await stranger.settle()
        self.assertIn(self.world.find_player('Stranger'), self.world.rooms['*\x03Cheesers'].players)
        await self.command(chief, 'invkick Stranger')
        await stranger.settle()
        self.assertNotIn(self.world.find_player('Stranger'), self.world.rooms['*\x03Cheesers'].players)
```

- Lines 372–375: a non-member typing the house name is refused silently (`may_enter`).
- Lines 377–378: `/inv` needs the LOAD_MAP right; a new member's attempt does nothing.
- Lines 379–382: the chief's `/inv` sends `TRIBE_HOUSE_INVITE (16, 2)` (inviter, tribe) and confirms in chat with the guest's name.
- Lines 383–386: the guest accepts with `JOIN_TRIBE_HOUSE_INVITE` (inviter name) and enters (the house is not an official room, so the bool is false).
- Lines 387–389: `/invkick` cancels the invitation and sends the guest back to the default room.

### Lines 391–397 — `/np` in the house

```python
        await self.command(chief, 'np @5')
        new_map = await chief.wait_for(Outgoing.NEW_MAP)
        self.assertEqual(new_map.int(), 5)
        await self.command(chief, 'np')
        self.assertEqual((await chief.wait_for(Outgoing.NEW_MAP)).int(), 0)
        await self.command(mouse, 'np @7')
        self.assertEqual(self.world.rooms['*\x03Cheesers'].map_code, 0)
```

- Lines 391–393: `/np` is staff-only, but the `allowed` hook lets members with LOAD_MAP use it in their own house: map 5 loads.
- Lines 394–395: `/np` with no code in a house reloads the house map (0).
- Lines 396–397: Mouse (no right, and not in the house) cannot change it.

### Lines 399–411 — changing the house map

```python
        await self.send(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP, 9, integer(4321))
        legacy = [PacketReader(p[2:]).utf() for p in chief.received if (p[0], p[1]) == Outgoing.LEGACY]
        self.assertIn('\x10\x04\x0116', legacy)
        await self.send(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP, 10, integer(7))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP_RESULT), Tribulle.SUCCESS)
        await chief.settle()
        self.assertEqual(self.world.rooms['*\x03Cheesers'].map_code, 7)
        self.world.maps.by_code[4321] = CustomMap(4321, '<C><P /><Z><S /><D /><O /></Z></C>', 'Hockpond', 0)
        await self.send(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP, 10, integer(4321))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.world.tribes.find('Cheesers').house_map, 4321)
        await chief.settle()
        self.assertEqual(self.world.rooms['*\x03Cheesers'].map_code, 4321)
```

- Lines 399–401: 4321 is neither a vanilla code (0–210) nor a known custom map: the server sends the legacy error `(16, 4)` with field `16` ("map not found"; `\x10\x04` are the code characters, `\x01` the separator). The source notes the Tribulle result is `NO_RIGHTS` because the client stays silent on it.
- Lines 402–405: vanilla map 7 is accepted; since the house has a player (the chief), it switches to map 7 at once.
- Line 406: add 4321 to the world's maps directly.
- Lines 407–411: now 4321 is accepted, saved on the tribe, and loaded in the house.

### Lines 414–415 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

The shared fixture `tribe_with_member`:

```mermaid
sequenceDiagram
    participant Ch as Chief client
    participant S as Server tribes/requests.py
    participant DB as Tribes store
    participant M as Mouse client
    Ch->>S: CREATE_TRIBE seq=1 "Cheesers"
    S->>DB: create tribe + 11 ranks, chief at top
    S-->>Ch: SHOP_CURRENCY, TRIBE_INFO, CREATE_TRIBE_RESULT SUCCESS
    Ch->>S: INVITE_TO_TRIBE seq=2 "Mouse"
    S-->>M: TRIBE_INVITATION ("Chief#1234", "Cheesers")
    S-->>Ch: INVITE_TO_TRIBE_RESULT SUCCESS
    M->>S: ANSWER_TRIBE_INVITE seq=3 "Chief#1234", 1
    S->>DB: add member at rank 0, log JOINED
    S-->>M: ANSWER_TRIBE_INVITE_RESULT, TRIBE_INFO
    S-->>Ch: TRIBE_MEMBER_JOINED, TRIBE_INVITE_ANSWERED
```

## Gotchas

- Member rows carry rank *positions*, not rank ids; positions shift when ranks are added, deleted or swapped (lines 276–283 rely on that).
- `TRIBE` packets are only pushed to members with the window open; others get `TRIBE_INFO` only if their own rank changed.
- Invitations and house invitations live in memory (`World.tribe_invites`, `World.house_invites`) and are dropped when the player logs out.
- `connect()` resets the account's shop cheese and items each time it is called.
- Rank 0 and the top rank are fixed for rights edits, deletion and swaps, but can be renamed (`fixed_ends=False` in `rename_rank`).
- The house-map error uses the legacy text protocol, not a Tribulle result the client shows.
