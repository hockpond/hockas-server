"""End to end over a real socket: registration, login, rewards, profile, shop persistence."""
import unittest

import support
from support import Client, block, client_hash, utf
from catalog import Catalog
from opcodes import Incoming, LoginResult, Outgoing
from server import start
from store import AccountStore
from world import World

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'


def login_body(name: str, password: str = '') -> bytes:
    return block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = AccountStore(support.temp_db_path(self))
        self.world = World(self.store, CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()

    async def register(self, client: Client, name: str, answer=None) -> None:
        await client.send(Incoming.REQUEST_CAPTCHA)
        text = support.read_captcha(bytes((await client.wait_for(Outgoing.CAPTCHA)).rest()))
        await client.send(Incoming.CREATE_ACCOUNT, utf(name) + utf(client_hash(PASSWORD)) + utf('') + utf(answer or text))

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

    async def test_register_then_log_in(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse', answer='XXXX')
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.WRONG_CAPTCHA)
            await client.wait_for(Outgoing.CAPTCHA)
            await self.register(client, 'mOUSE')
            await client.wait_for(Outgoing.JOINED_ROOM)
        self.assertIsNotNone(self.store.get('Mouse'))

        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', 'wrong'))
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.WRONG_LOGIN)
            await client.send(Incoming.LOGIN, login_body('mouse', PASSWORD))
            ok = await client.wait_for(Outgoing.LOGIN_OK)
            ok.int()
            self.assertEqual(ok.utf(), 'Mouse')
            async with Client(self.port) as second:
                await second.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
                result = await second.wait_for(Outgoing.LOGIN_RESULT)
                self.assertEqual(result.byte(), LoginResult.ALREADY_CONNECTED)

    async def test_skills_arrive_before_level(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            codes = [(p[0], p[1]) for p in client.received]
            self.assertLess(codes.index(Outgoing.SKILLS), codes.index(Outgoing.LEVEL))

    async def test_taken_name(self):
        self.store.create('Mouse', '', 'x')
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.NAME_TAKEN)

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
            self.assertEqual((await client.wait_for(Outgoing.PROFILE)).utf(), 'Mouse')
        account = self.store.get('Mouse')
        self.assertEqual((account.cheese, account.firsts, account.xp), (1, 1, 20))
        self.assertEqual(account.shop_cheese, 5001)

    async def test_bought_item_survives_reconnect(self):
        item_id = next(iter(CATALOG.clothing))
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.BUY_CLOTHING, item_id.to_bytes(4, 'big') + b'\x00')
            await client.wait_for(Outgoing.SHOP_ITEM_OWNED)
            await client.send(Incoming.EQUIP_CLOTHING, item_id.to_bytes(4, 'big'))
            await client.wait_for(Outgoing.SHOP_LOOK)
        account = self.store.get('Mouse')
        self.assertIn(item_id, dict(account.items['clothing']))
        self.assertLess(account.shop_cheese, 5000)
        self.assertNotEqual(account.items['look'], '1;0,0,0,0,0,0,0,0,0,0,0,0')


if __name__ == '__main__':
    unittest.main()
