# tests/test_fashion.py

## What this file does

End-to-end tests for the **Fashion Squad** features (`server/fashion/`): staff with the Fashion Squad role can publish
ready-made **outfits** in the shop and schedule **sales** (percentage discounts in fraises) on clothing or shaman items.
A real server runs on a random port and fake clients log in with real accounts. The tests prove the menus are
staff-only, outfits and sales are validated (unknown items, bad dates, bad percentages), scheduled vs live states,
what the shop shows, the outfit price (20 % off the missing parts), buying an outfit, sale banners being broadcast and
removed, discounted purchases, the `+minutes` date shortcut, and the server time sent at login.

## Where it fits

- Tests: `server/fashion/handlers.py` (menu packets, outfit details, buying), `server/fashion/store.py` (`Fashion`,
  `parse_date`, `show_date`, `discounted`, `PAST/LIVE/SCHEDULED`), `server/shop/handlers.py` (`send_shop`, `promotion`,
  `send_promotions`, `on_buy_clothing`), `server/accounts/login.py` (`SERVER_TIME` at login).
- Setup and helpers: `server/app.py` (`start`), `server/game/world.py` (`World.fashion`), `server/shop/catalog.py`
  (`Catalog`, `split_clothing_id`), `server/accounts/roles.py` (`Role`), `tests/support.py`.

```mermaid
flowchart LR
    FS[Fashion Squad client] -->|ADD_FASHION_OUTFIT / ADD_FASHION_SALE| H[fashion/handlers.py]
    H --> ST[fashion/store.py: fashion_outfits, fashion_sales tables]
    H -->|SHOP_PROMOTION to everyone| B[buyer client]
    B -->|OPEN_SHOP / BUY_CLOTHING / OUTFIT_DETAILS / BUY_OUTFIT| SH[shop/handlers.py + fashion/handlers.py]
    SH --> ST
```

## Key ideas

| Term | Meaning |
|---|---|
| Fraises | Strawberries, the game's premium currency (`inventory.strawberries`). Cheese is the other currency. |
| Fashion Squad | Staff role `Role.FASHION_SQUAD` (15). `Role.ADMIN` (10) passes every role check. |
| Look string | `fur;item0,item1,...,item11`: the fur number, then the worn index for each of the 12 clothing categories (0 = nothing). Colours may follow as `_hex+hex`. Example: `1;0,5,0,...`. |
| Clothing id | `category * 100 + index` (or `category * 10000 + index + 10000` when index > 99). `split_clothing_id` reverses it. |
| Outfit | Name, background number (0–255), start time, look. Status is `SCHEDULED` (2) before it starts, `LIVE` (1) after. Only live outfits appear in the shop. |
| Sale | Clothing or shaman item id, start, end, percent 1–99. Status `SCHEDULED`, `LIVE` or `PAST` (0). Shaman items are typed with an `s` prefix: `s101`. |
| `discounted(price, percent)` | `price - int(price * percent / 100)`, the same rounding as the client's shop card. |
| Dates | `dd/mm/yyyy`, `dd/mm/yyyy hh:mm`, `yyyy-mm-dd`, or `+N` = N minutes from now; empty = now. Must fit in 32-bit seconds (before 2038). Parsed in the server's local time zone. |
| `varint` | Variable-length integer; the sales window uses varints, the outfits window fixed-size ints. |

## Walkthrough

### Lines 1–11 — imports

```python
import time
import unittest

from server.accounts.roles import Role
from server.accounts.store import Accounts
from server.app import start
from server.fashion.store import LIVE, PAST, SCHEDULED, discounted, show_date
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog, split_clothing_id
```

- `time` for timestamps; `Role` for staff roles; `Accounts`, `World`, `start` to run a server.
- From the fashion store: status constants, `discounted` and `show_date`.
- `PacketReader` to decode packets kept in `received`; `Catalog` and `split_clothing_id` to pick test items.

### Lines 13–14 — shared helpers

```python
import support
from support import Client, client_hash, utf
```

- `support`, `Client`, `client_hash`, `utf`.

### Lines 16–18 — module constants

```python
CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
DAY = 24 * 3600
```

- The shop catalog loaded once, a dummy password, and the number of seconds in a day.

