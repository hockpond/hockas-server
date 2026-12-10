# tests/test_inventory.py

## What this file does

Tests for **consumables**: the inventory bag of usable items (fireworks, coins, snowballs, costumes, pets, paintbrushes,
chests, letters...) and trading them between players. One unit test checks the item catalog loaded from
`server/data/consumables.json`; the rest start a real server and drive fake clients. They prove the starting bag of a
new account, the quick bar, what each kind of item does when used (and which items are *not* used up), chest rewards,
letters with gifts, and the full trade flow including declines and error codes.

## Where it fits

- Tests: `server/consumables/items.py` (`load_catalog`, `item_entry`, `send_inventory`, `give`, `set_quantity`,
  `set_equipped`), `server/consumables/handlers.py` (`on_use` and the `USES` table, `on_paint`, `on_send_letter`,
  trade packets), `server/consumables/trade.py` (`request_trade`, `decline_trade`, `change_offer`, `set_ready`,
  `complete`), `server/commands/admin.py` (`/giveitem`).
- Setup: `server/app.py`, `server/game/world.py` (`trade_requests`), `server/accounts/store.py`
  (`consumables`, `quickbar`, `timed`, `rewards` columns), `tests/support.py`.

```mermaid
flowchart LR
    C[client] -->|USE_CONSUMABLE / EQUIP_CONSUMABLE| H[consumables/handlers.py]
    H -->|USES by kind| E[coin / throwable / costume / pet / paintbrush / chest / misc ...]
    H --> I[consumables/items.py: give, set_quantity, save]
    I --> DB[(accounts: consumables, quickbar)]
    C -->|TRADE_*| TR[consumables/trade.py]
    TR --> I
```

## Key ideas

| Term | Meaning |
|---|---|
| Consumable | An item in the bag with a quantity (`player.consumables = {item id: count}`), capped by the item's `max`. |
| Kind | What using it does: `firework`, `coin`, `throwable`, `costume`, `pet`, `paintbrush`, `wallpaper`, `selfie`, `letter`, `chest`, `misc`, ... |
| Tradable | Whether the item can be traded or sent in a letter. Item 0 (10 starter yellow fireworks) is untradable; item 23 (normal yellow fireworks) is tradable. |
| Quick bar | Up to 3 items pinned for quick use (`player.quickbar`); the bag shows slot 1–3, or 0 when not pinned. |
| Shaman | The player who can summon objects for the others. `SHAMAN_SUMMON` is the packet that makes an object appear; consumables like snowballs reuse it. |
| Cheese | The in-game currency won by playing; here also the shop wallet `inventory.cheese`. |
| Not used up | A use function may return `False` (e.g. wallpaper, balloon with no badges): then the quantity is not decreased. |
| Timed effect | Costume (20 min) and pet (60 min) are stored in `player.timed` as `[value, expiry time]` and saved. |
| Trade | Two players in the same room: request → accept by requesting back → each offers items → both press ready → items swap atomically. |
| `TradeError` codes | Sent in `TRADE_CANCELLED`: 0 busy, 1 declined, 2 ended, 3 other room, 4 done, 5 shaman, 6 offline, 7 internal. |

## Walkthrough

### Lines 1–9 — imports

```python
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.consumables.items import load_catalog
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog
```

- `Accounts`, `World`, `start` to run a server; `load_catalog` reads the consumables JSON; `PacketReader` decodes packets; `Catalog` is the *shop* catalog the world needs.

### Lines 11–12 — shared helpers

```python
import support
from support import Client, client_hash, utf
```

- `support`, `Client`, `client_hash`, `utf`.

### Lines 14–15 — module constants

```python
SHOP_CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
```

- Shop catalog loaded once and a dummy password.

### Lines 18–19 — login_body

```python
def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))
```

- Registered login form (name, unused byte, client hash, empty loader URL, empty room).

### Lines 22–37 — read_inventory: decode an INVENTORY packet

