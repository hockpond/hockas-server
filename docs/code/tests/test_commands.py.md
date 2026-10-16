# tests/test_commands.py

## What this file does

End-to-end tests for **chat commands** (`/np`, `/ban`, `/mute`, `/funcorp`, `/shutdown`, ...). Each test starts a
real server on a random port, logs in fake clients with real accounts and roles, sends commands as the client does
(the `COMMAND` packet with the text after `/`) and checks the replies and the server state. Together they prove the
permission model (who may use what), room commands (next map, shaman, sync, snow, password, vote bans), staff
moderation (bans, mutes, the sanction window, lookups, kick), FunCorp effects, admin tools (round time, respawn,
roles, currency, shutdown), `/ping`, tab completion and mode shortcuts.

## Where it fits

- Commands under test: `server/commands/room.py`, `server/commands/moderation.py`, `server/commands/admin.py`,
  `server/commands/player.py`, `server/funcorp/handlers.py` and `server/funcorp/effects.py`; dispatch and
  permissions in `server/commands/registry.py` (`on_command`, `can_use`, `on_complete_command`).
- Supporting code they reach: `server/game/room.py` (rounds, bans, sync, snow, password), `server/accounts/store.py`
  (sanctions, roles, currency), `server/accounts/login.py` (ban check at login), `server/progression/handlers.py`
  (`send_profile`), `server/game/translations.py` (`translate`, texts from the tfm-assets language files).
- Helpers: `tests/support.py` (`Client`, `client_hash`, `utf`, `block`, `temp_db_path`).

```mermaid
flowchart LR
    C[support.Client] -->|COMMAND utf text| REG[commands/registry.py on_command]
    REG -->|can_use: roles / allowed| CMD[room / moderation / admin / player / funcorp commands]
    CMD --> ROOM[game/room.py]
    CMD --> ACC[accounts/store.py]
    CMD -->|MESSAGE, LEGACY, ...| C
```

## Key ideas

| Term | Meaning |
|---|---|
| Role | Staff rank stored per account (`server/accounts/roles.py`): `ARBITRE` 3, `MODERATOR` 5, `ADMIN` 10, `MAPCREW` 11, `FUNCORP` 13, `FASHION_SQUAD` 15. `ADMIN` passes every role check. |
| Command permissions | `@command(name, roles=..., allowed=...)`. `STAFF` = mapcrew or moderator (`/np`, `/npp`); `MODERATORS` = moderator (`/ch`, `/sy`, `/neige`); `MODERATION` = moderator or arbitre (sanctions, lookups); `ADMIN` (admin tools); `FUNCORP`. A command you may not use is **silently ignored**. |
| Staff tag | Staff names show a fixed tag: admin `#0001`, moderator `#0010`, arbitre `#0015`, mapcrew `#0020`. Other accounts here get `#1234` from `support`. |
| Room names | Rooms are per community: typing `room` as an English player gives `en-room`. Names starting with `*` are shared. `*strm_<name>` is a room **owned** by that player. |
| Official room | Names like `1` or `vanilla1` (matched by `OFFICIAL_ROOM`); they cannot get a password. |
| Round | One map played until everyone is done or time runs out (`Room.run_rounds`). Setting `room.round_over` ends it early. A player who joins mid-round waits dead until the next one. |
| Shaman | The player who can summon objects for the others; `/ch` picks next round's shaman. |
| Synchronizer | The client chosen to send physics updates for the room (`/sy`); announced with the legacy packet `(8, 21)`. |
| Legacy packet | Old text protocol: packet `(1, 1)` carrying one string `chr(a) + chr(b) + "\x01" + fields joined by "\x01"`. `\x1a\x11` = code (26, 17) "banned", `\x1a\x12` = (26, 18) "banned at login", `\x08\x15` = (8, 21) sync. |
| Sanction | A ban or mute row in the `sanctions` table: hours (or none = permanent), reason, author, offline flag, revoked flag. |
| FunCorp | Event mode for a room: the FunCorp role can resize mice, recolour them, change nicknames, link mice and give the meep/transformation powers. Effects are reset when the mode is turned off. |
| `translate(lang, key, ...)` | Looks up the game's own texts (`$Key` translations) in the tfm-assets language files. |

## Walkthrough

### Lines 1–12 — imports

```python
import asyncio
import time
import unittest

from server.accounts.roles import Role
from server.accounts.store import Accounts
from server.app import start
from server.game.translations import translate
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog
```

- `asyncio` for the shutdown wait, `time` for round deadlines.
- `Role`, `Accounts`, `start`, `World`, `Catalog` to build a server; `translate` to compute expected texts; `Incoming`/`Outgoing` codes; `PacketReader` to decode stored packets.

### Lines 14–15 — shared helpers

```python
import support
from support import Client, client_hash, utf
```

- `support`, `Client`, `client_hash`, `utf`.

### Lines 17–18 — module constants

```python
CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
```

- Shop catalog loaded once and a dummy password.

### Lines 21–22 — login_body

```python
def login_body(name: str, password: str = '') -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))
```

- Login form: registered when a password is given, guest otherwise (empty hash). Room is empty, so the default room `1`.

### Lines 25–26 — join_body

```python
def join_body(room: str, password: str = '') -> bytes:
    return utf('') + utf(room) + utf(password) + b'\x00'
```