### Lines 21–22 — login_body

```python
def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))
```

- A registered login form: name, unused byte `0x2e`, client hash, empty loader URL, empty room (the default room).

### Lines 25–34 — priced_clothing: pick test items

```python
def priced_clothing(count: int):
    """Clothing items sold for fraises, in distinct non-fur slots."""
    chosen, slots = [], set()
    for item_id, item in CATALOG.clothing.items():
        category, index = split_clothing_id(item_id)
        if item.fraise_price and category < 12 and category not in slots:
            chosen.append((item_id, category, index, item))
            slots.add(category)
        if len(chosen) == count:
            return chosen
```

- Walks the catalog and keeps items that cost fraises, are in a normal category (< 12, so no furs) and are each in a **different** category, until `count` are found.
- Returns tuples `(item_id, category, index, item)`. Distinct categories matter because one look can only wear one item per category.
- If the catalog had too few such items the function would return `None` (falls off the loop).

### Lines 37–41 — look_of: build a look string

```python
def look_of(items) -> str:
    worn = ['0'] * 12
    for _, category, index, _ in items:
        worn[category] = str(index)
    return '1;' + ','.join(worn)
```

- Starts with 12 zeros, puts each item's index in its category slot, and prefixes fur `1` (the default fur, so no fur is part of the outfit).

### Lines 44–51 — FashionTest.asyncSetUp

```python
class FashionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.fashion = self.world.fashion
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Fresh database and world; `self.fashion` is the world's `Fashion` store, used to check and seed data directly.
- Starts the server on a random port.

### Lines 53–59 — FashionTest.asyncTearDown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Closes clients and the listener, cancels round tasks.

### Lines 61–70 — connect: log in a registered player with roles

```python
    async def connect(self, name: str, roles=()) -> Client:
        if not self.accounts.get(name):
            self.accounts.create(name, '', client_hash(PASSWORD))
        self.accounts.set_roles(name, list(roles))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, login_body(name))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client
```

- Creates the account if needed, sets its roles (before login, since roles are loaded then), logs in, waits to be in a room and lets the login packets arrive.

### Lines 72–74 — send: send and wait

```python
    async def send(self, client: Client, code, body: bytes = b'') -> None:
        await client.send(code, body)
        await client.settle()
```

- Sends a packet and waits 150 ms for the effects.

### Lines 76–80 — packets / messages

```python
    def packets(self, client: Client, code):
        return [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code]

    def messages(self, client: Client):
        return [r.utf() for r in self.packets(client, Outgoing.MESSAGE)]
```

- `packets` returns readers for every received packet with the code (not consumed, unlike `wait_for`).
- `messages` returns the text of every `MESSAGE` packet.

### Lines 82–87 — read_outfits_window

```python
    def read_outfits_window(self, client: Client):
        window = self.packets(client, Outgoing.FASHION_OUTFITS)[-1]
        return [
            (window.int(), window.utf(), window.byte(), window.utf(), window.utf(), window.byte())
            for _ in range(window.int())
        ]
```

- Decodes the **last** `FASHION_OUTFITS` packet: int count, then per outfit `id (int), name, background (byte), shown start date, look, status (byte)`.

### Lines 89–94 — read_sales_window

```python
    def read_sales_window(self, client: Client):
        window = self.packets(client, Outgoing.FASHION_SALES)[-1]
        return [
            (window.varint(), window.utf(), window.utf(), window.utf(), window.varint(), window.varint())
            for _ in range(window.varint())
        ]
```

- Decodes the last `FASHION_SALES` packet: varint count, then per sale `id, label, start date, end date, percent, status` (numbers as varints).

### Lines 96–105 — shop_outfits: the outfits tab of SHOP_DATA

```python
    def shop_outfits(self, client: Client):
        shop = self.packets(client, Outgoing.SHOP_DATA)[-1]
        shop.int(), shop.int(), shop.utf()
        for _ in range(shop.varint()):
            shop.varint(), shop.bool()
            for _ in range(max(shop.varint(), 0)):
                shop.varint()
        for _ in range(shop.int()):
            shop.take(2 + 2 + 1 + 1 + 1 + 4 + 4 + 1)
        return [(shop.short(), shop.utf(), shop.byte()) for _ in range(shop.byte())]