```python
def read_inventory(packet: PacketReader) -> dict:
    items = {}
    for _ in range(packet.short()):
        item_id, quantity = packet.short(), packet.short()
        packet.short(), packet.byte()
        _event, usable, _equippable, tradable = packet.bool(), packet.bool(), packet.bool(), packet.bool()
        category, cooldown, _when_dead, _has_icon = packet.byte(), packet.byte(), packet.bool(), packet.bool()
        items[item_id] = dict(
            quantity=quantity,
            tradable=tradable,
            usable=usable,
            category=category,
            cooldown=cooldown,
            slot=packet.byte(),
        )
    return items
```

- Short count, then per item (see `item_entry` in `items.py`):

| Field | Type | Meaning |
|---|---|---|
| item id, quantity | short, short | |
| (skipped) | short, byte | always 0 |
| `_event`, usable, `_equippable`, tradable | 4 bools | the server sends `False`, usable, usable, tradable |
| category, cooldown | byte, byte | bag tab; 10 s for throwables, else 0 |
| `_when_dead`, `_has_icon` | 2 bools | the server sends "is a coin" and `False`; the test's names for them are its own guesses and the values are ignored |
| slot | byte | quick bar slot 1–3, 0 = not pinned |

- Returns `{item id: {quantity, tradable, usable, category, cooldown, slot}}`.

### Lines 40–47 — CatalogTest.test_wiki_catalog

```python
class CatalogTest(unittest.TestCase):
    def test_wiki_catalog(self):
        catalog = load_catalog()
        self.assertGreater(len(catalog), 150)
        self.assertEqual((catalog[0].tradable, catalog[23].tradable), (False, True))
        self.assertEqual((catalog[800].max, catalog[800].tradable, catalog[801].tradable), (1500, True, False))
        self.assertEqual((catalog[2473].kind, catalog[2473].max, catalog[2473].tradable), ('chest', 5, False))
        self.assertEqual(catalog[6].category, 30)
```

- More than 150 items are loaded (the file has 185).
- Item 0 (starter fireworks) is untradable, item 23 tradable.
- Item 800 (cheese coin) holds up to 1500 and is tradable; 801 (fraise coin) is not.
- Item 2473 is a chest holding at most 5, untradable.
- Item 6 (snowball) is in bag category 30.

### Lines 50–56 — InventoryTest.asyncSetUp

```python
class InventoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, SHOP_CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []
```

- Fresh database, world and server on a random port.

### Lines 58–64 — InventoryTest.asyncTearDown

```python
    async def asyncTearDown(self):
        for client in self.clients:
            await client.__aexit__()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Closes clients and the server, cancels round tasks.

### Lines 66–75 — connect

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

- Creates the account if missing, connects, sends an empty `HANDSHAKE` (the server ignores its body), logs in and waits until in a room. All players land in the default room `1`, so they share a room.

### Lines 77–83 — last / count

```python
    def last(self, client: Client, code: tuple) -> PacketReader:
        packets = [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code]
        self.assertTrue(packets, f'no packet {code}')
        return packets[-1]

    def count(self, client: Client, code: tuple) -> int:
        return sum((p[0], p[1]) == code for p in client.received)
```

- `last` returns the most recent packet with a code (and fails clearly if there is none).
- `count` counts packets with a code.

### Lines 85–89 — send: send and let several clients settle

```python
    async def send(self, client: Client, code: tuple, body: bytes, *others: Client) -> None:
        await client.send(code, body)
        await client.settle()
        for other in others:
            await other.settle()
```

- Sends from one client, then waits on it and on every other client given, so their packets have arrived.

### Lines 91–92 — player: the server-side Player

```python
    def player(self, name: str):
        return self.world.find_player(name)
```

- Looks the player up in the world, to read or change its state directly.

### Lines 94–98 — test_new_account_bag_and_fireworks: the starting bag

```python
    async def test_new_account_bag_and_fireworks(self):
        mouse = await self.connect('Mouse')
        self.assertEqual(self.accounts.get('Mouse').consumables, {0: 10})
        bag = read_inventory(self.last(mouse, Outgoing.INVENTORY))
        self.assertEqual(bag, {0: dict(quantity=10, tradable=False, usable=True, category=30, cooldown=0, slot=0)})