- `JOIN_ROOM` body: empty language (keep my community), room name, room password, plus one extra byte the server ignores.

### Lines 29–35 — CommandTest.asyncSetUp

```python
class CommandTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Fresh database and world, server on a random port, list of clients to close.

### Lines 37–43 — CommandTest.asyncTearDown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Closes clients and listener, cancels room round tasks.

### Lines 45–56 — connect: account, roles, login, optional room

```python
    async def connect(self, name: str, room: str = '', roles=()) -> Client:
        if not self.accounts.get(name):
            self.accounts.create(name, '', client_hash(PASSWORD))
        self.accounts.set_roles(name, list(roles))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, login_body(name, PASSWORD))
        await client.wait_for(Outgoing.JOINED_ROOM)
        if room:
            await client.send(Incoming.JOIN_ROOM, join_body(room))
            await client.wait_for(Outgoing.JOINED_ROOM)
        return client
```

- Creates the account if needed and sets its roles (before login: roles are loaded then).
- Logs in and waits for the first `JOINED_ROOM` (room `1`). If `room` is given, joins it and waits for the second `JOINED_ROOM`.

### Lines 58–60 — command

```python
    async def command(self, client: Client, text: str) -> None:
        await client.send(Incoming.COMMAND, utf(text))
        await client.settle()
```

- Sends `COMMAND` with the text (no leading `/`) and waits 150 ms.

### Lines 62–63 — room_of

```python
    def room_of(self, name: str):
        return self.world.find_player(name).room
```

- The server-side room of an online player.

### Lines 65–73 — test_np_needs_staff: players cannot

```python
    async def test_np_needs_staff(self):
        for name, room in (('Mouse', 'plain'), ('Owner', '*strm_owner')):
            player = await self.connect(name, room=room)
            before = self.room_of(name).round_code
            await self.command(player, 'np 7')
            await self.command(player, 'npp 7')
            self.assertIsNone(self.room_of(name).forced_next_map)
            self.assertIsNone(self.room_of(name).queued_map)
            self.assertEqual(self.room_of(name).round_code, before)
```

- A plain player in `plain`, and the **owner** of `*strm_owner` (no roles), each try `/np 7` and `/npp 7`.
- Nothing changes: no forced map, no queued map, same round. Owning a room does not give map rights (`allowed=loads_house_maps` only helps in tribe houses).

### Lines 74–79 — test_np_needs_staff: staff can

```python
        modo = await self.connect('Modo', room='modo', roles=[Role.MODERATOR])
        await self.command(modo, 'np @7')
        self.assertEqual(self.room_of('Modo').map_code, 7)
        crew = await self.connect('Crew', room='other', roles=[Role.MAPCREW])
        await self.command(crew, 'np 8')
        self.assertEqual(self.room_of('Crew').map_code, 8)
```

- A moderator's `/np @7` ends the round and the next one loads map 7 (the `@` is optional).
- A mapcrew member's `/np 8` works too (both are in `STAFF`).

### Lines 81–91 — test_npp_and_ch_apply_to_the_next_round

```python
    async def test_npp_and_ch_apply_to_the_next_round(self):
        owner = await self.connect('Owner', room='*strm_owner', roles=[Role.MODERATOR])
        await self.connect('Other', room='*strm_owner')
        room = self.room_of('Owner')
        await self.command(owner, 'npp 999')
        await self.command(owner, 'ch other')
        self.assertNotEqual(room.map_code, 999)
        room.round_over.set()
        await owner.settle()
        self.assertEqual(room.map_code, 999)
        self.assertTrue(self.world.find_player('Other').is_shaman)
```

- A moderator queues map 999 (`/npp`) and picks `Other` as next shaman (`/ch`). The current map is unchanged.
- Line 88 ends the round by hand (`round_over.set()`); after a short wait the new round uses map 999 and `Other` is shaman.

### Lines 93–101 — test_room_password

```python
    async def test_room_password(self):
        creator = await self.connect('Creator', room='secret')
        await self.command(creator, 'pw cheese')
        other = await self.connect('Other')
        await other.send(Incoming.JOIN_ROOM, join_body('secret'))
        self.assertEqual((await other.wait_for(Outgoing.ROOM_PASSWORD)).utf(), 'en-secret')
        await other.send(Incoming.JOIN_ROOM, join_body('secret', 'cheese'))
        await other.wait_for(Outgoing.JOINED_ROOM)
        self.assertEqual(self.room_of('Other').name, 'en-secret')
```

- `Creator` makes room `secret` (the first player becomes its creator) and sets password `cheese`.
- Another player joining without the password gets `ROOM_PASSWORD` with the full name `en-secret`; with the password he gets in.

### Lines 103–106 — test_no_password_on_official_rooms

```python
    async def test_no_password_on_official_rooms(self):
        player = await self.connect('Mouse', room='vanilla1')
        await self.command(player, 'pw cheese')
        self.assertEqual(self.room_of('Mouse').password, '')
```

- `vanilla1` is an official room: `/pw` is refused and the password stays empty.

### Lines 108–117 — test_owner_bans_from_strm_room

```python
    async def test_owner_bans_from_strm_room(self):
        owner = await self.connect('Owner', room='*strm_owner')
        target = await self.connect('Target', room='*strm_owner')
        await self.command(owner, 'ban target')
        message = await owner.wait_for(Outgoing.MESSAGE)
        self.assertIn('Target#1234 o/', message.utf())
        self.assertNotEqual(self.room_of('Target').name, '*strm_owner')
        await target.send(Incoming.JOIN_ROOM, join_body('*strm_owner'))
        await target.settle()
        self.assertNotEqual(self.room_of('Target').name, '*strm_owner')
