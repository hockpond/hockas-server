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

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
DAY = 24 * 3600


def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))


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


def look_of(items) -> str:
    worn = ['0'] * 12
    for _, category, index, _ in items:
        worn[category] = str(index)
    return '1;' + ','.join(worn)


class FashionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
        self.fashion = self.world.fashion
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

    async def send(self, client: Client, code, body: bytes = b'') -> None:
        await client.send(code, body)
        await client.settle()

    def packets(self, client: Client, code):
        return [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code]

    def messages(self, client: Client):
        return [r.utf() for r in self.packets(client, Outgoing.MESSAGE)]

    def read_outfits_window(self, client: Client):
        window = self.packets(client, Outgoing.FASHION_OUTFITS)[-1]
        return [
            (window.int(), window.utf(), window.byte(), window.utf(), window.utf(), window.byte())
            for _ in range(window.int())
        ]

    def read_sales_window(self, client: Client):
        window = self.packets(client, Outgoing.FASHION_SALES)[-1]
        return [
            (window.varint(), window.utf(), window.utf(), window.utf(), window.varint(), window.varint())
            for _ in range(window.varint())
        ]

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

    async def test_menu_is_for_the_fashion_squad(self):
        mouse = await self.connect('Mouse')
        await self.send(mouse, Incoming.FASHION_OUTFITS)
        await self.send(mouse, Incoming.FASHION_SALES)
        await self.send(mouse, Incoming.ADD_FASHION_SALE, utf('1') + utf('') + utf('01/01/2030') + b'\x0a')
        self.assertFalse(self.packets(mouse, Outgoing.FASHION_OUTFITS) + self.packets(mouse, Outgoing.FASHION_SALES))
        self.assertFalse(self.fashion.sales())
        for role in (Role.FASHION_SQUAD, Role.ADMIN):
            staff = await self.connect(f'Staff{role}', roles=[role])
            await self.send(staff, Incoming.FASHION_OUTFITS)
            await self.send(staff, Incoming.FASHION_SALES)
            self.assertEqual(self.read_outfits_window(staff), [])
            self.assertEqual(self.read_sales_window(staff), [])

    async def test_outfits(self):
        fs = await self.connect('Fs', roles=[Role.FASHION_SQUAD])
        look = look_of(priced_clothing(3))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Spring') + b'\x00\x02' + utf('') + utf(look))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Later') + b'\x00\x00' + utf('01/01/2030') + utf(look))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Broken') + b'\x00\x00' + utf('') + utf('1;99999'))
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Bad date') + b'\x00\x00' + utf('soon') + utf(look))
        self.assertIn('<R>Not in the shop: 109999', self.messages(fs))
        self.assertTrue(any('Unknown date' in m for m in self.messages(fs)))
        rows = self.read_outfits_window(fs)
        self.assertEqual(
            [(name, background, row_look, state) for _, name, background, _, row_look, state in rows],
            [('Later', 0, look, SCHEDULED), ('Spring', 2, look, LIVE)],
        )
        self.assertEqual(rows[0][3], '01/01/2030 00:00')
        await self.send(fs, Incoming.ADD_FASHION_OUTFIT, utf('Too late') + b'\x00\x00' + utf('01/01/2040') + utf(look))
        self.assertEqual(len(self.read_outfits_window(fs)), 2)

        later_id, spring_id = rows[0][0], rows[1][0]
        await self.send(fs, Incoming.OPEN_SHOP)
        self.assertEqual(self.shop_outfits(fs), [(spring_id, look, 2)])
        await self.send(fs, Incoming.REMOVE_FASHION_OUTFIT, spring_id.to_bytes(4, 'big'))
        await self.send(fs, Incoming.REMOVE_FASHION_OUTFIT, later_id.to_bytes(4, 'big'))
        self.assertEqual(self.read_outfits_window(fs), [])
        await self.send(fs, Incoming.OPEN_SHOP)
        self.assertEqual(self.shop_outfits(fs), [])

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
        full = sum(item.fraise_price for item_id, _, _, item in items[1:])
        price = sum(discounted(item.fraise_price, 20) for _, _, _, item in items[1:])
        self.assertEqual((details.short(), details.short()), (full, price))
        self.assertEqual(parts[-1][0], 0)
        self.assertEqual(parts[owned_id][0], 0)
        item_id, _, _, item = items[1]
        self.assertEqual(parts[item_id][:3], (1, item.fraise_price, discounted(item.fraise_price, 20)))

        await self.send(mouse, Incoming.BUY_OUTFIT, outfit_id.to_bytes(2, 'big') + utf(look))
        self.assertEqual(player.inventory.strawberries, 10000 - price)
        self.assertTrue(all(item_id in player.inventory.clothing for item_id, _, _, _ in items))
        self.assertEqual(player.inventory.look_string(), look)
        saved = self.accounts.get('Mouse')
        self.assertEqual(saved.shop_fraise, 10000 - price)

    async def test_sales(self):
        fs = await self.connect('Fs', roles=[Role.FASHION_SQUAD])
        buyer = await self.connect('Buyer')
        item_id, _, _, item = priced_clothing(1)[0]
        shaman_id, shaman = next((i, s) for i, s in CATALOG.shaman.items() if s.fraise_price)
        await self.send(fs, Incoming.ADD_FASHION_SALE, utf(str(item_id)) + utf('') + utf('01/01/2030') + b'\x32')
        await self.send(
            fs, Incoming.ADD_FASHION_SALE, utf(f's{shaman_id}') + utf('01/01/2029') + utf('01/01/2030') + b'\x0a'
        )
        await self.send(fs, Incoming.ADD_FASHION_SALE, utf('nothing') + utf('') + utf('01/01/2030') + b'\x0a')
        await self.send(fs, Incoming.ADD_FASHION_SALE, utf(str(item_id)) + utf('') + utf('01/01/2030') + b'\x00')
        self.assertTrue(any('Unknown item' in m for m in self.messages(fs)))
        self.assertTrue(any('1 to 99' in m for m in self.messages(fs)))
        rows = self.read_sales_window(fs)
        self.assertEqual(
            [(label, percent, state) for _, label, _, _, percent, state in rows],
            [(f's{shaman_id}', 10, SCHEDULED), (str(item_id), 50, LIVE)],
        )
        self.assertEqual(rows[1][3], show_date(self.fashion.sales()[1].ends))

        promotion = self.packets(buyer, Outgoing.SHOP_PROMOTION)[-1]
        self.assertEqual(
            (promotion.bool(), promotion.bool(), promotion.int(), promotion.bool()), (True, True, item_id, True)
        )
        promotion.int()
        self.assertEqual(promotion.byte(), 50)

        player = self.world.find_player('Buyer')
        player.inventory.strawberries = 10000
        await self.send(buyer, Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x01')
        self.assertEqual(player.inventory.strawberries, 10000 - discounted(item.fraise_price, 50))

        scheduled_id = rows[0][0]
        await self.send(fs, Incoming.REMOVE_FASHION_SALE, scheduled_id.to_bytes(4, 'big'))
        self.assertEqual([sale.item_id for sale in self.fashion.sales()], [item_id])

        self.fashion.add_sale(True, item_id, int(time.time()) - 2 * 24 * 3600, int(time.time()) - 3600, 30)
        self.assertEqual(self.fashion.sales()[-1].status, PAST)
        buyer.received.clear()
        await self.send(buyer, Incoming.OPEN_SHOP)
        states = [(p.bool(), p.bool(), p.int(), p.bool()) for p in self.packets(buyer, Outgoing.SHOP_PROMOTION)]
        self.assertEqual(sorted(state[3] for state in states), [False, True])

        live_id = next(sale.id for sale in self.fashion.sales() if sale.status == LIVE)
        buyer.received.clear()
        await self.send(fs, Incoming.REMOVE_FASHION_SALE, live_id.to_bytes(4, 'big'))
        ended = self.packets(buyer, Outgoing.SHOP_PROMOTION)[-1]
        self.assertEqual((ended.bool(), ended.bool(), ended.int(), ended.bool()), (True, True, item_id, False))
        self.assertNotIn(live_id, [sale.id for sale in self.fashion.sales()])
        player.inventory.strawberries = 10000
        player.inventory.clothing.pop(item_id, None)
        await self.send(buyer, Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'')
        self.assertEqual(player.inventory.strawberries, 10000 - item.fraise_price)

    def test_relative_dates(self):
        from server.fashion.store import parse_date

        self.assertAlmostEqual(parse_date('+0'), time.time(), delta=5)
        self.assertAlmostEqual(parse_date('+1440'), time.time() + DAY, delta=5)
        self.assertIsNone(parse_date('+99999999'))
        self.assertIsNone(parse_date('+x'))

    async def test_server_time_at_login(self):
        mouse = await self.connect('Mouse')
        self.assertAlmostEqual(self.packets(mouse, Outgoing.SERVER_TIME)[-1].int(), time.time(), delta=5)


if __name__ == '__main__':
    unittest.main()
