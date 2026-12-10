# tests/test_gift_codes.py

## What this file does

Tests for single-use **gift codes**: codes an admin generates (in game with `/gencode` or with `tools/gen_codes.py`)
and a player redeems once to get a reward pack — today only the "Japan Expo" pack (a headband and a fan). The file has
two classes: store-level unit tests for `server/shop/gift_codes.py` and the tool, and end-to-end tests with a real
server and fake clients that check the shop hides and refuses the code-only items, that admins can generate codes,
that players can redeem a code exactly once, and that guests and non-admins are refused.

## Where it fits

- Tests: `server/shop/gift_codes.py` (`GiftCodes`, `normalize`, `show`), `server/shop/catalog.py` (`CODE_REWARDS`,
  `CODE_ONLY_CLOTHING`, `HIDDEN_UNLESS_OWNED`, `sold_clothing`, `clothing_id`), `tools/gen_codes.py` (`main`),
  `server/commands/admin.py` (`/gencode`), `server/commands/player.py` (`/codecadeau`, `showcase_item`),
  `server/shop/handlers.py` (`send_shop`, `on_buy_clothing`, `write_clothing_catalog`).
- Setup and helpers: `server/app.py` (`start`), `server/game/world.py` (`World`, which owns `world.gift_codes`),
  `tests/support.py`.

```mermaid
flowchart LR
    A[admin client] -->|COMMAND gencode 2| ADM[commands/admin.py]
    ADM --> GC[shop/gift_codes.py]
    TOOL[tools/gen_codes.py] --> GC
    M[player client] -->|COMMAND codecadeau CODE| PL[commands/player.py]
    PL --> GC
    PL -->|clothing + SHOWCASE_ITEM| ROOM[room broadcast]
    GC --> DB[(gift_codes table)]
```

## Key ideas

| Term | Meaning |
|---|---|
| Gift code | 12 characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (no `I`, `O`, `0`, `1`), generated with `secrets` (cryptographically random). Shown in groups of 4: `ABCD-EFGH-JKLM`. |
| `normalize` | Upper-cases and drops everything that is not a letter or digit, so `abcd_efgh-jklm` matches `ABCDEFGHJKLM`. |
| Reward pack | `CODE_REWARDS['japan_expo'] = (headband, fan)` = clothing ids `clothing_id(1, 16)` and `clothing_id(3, 32)`. |
| Clothing id | `category * 100 + index` (or `category * 10000 + index + 10000` for index > 99). `(1, 16)` = 116, `(3, 32)` = 332. |
| `HIDDEN_UNLESS_OWNED` | Visibility flag in the shop catalog packet: the client hides the item unless the player owns it. |
| `/code` vs `codecadeau` | The player types `/code` in the game; the server registers the command as `codecadeau` (French for "gift code"). `code` is listed in `CLIENT_COMMANDS` (handled by the client); the tests send `codecadeau` directly. |
| Showcase | The `SHOWCASE_ITEM` packet makes the room show "X got item Y"; the second item is shown 2.5 s after the first (`loop.call_later`). |
| Unknown command | `on_command` silently ignores commands the player may not use, so a non-admin gets no answer at all. |

## Walkthrough

### Lines 1–3 — standard imports

```python
import contextlib
import io
import unittest
```

- `contextlib.redirect_stdout` + `io.StringIO`: capture what the tool prints.

### Lines 5–13 — server and tool imports

```python
from server.accounts.roles import Role
from server.accounts.store import Accounts
from server.app import start
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import CODE_ONLY_CLOTHING, CODE_REWARDS, HIDDEN_UNLESS_OWNED, Catalog, clothing_id
from server.shop.gift_codes import GiftCodes, normalize, show
from tools import gen_codes
```

- `Role` for the admin role; `Accounts`, `World`, `start` to run a server; `PacketReader` to read packets kept in `received`.
- Catalog names for the code-only items, `GiftCodes`/`normalize`/`show` from the store, `gen_codes` the CLI tool.

### Lines 15–16 — shared helpers

```python
import support
from support import Client, client_hash, utf
```

- `support` and the client helpers.

### Lines 18–20 — module constants

```python
CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
HEADBAND, FAN = clothing_id(1, 16), clothing_id(3, 32)
```

- The catalog (loaded once), a dummy password, and the two Japan Expo items: `HEADBAND` = 116, `FAN` = 332.

### Lines 23–24 — login_body

```python
def login_body(name: str, password: str = '') -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))
```

- Builds the login form. With a password it sends the client hash (registered login); with `''` it sends an empty hash, which means "log in as a guest".

### Lines 27–38 — shop_kinds: read visibility flags from SHOP_DATA