```

- In `*strm_owner`, the owner `Owner` (no staff role) uses `/ban target`. For non-moderators `/ban` is a vote; the room owner needs only 1 vote.
- The room gets the `Target#1234 o/` message, the target is moved out (to room `1`), and trying to come back is silently refused (room bans last 1 hour, `BAN_SECONDS`).

### Lines 119–126 — test_vote_ban_needs_eight_votes

```python
    async def test_vote_ban_needs_eight_votes(self):
        await self.connect('Target', room='room')
        voters = [await self.connect(f'Voter{i}', room='room') for i in range(8)]
        for voter in voters[:7]:
            await self.command(voter, 'ban target')
        self.assertEqual(self.room_of('Target').name, 'en-room')
        await self.command(voters[7], 'ban target')
        self.assertNotEqual(self.room_of('Target').name, 'en-room')
```

- In a normal room, 7 players voting is not enough; the 8th vote (`BAN_VOTES = 8`) bans and moves the target.

### Lines 128–138 — test_ch_sy_and_neige_need_a_moderator

```python
    async def test_ch_sy_and_neige_need_a_moderator(self):
        crew = await self.connect('Crew', room='room', roles=[Role.MAPCREW])
        await self.connect('Other', room='room')
        sync = self.room_of('Crew').sync_player
        await self.command(crew, 'ch other')
        await self.command(crew, 'sy other')
        await self.command(crew, 'sy?')
        await self.command(crew, 'neige')
        self.assertIsNone(self.room_of('Crew').next_shaman)
        self.assertIs(self.room_of('Crew').sync_player, sync)
        self.assertFalse([p for p in crew.received if (p[0], p[1]) in (Outgoing.MESSAGE, Outgoing.SNOW)])
```

- A mapcrew member (staff, but not a moderator) tries `/ch`, `/sy`, `/sy?` and `/neige` (snow).
- None of them work and he gets no `MESSAGE` or `SNOW` packet: forbidden commands are silent.

### Lines 140–147 — test_sync: setting

```python
    async def test_sync(self):
        owner = await self.connect('Owner', room='*strm_owner', roles=[Role.MODERATOR])
        await self.connect('Other', room='*strm_owner')
        await self.command(owner, 'sy other')
        other_id = self.world.find_player('Other').id
        self.assertIs(self.room_of('Owner').sync_player, self.world.find_player('Other'))
        legacy = [PacketReader(p[2:]).utf() for p in owner.received if (p[0], p[1]) == Outgoing.LEGACY]
        self.assertIn(f'\x08\x15\x01{other_id}', legacy)
```

- A moderator sets `Other` as synchronizer.
- The room's `sync_player` is Other, and the owner received the legacy packet `\x08\x15\x01<Other id>`.

### Lines 148–151 — test_sync: asking

```python
        owner.received.clear()
        await self.command(owner, 'sy?')
        self.assertEqual((await owner.wait_for(Outgoing.MESSAGE)).utf(), '<BL>Current synchronizer:</BL>')
        self.assertIn('Other', (await owner.wait_for(Outgoing.MESSAGE)).utf())
```

- `/sy?` replies with two messages: the translated `<BL>Current synchronizer:</BL>` and a line with Other's name.

### Lines 153–162 — test_profile_carries_the_staff_role_for_the_name_colour

```python
    async def test_profile_carries_the_staff_role_for_the_name_colour(self):
        self.accounts.create('Offline', '', client_hash(PASSWORD))
        self.accounts.set_roles('Offline', [Role.FUNCORP, Role.MAPCREW])
        viewer = await self.connect('Viewer')
        await self.connect('Admin', roles=[Role.MODERATOR, Role.ADMIN])
        for name, role in (('Admin', Role.ADMIN), ('Offline', Role.MAPCREW), ('Viewer', 0)):
            await self.command(viewer, f'profil {name}')
            profile = await viewer.wait_for(Outgoing.PROFILE)
            profile.utf(), profile.int(), profile.int()
            self.assertEqual(profile.byte(), role, name)
```

- `Offline` has roles FunCorp and Mapcrew but is not online; `Admin` has Moderator and Admin.
- `/profil <name>` sends `PROFILE`: full name, an int, creation time, then a **role byte** the client uses to colour the name.
- The byte is the first match in the order Admin, Moderator, Mapcrew, FunCorp: Admin → 10, Offline → 11 (Mapcrew), Viewer → 0. Offline accounts are read from the database.

### Lines 164–169 — test_commands_confirm_in_chat: setup

```python
    async def test_commands_confirm_in_chat(self):
        modo = await self.connect('Modo', room='mine', roles=[Role.MODERATOR])
        other = await self.connect('Other', room='mine')

        async def last_translated(client):
            return (await client.wait_for(Outgoing.MESSAGE)).utf()
```

- A moderator and another player in room `mine`. `last_translated` is a small local helper that waits for the next message.

### Lines 171–178 — test_commands_confirm_in_chat: map commands

