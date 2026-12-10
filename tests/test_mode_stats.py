import time
import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import CustomMap, Maps
from server.game.room import RACING_ROUNDS
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog

import support
from support import Client, block, client_hash, utf

PASSWORD = 'not-a-real-password'
XML = '<C><P /><Z><S /><D><T X="700" Y="360" /><F X="100" Y="360" /><DS X="400" Y="300" /></D><O /></Z></C>'


def legacy_fields(packet: PacketReader):
    return packet.utf().split('\x01')


class ModeStatsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        maps = Maps(
            {
                1001: CustomMap(1001, XML, 'A', 17),
                1801: CustomMap(1801, XML, 'A', 18),
                1301: CustomMap(1301, XML, 'A', 3),
            }
        )
        self.accounts = Accounts(support.temp_db_path(self))
        self.world = World(self.accounts, Catalog.load(), maps)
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
        self.accounts.create(name, '', client_hash(PASSWORD))
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.LOGIN, block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(room)))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client

    async def new_round(self, room_name: str, map_code: int) -> int:
        room = self.world.rooms['en-' + room_name]
        room.skip_to_map(map_code)
        await self.clients[0].settle()
        for client in self.clients:
            client.received.clear()
        return room.round_code

    async def finish(self, client: Client, round_code: int) -> None:
        await client.send(Incoming.GOT_CHEESE, round_code.to_bytes(4, 'big'))
        await client.send(Incoming.ENTERED_HOLE, b'\x00' + round_code.to_bytes(4, 'big'))
        await client.settle()

    def stats(self, name: str) -> dict:
        return self.accounts.get(name).stats

    def received(self, client: Client, code):
        return [PacketReader(p[2:]) for p in client.received if (p[0], p[1]) == code]

    async def test_racing(self):
        clients = [await self.join(name, 'racing1') for name in ('Aa', 'Bb', 'Cc')]
        before = {name: self.stats(name) for name in ('Aa', 'Bb', 'Cc')}
        round_code = await self.new_round('racing1', 1001)
        await self.finish(clients[0], round_code)
        await self.finish(clients[1], round_code)
        delta = {
            name: {k: v - before[name][k] for k, v in self.stats(name).items() if k.startswith('racing')}
            for name in before
        }
        self.assertEqual(
            delta['Aa'], {'racing_rounds': 1, 'racing_finished': 1, 'racing_firsts': 1, 'racing_podiums': 1}
        )
        self.assertEqual(
            delta['Bb'], {'racing_rounds': 1, 'racing_finished': 1, 'racing_firsts': 0, 'racing_podiums': 1}
        )
        self.assertEqual(
            delta['Cc'], {'racing_rounds': 1, 'racing_finished': 0, 'racing_firsts': 0, 'racing_podiums': 0}
        )
        self.assertEqual(self.accounts.get('Aa').firsts, 1)

    async def test_survivor(self):
        clients = [await self.join(name, 'survivor1') for name in ('Aa', 'Bb', 'Cc')]
        room = self.world.rooms['en-survivor1']
        round_code = await self.new_round('survivor1', 5)
        before = {name: self.stats(name) for name in ('Aa', 'Bb', 'Cc')}
        shaman = next(p for p in room.players if p.is_shaman)
        victim, survivor = [p for p in room.players if not p.is_shaman]
        xp_before = self.accounts.get(survivor.name).xp
        victim_client = clients[[p.name for p in room.players].index(victim.name)]
        await victim_client.send(Incoming.DIED, round_code.to_bytes(4, 'big') + b'\x00')
        await victim_client.settle()
        self.assertEqual(victim.score, 1)
        room.end_round()
        self.assertEqual(survivor.score, 10)

        def delta(player):
            name = player.name.split('#')[0]
            return {
                k: v - before[name][k]
                for k, v in self.stats(name).items()
                if k in ('survivor_kills', 'survivor_survived')
            }

        self.assertEqual(delta(shaman), {'survivor_kills': 1, 'survivor_survived': 0})
        self.assertEqual(delta(victim), {'survivor_kills': 0, 'survivor_survived': 0})
        self.assertEqual(delta(survivor), {'survivor_kills': 0, 'survivor_survived': 1})
        self.assertEqual(before[shaman.name.split('#')[0]]['survivor_shaman'], 1)
        self.assertEqual([before[name]['survivor_rounds'] for name in ('Aa', 'Bb', 'Cc')], [2, 1, 1])
        self.assertEqual(self.accounts.get(survivor.name).xp - xp_before, 20)

    async def test_defilante(self):
        clients = [await self.join(name, 'defilante1') for name in ('Aa', 'Bb', 'Cc')]
        room = self.world.rooms['en-defilante1']
        before = self.stats('Aa')
        round_code = await self.new_round('defilante1', 1801)
        for _ in range(2):
            await clients[0].send(Incoming.DEFILANTE_BONUS, (7).to_bytes(4, 'big'))
        await clients[0].settle()
        scores = self.received(clients[1], Outgoing.PLAYER_SCORE)
        self.assertEqual(len(scores), 1)
        self.assertEqual((scores[0].int(), scores[0].short()), (self.world.find_player('Aa').id, 1))
        await self.finish(clients[0], round_code)
        self.assertLessEqual(room.round_ends_at - time.monotonic(), 20)
        after = self.stats('Aa')
        self.assertEqual(
            (
                after['defilante_rounds'] - before['defilante_rounds'],
                after['defilante_finished'] - before['defilante_finished'],
                after['defilante_points'] - before['defilante_points'],
            ),
            (1, 1, 5),
        )
        self.assertEqual(self.accounts.get('Aa').firsts, 0)
        room.game_round = RACING_ROUNDS - 1
        room.end_game_round()
        self.assertEqual(self.accounts.get('Aa').firsts, 1)

    async def test_bootcamp_counts_alone(self):
        client = await self.join('Aa', 'bootcamp1')
        round_code = await self.new_round('bootcamp1', 1301)
        await self.finish(client, round_code)
        self.assertEqual(self.stats('Aa')['bootcamp'], 1)
        unlocked = [legacy_fields(p) for p in self.received(client, Outgoing.LEGACY)]
        self.assertIn(['\x08\x0e', str(self.world.find_player('Aa').id), '256', '1', '0'], unlocked)

    async def test_profile_shows_mode_stats_badges_and_title_stars(self):
        client = await self.join('Aa', 'room2')
        self.accounts.add_mode_stats('Aa', {'racing_firsts': 10000, 'bootcamp': 1001, 'survivor_kills': 5})
        await client.send(Incoming.COMMAND, utf('profil'))
        profile = await client.wait_for(Outgoing.PROFILE)
        profile.utf(), profile.int(), profile.int(), profile.byte(), profile.byte(), profile.utf(), profile.utf()
        stats = [profile.int() for _ in range(10)]
        self.assertEqual(stats[5], 1001)
        profile.short()
        titles = dict((profile.short(), profile.byte()) for _ in range(profile.short()))
        self.assertEqual((titles[256], titles[286]), (2, 1))
        profile.utf(), profile.short()
        badges = [profile.short() for _ in range(profile.short())][::2]
        self.assertIn(126, badges)
        self.assertNotIn(122, badges)
        entries = [(profile.byte(), profile.int(), profile.int(), profile.short()) for _ in range(profile.byte())]
        self.assertEqual([entry[0] for entry in entries], [30, 31, 32, 33, 26, 27, 28, 29, 42, 43, 44])
        self.assertIn((32, 10000, 10000, 126), entries)
        self.assertIn((28, 5, 20000, 122), entries)


if __name__ == '__main__':
    unittest.main()