```

- Line 98: skips cheese, fraises and the look.
- Lines 99–102: skips owned clothing (varint count; per item varint id, bool, varint colour count, colours).
- Lines 103–104: skips the clothing catalog: int count, each entry 16 bytes (2 + 2 + 1 + 1 + 1 + 4 + 4 + 1: category, index, colour slots, bool, visibility, cheese price, fraise price, bool).
- Line 105: reads the outfits: byte count, then `(id as short, look, background byte)`.

### Lines 107–113 — test_menu_is_for_the_fashion_squad: a normal player

```python
    async def test_menu_is_for_the_fashion_squad(self):
        mouse = await self.connect('Mouse')
        await self.send(mouse, Incoming.FASHION_OUTFITS)
        await self.send(mouse, Incoming.FASHION_SALES)
        await self.send(mouse, Incoming.ADD_FASHION_SALE, utf('1') + utf('') + utf('01/01/2030') + b'\x0a')
        self.assertFalse(self.packets(mouse, Outgoing.FASHION_OUTFITS) + self.packets(mouse, Outgoing.FASHION_SALES))
        self.assertFalse(self.fashion.sales())
```

- A player without roles asks for both windows and tries to add a sale.
- Nothing comes back and no sale is stored: handlers return early when `is_fashion_squad` is false.

### Lines 114–119 — test_menu_is_for_the_fashion_squad: staff

```python
        for role in (Role.FASHION_SQUAD, Role.ADMIN):
            staff = await self.connect(f'Staff{role}', roles=[role])
            await self.send(staff, Incoming.FASHION_OUTFITS)
            await self.send(staff, Incoming.FASHION_SALES)
            self.assertEqual(self.read_outfits_window(staff), [])
            self.assertEqual(self.read_sales_window(staff), [])
```

- Both a Fashion Squad member and an admin (account names `Staff15` and `Staff10`: `f'Staff{role}'` formats an `IntEnum` as its number on Python 3.11+) get the two windows, both empty.

### Lines 121–127 — test_outfits: adding four outfits

```python
    async def test_outfits(self):
        fs = await self.connect('Fs', roles=[Role.FASHION_SQUAD])
        look = look_of(priced_clothing(3))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Spring') + b'\x00\x02' + utf('') + utf(look))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Later') + b'\x00\x00' + utf('01/01/2030') + utf(look))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Broken') + b'\x00\x00' + utf('') + utf('1;99999'))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Bad date') + b'\x00\x00' + utf('soon') + utf(look))
```

- Each `ADD_FASHION_OUTFIT` body is `utf name, short background, utf date, utf look`.
- `Spring`: background 2, empty date (now) → live.
- `Later`: starts on 01/01/2030 → scheduled.
- `Broken`: look `1;99999` puts index 99999 in category 0, i.e. item id 109999, which is not in the shop.
- `Bad date`: the date `soon` cannot be parsed.

### Lines 128–135 — test_outfits: what was accepted

```python
        self.assertIn('<R>Not in the shop: 109999', self.messages(fs))
        self.assertTrue(any('Unknown date' in m for m in self.messages(fs)))
        rows = self.read_outfits_window(fs)
        self.assertEqual(
            [(name, background, row_look, state) for _, name, background, _, row_look, state in rows],
            [('Later', 0, look, SCHEDULED), ('Spring', 2, look, LIVE)],
        )
        self.assertEqual(rows[0][3], '01/01/2030 00:00')
```

- Error messages: `<R>Not in the shop: 109999` and one containing `Unknown date`.
- The window lists only the two valid outfits, newest start first: `Later` (scheduled) then `Spring` (live), with their backgrounds and looks.
- The shown start of `Later` is `01/01/2030 00:00` (format `%d/%m/%Y %H:%M`).

### Lines 136–137 — test_outfits: date too far

```python
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Too late') + b'\x00\x00' + utf('01/01/2040') + utf(look))
        self.assertEqual(len(self.read_outfits_window(fs)), 2)
