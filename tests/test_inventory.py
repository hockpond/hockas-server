import unittest

from server.accounts.store import Accounts
from server.app import start
from server.consumables.items import load_catalog
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, client_hash, utf

SHOP_CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'


def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))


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


class CatalogTest(unittest.TestCase):
    def test_wiki_catalog(self):
        catalog = load_catalog()
        self.assertGreater(len(catalog), 150)
        self.assertEqual((catalog[0].tradable, catalog[23].tradable), (False, True))
        self.assertEqual((catalog[800].max, catalog[800].tradable, catalog[801].tradable), (1500, True, False))
        self.assertEqual((catalog[2473].kind, catalog[2473].max, catalog[2473].tradable), ('chest', 5, False))
        self.assertEqual(catalog[6].category, 30)


class InventoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, SHOP_CATALOG)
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

    def last(self, client: Client, code: tuple) -> PacketReader:
        packets = [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code]
        self.assertTrue(packets, f'no packet {code}')
        return packets[-1]

    def count(self, client: Client, code: tuple) -> int:
        return sum((p[0], p[1]) == code for p in client.received)

    async def send(self, client: Client, code: tuple, body: bytes, *others: Client) -> None:
        await client.send(code, body)
        await client.settle()
        for other in others:
            await other.settle()

    def player(self, name: str):
        return self.world.find_player(name)

    async def test_new_account_bag_and_fireworks(self):
        mouse = await self.connect('Mouse')
        self.assertEqual(self.accounts.get('Mouse').consumables, {0: 10})
        bag = read_inventory(self.last(mouse, Outgoing.INVENTORY))
        self.assertEqual(bag, {0: dict(quantity=10, tradable=False, usable=True, category=30, cooldown=0, slot=0)})

        await self.send(mouse, Incoming.EQUIP_CONSUMABLE, b'\x00\x00\x01')
        await self.send(mouse, Incoming.USE_CONSUMABLE, b'\x00\x00')
        used = self.last(mouse, Outgoing.CONSUMABLE_USED)
        self.assertEqual((used.int(), used.short()), (self.player('Mouse').id, 0))
        count = self.last(mouse, Outgoing.CONSUMABLE_COUNT)
        self.assertEqual((count.short(), count.short()), (0, 9))
        self.assertEqual(self.accounts.get('Mouse').quickbar, [0])

        await mouse.__aexit__()
        self.clients.remove(mouse)
        mouse = await self.connect('Mouse')
        self.assertEqual(read_inventory(self.last(mouse, Outgoing.INVENTORY))[0]['quantity'], 9)
        self.assertEqual(read_inventory(self.last(mouse, Outgoing.INVENTORY))[0]['slot'], 1)

    async def test_coins_and_throwables(self):
        mouse = await self.connect('Mouse')
        watcher = await self.connect('Watcher')
        player = self.player('Mouse')
        self.world.accounts.set_roles('Mouse', [10])
        player.roles = [10]
        await self.send(mouse, Incoming.COMMAND, utf('giveitem mouse 800 3'))
        await self.send(mouse, Incoming.COMMAND, utf('giveitem mouse 6 2'))
        self.assertEqual(player.consumables, {0: 10, 800: 3, 6: 2})
        cheese = player.inventory.cheese
        await self.send(mouse, Incoming.USE_CONSUMABLE, (800).to_bytes(2, 'big'))
        self.assertEqual((player.inventory.cheese, player.consumables[800]), (cheese + 1, 2))
        self.assertEqual(self.accounts.get('Mouse').shop_cheese, cheese + 1)

        player.x, player.y, player.facing_right = 400, 300, False
        await self.send(mouse, Incoming.USE_CONSUMABLE, (6).to_bytes(2, 'big'), watcher)
        thrown = self.last(watcher, Outgoing.SHAMAN_SUMMON)
        thrown.int()
        self.assertEqual((thrown.varint(), thrown.varint(), thrown.varint()), (34, 372, 300))
        thrown.varint()
        self.assertLess(thrown.varint(), 0)

        await self.send(mouse, Incoming.USE_CONSUMABLE, (2473).to_bytes(2, 'big'))
        self.assertNotIn(2473, player.consumables)

    async def use(self, client: Client, item_id: int, *others: Client) -> None:
        await self.send(client, Incoming.USE_CONSUMABLE, item_id.to_bytes(2, 'big'), *others)

    async def test_costume_pet_selfie_and_emotes(self):
        mouse = await self.connect('Mouse')
        watcher = await self.connect('Watcher')
        player = self.player('Mouse')
        player.consumables.update({9: 1, 31: 1, 21: 1, 2234: 1, 2246: 1, 28: 1})
        await self.use(mouse, 9, watcher)
        self.assertTrue(player.look_string().startswith('10;'))
        self.assertTrue(self.last(watcher, Outgoing.PLAYER_JOINED).utf())
        self.assertEqual(self.accounts.get('Mouse').timed['costume'][0], 10)
        await self.use(mouse, 31, watcher)
        pet = self.last(watcher, Outgoing.PET)
        self.assertEqual((pet.int(), pet.byte()), (player.id, 2))
        for item_id, emote_id in ((21, 12), (2234, 20), (2246, 24)):
            await self.use(mouse, item_id, watcher)
            emote = self.last(mouse, Outgoing.PLAYER_EMOTE)
            self.assertEqual((emote.int(), emote.byte()), (player.id, emote_id))
        player.x, player.y = 100, 200
        await self.use(mouse, 28, watcher)
        fire = self.last(watcher, Outgoing.SHAMAN_SUMMON)
        fire.int()
        self.assertEqual((fire.varint(), fire.varint(), fire.varint()), (86, 100, 200))
        self.assertEqual({i: n for i, n in player.consumables.items() if i != 0}, {})

    async def test_paintbrush_wallpaper_and_counters(self):
        mouse = await self.connect('Mouse')
        watcher = await self.connect('Watcher')
        player = self.player('Mouse')
        player.consumables.update({2252: 1, 2616: 1, 2239: 1, 2259: 1})
        await self.use(mouse, 2252)
        start = self.last(mouse, Outgoing.PAINT)
        self.assertEqual((start.byte(), start.short(), start.int()), (1, 2000, 0x56C93E))
        await self.send(
            mouse, Incoming.PAINT, b'\x02' + b''.join(n.to_bytes(4, 'big') for n in (10, 20, 30, 40)), watcher
        )
        stroke = self.last(watcher, Outgoing.PAINT)
        self.assertEqual(
            [stroke.byte(), stroke.int(), stroke.int()] + [stroke.int() for _ in range(4)],
            [2, player.id, 0x56C93E, 10, 20, 30, 40],
        )
        await self.use(mouse, 2616)
        self.assertEqual(self.last(mouse, Outgoing.WALLPAPER).utf(), 'elisah')
        self.assertEqual(player.consumables[2616], 1)
        await self.use(mouse, 2239, watcher)
        shown = self.last(watcher, Outgoing.PAINT)
        self.assertEqual((shown.byte(), shown.int(), shown.int()), (4, player.id, player.inventory.cheese))
        await self.use(mouse, 2259, watcher)
        self.assertEqual(self.last(watcher, Outgoing.PAINT).byte(), 5)

    async def test_chests_present_and_balloon(self):
        mouse = await self.connect('Mouse')
        player = self.player('Mouse')
        player.consumables.update({2490: 5, 2498: 1, 35: 1})
        await self.use(mouse, 35)
        self.assertEqual(player.consumables[35], 1)
        for _ in range(5):
            await self.use(mouse, 2490)
        account = self.accounts.get('Mouse')
        self.assertEqual(
            (sorted(account.rewards['titles']), sorted(account.rewards['badges'])), ([377, 607], [69, 522])
        )
        self.assertIn(30154, player.inventory.clothing)
        player.consumables[2490] = 1
        await self.use(mouse, 2490)
        self.assertEqual(player.consumables[2257], 40)
        await self.use(mouse, 35)
        self.assertIn(self.last(mouse, Outgoing.BADGE_BALLOON).rest()[-2:], [b'\x00\x45', b'\x02\x0a'])
        await self.use(mouse, 2498)
        self.assertEqual(sum(player.consumables.get(i, 0) for i in (800, 2257, 2497)) > 40, True)

    async def test_letter_with_gift(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        me, other = self.player('Mouse'), self.player('Friend')
        me.consumables.update({30: 2, 23: 3})
        gift = b'\x01' + (23).to_bytes(4, 'big') + (2).to_bytes(2, 'big')
        body = utf('Friend#1234') + b'\x01' + gift + b'\x05\x06\x01\x00\x07'
        await self.send(mouse, Incoming.SEND_LETTER, body, friend)
        letter = self.last(friend, Outgoing.LETTER)
        self.assertEqual(
            (letter.utf(), bool(letter.utf()), letter.byte(), letter.byte(), letter.int(), letter.short()),
            ('Mouse#1234', True, 1, 1, 23, 2),
        )
        self.assertEqual(letter.rest(), b'\x05\x06\x01\x00\x07')
        self.assertEqual((me.consumables[30], me.consumables[23], other.consumables[23]), (1, 1, 2))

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

        await self.send(mouse, Incoming.TRADE_CHANGE_ITEM, b'\x00\x00\x01\x00', friend)
        self.assertEqual(self.count(friend, Outgoing.TRADE_ITEM), 0)
        await self.send(mouse, Incoming.TRADE_CHANGE_ITEM, b'\x00\x17\x01\x01', friend)
        offer = self.last(friend, Outgoing.TRADE_ITEM)
        self.assertEqual((offer.bool(), offer.short(), offer.bool(), offer.byte()), (False, 23, True, 4))
        await self.send(mouse, Incoming.TRADE_CHANGE_ITEM, b'\x00\x17\x00\x00', friend)
        await self.send(friend, Incoming.TRADE_CHANGE_ITEM, b'\x00\x02\x01\x00', mouse)

        await self.send(mouse, Incoming.TRADE_READY, b'\x01', friend)
        ready = self.last(friend, Outgoing.TRADE_READY)
        self.assertEqual((ready.byte(), ready.bool()), (0, True))
        await self.send(friend, Incoming.TRADE_READY, b'\x01', mouse)
        self.assertEqual((self.count(mouse, Outgoing.TRADE_DONE), self.count(friend, Outgoing.TRADE_DONE)), (1, 1))
        self.assertEqual((me.consumables, other.consumables), ({0: 10, 23: 1, 2: 1}, {0: 10, 23: 3}))
        self.assertEqual(self.accounts.get('Friend').consumables, {0: 10, 23: 3})
        self.assertIsNone(me.trade)

    async def test_trade_declined_and_refused(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'), friend)
        await self.send(friend, Incoming.TRADE_DECLINE, utf('Mouse#1234') + b'\x00', mouse)
        refused = self.last(mouse, Outgoing.TRADE_CANCELLED)
        self.assertEqual((refused.utf(), refused.byte()), ('Friend#1234', 1))
        self.assertFalse(self.world.trade_requests)

        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'), friend)
        await self.send(friend, Incoming.TRADE_REQUEST, utf('Mouse#1234'), mouse)
        await self.send(friend, Incoming.TRADE_DECLINE, utf('Mouse#1234') + b'\x00', mouse)
        ended = self.last(mouse, Outgoing.TRADE_CANCELLED)
        self.assertEqual((ended.utf(), ended.byte()), ('Friend#1234', 2))
        self.assertIsNone(self.player('Mouse').trade)

        await self.send(friend, Incoming.JOIN_ROOM, utf('') + utf('elsewhere') + utf('') + b'\x00')
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Friend#1234'))
        self.assertEqual(self.last(mouse, Outgoing.TRADE_CANCELLED).rest()[-1], 3)
        await self.send(mouse, Incoming.TRADE_REQUEST, utf('Nobody'))
        self.assertEqual(self.last(mouse, Outgoing.TRADE_CANCELLED).rest()[-1], 6)


if __name__ == '__main__':
    unittest.main()