```python
def shop_kinds(shop: PacketReader) -> dict:
    shop.int(), shop.int(), shop.utf()
    for _ in range(shop.varint()):
        shop.varint(), shop.bool()
        for _ in range(max(0, shop.varint())):
            shop.varint()
    kinds = {}
    for _ in range(shop.int()):
        category, index, _, _, kind = shop.short(), shop.short(), shop.byte(), shop.bool(), shop.byte()
        shop.int(), shop.int(), shop.bool()
        kinds[clothing_id(category, index)] = kind
    return kinds
```

- Line 28: skips cheese (int), fraises (int) and the look string.
- Lines 29–32: skips the owned-clothing list: varint count, then per item varint id, a bool, a varint colour count (-1 = no colours) and that many varint colours. `max(0, ...)` turns -1 into 0.
- Lines 34–37: reads the clothing catalog: int count, then per item category (short), index (short), colour slots (byte), a bool, the **visibility kind** (byte), cheese and fraise prices (ints) and a bool.
- Returns `{clothing id: kind}`.

### Lines 41–43 — GiftCodeStoreTest.setUp

```python
class GiftCodeStoreTest(unittest.TestCase):
    def setUp(self):
        self.codes = GiftCodes(support.temp_db_path(self))
```

- A `GiftCodes` store on a fresh temporary database (it creates the `gift_codes` table).

### Lines 45–51 — test_japan_expo_items_are_code_only

```python
    def test_japan_expo_items_are_code_only(self):
        self.assertEqual(set(CODE_REWARDS['japan_expo']), {HEADBAND, FAN})
        self.assertEqual(CODE_ONLY_CLOTHING, {HEADBAND, FAN})
        self.assertIn(HEADBAND, CATALOG.clothing)
        self.assertIsNone(CATALOG.sold_clothing(HEADBAND))
        self.assertIsNone(CATALOG.sold_clothing(FAN))
        self.assertIsNotNone(CATALOG.sold_clothing(clothing_id(1, 17)))
```

- The Japan Expo reward is exactly the headband and the fan, and those are the only code-only items.
- The headband exists in the catalog (so it can be drawn and owned) ...
- ... but `sold_clothing` returns `None` for both: they cannot be bought.
- A neighbour item `(1, 17)` is still sold normally.

### Lines 53–64 — test_generate_and_redeem_once

```python
    def test_generate_and_redeem_once(self):
        codes = self.codes.generate('japan_expo', 5, 'Admin')
        self.assertEqual(len(set(codes)), 5)
        self.assertEqual(len(self.codes.unused()), 5)
        typed = show(codes[0]).lower().replace('-', '_')
        self.assertEqual(normalize(typed), codes[0])
        self.assertEqual(self.codes.get(typed).reward, 'japan_expo')
        self.assertTrue(self.codes.redeem(typed, 'Mouse'))
        self.assertFalse(self.codes.redeem(codes[0], 'Other'))
        self.assertEqual(self.codes.get(codes[0]).redeemed_by, 'Mouse')
        self.assertEqual(len(self.codes.unused('japan_expo')), 4)
        self.assertIsNone(self.codes.get('NOPE'))
```

- Generates 5 codes for `japan_expo` by `Admin`: all distinct and all unused.
- Line 57: simulates a player typing the code in lower case with `_` instead of `-`. `normalize` turns it back into the stored code.
- `get(typed)` finds the code and its reward.
- The first `redeem` succeeds; a second `redeem` of the same code by `Other` fails (the SQL only updates rows with `redeemed_by IS NULL`, so redeeming is atomic).
- The code remembers who redeemed it; 4 unused codes remain; an unknown code returns `None`.

### Lines 66–70 — test_bad_requests

```python
    def test_bad_requests(self):
        with self.assertRaises(ValueError):
            self.codes.generate('unknown', 1, 'Admin')
        with self.assertRaises(ValueError):
            self.codes.generate('japan_expo', 0, 'Admin')
```

- An unknown reward name and a count of 0 both raise `ValueError` (counts must be 1 to 100).

### Lines 72–77 — test_tool

```python
    def test_tool(self):
        path = support.temp_db_path(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            gen_codes.main(['3', '--db', path])
        self.assertEqual(len(out.getvalue().split()), 3)
        self.assertEqual(len(GiftCodes(path).unused('japan_expo')), 3)
```

- Runs `tools/gen_codes.py 3 --db <temp>` in-process, capturing stdout.
- It prints 3 codes (one per line) and the database now has 3 unused `japan_expo` codes.

### Lines 80–86 — GiftCodeCommandTest.asyncSetUp