```

- A new account has `{0: 10}` in the database.
- The bag sent at login contains only item 0: 10 of them, untradable, usable, category 30, no cooldown, not pinned.

### Lines 100–106 — test_new_account_bag_and_fireworks: pin and use

```python
        await self.send(mouse, Incoming.EQUIP_CONSUMABLE, b'\x00\x00\x01')
        await self.send(mouse, Incoming.USE_CONSUMABLE, b'\x00\x00')
        used = self.last(mouse, Outgoing.CONSUMABLE_USED)
        self.assertEqual((used.int(), used.short()), (self.player('Mouse').id, 0))
        count = self.last(mouse, Outgoing.CONSUMABLE_COUNT)
        self.assertEqual((count.short(), count.short()), (0, 9))
        self.assertEqual(self.accounts.get('Mouse').quickbar, [0])
```

- `EQUIP_CONSUMABLE` body `00 00 01` = item 0 (short), equipped `True` (bool): pins it to the quick bar.
- `USE_CONSUMABLE` item 0: a firework, so the room gets `CONSUMABLE_USED (player id, item 0)`.
- Since the item is still owned, only a `CONSUMABLE_COUNT (0, 9)` update is sent (not the whole bag).
- The quick bar `[0]` is saved in the database.

### Lines 108–112 — test_new_account_bag_and_fireworks: it survives a reconnect

```python
        await mouse.__aexit__()
        self.clients.remove(mouse)
        mouse = await self.connect('Mouse')
        self.assertEqual(read_inventory(self.last(mouse, Outgoing.INVENTORY))[0]['quantity'], 9)
        self.assertEqual(read_inventory(self.last(mouse, Outgoing.INVENTORY))[0]['slot'], 1)
```

- Disconnects, logs in again: the bag shows 9 fireworks in quick bar slot 1.

### Lines 114–122 — test_coins_and_throwables: /giveitem

```python
    async def test_coins_and_throwables(self):
        mouse = await self.connect('Mouse')
        watcher = await self.connect('Watcher')
        player = self.player('Mouse')
        self.world.accounts.set_roles('Mouse', [10])
        player.roles = [10]
        await self.send(mouse, Incoming.COMMAND, utf('giveitem mouse 800 3'))
        await self.send(mouse, Incoming.COMMAND, utf('giveitem mouse 6 2'))
        self.assertEqual(player.consumables, {0: 10, 800: 3, 6: 2})
```

- Makes `Mouse` an admin both in the database and on the live `Player` (role 10).
- `/giveitem mouse 800 3` and `/giveitem mouse 6 2` add 3 cheese coins and 2 snowballs.

### Lines 123–126 — test_coins_and_throwables: a cheese coin

```python
        cheese = player.inventory.cheese
        await self.send(mouse, Incoming.USE_CONSUMABLE, (800).to_bytes(2, 'big'))
        self.assertEqual((player.inventory.cheese, player.consumables[800]), (cheese + 1, 2))
        self.assertEqual(self.accounts.get('Mouse').shop_cheese, cheese + 1)
```

- Using item 800 adds 1 shop cheese and leaves 2 coins; the new cheese total is saved.

### Lines 128–134 — test_coins_and_throwables: a snowball

```python
        player.x, player.y, player.facing_right = 400, 300, False
        await self.send(mouse, Incoming.USE_CONSUMABLE, (6).to_bytes(2, 'big'), watcher)
        thrown = self.last(watcher, Outgoing.SHAMAN_SUMMON)
        thrown.int()
        self.assertEqual((thrown.varint(), thrown.varint(), thrown.varint()), (34, 372, 300))
        thrown.varint()
        self.assertLess(thrown.varint(), 0)
```

- Puts the mouse at (400, 300) facing left, uses item 6, and reads what the watcher receives.
- `SHAMAN_SUMMON`: object id (int, skipped), then varints: object type 34 (snowball), x = 400 − 28 = 372 (thrown 28 px in front, to the left), y = 300, a field the server always sends as 0 (skipped), and horizontal speed negative (−10 × 100: flying left).

### Lines 136–137 — test_coins_and_throwables: a chest with no rewards

```python
        await self.send(mouse, Incoming.USE_CONSUMABLE, (2473).to_bytes(2, 'big'))
        self.assertNotIn(2473, player.consumables)
