import contextlib
import io
import unittest

from server.accounts.roles import Role
from server.accounts.store import Accounts
from server.app import start
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import CODE_ONLY_CLOTHING, CODE_REWARDS, HIDDEN_UNLESS_OWNED, Catalog, clothing_id
from server.shop.gift_codes import GiftCodes, normalize, show
from tools import gen_codes

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
HEADBAND, FAN = clothing_id(1, 16), clothing_id(3, 32)


def login_body(name: str, password: str = '') -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))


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


class GiftCodeStoreTest(unittest.TestCase):
    def setUp(self):
        self.codes = GiftCodes(support.temp_db_path(self))

    def test_japan_expo_items_are_code_only(self):
        self.assertEqual(set(CODE_REWARDS['japan_expo']), {HEADBAND, FAN})
        self.assertEqual(CODE_ONLY_CLOTHING, {HEADBAND, FAN})
        self.assertIn(HEADBAND, CATALOG.clothing)
        self.assertIsNone(CATALOG.sold_clothing(HEADBAND))
        self.assertIsNone(CATALOG.sold_clothing(FAN))
        self.assertIsNotNone(CATALOG.sold_clothing(clothing_id(1, 17)))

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

    def test_bad_requests(self):
        with self.assertRaises(ValueError):
            self.codes.generate('unknown', 1, 'Admin')
        with self.assertRaises(ValueError):
            self.codes.generate('japan_expo', 0, 'Admin')

    def test_tool(self):
        path = support.temp_db_path(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            gen_codes.main(['3', '--db', path])
        self.assertEqual(len(out.getvalue().split()), 3)
        self.assertEqual(len(GiftCodes(path).unused('japan_expo')), 3)


class GiftCodeCommandTest(unittest.IsolatedAsyncioTestCase):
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

    async def command(self, client: Client, text: str) -> list:
        start_at = len(client.received)
        await client.send(Incoming.COMMAND, utf(text))
        await client.settle()
        return [PacketReader(p[2:]).utf() for p in client.received[start_at:] if (p[0], p[1]) == Outgoing.MESSAGE]

    async def test_shop_hides_and_refuses_japan_expo_items(self):
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.accounts.save_inventory('Mouse', 50000, 5000, {})
        client = await self.connect('Mouse')
        await client.send(Incoming.OPEN_SHOP)
        kinds = shop_kinds(await client.wait_for(Outgoing.SHOP_DATA))
        self.assertEqual(kinds[HEADBAND], HIDDEN_UNLESS_OWNED)
        self.assertEqual(kinds[FAN], HIDDEN_UNLESS_OWNED)
        self.assertEqual(kinds[clothing_id(1, 17)], 0)
        for item_id in (HEADBAND, FAN):
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x00')
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x01')
        await client.settle()
        self.assertFalse([p for p in client.received if (p[0], p[1]) == Outgoing.SHOP_ITEM_OWNED])
        inventory = self.world.find_player('Mouse').inventory
        self.assertNotIn(HEADBAND, inventory.clothing)
        self.assertEqual((inventory.cheese, inventory.strawberries), (50000, 5000))

    async def test_admin_generates_and_player_redeems(self):
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        lines = await self.command(admin, 'gencode 2')
        self.assertIn('2 japan_expo code(s)', lines[0])
        codes = [line.replace('<V>', '') for line in lines[1:]]
        self.assertEqual(len(codes), 2)

        mouse = await self.connect('Mouse')
        self.assertEqual(await self.command(mouse, 'codecadeau WRONG_CODE'), ['<R>Invalid code.'])
        typed = codes[0].replace('-', '_')
        self.assertIn('Code accepted', (await self.command(mouse, f'codecadeau {typed}'))[0])
        self.assertTrue({HEADBAND, FAN} <= self.world.find_player('Mouse').inventory.clothing.keys())
        mouse_id = self.world.find_player('Mouse').id
        for item_id in (HEADBAND, FAN):
            shown = await mouse.wait_for(Outgoing.SHOWCASE_ITEM)
            self.assertEqual((shown.int(), shown.byte(), shown.int()), (mouse_id, 0, item_id))
        self.assertTrue({HEADBAND, FAN} <= dict(self.accounts.get('Mouse').items['clothing']).keys())
        self.assertIn('already', (await self.command(mouse, f'codecadeau {codes[1]}'))[0])
        self.assertIsNone(self.world.gift_codes.get(codes[1]).redeemed_by)

        other = await self.connect('Other')
        self.assertIn('already been used', (await self.command(other, f'codecadeau {codes[0]}'))[0])
        self.assertIn('Code accepted', (await self.command(other, f'codecadeau {codes[1]}'))[0])
        other_id = self.world.find_player('Other').id
        seen = await mouse.wait_for(Outgoing.SHOWCASE_ITEM)
        self.assertEqual((seen.int(), seen.byte(), seen.int()), (other_id, 0, HEADBAND))

        await mouse.send(Incoming.OPEN_SHOP)
        await mouse.wait_for(Outgoing.SHOP_DATA)
        await mouse.send(Incoming.EQUIP_CLOTHING, HEADBAND.to_bytes(4, 'big'))
        await mouse.wait_for(Outgoing.SHOP_LOOK)
        self.assertEqual(self.world.find_player('Mouse').inventory.worn[1], 16)

    async def test_guests_and_non_admins(self):
        mouse = await self.connect('Mouse')
        self.assertEqual(await self.command(mouse, 'gencode 1'), [])
        self.assertEqual(self.world.gift_codes.unused(), [])
        code = self.world.gift_codes.generate('japan_expo', 1, 'test')[0]
        guest = await self.connect('Guest', guest=True)
        self.assertIn('account', (await self.command(guest, f'codecadeau {code}'))[0])
        self.assertIsNone(self.world.gift_codes.get(code).redeemed_by)
        admin = await self.connect('Admin', roles=[Role.ADMIN])
        self.assertIn('/gencode', (await self.command(admin, 'gencode 500'))[0])
        self.assertIn('/gencode', (await self.command(admin, 'gencode 1 nothing'))[0])


if __name__ == '__main__':
    unittest.main()