```python
class GiftCodeCommandTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- A fresh world and server on a random port, like the other end-to-end tests.

### Lines 88–94 — GiftCodeCommandTest.asyncTearDown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Closes clients, the listener and the room round tasks.

### Lines 96–106 — connect: registered or guest login

```python
    async def connect(self, name: str, roles=(), guest=False) -> Client:
        if not guest:
            if not self.accounts.get(name):
                self.accounts.create(name, '', client_hash(PASSWORD))
            self.accounts.set_roles(name, list(roles))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, login_body(name, '' if guest else PASSWORD))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client
```

- For a registered player: creates the account if needed and sets its roles **before** logging in (roles are read at login).
- For a guest: no account; the empty hash makes the server pick the guest name `*Guest`.
- Waits for `JOINED_ROOM` and lets the login burst arrive.

### Lines 108–112 — command: send a chat command and collect the replies

```python
    async def command(self, client: Client, text: str) -> list:
        start_at = len(client.received)
        await client.send(Incoming.COMMAND, utf(text))
        await client.settle()
        return [PacketReader(p[2:]).utf() for p in client.received[start_at:] if (p[0], p[1]) == Outgoing.MESSAGE]
```

- Remembers how many packets were already received, sends `COMMAND` with the text (no leading `/`), waits, and returns the text of every new `MESSAGE` packet.

### Lines 114–122 — test_shop_hides_and_refuses_japan_expo_items: the catalog

```python
    async def test_shop_hides_and_refuses_japan_expo_items(self):
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.accounts.save_inventory('Mouse', 50000, 5000, {})
        client = await self.connect('Mouse')
        await client.send(Incoming.OPEN_SHOP)
        kinds = shop_kinds(await client.wait_for(Outgoing.SHOP_DATA))
        self.assertEqual(kinds[HEADBAND], HIDDEN_UNLESS_OWNED)
        self.assertEqual(kinds[FAN], HIDDEN_UNLESS_OWNED)
        self.assertEqual(kinds[clothing_id(1, 17)], 0)
```

- Creates `Mouse` and gives it 50 000 cheese and 5 000 fraises.
- Opens the shop: the headband and fan have kind `HIDDEN_UNLESS_OWNED`; a normal item has kind 0.

### Lines 123–130 — test_shop_hides_and_refuses_japan_expo_items: buying

```python
        for item_id in (HEADBAND, FAN):
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x00')
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x01')
        await client.settle()
        self.assertFalse([p for p in client.received if (p[0], p[1]) == Outgoing.SHOP_ITEM_OWNED])
        inventory = self.world.find_player('Mouse').inventory
        self.assertNotIn(HEADBAND, inventory.clothing)
        self.assertEqual((inventory.cheese, inventory.strawberries), (50000, 5000))
```

- Tries to buy each item with cheese (`\x00`) and with fraises (`\x01`).
- No `SHOP_ITEM_OWNED` packet arrives, the headband is not in the wardrobe, and the wallet is unchanged. `on_buy_clothing` uses `sold_clothing`, which refuses code-only items.

### Lines 132–137 — test_admin_generates_and_player_redeems: /gencode

```python
    async def test_admin_generates_and_player_redeems(self):
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        lines = await self.command(admin, 'gencode 2')
        self.assertIn('2 japan_expo code(s)', lines[0])
        codes = [line.replace('<V>', '') for line in lines[1:]]
        self.assertEqual(len(codes), 2)
```

- An admin sends `gencode 2`. The first reply says `2 japan_expo code(s)`; each following reply is `<V>CODE` in the shown (dashed) form.
- Line 136 strips the `<V>` colour tag to keep the codes.

### Lines 139–143 — test_admin_generates_and_player_redeems: redeeming

```python
        mouse = await self.connect('Mouse')
        self.assertEqual(await self.command(mouse, 'codecadeau WRONG_CODE'), ['<R>Invalid code.'])
        typed = codes[0].replace('-', '_')
        self.assertIn('Code accepted', (await self.command(mouse, f'codecadeau {typed}'))[0])
        self.assertTrue({HEADBAND, FAN} <= self.world.find_player('Mouse').inventory.clothing.keys())
```

- A wrong code answers exactly `<R>Invalid code.`.
- The first code typed with underscores is accepted, and both items are now in Mouse's wardrobe.

### Lines 144–148 — test_admin_generates_and_player_redeems: showcase and saving

```python
        mouse_id = self.world.find_player('Mouse').id
        for item_id in (HEADBAND, FAN):
            shown = await mouse.wait_for(Outgoing.SHOWCASE_ITEM)
            self.assertEqual((shown.int(), shown.byte(), shown.int()), (mouse_id, 0, item_id))
        self.assertTrue({HEADBAND, FAN} <= dict(self.accounts.get('Mouse').items['clothing']).keys())
