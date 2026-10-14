import os
import tempfile
import time
import unittest
import zlib

import support
from support import Client, block, utf
from accounts import Accounts
from catalog import Catalog
from maps import CustomMap, Maps
from opcodes import Incoming, Outgoing
from protocol import PacketReader
from room import HURRY_SECONDS, RACING_ROUNDS

RACING_ROUND_SECONDS = 60
from server import start
from world import World

CATALOG = Catalog.load()
XML = '<C><P /><Z><S><S L="800" H="40" X="400" Y="380" T="0" P="0,0,0.3,0.2,0,0,0,0" /></S><D><T X="700" Y="360" />' \
      '<F X="100" Y="360" /><DS X="400" Y="300" /></D><O /></Z></C>'


def read_new_map(packet: PacketReader):
    code, _, round_code = packet.int(), packet.short(), packet.byte()
    length = packet.int()
    xml = zlib.decompress(bytes(packet.take(length))).decode() if length else ''
    return code, round_code, xml, packet.utf(), packet.byte()


class MapsFolderTest(unittest.TestCase):
    def test_load(self):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, '@744038.xml'), 'w', encoding='utf-8') as f:
            f.write(XML)
        with open(os.path.join(folder, '@5.xml'), 'w', encoding='utf-8') as f:
            f.write(XML)
        with open(os.path.join(folder, 'notes.txt'), 'w', encoding='utf-8') as f:
            f.write('ignored')
        with open(os.path.join(folder, 'index.json'), 'w', encoding='utf-8') as f:
            f.write('{"744038": {"author": "Kay#0095", "category": 17}}')
        maps = Maps.load(folder)
        self.assertEqual(sorted(maps.by_code), [5, 744038])
        self.assertEqual((maps.get(744038).author, maps.get(744038).category), ('Kay#0095', 17))
        self.assertEqual([custom.code for custom in maps.racing()], [744038])
        self.assertEqual(Maps.load(os.path.join(folder, 'missing')).by_code, {})


class RacingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        maps = Maps({code: CustomMap(code, XML, f'Author{code}', category)
                     for code, category in ((1001, 17), (1002, 27), (1003, 37), (2001, 0))})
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

    async def join(self, name: str, room: str = 'racing1') -> Client:
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf('') + utf('') + utf('')))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.send(Incoming.JOIN_ROOM, utf('') + utf(room) + utf(''))
        await client.settle()
        return client

    def last(self, client: Client, code):
        return [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code][-1]

    async def finish(self, client: Client, round_code: int) -> None:
        await client.send(Incoming.GOT_CHEESE, round_code.to_bytes(4, 'big'))
        await client.send(Incoming.ENTERED_HOLE, b'\x00' + round_code.to_bytes(4, 'big'))
        await client.settle()

    async def test_racing_room_plays_racing_maps_without_shaman(self):
        first = await self.join('First')
        second = await self.join('Second')
        room = self.world.rooms['racing1']
        self.assertEqual(room.mode, 'racing')
        room.skip_to_map(room.pick_map())
        await first.settle()
        code, _, xml, author, category = read_new_map(self.last(second, Outgoing.NEW_MAP))
        self.assertIn(code, (1001, 1002, 1003))
        self.assertEqual((xml, author, category), (XML, f'Author{code}', 17))
        self.assertFalse(any(p.is_shaman for p in room.players))
        self.assertAlmostEqual(room.round_ends_at - time.monotonic(), RACING_ROUND_SECONDS, delta=2)
        counter = self.last(second, Outgoing.ROUND_COUNTER)
        self.assertEqual((counter.byte(), counter.int()), (room.game_round, 0))
        for _ in range(20):
            self.assertIn(room.pick_map(), (1001, 1002, 1003))

    async def test_points_hurry_and_game_end(self):
        clients = [await self.join(name) for name in ('Aa', 'Bb', 'Cc', 'Dd')]
        room = self.world.rooms['racing1']
        room.skip_to_map(1001)
        await clients[0].settle()
        for client in clients:
            client.received.clear()
        round_code = room.round_code
        await self.finish(clients[0], round_code)
        self.assertGreater(room.round_ends_at - time.monotonic(), HURRY_SECONDS + 5)
        await self.finish(clients[1], round_code)
        self.assertLessEqual(room.round_ends_at - time.monotonic(), HURRY_SECONDS)
        self.assertEqual(self.last(clients[3], Outgoing.ROUND_TIME).short(), HURRY_SECONDS)
        await self.finish(clients[2], round_code)
        players = {p.name: p.score for p in room.players}
        self.assertEqual((players['*Aa'], players['*Bb'], players['*Cc'], players['*Dd']), (4, 3, 2, 0))

        room.game_round = RACING_ROUNDS - 1
        room.end_racing_round()
        await clients[0].settle()
        messages = [PacketReader(p[2:]).utf() for p in clients[3].received if (p[0], p[1]) == Outgoing.MESSAGE]
        self.assertTrue(any('*Aa' in m and 'wins the game' in m for m in messages))
        self.assertEqual((room.game_round, [p.score for p in room.players]), (0, [0, 0, 0, 0]))

    async def test_np_loads_an_extracted_map_anywhere(self):
        client = await self.join('Mouse', room='2')
        room = self.world.rooms['2']
        self.assertEqual(room.mode, 'normal')
        room.skip_to_map(2001)
        await client.settle()
        code, _, xml, author, category = read_new_map(self.last(client, Outgoing.NEW_MAP))
        self.assertEqual((code, xml, author, category), (2001, XML, 'Author2001', 0))
        room.skip_to_map(5)
        await client.settle()
        self.assertEqual(read_new_map(self.last(client, Outgoing.NEW_MAP))[2], '')


if __name__ == '__main__':
    unittest.main()
