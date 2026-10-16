import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game import communities
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.shop.catalog import Catalog

import support
from support import Client, block, utf

CATALOG = Catalog.load()


class CommunityTest(unittest.IsolatedAsyncioTestCase):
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

    async def connect(self, name: str, language: str, room: str = '1') -> Client:
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LANGUAGE, utf(language))
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf('') + utf('') + utf(room)))
        client.joined = await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client

    async def test_language_list_and_choice(self):
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LANGUAGE_LIST)
        listed = await client.wait_for(Outgoing.LANGUAGE_LIST)
        entries = [(listed.utf(), listed.utf(), listed.utf()) for _ in range(listed.short())]
        self.assertEqual(len(entries), len(communities.LANGUAGES))
        self.assertIn(('br', 'Português (Brasil)', 'BR'), entries)
        await client.send(Incoming.LANGUAGE, utf('pt-BR'))
        chosen = await client.wait_for(Outgoing.LANGUAGE_OK)
        self.assertEqual((chosen.utf(), chosen.utf(), chosen.bool()), ('br', 'BR', False))
        await client.send(Incoming.LANGUAGE, utf('ar'))
        chosen = await client.wait_for(Outgoing.LANGUAGE_OK)
        self.assertEqual((chosen.utf(), chosen.utf(), chosen.bool()), ('ar', 'SA', True))
        await client.send(Incoming.LANGUAGE, utf('klingon'))
        self.assertEqual((await client.wait_for(Outgoing.LANGUAGE_OK)).utf(), 'en')

    async def test_communities_have_their_own_rooms(self):
        english = await self.connect('Anglo', 'en')
        brazilian = await self.connect('Brasileiro', 'br')
        self.assertIsNot(self.world.find_player('*Anglo').room, self.world.find_player('*Brasileiro').room)
        packet = (await self.connect('Outro', 'br')).joined
        self.assertEqual((packet.bool(), packet.utf(), packet.utf()), (True, 'br-1', 'BR'))
        self.assertIs(self.world.find_player('*Outro').room, self.world.find_player('*Brasileiro').room)

        await english.send(Incoming.ROOM_LIST, bytes([1]))
        listing = await english.wait_for(Outgoing.ROOM_LIST)
        listing.take(listing.byte() + 1)
        rooms = []
        while listing.rest():
            listing.byte()
            rooms.append((listing.utf(), listing.utf(), listing.utf()))
            listing.take(5)
        self.assertEqual(rooms, [('en', 'GB', '1')])

        await english.send(Incoming.JOIN_ROOM, utf('') + utf('br-1') + utf(''))
        await english.settle()
        self.assertEqual(self.world.find_player('*Anglo').room.name, 'br-1')
        await brazilian.send(Incoming.JOIN_ROOM, utf('br') + utf('*shared') + utf(''))
        await english.send(Incoming.JOIN_ROOM, utf('en') + utf('*shared') + utf(''))
        await english.settle()
        self.assertIs(self.world.find_player('*Anglo').room, self.world.find_player('*Brasileiro').room)


if __name__ == '__main__':
    unittest.main()