```python
        await self.command(modo, 'np @7')
        self.assertIn('@7', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'npp @9')
        self.assertEqual(
            await last_translated(other), '<BL>' + translate('en', 'ProchaineCarteAvecInfo', '@9') + '</BL>'
        )
        await self.command(modo, 'npp')
        self.assertEqual(await last_translated(other), '<BL>' + translate('en', 'ProchaineCarteAleatoire') + '</BL>')
```

- `/np @7` confirms to the moderator with a message containing `@7`.
- `/npp @9` tells **the whole room** the translated "next map" text with `@9`; `/npp` alone tells it the next map is random.

### Lines 179–186 — test_commands_confirm_in_chat: shaman

```python
        await self.command(modo, 'ch other')
        self.assertEqual(
            await last_translated(other), '<BL>' + translate('en', 'ProchaineChamane', 'Other#1234') + '</BL>'
        )
        await self.command(modo, 'ch other')
        self.assertEqual(
            await last_translated(other), '<BL>' + translate('en', 'PasProchaineChamane', 'Other#1234') + '</BL>'
        )
```

- `/ch other` announces Other as next shaman; the same command again cancels it (`PasProchaineChamane`).

### Lines 187–193 — test_commands_confirm_in_chat: snow and password

```python
        modo.received.clear()
        await self.command(modo, 'neige')
        self.assertIn('Snow', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'pw cheese')
        self.assertIn('password set', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'pw')
        self.assertIn('password removed', (await modo.wait_for(Outgoing.MESSAGE)).utf())
```

- `/neige` confirms "Snow for 1 minute."; `/pw cheese` and `/pw` confirm set and removed (a moderator may set passwords on any non-official room).

### Lines 194–196 — test_commands_confirm_in_chat: vote message

```python
        await self.command(other, 'ban modo')
        await other.settle()
        self.assertIn('<J>Vote to ban <V>Modo#0010</V>: 1/8.', self.messages(other))
```

- When `Other` votes to ban the moderator, he sees `<J>Vote to ban <V>Modo#0010</V>: 1/8.` (`#0010` is the moderator tag).

### Lines 198–207 — test_funcorp_needs_the_role_and_the_mode

```python
    async def test_funcorp_needs_the_role_and_the_mode(self):
        player = await self.connect('Mouse', room='fun')
        await self.command(player, 'funcorp')
        self.assertFalse(self.room_of('Mouse').funcorp.active)
        fc = await self.connect('Fc', room='fun', roles=[Role.FUNCORP])
        await self.command(fc, 'changesize mouse 2')
        self.assertIn('<R>Turn on the FunCorp mode first with /funcorp.', self.messages(fc))
        await self.command(fc, 'funcorp')
        self.assertTrue(self.room_of('Fc').funcorp.active)
        self.assertIn('<BL>' + translate('en', 'FunCorpActiveAvecMembres', 'Fc#1234') + '</BL>', self.messages(player))
```

- A player without the role cannot turn on FunCorp mode.
- A FunCorp member's `/changesize` before the mode is on answers "Turn on the FunCorp mode first".
- `/funcorp` turns it on and the room is told who the organizers are (`Fc#1234`).

### Lines 209–215 — test_funcorp_effects: setup

```python
    async def test_funcorp_effects(self):
        fc = await self.connect('Fc', room='fun', roles=[Role.FUNCORP])
        mouse = await self.connect('Mouse', room='fun')
        await self.command(fc, 'funcorp')
        room = self.room_of('Fc')
        mouse_id = self.world.find_player('Mouse').id
        fc_id = self.world.find_player('Fc').id
```

- FunCorp member and `Mouse` in room `fun`, mode on; remembers both player ids.

### Lines 217–220 — test_funcorp_effects: size

```python
        await self.command(fc, 'changesize mouse 2.5')
        size = await mouse.wait_for(Outgoing.PLAYER_SIZE)
        self.assertEqual((size.int(), size.short()), (mouse_id, 250))
        self.assertIn('<J>Size of <V>Mouse#1234</V> set to <BL>2.5</BL>.', self.messages(fc))
```

- `/changesize mouse 2.5` broadcasts `PLAYER_SIZE (Mouse id, 250)` (size × 100) and confirms with `2.5`.

### Lines 222–224 — test_funcorp_effects: name colour

```python
        await self.command(fc, 'colornick * ff0000')
        colors = {(c.int(), c.int()) for c in [await mouse.wait_for(Outgoing.NAME_COLOR) for _ in range(2)]}
        self.assertEqual(colors, {(mouse_id, 0xFF0000), (fc_id, 0xFF0000)})
```

- `/colornick * ff0000` (`*` = everyone in the room) sends two `NAME_COLOR` packets, one per player, colour 0xFF0000.

### Lines 226–227 — test_funcorp_effects: fur colour

```python
        await self.command(fc, 'colormouse mouse 00ff00')
        self.assertEqual(room.funcorp.get(self.world.find_player('Mouse')).fur_color, 0x00FF00)
```

- `/colormouse mouse 00ff00` stores the fur colour in the room's FunCorp effects.

### Lines 229–232 — test_funcorp_effects: nickname

```python
        await self.command(fc, 'changenick mouse Cheese')
        self.assertEqual(self.world.find_player('Mouse').display_name, 'Cheese')
        await mouse.send(Incoming.CHAT, utf('hi'))
        self.assertEqual((await fc.wait_for(Outgoing.CHAT_MESSAGE)).utf(), 'Cheese')
```