```

- 01/01/2040 is after 2038 (beyond 32-bit seconds, `LAST_TIMESTAMP`), so it is refused: still 2 outfits.

### Lines 139–141 — test_outfits: the shop shows only live outfits

```python
        later_id, spring_id = rows[0][0], rows[1][0]
        await self.send(fs, Incoming.OPEN_SHOP)
        self.assertEqual(self.shop_outfits(fs), [(spring_id, look, 2)])
```

- Remembers both ids, opens the shop: only `Spring` is offered, with its look and background 2.

### Lines 142–146 — test_outfits: removing

```python
        await self.send(fs, Incoming.REMOVE_FASHION_OUTFIT, spring_id.to_bytes(4, 'big'))
        await self.send(fs, Incoming.REMOVE_FASHION_OUTFIT, later_id.to_bytes(4, 'big'))
        self.assertEqual(self.read_outfits_window(fs), [])
        await self.send(fs, Incoming.OPEN_SHOP)
        self.assertEqual(self.shop_outfits(fs), [])
```

- `REMOVE_FASHION_OUTFIT` takes the id as a 4-byte int. After removing both, the window and the shop tab are empty.

### Lines 148–157 — test_buying_an_outfit: setup

```python
    async def test_buying_an_outfit(self):
        items = priced_clothing(3)
        look = look_of(items)
        self.fashion.add_outfit('Spring', 0, int(time.time()) - 10, look)
        outfit_id = self.fashion.shop_outfits()[0].id
        mouse = await self.connect('Mouse')
        owned_id, _, _, owned = items[0]
        player = self.world.find_player('Mouse')
        player.inventory.clothing[owned_id] = None
        player.inventory.strawberries = 10000
```

- Picks 3 priced items, adds a live outfit straight into the store (started 10 s ago) and reads its id.
- Logs in `Mouse`, gives it the first item already (`None` = no custom colours) and 10 000 fraises, by editing the live `Player` object.

### Lines 159–172 — test_buying_an_outfit: OUTFIT_DETAILS

```python
        await self.send(mouse, Incoming.OUTFIT_DETAILS, outfit_id.to_bytes(2, 'big'))
        details = self.packets(mouse, Outgoing.OUTFIT_DETAILS)[-1]
        self.assertEqual((details.short(), details.byte(), details.utf()), (outfit_id, 0, look))
        parts = {}
        for _ in range(details.byte()):
            part = details.int()
            parts[part] = (
                details.byte(),
                details.short(),
                details.short(),
                details.byte(),
                details.short(),
                details.short(),
            )
```

- Requests details with the outfit id as a 2-byte short.
- Header: id, a 0 byte, the look, then a byte count of parts.
- Each part: `int part id, byte state, short full price, short outfit price, byte customization, short, short`; the test keeps them by part id.

### Lines 173–179 — test_buying_an_outfit: prices and part states

```python
        full = sum(item.fraise_price for item_id, _, _, item in items[1:])
        price = sum(discounted(item.fraise_price, 20) for _, _, _, item in items[1:])
        self.assertEqual((details.short(), details.short()), (full, price))
        self.assertEqual(parts[-1][0], 0)
        self.assertEqual(parts[owned_id][0], 0)
        item_id, _, _, item = items[1]
        self.assertEqual(parts[item_id][:3], (1, item.fraise_price, discounted(item.fraise_price, 20)))
```

- Expected full price: sum of the fraise prices of the 2 items not owned; expected outfit price: each discounted 20 %.
- The two shorts after the parts are exactly those totals.
- Part `-1` is the outfit slot itself, state 0 (owned). The already owned item also has state 0.
- A missing item has state 1 (for sale), its full price and its 20 %-off price.

### Lines 181–186 — test_buying_an_outfit: BUY_OUTFIT

```python
        await self.send(mouse, Incoming.BUY_OUTFIT, outfit_id.to_bytes(2, 'big') + utf(look))
        self.assertEqual(player.inventory.strawberries, 10000 - price)
        self.assertTrue(all(item_id in player.inventory.clothing for item_id, _, _, _ in items))
        self.assertEqual(player.inventory.look_string(), look)
        saved = self.accounts.get('Mouse')
        self.assertEqual(saved.shop_fraise, 10000 - price)