```

- /giveitem was not used for 2473, so the player has none: `on_use` ignores items not owned, and 2473 stays absent.

### Lines 139–140 — use helper

```python
    async def use(self, client: Client, item_id: int, *others: Client) -> None:
        await self.send(client, Incoming.USE_CONSUMABLE, item_id.to_bytes(2, 'big'), *others)
```

- Shortcut: send `USE_CONSUMABLE` with the item id as a 2-byte short and settle the other clients.

### Lines 142–150 — test_costume_pet_selfie_and_emotes: costume

```python
    async def test_costume_pet_selfie_and_emotes(self):
        mouse = await self.connect('Mouse')
        watcher = await self.connect('Watcher')
        player = self.player('Mouse')
        player.consumables.update({9: 1, 31: 1, 21: 1, 2234: 1, 2246: 1, 28: 1})
        await self.use(mouse, 9, watcher)
        self.assertTrue(player.look_string().startswith('10;'))
        self.assertTrue(self.last(watcher, Outgoing.PLAYER_JOINED).utf())
        self.assertEqual(self.accounts.get('Mouse').timed['costume'][0], 10)
```

- Adds one of each item directly to the bag: 9 skeleton costume, 31 reindeer pet, 21 selfie, 2234 microphone, 2246 carnival dance, 28 campfire.
- Using the costume changes the look to fur 10 (`10;...`), re-sends the mouse to others (`PLAYER_JOINED`, via `room.respawn`), and saves `timed['costume']` with value 10.

### Lines 151–153 — test_costume_pet_selfie_and_emotes: pet

```python
        await self.use(mouse, 31, watcher)
        pet = self.last(watcher, Outgoing.PET)
        self.assertEqual((pet.int(), pet.byte()), (player.id, 2))
```

- The reindeer broadcasts `PET (player id, pet 2)`.

### Lines 154–157 — test_costume_pet_selfie_and_emotes: emotes

```python
        for item_id, emote_id in ((21, 12), (2234, 20), (2246, 24)):
            await self.use(mouse, item_id, watcher)
            emote = self.last(mouse, Outgoing.PLAYER_EMOTE)
            self.assertEqual((emote.int(), emote.byte()), (player.id, emote_id))
```

- Selfie plays emote 12, microphone 20, carnival dance 24 (`PLAYER_EMOTE (player id, emote)`), seen by the user too.

### Lines 158–163 — test_costume_pet_selfie_and_emotes: campfire

```python
        player.x, player.y = 100, 200
        await self.use(mouse, 28, watcher)
        fire = self.last(watcher, Outgoing.SHAMAN_SUMMON)
        fire.int()
        self.assertEqual((fire.varint(), fire.varint(), fire.varint()), (86, 100, 200))
        self.assertEqual({i: n for i, n in player.consumables.items() if i != 0}, {})
```

- At (100, 200) the campfire summons object 86 exactly at the mouse's position.
- Every item used was a single copy, so only item 0 remains.

### Lines 165–172 — test_paintbrush_wallpaper_and_counters: paintbrush

```python
    async def test_paintbrush_wallpaper_and_counters(self):
        mouse = await self.connect('Mouse')
        watcher = await self.connect('Watcher')
        player = self.player('Mouse')
        player.consumables.update({2252: 1, 2616: 1, 2239: 1, 2259: 1})
        await self.use(mouse, 2252)
        start = self.last(mouse, Outgoing.PAINT)
        self.assertEqual((start.byte(), start.short(), start.int()), (1, 2000, 0x56C93E))
```

- Using the green paintbrush 2252 sends the user `PAINT (1 = start, 2000 ink, colour 0x56C93E)`.

### Lines 173–180 — test_paintbrush_wallpaper_and_counters: a stroke

```python
        await self.send(
            mouse, Incoming.PAINT, b'\x02' + b''.join(n.to_bytes(4, 'big') for n in (10, 20, 30, 40)), watcher
        )
        stroke = self.last(watcher, Outgoing.PAINT)
        self.assertEqual(
            [stroke.byte(), stroke.int(), stroke.int()] + [stroke.int() for _ in range(4)],
            [2, player.id, 0x56C93E, 10, 20, 30, 40],
        )