- `/changenick mouse Cheese` changes `display_name`; Mouse's next chat message reaches the FunCorp member with the name `Cheese`.

### Lines 234–238 — test_funcorp_effects: linked mice

```python
        await self.command(fc, 'linkmice fc mouse')
        link = await mouse.wait_for(Outgoing.LINK_MICE)
        while not link.bool():
            link = await mouse.wait_for(Outgoing.LINK_MICE)
        self.assertEqual({link.int(), link.int()}, {mouse_id, fc_id})
```

- `/linkmice fc mouse` first sends "unlink" packets (`LINK_MICE` with `False`), then a link packet with `True` and both ids. The loop skips the unlink packets.

### Lines 240–243 — test_funcorp_effects: powers

```python
        await self.command(fc, 'meep mouse')
        self.assertTrue((await mouse.wait_for(Outgoing.MEEP)).bool())
        await self.command(fc, 'transformation mouse')
        self.assertTrue((await mouse.wait_for(Outgoing.TRANSFORMATIONS)).bool())
```

- `/meep mouse` and `/transformation mouse` send Mouse `MEEP True` and `TRANSFORMATIONS True`.

### Lines 245–249 — test_funcorp_effects: turning it off resets everything

```python
        await self.command(fc, 'funcorp')
        self.assertFalse(room.funcorp.active)
        self.assertFalse(room.funcorp.effects)
        self.assertEqual(self.world.find_player('Mouse').display_name, 'Mouse#1234')
        self.assertFalse((await mouse.wait_for(Outgoing.MEEP)).bool())
```

- The mode is off, no effects remain, the nickname is back to `Mouse#1234`, and Mouse is told the meep power is gone.

### Lines 251–259 — test_meep_and_transform_only_when_given: refused

```python
    async def test_meep_and_transform_only_when_given(self):
        fc = await self.connect('Fc', room='solo', roles=[Role.FUNCORP])
        watcher = await self.connect('Watcher', room='solo')
        await self.command(fc, 'funcorp')
        fc_id = self.world.find_player('Fc').id
        await fc.send(Incoming.MEEP, b'\x0a\x14')
        await fc.send(Incoming.TRANSFORM, b'\x00\x05')
        await watcher.settle()
        self.assertFalse([p for p in watcher.received if (p[0], p[1]) in (Outgoing.MEEP_EXPLOSION, Outgoing.TRANSFORM)])
```

- FunCorp member alone in `solo` (so alive and not shaman), plus a watcher; mode on.
- Without the powers, a `MEEP` (varints 10, 20) and a `TRANSFORM` (short 5) do nothing visible to the watcher.

### Lines 260–267 — test_meep_and_transform_only_when_given: given

```python
        await self.command(fc, 'meep fc')
        await self.command(fc, 'transformation fc')
        await fc.send(Incoming.MEEP, b'\x0a\x14')
        explosion = await watcher.wait_for(Outgoing.MEEP_EXPLOSION)
        self.assertEqual((explosion.int(), explosion.short(), explosion.short(), explosion.int()), (fc_id, 10, 20, 5))
        await fc.send(Incoming.TRANSFORM, b'\x00\x05')
        transform = await watcher.wait_for(Outgoing.TRANSFORM)
        self.assertEqual((transform.int(), transform.short()), (fc_id, 5))
```

- After giving himself both powers, the meep makes the room receive `MEEP_EXPLOSION (id, 10, 20, power 5)` (10 for a shaman) and the transform `TRANSFORM (id, 5)`.

### Lines 269–275 — test_admin_commands_need_admin

```python
    async def test_admin_commands_need_admin(self):
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        await self.command(modo, 'givecheese modo 50')
        await self.command(modo, 'setrole modo admin')
        await self.command(modo, 'shutdown 1s')
        self.assertEqual(self.accounts.get('Modo').roles, [Role.MODERATOR])
        self.assertIsNone(self.world.shutdown_task)
```

- A moderator tries `/givecheese`, `/setrole modo admin` and `/shutdown`: roles unchanged, no shutdown task.

### Lines 277–288 — test_ping_measures_the_round_trip

```python
    async def test_ping_measures_the_round_trip(self):
        mouse = await self.connect('Mouse', room='pinged')
        await self.command(mouse, 'ping')
        request = await mouse.wait_for(Outgoing.PING)
        sequence = request.byte()
        self.assertTrue(request.bool())
        await mouse.send(Incoming.PING_ECHO, bytes([(sequence + 1) % 128]))
        await mouse.send(Incoming.PING_ECHO, bytes([sequence]))
        await mouse.settle()
        replies = [m for m in self.messages(mouse) if m.startswith('<BL>Ping : <V>')]
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0].endswith('</V> ms'))
```

- `/ping` sends `PING (sequence byte, True)`.
- An echo with the wrong sequence is ignored; the right one produces exactly one `<BL>Ping : <V>N</V> ms` message.

### Lines 290–302 — test_set_round_time_and_respawn

