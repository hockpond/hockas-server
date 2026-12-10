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

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'


def login_body(name: str, password: str = '') -> bytes:
    return block(utf(name) + b'\x2e' + utf(client_hash(password) if password else '') + utf('') + utf(''))


def change_gender_body(sequence: int, gender: int) -> bytes:
    return Tribulle.CHANGE_GENDER.to_bytes(2, 'big') + sequence.to_bytes(4, 'big') + gender.to_bytes(1, 'big')


async def next_tribulle(client: Client, code: int):
    while True:
        packet = await client.wait_for(Outgoing.TRIBULLE)
        if packet.short() == code:
            return packet


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, CATALOG)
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
        await client.send(
            Incoming.CREATE_ACCOUNT, utf(name) + utf(client_hash(PASSWORD)) + utf('') + utf(answer or text)
        )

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

    async def test_skills_arrive_before_level(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            codes = [(p[0], p[1]) for p in client.received]
            self.assertLess(codes.index(Outgoing.SKILLS), codes.index(Outgoing.LEVEL))

    async def test_player_list_has_no_name_color(self):
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse'))
            players = await client.wait_for(Outgoing.PLAYER_LIST)
            players.short()
            players.utf(), players.int(), players.take(5), players.short(), players.take(2)
            players.utf(), players.utf(), players.take(1), players.int(), players.int(), players.int()
            self.assertEqual(players.int(), -1)

    async def test_taken_name(self):
        self.accounts.create('Mouse', '', 'x')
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
            self.assertEqual((await client.wait_for(Outgoing.PROFILE)).utf(), 'Mouse#1234')
        account = self.accounts.get('Mouse')
        self.assertEqual((account.cheese, account.firsts, account.xp), (1, 1, 20))
        self.assertEqual(account.shop_cheese, 1)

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

    async def test_invalid_gender_is_refused(self):
        async with Client(self.port) as client:
            await self.register(client, 'Mouse')
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.TRIBULLE, change_gender_body(1, 9))
            result = await next_tribulle(client, Tribulle.CHANGE_GENDER_RESULT)
            self.assertEqual((result.int(), result.byte()), (1, Tribulle.IMPOSSIBLE))
        self.assertEqual(self.accounts.get('Mouse').gender, 0)

    async def test_guest_gender_lasts_the_session_only(self):
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse'))
            await client.wait_for(Outgoing.JOINED_ROOM)
            await client.send(Incoming.TRIBULLE, change_gender_body(1, 1))
            result = await next_tribulle(client, Tribulle.CHANGE_GENDER_RESULT)
            self.assertEqual((result.int(), result.byte()), (1, Tribulle.SUCCESS))
            self.assertEqual(self.world.find_player('*Mouse').gender, 1)
        self.assertIsNone(self.accounts.get('*Mouse'))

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


if __name__ == '__main__':
    unittest.main()