```

- Sends the outfit id and the look (the server only reads the id).
- Fraises drop by the outfit price; all 3 items are owned; the player now wears exactly the outfit's look; the account in the database shows the new balance (the route has `saves_inventory=True`).

### Lines 188–192 — test_sales: setup

```python
    async def test_sales(self):
        fs = await self.connect('Fs', roles=[Role.FASHION_SQUAD])
        buyer = await self.connect('Buyer')
        item_id, _, _, item = priced_clothing(1)[0]
        shaman_id, shaman = next((i, s) for i, s in CATALOG.shaman.items() if s.fraise_price)
```

- A Fashion Squad member and a buyer are online. Picks one priced clothing item and the first shaman item sold for fraises.

### Lines 193–198 — test_sales: adding four sales

```python
        await self.send(fs, Incoming.ADD_FASHION_SALE, utf(str(item_id)) + utf('') + utf('01/01/2030') + b'\x32')
        await self.send(
            fs, Incoming.ADD_FASHION_SALE, utf(f's{shaman_id}') + utf('01/01/2029') + utf('01/01/2030') + b'\x0a'
        )
        await self.send(fs, Incoming.ADD_FASHION_SALE, utf('nothing') + utf('') + utf('01/01/2030') + b'\x0a')
        await self.send(fs, Incoming.ADD_FASHION_SALE, utf(str(item_id)) + utf('') + utf('01/01/2030') + b'\x00')
```

- Body: `utf item, utf start, utf end, byte percent`.
- Clothing item, starts now, ends 2030, `0x32` = 50 % → live.
- Shaman item `s<id>`, 2029–2030, `0x0a` = 10 % → scheduled.
- `nothing` → unknown item.
- Percent 0 → refused ("must be 1 to 99").

### Lines 199–206 — test_sales: the sales window

```python
        self.assertTrue(any('Unknown item' in m for m in self.messages(fs)))
        self.assertTrue(any('1 to 99' in m for m in self.messages(fs)))
        rows = self.read_sales_window(fs)
        self.assertEqual(
            [(label, percent, state) for _, label, _, _, percent, state in rows],
            [(f's{shaman_id}', 10, SCHEDULED), (str(item_id), 50, LIVE)],
        )
        self.assertEqual(rows[1][3], show_date(self.fashion.sales()[1].ends))
```

- Both error messages arrived.
- The window lists the two valid sales, latest start first: shaman (scheduled, 10 %), then clothing (live, 50 %). Labels are the typed text (`s` + id for shaman).
- The clothing sale's shown end date matches `show_date` of the stored end.

### Lines 208–213 — test_sales: the buyer saw a live banner

```python
        promotion = self.packets(buyer, Outgoing.SHOP_PROMOTION)[-1]
        self.assertEqual(
            (promotion.bool(), promotion.bool(), promotion.int(), promotion.bool()), (True, True, item_id, True)
        )
        promotion.int()
        self.assertEqual(promotion.byte(), 50)