```python
    async def test_set_round_time_and_respawn(self):
        admin = await self.connect('Admin', room='timed', roles=[Role.ADMIN])
        await self.connect('Other', room='timed')
        admin.received.clear()
        await self.command(admin, 'setroundtime 30')
        self.assertEqual((await admin.wait_for(Outgoing.ROUND_TIME)).short(), 30)
        self.assertAlmostEqual(self.room_of('Admin').round_ends_at - time.monotonic(), 30, delta=1)
        other = self.world.find_player('Other')
        self.assertTrue(other.is_dead)
        await self.command(admin, 'respawn other')
        self.assertFalse(other.is_dead)
        joined = await admin.wait_for(Outgoing.PLAYER_JOINED)
        self.assertEqual(joined.utf(), 'Other#1234')
```

- `/setroundtime 30` broadcasts `ROUND_TIME 30` and moves the round end to about 30 s from now.
- `Other` joined mid-round so he is dead; `/respawn other` revives him and the room receives `PLAYER_JOINED` for `Other#1234`.

### Lines 304–312 — test_set_role_and_give_currency: roles

```python
    async def test_set_role_and_give_currency(self):
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        target = await self.connect('Target')
        self.accounts.create('Offline', '', client_hash(PASSWORD))
        await self.command(admin, 'setrole target funcorp mapcrew')
        self.assertEqual(self.accounts.get('Target').roles, [Role.MAPCREW, Role.FUNCORP])
        self.assertEqual(self.world.find_player('Target').roles, [Role.MAPCREW, Role.FUNCORP])
        await self.command(admin, 'setrole target wizard')
        self.assertIn('<R>Unknown role wizard.', self.messages(admin))
```

- `/setrole target funcorp mapcrew` stores the roles sorted by number (`[MAPCREW, FUNCORP]`) in the database and on the online player.
- An unknown role name answers `<R>Unknown role wizard.`.

### Lines 313–320 — test_set_role_and_give_currency: currency

```python
        await self.command(admin, 'givecheese target 40')
        popup = await target.wait_for(Outgoing.CURRENCY_RECEIVED)
        self.assertEqual((popup.byte(), popup.int()), (0, 40))
        self.assertEqual(self.accounts.get('Target').shop_cheese, 40)
        await self.command(admin, 'givefraises offline 7')
        await self.command(admin, 'givefraises offline -10')
        self.assertEqual(self.accounts.get('Offline').shop_fraise, 0)
        self.assertIn('<V>Offline</V> <J>now has <BL>7</BL> fraises.', self.messages(admin))
```

- `/givecheese target 40` pops up `CURRENCY_RECEIVED (0 = cheese, 40)` and saves 40 cheese.
- For an offline account the database is updated directly: +7 then −10 gives 0 (never negative, `MAX(0, ...)` in SQL); the admin saw "now has 7 fraises" after the first one.

### Lines 322–328 — test_shutdown_warns_and_stops: shutting down

```python
    async def test_shutdown_warns_and_stops(self):
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        await self.command(admin, 'shutdown 1s')
        self.assertEqual((await admin.wait_for(Outgoing.SERVER_SHUTDOWN)).int(), 1000)
        await asyncio.wait_for(self.world.stopped.wait(), 3)
        await asyncio.sleep(0.2)
        self.assertIsNone(self.world.find_player('Admin'))
```

- `/shutdown 1s` warns everyone with `SERVER_SHUTDOWN 1000` ms, then closes all connections and sets `world.stopped` within 3 s; the admin is no longer online.

### Lines 329–335 — test_shutdown_warns_and_stops: cancelling

```python
        self.world.stopped.clear()
        admin = await self.connect('Admin2', roles=[Role.ADMIN])
        await self.command(admin, 'shutdown 5')
        task = self.world.shutdown_task
        await self.command(admin, 'shutdown off')
        self.assertTrue(task.cancelled())
        self.assertIn('<J>Shutdown cancelled.', self.messages(admin))
```

- Resets the event, logs in another admin, schedules `/shutdown 5` (5 minutes) and cancels it with `/shutdown off`: the task is cancelled and the admin is told so.

### Lines 337–349 — test_tab_completes_only_allowed_commands: matches

```python
    async def test_tab_completes_only_allowed_commands(self):
        player = await self.connect('Mouse')
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        await player.send(Incoming.COMPLETE_COMMAND, utf('/frie'))
        self.assertEqual((await player.wait_for(Outgoing.COMPLETED_COMMAND)).utf(), 'friend')
        await player.send(Incoming.COMPLETE_COMMAND, utf('/casi'))
        await player.settle()
        self.assertFalse([p for p in player.received if (p[0], p[1]) == Outgoing.COMPLETED_COMMAND])
        await modo.send(Incoming.COMPLETE_COMMAND, utf('/casi'))
        self.assertEqual((await modo.wait_for(Outgoing.COMPLETED_COMMAND)).utf(), 'casier')
        await modo.send(Incoming.COMPLETE_COMMAND, utf('/ban'))
        await modo.settle()
        self.assertIn('<BL>/ban  /bandef', self.messages(modo))
```

- `COMPLETE_COMMAND '/frie'` has one match, `friend` (a client-side command), returned in `COMPLETED_COMMAND`.
- `/casi` gives nothing to a player (`/casier` is for moderation) but completes to `casier` for a moderator.
- `/ban` has several matches for a moderator, so they are listed in a message: `<BL>/ban  /bandef`.

### Lines 350–355 — test_tab_completes_only_allowed_commands: everything