```

- Mouse's room receives two `SHOWCASE_ITEM` packets `(player id, 0 = clothing, item id)`, headband first, fan 2.5 s later (within `wait_for`'s 5 s timeout).
- The saved account's `items['clothing']` contains both: the redemption was written to the database (`player.save_inventory()`). `dict(...)` is needed because the inventory stores clothing as a JSON list of `[id, colours]` pairs (`Inventory.to_dict` in `server/shop/inventory.py`).

### Lines 149–150 — test_admin_generates_and_player_redeems: nothing left to give

```python
        self.assertIn('already', (await self.command(mouse, f'codecadeau {codes[1]}'))[0])
        self.assertIsNone(self.world.gift_codes.get(codes[1]).redeemed_by)
```

- Redeeming the second code when Mouse already owns every item answers "already ..." and does **not** use up the code.

### Lines 152–157 — test_admin_generates_and_player_redeems: another player

```python
        other = await self.connect('Other')
        self.assertIn('already been used', (await self.command(other, f'codecadeau {codes[0]}'))[0])
        self.assertIn('Code accepted', (await self.command(other, f'codecadeau {codes[1]}'))[0])
        other_id = self.world.find_player('Other').id
        seen = await mouse.wait_for(Outgoing.SHOWCASE_ITEM)
        self.assertEqual((seen.int(), seen.byte(), seen.int()), (other_id, 0, HEADBAND))
```

- `Other` cannot use the first code ("already been used") but can use the second.
- Mouse, in the same room, sees Other's showcase for the headband.

### Lines 159–163 — test_admin_generates_and_player_redeems: wearing it

```python
        await mouse.send(Incoming.OPEN_SHOP)
        await mouse.wait_for(Outgoing.SHOP_DATA)
        await mouse.send(Incoming.EQUIP_CLOTHING, HEADBAND.to_bytes(4, 'big'))
        await mouse.wait_for(Outgoing.SHOP_LOOK)
        self.assertEqual(self.world.find_player('Mouse').inventory.worn[1], 16)
```

- Mouse opens the shop and equips the headband; after `SHOP_LOOK` the worn slot 1 (eyes category) holds index 16.

### Lines 165–168 — test_guests_and_non_admins: non-admin

```python
    async def test_guests_and_non_admins(self):
        mouse = await self.connect('Mouse')
        self.assertEqual(await self.command(mouse, 'gencode 1'), [])
        self.assertEqual(self.world.gift_codes.unused(), [])
```

- A normal player's `gencode 1` gets no reply and creates no code.

### Lines 169–172 — test_guests_and_non_admins: guest

```python
        code = self.world.gift_codes.generate('japan_expo', 1, 'test')[0]
        guest = await self.connect('Guest', guest=True)
        self.assertIn('account', (await self.command(guest, f'codecadeau {code}'))[0])
        self.assertIsNone(self.world.gift_codes.get(code).redeemed_by)
```

- A code generated directly in the store is refused for a guest ("Create an **account** to use a code.") and stays unused.

### Lines 173–175 — test_guests_and_non_admins: bad /gencode arguments

```python
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        self.assertIn('/gencode', (await self.command(admin, 'gencode 500'))[0])
        self.assertIn('/gencode', (await self.command(admin, 'gencode 1 nothing'))[0])
```

- `gencode 500` (over 100) and `gencode 1 nothing` (unknown reward) both answer the usage text, which contains `/gencode`.

### Lines 178–179 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

```mermaid
sequenceDiagram
    participant Ad as Admin client
    participant S as server
    participant M as Mouse client
    Ad->>S: COMMAND "gencode 2"
    S->>Ad: MESSAGE "<J>2 japan_expo code(s), single use, ..."
    S->>Ad: MESSAGE "<V>ABCD-EFGH-JKLM" (x2)
    M->>S: COMMAND "codecadeau ABCD_EFGH_JKLM"
    Note over S: get(normalize) -> unused -> redeem (UPDATE ... WHERE redeemed_by IS NULL)
    S->>M: MESSAGE "<J>Code accepted! ..."
    S->>M: SHOWCASE_ITEM (id, 0, 116)
    S-->>M: 2.5 s later SHOWCASE_ITEM (id, 0, 332)
```

## Gotchas

- A code is only marked used when at least one new item is given; owning everything already returns an error and keeps
  the code valid.
- Code-only items are in the catalog (so owned ones can be drawn and worn) but `sold_clothing` hides them from buying.
  Use `sold_clothing`, not `catalog.clothing`, whenever selling.
- The showcase of the second item is delayed 2.5 s with `call_later`; tests waiting for it depend on the 5 s default
  `wait_for` timeout.
- Non-admin use of `/gencode` is silent (no "unknown command" message).
- `generate` loops until it has `count` new codes, using `INSERT OR IGNORE` to skip the (unlikely) collisions.