```

- The client sends `PAINT` action 2 with four int coordinates (10, 20, 30, 40).
- Others receive `(2, painter id, colour, 10, 20, 30, 40)`; the painter does not get his own stroke back.

### Lines 181–183 — test_paintbrush_wallpaper_and_counters: wallpaper

```python
        await self.use(mouse, 2616)
        self.assertEqual(self.last(mouse, Outgoing.WALLPAPER).utf(), 'elisah')
        self.assertEqual(player.consumables[2616], 1)
```

- The Elisah wallpaper sends `WALLPAPER 'elisah'` and is **not** used up (its use function returns `False`).

### Lines 184–188 — test_paintbrush_wallpaper_and_counters: counters

```python
        await self.use(mouse, 2239, watcher)
        shown = self.last(watcher, Outgoing.PAINT)
        self.assertEqual((shown.byte(), shown.int(), shown.int()), (4, player.id, player.inventory.cheese))
        await self.use(mouse, 2259, watcher)
        self.assertEqual(self.last(watcher, Outgoing.PAINT).byte(), 5)
```

- The cheese counter 2239 shows `(4, player id, current cheese)` to the room.
- The playtime counter 2259 shows action 5 (days and hours played).

### Lines 190–195 — test_chests_present_and_balloon: balloon first

```python
    async def test_chests_present_and_balloon(self):
        mouse = await self.connect('Mouse')
        player = self.player('Mouse')
        player.consumables.update({2490: 5, 2498: 1, 35: 1})
        await self.use(mouse, 35)
        self.assertEqual(player.consumables[35], 1)
```

- Bag: 5 astrological chests (2490), a present (2498), a hot air balloon (35).
- The balloon shows a random owned badge; with no badges yet it does nothing and is not used up.

### Lines 196–202 — test_chests_present_and_balloon: five chests

```python
        for _ in range(5):
            await self.use(mouse, 2490)
        account = self.accounts.get('Mouse')
        self.assertEqual(
            (sorted(account.rewards['titles']), sorted(account.rewards['badges'])), ([377, 607], [69, 522])
        )
        self.assertIn(30154, player.inventory.clothing)
```

- Chest 2490's reward pool is 2 titles (377, 607), 2 badges (69, 522) and one clothing item (category 2, index 154 → id 30154).
- Each opening picks a reward not owned yet, so 5 openings give all of them: titles and badges are stored in the account's `rewards`, the clothing goes into the wardrobe.

### Lines 203–205 — test_chests_present_and_balloon: empty pool

```python
        player.consumables[2490] = 1
        await self.use(mouse, 2490)
        self.assertEqual(player.consumables[2257], 40)
```

- A sixth chest has nothing left to give, so it gives the fallback: 40 golden tickets (item 2257).

### Lines 206–207 — test_chests_present_and_balloon: balloon again

```python
        await self.use(mouse, 35)
        self.assertIn(self.last(mouse, Outgoing.BADGE_BALLOON).rest()[-2:], [b'\x00\x45', b'\x02\x0a'])
```

- Now the player owns badges 69 and 522; the `BADGE_BALLOON` packet ends with one of them as a short: `00 45` (69) or `02 0a` (522).

### Lines 208–209 — test_chests_present_and_balloon: present

```python
        await self.use(mouse, 2498)
        self.assertEqual(sum(player.consumables.get(i, 0) for i in (800, 2257, 2497)) > 40, True)