```python
        player.received.clear()
        await player.send(Incoming.COMPLETE_COMMAND, utf('/'))
        await player.settle()
        listed = self.messages(player)[-1]
        self.assertIn('/profil', listed)
        self.assertNotIn('/kick', listed)
```

- Completing `/` lists every allowed command: it includes `/profil` but not `/kick`.

### Lines 357–360 — test_game_mode_rooms

```python
    async def test_game_mode_rooms(self):
        player = await self.connect('Mouse')
        await self.command(player, 'racing')
        self.assertEqual(self.room_of('Mouse').name, 'en-racing1')
```

- `/racing` moves the player to `racing1` of his community: `en-racing1`.

### Lines 362–363 — legacy helper

```python
    def legacy(self, client: Client):
        return [PacketReader(p[2:]).utf() for p in client.received if (p[0], p[1]) == Outgoing.LEGACY]
```

- Texts of every legacy `(1, 1)` packet received.

### Lines 365–370 — test_ban_kicks_blocks_login_and_unban: the ban

```python
    async def test_ban_kicks_blocks_login_and_unban(self):
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        target = await self.connect('Target')
        await self.command(modo, 'ban target 2 spam')
        self.assertIn('\x1a\x11\x01' + str(2 * 3600 * 1000) + '\x01spam', self.legacy(target))
        self.assertIsNone(self.world.find_player('Target'))
```

- `/ban target 2 spam` (2 hours): the target receives legacy `(26, 17)` with `7200000` ms and the reason, then is disconnected.

### Lines 371–375 — test_ban_kicks_blocks_login_and_unban: login refused

```python
        async with Client(self.port) as again:
            await again.send(Incoming.LOGIN, login_body('Target', PASSWORD))
            fields = (await again.wait_for(Outgoing.LEGACY)).utf().split('\x01')
            self.assertEqual((fields[0], fields[2]), ('\x1a\x12', 'spam'))
            self.assertGreater(int(fields[1]), 7000 * 1000)
```

- Logging in again gets legacy `(26, 18)` with the milliseconds left (more than 7000 s) and the reason.

### Lines 376–378 — test_ban_kicks_blocks_login_and_unban: unban

```python
        await self.command(modo, 'unban target')
        await self.connect('Target')
        self.assertIsNotNone(self.world.find_player('Target'))
```

- After `/unban target` the target can log in.

### Lines 380–381 — messages helper

```python
    def messages(self, client: Client):
        return [PacketReader(p[2:]).utf() for p in client.received if (p[0], p[1]) == Outgoing.MESSAGE]
```

- Texts of every `MESSAGE` packet received. Defined after the tests that use it, which is fine in a class.

### Lines 383–391 — test_ban_is_pink_for_the_room

```python
    async def test_ban_is_pink_for_the_room(self):
        modo = await self.connect('Modo', room='a', roles=[Role.MODERATOR])
        watcher = await self.connect('Watcher', room='b')
        await self.connect('Target', room='b')
        await self.command(modo, 'ban target 2 spam')
        await watcher.settle()
        pink = '<ROSE>Target was banned for 2 hour(s). Reason: spam</ROSE>'
        self.assertIn(pink, self.messages(watcher))
        self.assertIn(pink, self.messages(modo))
```

