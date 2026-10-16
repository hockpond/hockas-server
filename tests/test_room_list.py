import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.shop.catalog import Catalog

import support
from support import Client, block, utf

CATALOG = Catalog.load()


class RoomListTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG)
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

    async def room_list(self, client: Client, mode: int):
        client.received.clear()
        await client.send(Incoming.ROOM_LIST, bytes([mode]))
        packet = await client.wait_for(Outgoing.ROOM_LIST)
        modes = [packet.byte() for _ in range(packet.byte())]
        selected, rooms = packet.byte(), []
        while packet.rest():
            self.assertEqual(packet.byte(), 0)
            community, flag, name = packet.utf(), packet.utf(), packet.utf()
            rooms.append((name, packet.short(), packet.byte(), packet.bool(), packet.bool()))
            self.assertEqual((community, flag), ('en', 'GB'))
        return modes, selected, rooms

    async def test_lists_rooms_of_the_mode(self):
        racer = await self.join('Racer', 'racing2')
        await self.join('Other', 'racing2')
        await self.join('Mouse', '5')
        await self.join('Hidden', '*strm_hidden')
        modes, selected, rooms = await self.room_list(racer, 0)
        self.assertEqual(modes, [1, 3, 8, 9, 2, 10])
        self.assertEqual(selected, 9)
        self.assertEqual([room[:2] for room in rooms], [('racing2', 2), ('racing1', 0)])
        _, selected, rooms = await self.room_list(racer, 1)
        self.assertEqual(selected, 1)
        self.assertEqual([room[:2] for room in rooms], [('5', 1), ('1', 0)])
        _, selected, rooms = await self.room_list(racer, 2)
        self.assertEqual((selected, [room[0] for room in rooms]), (2, ['bootcamp1']))


if __name__ == '__main__':
    unittest.main()