```

- The present randomly gives 1–2 cheese coins, 1 golden ticket or 1–6 seashells. Since the player already had 40 tickets, the sum of those three items is always above 40, whatever was drawn.

### Lines 211–218 — test_letter_with_gift: sending

```python
    async def test_letter_with_gift(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        me, other = self.player('Mouse'), self.player('Friend')
        me.consumables.update({30: 2, 23: 3})
        gift = b'\x01' + (23).to_bytes(4, 'big') + (2).to_bytes(2, 'big')
        body = utf('Friend#1234') + b'\x01' + gift + b'\x05\x06\x01\x00\x07'
        await self.send(mouse, Incoming.SEND_LETTER, body, friend)
```

- Mouse owns 2 Christmas letters (item 30) and 3 tradable fireworks (23).
- Gift list: count 1, item 23 (int), amount 2 (short).
- Body: recipient `Friend#1234`, paper index 1 (= item 30 in `LETTERS`), the gifts, then 5 bytes of drawing strokes.

### Lines 219–225 — test_letter_with_gift: receiving

```python
        letter = self.last(friend, Outgoing.LETTER)
        self.assertEqual(
            (letter.utf(), bool(letter.utf()), letter.byte(), letter.byte(), letter.int(), letter.short()),
            ('Mouse#1234', True, 1, 1, 23, 2),
        )
        self.assertEqual(letter.rest(), b'\x05\x06\x01\x00\x07')
        self.assertEqual((me.consumables[30], me.consumables[23], other.consumables[23]), (1, 1, 2))
```

- Friend gets `LETTER`: sender `Mouse#1234`, sender look (non-empty), paper 1, 1 gift, item 23, amount 2, then the strokes passed through unchanged.
- Mouse used one letter and 2 fireworks; Friend gained 2 fireworks.

### Lines 227–237 — test_trade: starting

```python
    async def test_trade(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        me, other = self.player('Mouse'), self.player('Friend')
        me.consumables[23] = 4
        other.consumables[2] = 1
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'), friend)
        self.assertEqual(self.last(friend, Outgoing.TRADE_INVITE).int(), me.id)
        await self.send(friend, Incoming.TRADE_REQUEST, utf('Mouse#1234'), mouse)
        self.assertEqual(self.last(mouse, Outgoing.TRADE_STARTED).int(), other.id)
        self.assertEqual(self.last(friend, Outgoing.TRADE_STARTED).int(), me.id)
```

- Mouse has 4 tradable fireworks (23); Friend has 1 blue firework (2).
- Mouse requests a trade: Friend gets `TRADE_INVITE (Mouse id)`.
- Friend requests back, which accepts: both get `TRADE_STARTED` with the partner's id.

### Lines 239–245 — test_trade: offers

```python
        await self.send(mouse, Incoming.TRADE_CHANGE_ITEM, b'\x00\x00\x01\x00', friend)
        self.assertEqual(self.count(friend, Outgoing.TRADE_ITEM), 0)
        await self.send(mouse, Incoming.TRADE_CHANGE_ITEM, b'\x00\x17\x01\x01', friend)
        offer = self.last(friend, Outgoing.TRADE_ITEM)
        self.assertEqual((offer.bool(), offer.short(), offer.bool(), offer.byte()), (False, 23, True, 4))
        await self.send(mouse, Incoming.TRADE_CHANGE_ITEM, b'\x00\x17\x00\x00', friend)
        await self.send(friend, Incoming.TRADE_CHANGE_ITEM, b'\x00\x02\x01\x00', mouse)
```

- Body of `TRADE_CHANGE_ITEM`: item (short), add (bool), bulk (bool).
- Offering item 0 (untradable) is ignored: no `TRADE_ITEM` reaches Friend.
- `00 17 01 01` = item 23, add, bulk: bulk adds up to 10, limited to the 4 owned → Friend sees `(False = partner's offer, 23, add True, 4)`.
- `00 17 00 00` removes one: 3 offered. Friend offers one item 2.

### Lines 247–254 — test_trade: ready and done

```python
        await self.send(mouse, Incoming.TRADE_READY, b'\x01', friend)
        ready = self.last(friend, Outgoing.TRADE_READY)
        self.assertEqual((ready.byte(), ready.bool()), (0, True))
        await self.send(friend, Incoming.TRADE_READY, b'\x01', mouse)
        self.assertEqual((self.count(mouse, Outgoing.TRADE_DONE), self.count(friend, Outgoing.TRADE_DONE)), (1, 1))
        self.assertEqual((me.consumables, other.consumables), ({0: 10, 23: 1, 2: 1}, {0: 10, 23: 3}))
        self.assertEqual(self.accounts.get('Friend').consumables, {0: 10, 23: 3})
        self.assertIsNone(me.trade)
```

- Mouse presses ready (`01`). Friend's last `TRADE_READY` is `(0 = partner, True)`.
- Friend presses ready: the trade completes, both get one `TRADE_DONE`.
- Mouse: 10 starter fireworks, 1 yellow firework, 1 blue firework; Friend: 10 starter, 3 yellow. Friend's new bag is saved; Mouse's `trade` is cleared.

### Lines 256–263 — test_trade_declined_and_refused: declined request

```python
    async def test_trade_declined_and_refused(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'), friend)
        await self.send(friend, Incoming.TRADE_DECLINE, utf('Mouse#1234') + b'\x00', mouse)
        refused = self.last(mouse, Outgoing.TRADE_CANCELLED)
        self.assertEqual((refused.utf(), refused.byte()), ('Friend#1234', 1))
        self.assertFalse(self.world.trade_requests)
```

- Friend declines a pending request (`TRADE_DECLINE`: name, bool silent = `False`).
- Mouse gets `TRADE_CANCELLED ('Friend#1234', 1 = declined)` and the pending request is gone.

### Lines 265–270 — test_trade_declined_and_refused: ending a running trade

```python
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'), friend)
        await self.send(friend, Incoming.TRADE_REQUEST, utf('Mouse#1234'), mouse)
        await self.send(friend, Incoming.TRADE_DECLINE, utf('Mouse#1234') + b'\x00', mouse)
        ended = self.last(mouse, Outgoing.TRADE_CANCELLED)
        self.assertEqual((ended.utf(), ended.byte()), ('Friend#1234', 2))
        self.assertIsNone(self.player('Mouse').trade)
```

- A trade is started, then Friend "declines" it: that ends the trade, code 2 (ended); Mouse is no longer trading.

### Lines 272–276 — test_trade_declined_and_refused: other room and offline

```python
        await self.send(friend, Incoming.JOIN_ROOM, utf('') + utf('elsewhere') + utf('') + b'\x00')
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'))
        self.assertEqual(self.last(mouse, Outgoing.TRADE_CANCELLED).rest()[-1], 3)
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Nobody'))
        self.assertEqual(self.last(mouse, Outgoing.TRADE_CANCELLED).rest()[-1], 6)
```

- Friend moves to room `elsewhere` (an extra trailing byte in `JOIN_ROOM` is ignored).
- Requesting a trade with someone online in another room gives code 3; with an unknown name, code 6 (offline). `rest()[-1]` reads the last byte of the packet, the reason.

### Lines 279–280 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

`test_trade` as a message flow:

```mermaid
sequenceDiagram
    participant M as Mouse
    participant S as server
    participant F as Friend
    M->>S: TRADE_REQUEST "Friend#1234"
    S->>F: TRADE_INVITE (Mouse id)
    F->>S: TRADE_REQUEST "Mouse#1234"
    S->>M: TRADE_STARTED (Friend id)
    S->>F: TRADE_STARTED (Mouse id)
    M->>S: TRADE_CHANGE_ITEM 23, add, bulk
    S->>F: TRADE_ITEM (False, 23, True, 4)
    M->>S: TRADE_CHANGE_ITEM 23, remove, single
    F->>S: TRADE_CHANGE_ITEM 2, add, single
    M->>S: TRADE_READY true
    S->>F: TRADE_READY (1, own), (0, partner True)
    F->>S: TRADE_READY true
    Note over S: complete(): re-check ownership, tradable, max; swap; save both
    S->>M: TRADE_DONE + INVENTORY
    S->>F: TRADE_DONE + INVENTORY
```

## Gotchas

- Most items can only be used while the mouse is alive and playing; coins, chests and wallpapers work any time.
  All tests use players who are first in their room or joined at login, which keeps them alive.
- A use function returning `False` means "not consumed" (wallpaper, balloon without badges, chests for guests).
- Changing an offer resets both players' ready flags, so the order "offer, then ready" matters.
- `complete()` re-validates everything at the end (still owned, tradable, under `max`); a failure ends the trade with
  code 7 instead of swapping.
- Several tests edit `player.consumables` directly; such edits are not saved until the next change goes through
  `set_quantity`/`save`.
- Chest rewards and presents are random; the tests are written so every possible draw passes (exhaust the pool, or
  check a sum that is above 40 in every case).