- The moderator is in room `a`, the target and a watcher in room `b`.
- Both the watcher (target's room) and the moderator get the pink (`<ROSE>`) ban notice.

### Lines 393–400 — test_casier_opens_the_sanction_window: history

```python
    async def test_casier_opens_the_sanction_window(self):
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        self.accounts.create('Target', '', client_hash(PASSWORD))
        await self.command(modo, 'mute target 3 insulting')
        await self.command(modo, 'unmute target')
        await self.command(modo, 'bandef target hack')
        modo.received.clear()
        await self.command(modo, 'casier target')
```

- `Target` is offline. The moderator mutes him 3 h, unmutes him, then bans him permanently (`/bandef`).

### Lines 401–407 — test_casier_opens_the_sanction_window: the window

```python
        window = await modo.wait_for(Outgoing.INFO_WINDOW)
        self.assertEqual((window.byte(), window.utf()), (0, 'casier'))
        html = window.rest()[3:].decode()
        self.assertIn('Sanction logs for <V>Target</V>', html)
        running, past = html.split('Currently running sanctions:')[1].split('<br><br>', 1)
        self.assertIn('BAN DEF</V></b> (offline) by <N>Modo#0010</N> : <BL>hack', running)
        self.assertIn('<G>- <b>MUTE 3h</b> (offline) by Modo#0010 : insulting<br>    Cancelled by Modo#0010', past)
```

- `INFO_WINDOW`: byte 0, key `casier`, then a 3-byte length and the HTML (`rest()[3:]` skips the length).
- The HTML title names the account. Running sanctions (the permanent ban, marked `(offline)`) come before a `<br><br>`; past ones (the cancelled mute, greyed `<G>`, with "Cancelled by") come after.

### Lines 409–415 — test_permanent_ban

```python
    async def test_permanent_ban(self):
        self.accounts.create('Target', '', client_hash(PASSWORD))
        modo = await self.connect('Modo', roles=[Role.MODERATOR])
        await self.command(modo, 'bandef target hack')
        async with Client(self.port) as again:
            await again.send(Incoming.LOGIN, login_body('Target', PASSWORD))
            self.assertEqual((await again.wait_for(Outgoing.LEGACY)).utf(), '\x1a\x12\x01hack')
```

- After `/bandef target hack`, the login answer is legacy `(26, 18)` with only the reason (no duration).

### Lines 417–427 — test_mute_blocks_chat_until_unmute: muting

```python
    async def test_mute_blocks_chat_until_unmute(self):
        modo = await self.connect('Modo', room='room', roles=[Role.MODERATOR])
        target = await self.connect('Target', room='room')
        await self.command(modo, 'mute target 1 flood')
        self.assertEqual(
            (await target.wait_for(Outgoing.MESSAGE)).utf(), '<ROSE>You can not talk for 1 hours. Reason: flood</ROSE>'
        )
        self.assertEqual(
            (await modo.wait_for(Outgoing.MESSAGE)).utf(),
            '<ROSE>Target can not speak for 1 hours. Reason: flood</ROSE>',
        )
```

- `/mute target 1 flood`: the target gets "You can not talk for 1 hours..." and the moderator (same room) gets "Target can not speak for 1 hours..." (translated texts, pink).

### Lines 428–432 — test_mute_blocks_chat_until_unmute: muted chat

```python
        modo.received.clear()
        target.received.clear()
        await target.send(Incoming.CHAT, utf('hello'))
        self.assertEqual((await target.wait_for(Outgoing.MESSAGE)).utf(), '<ROSE>You have been muted.</ROSE>')
        self.assertFalse([p for p in modo.received if (p[0], p[1]) in (Outgoing.CHAT_MESSAGE, Outgoing.MESSAGE)])
```

- The target's chat is refused with "You have been muted." and nothing reaches the moderator.

### Lines 433–436 — test_mute_blocks_chat_until_unmute: unmute

```python
        await self.command(modo, 'unmute target')
        await target.send(Incoming.CHAT, utf('hello'))
        await modo.wait_for(Outgoing.CHAT_MESSAGE)
        self.assertEqual([s.kind for s in self.accounts.sanctions('Target')], ['mute'])
```

- After `/unmute` the chat reaches the moderator. The sanction list has one mute (revoked, not deleted).

### Lines 438–448 — test_lookups_and_kick

```python
    async def test_lookups_and_kick(self):
        modo = await self.connect('Modo', room='here', roles=[Role.ARBITRE])
        await self.connect('Target', room='there')
        await self.command(modo, 'chercher target')
        self.assertIn('there', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'join target')
        self.assertEqual(self.room_of('Modo').name, 'en-there')
        await self.command(modo, 'lsroom')
        self.assertIn('Target', (await modo.wait_for(Outgoing.MESSAGE)).utf())
        await self.command(modo, 'kick target')
        self.assertIsNone(self.world.find_player('Target'))
```

- An **arbitre** (role 3, part of `MODERATION`) uses `/chercher target` (shows his room `en-there`), `/join target` (moves there), `/lsroom` (lists names in the room) and `/kick target` (disconnects him).

### Lines 450–456 — test_players_cant_use_staff_commands

```python
    async def test_players_cant_use_staff_commands(self):
        player = await self.connect('Mouse')
        await self.connect('Target')
        await self.command(player, 'kick target')
        await self.command(player, 'mute target 1 x')
        self.assertIsNotNone(self.world.find_player('Target'))
        self.assertIsNone(self.accounts.active_sanction('Target', 'mute'))
```

- A plain player's `/kick` and `/mute` do nothing: the target stays online and unmuted.

### Lines 459–460 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

A moderator bans a player for 2 hours (`test_ban_kicks_blocks_login_and_unban`):

```mermaid
sequenceDiagram
    participant Mo as Modo client
    participant S as server
    participant T as Target client
    Mo->>S: COMMAND "ban target 2 spam"
    Note over S: on_command -> can_use (MODERATOR) -> ban_command -> parse_sanction
    Note over S: accounts.add_sanction('Target', 'ban', 2, 'spam', 'Modo#0010')
    S->>Mo: MESSAGE <ROSE>Target was banned for 2 hour(s)...
    S->>T: LEGACY "\x1a\x11\x017200000\x01spam"
    S--xT: connection closed
    T->>S: (new connection) LOGIN Target
    Note over S: password ok -> active_sanction('ban') found
    S->>T: LEGACY "\x1a\x12\x01<ms left>\x01spam" and close
```

## Gotchas

- **Forbidden commands are silent.** Many tests assert the *absence* of an effect after `settle()`; if a command fails
  for another reason (typo, wrong arguments) those tests still pass.
- **Translated texts need tfm-assets.** Expected messages such as "You can not talk for 1 hours" come from the language
  files in the `tfm-assets` checkout (`TFM_ASSETS`). Without them `translate` returns the key and these tests fail.
- `/ban` means two things: a sanction for moderators/arbitres, a room vote for everyone else (1 vote in your own
  `*strm_` room, 8 elsewhere). Room bans last 1 hour and only block that room.
- Roles are loaded at login; `/setrole` updates the live player too, but the client only shows the change after a new login.
- `/shutdown` takes minutes by default and seconds with an `s` suffix; `off` cancels.
- A mouse joining a running round is dead until the next round, which matters for `/respawn` and for FunCorp respawns.
- The staff tag (`#0010` for moderators) replaces the account's own tag in names shown to others.