```

- Adding a live sale broadcasts `SHOP_PROMOTION` to every online player.
- Fields: `bool True, bool clothing, int item id, bool active, int end time, byte percent` → `(True, True, item, True)`, end skipped, percent 50.

### Lines 215–218 — test_sales: discounted purchase

```python
        player = self.world.find_player('Buyer')
        player.inventory.strawberries = 10000
        await self.send(buyer, Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x01')
        self.assertEqual(player.inventory.strawberries, 10000 - discounted(item.fraise_price, 50))
```

- Gives the buyer 10 000 fraises and buys the item with fraises (`\x01`): the price paid is 50 % off.

### Lines 220–222 — test_sales: removing the scheduled sale

```python
        scheduled_id = rows[0][0]
        await self.send(fs, Incoming.REMOVE_FASHION_SALE, scheduled_id.to_bytes(4, 'big'))
        self.assertEqual([sale.item_id for sale in self.fashion.sales()], [item_id])
```

- Only the clothing sale is left.

### Lines 224–229 — test_sales: ended sales still send a banner

```python
        self.fashion.add_sale(True, item_id, int(time.time()) - 2 * 24 * 3600, int(time.time()) - 3600, 30)
        self.assertEqual(self.fashion.sales()[-1].status, PAST)
        buyer.received.clear()
        await self.send(buyer, Incoming.OPEN_SHOP)
        states = [(p.bool(), p.bool(), p.int(), p.bool()) for p in self.packets(buyer, Outgoing.SHOP_PROMOTION)]
        self.assertEqual(sorted(state[3] for state in states), [False, True])
```

- Adds a sale that ended an hour ago (status `PAST`).
- When the buyer opens the shop, `send_promotions` sends live sales and sales that ended in the last 7 days, so the client can drop their banners: one active (`True`) and one inactive (`False`).

### Lines 231–236 — test_sales: removing the live sale

```python
        live_id = next(sale.id for sale in self.fashion.sales() if sale.status == LIVE)
        buyer.received.clear()
        await self.send(fs, Incoming.REMOVE_FASHION_SALE, live_id.to_bytes(4, 'big'))
        ended = self.packets(buyer, Outgoing.SHOP_PROMOTION)[-1]
        self.assertEqual((ended.bool(), ended.bool(), ended.int(), ended.bool()), (True, True, item_id, False))
        self.assertNotIn(live_id, [sale.id for sale in self.fashion.sales()])
```

- Removing a live sale broadcasts the same promotion with active `False`; the sale is gone from the store.

### Lines 237–240 — test_sales: full price again

```python
        player.inventory.strawberries = 10000
        player.inventory.clothing.pop(item_id, None)
        await self.send(buyer, Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'')
        self.assertEqual(player.inventory.strawberries, 10000 - item.fraise_price)
```

- Removes the item from the buyer's wardrobe and buys again: full fraise price, no discount.
- Note: line 239 contains a raw control character `\x01` inside `b'...'` (invisible in most viewers), which is the same byte as `b'\x01'` on line 217.

### Lines 242–248 — test_relative_dates

```python
    def test_relative_dates(self):
        from server.fashion.store import parse_date

        self.assertAlmostEqual(parse_date('+0'), time.time(), delta=5)
        self.assertAlmostEqual(parse_date('+1440'), time.time() + DAY, delta=5)
        self.assertIsNone(parse_date('+99999999'))
        self.assertIsNone(parse_date('+x'))
```

- A plain (non-async) test of `parse_date`. `+0` is now, `+1440` is 1440 minutes = one day later (5 s tolerance).
- `+999****9999` and `+x` are not digits after `+` and not any date format, so `None`.

### Lines 250–252 — test_server_time_at_login

```python
    async def test_server_time_at_login(self):
        mouse = await self.connect('Mouse')
        self.assertAlmostEqual(self.packets(mouse, Outgoing.SERVER_TIME)[-1].int(), time.time(), delta=5)
```

- The login sends `SERVER_TIME` with the current Unix time as an int.

### Lines 255–256 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

Buying an outfit (`test_buying_an_outfit`):

```mermaid
sequenceDiagram
    participant M as Mouse client
    participant S as server
    M->>S: OUTFIT_DETAILS short(outfit id)
    Note over S: parse_look -> parts; owned parts state 0; missing parts priced (sales applied), 20% off
    S->>M: OUTFIT_DETAILS id, 0, look, parts..., short(full), short(outfit price)
    M->>S: BUY_OUTFIT short(id) + utf(look)
    Note over S: pay(fraises = outfit price); add parts to wardrobe; wear_look
    S->>M: SHOP_CURRENCY, SHOP_DATA, SHOP_LOOK, MESSAGE "You bought the outfit Spring."
    Note over S: route saves_inventory=True -> database updated
```

## Gotchas

- Dates are parsed and shown in the **server's local time zone** (`datetime.strptime(...).timestamp()`), so
  `01/01/2030 00:00` round-trips, but the Unix value depends on the machine's zone.
- Anything after 2038-01-19 is refused because the client reads times as signed 32-bit seconds.
- Outfit and sale windows are sorted by start time, newest first, then by id.
- Outfit details only list parts that are in the catalog; parts are priced only if the player does not own them, and
  live sales are applied before the 20 % outfit discount.
- `BUY_OUTFIT` ignores the look sent by the client and uses the stored one.
- The test edits `Player` objects directly (`player.inventory.strawberries = 10000`); that is test-only shortcutting,
  not something a client can do.
