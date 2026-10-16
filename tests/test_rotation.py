import asyncio
import time
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import ROTATIONS, VANILLA, CustomMap, Maps, round_seconds, shamans
from server.game.room import VANILLA_MAPS
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, block, utf

CATALOG = Catalog.load()
XML = '<C><P /><Z><S /><D /><O /></Z></C>'
CATEGORY_OF = {
    1100: 0,
    1101: 1,
    1104: 4,
    1105: 5,
    1106: 6,
    1107: 7,
    1108: 8,
    1109: 9,
    1166: 66,
    1203: 3,
    1213: 13,
    1210: 10,
    1211: 11,
    1224: 24,
    1218: 18,
    1217: 17,
}


class RotationRulesTest(unittest.TestCase):
    def test_rules_from_the_wiki(self):
        self.assertEqual(
            [shamans(c) for c in (VANILLA, 0, 4, 7, 8, 10, 11, 24, 17, 3, 18)], [1, 1, 1, 0, 2, 1, 0, 2, 0, 0, 0]
        )
        self.assertEqual(
            [round_seconds(c) for c in (VANILLA, 5, 17, 3, 13, 10, 24, 18)], [120, 120, 60, 360, 360, 90, 90, 120]
        )
        self.assertEqual(len(ROTATIONS['normal']), 11)


class RotationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        maps = Maps({code: CustomMap(code, XML, 'A', category) for code, category in CATEGORY_OF.items()})
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG, maps)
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

    async def join(self, name: str, room: str) -> Client:
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf('') + utf('') + utf('')))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.send(Incoming.JOIN_ROOM, utf('') + utf(room) + utf(''))
        await client.settle()
        return client

    def category(self, room, code):
        return CATEGORY_OF.get(code, VANILLA)

    async def test_normal_rotation_order(self):
        await self.join('Mouse', 'rotation')
        room = self.world.rooms['en-rotation']
        room.rotation_slot = -1
        picked = [self.category(room, room.pick_map()) for _ in range(11)]
        self.assertIn(picked[0], (0, 1))
        self.assertEqual(picked[1:], [VANILLA, 4, 9, 5, picked[5], VANILLA, 8, 6, 7, 66])
        self.assertIn(picked[5], (0, 1))

    async def test_modes_only_play_their_categories(self):
        expected = {'bootcamp1': {3, 13}, 'survivor1': {10, 11, 24}, 'defilante1': {18}, 'vanilla1': {VANILLA}}
        for name, categories in expected.items():
            await self.join(name.title(), name)
            room = self.world.rooms['en-' + name]
            room.map_code = 0
            self.assertEqual({self.category(room, room.pick_map()) for _ in range(20)}, categories, name)

    async def test_empty_slot_falls_back_to_vanilla(self):
        self.world.maps = Maps({})
        await self.join('Mouse', 'empty')
        room = self.world.rooms['en-empty']
        self.assertTrue(all(room.pick_map() in VANILLA_MAPS for _ in range(11)))

    async def test_shamans_and_round_time_follow_the_map(self):
        clients = [await self.join(name, 'shamans') for name in ('Aa', 'Bb', 'Cc')]
        room = self.world.rooms['en-shamans']
        for code, count, seconds in ((1108, 2, 120), (1107, 0, 120), (1104, 1, 120)):
            room.skip_to_map(code)
            await clients[0].settle()
            self.assertEqual(sum(p.is_shaman for p in room.players), count, code)
            self.assertAlmostEqual(room.round_ends_at - time.monotonic(), seconds, delta=2)
            info = [PacketReader(p[2:]) for p in clients[2].received if (p[0], p[1]) == Outgoing.SHAMAN_INFO][-1]
            ids = {info.int(), info.int()} - {0}
            self.assertEqual(ids, {p.id for p in room.players if p.is_shaman})

    async def test_bootcamp_respawns_and_never_ends_early(self):
        client = await self.join('Mouse', 'bootcamp1')
        room = self.world.rooms['en-bootcamp1']
        room.skip_to_map(1203)
        await client.settle()
        self.assertAlmostEqual(room.round_ends_at - time.monotonic(), 360, delta=2)
        player = room.players[0]
        client.received.clear()
        await client.send(Incoming.DIED, room.round_code.to_bytes(4, 'big') + b'\x00')
        await client.settle()
        self.assertTrue(player.is_dead)
        self.assertFalse(room.round_over.is_set())
        await asyncio.sleep(2.3)
        self.assertTrue(player.is_playing)
        self.assertIn(Outgoing.PLAYER_JOINED, [(p[0], p[1]) for p in client.received])


if __name__ == '__main__':
    unittest.main()
