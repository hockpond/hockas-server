import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.maps import TRIBE_HOUSE, CustomMap
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing, Tribulle
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog
from server.tribes.requests import CREATION_COST
from server.tribes.store import ALL_RIGHTS, History, Right

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
CHIEF_RANK = '${trad#TG_9}'


def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))


def request(code: int, sequence: int, *fields) -> bytes:
    body = code.to_bytes(2, 'big') + sequence.to_bytes(4, 'big')
    for value in fields:
        body += utf(value) if isinstance(value, str) else value
    return body


def byte(value: int) -> bytes:
    return value.to_bytes(1, 'big')


def integer(value: int) -> bytes:
    return value.to_bytes(4, 'big', signed=True)


def read_info(packet: PacketReader) -> tuple:
    return packet.utf(), packet.int(), packet.utf(), packet.int(), packet.utf(), packet.int()


def read_connection_tribe(packet: PacketReader) -> tuple:
    packet.byte(), packet.int()
    packet.int(), packet.utf(), packet.byte(), packet.int(), packet.byte(), packet.byte(), packet.int(), packet.utf()
    packet.int()
    assert (packet.short(), packet.short()) == (0, 0)
    return read_info(packet)


def read_tribe(packet: PacketReader) -> dict:
    tribe = dict(id=packet.int(), name=packet.utf(), greeting=packet.utf(), house=packet.int())
    tribe['members'] = [
        dict(
            id=packet.int(),
            name=packet.utf(),
            gender=packet.byte(),
            avatar=packet.int(),
            last=packet.int(),
            rank=packet.byte(),
            service=packet.int(),
            room=packet.utf(),
        )
        for _ in range(packet.short())
    ]
    tribe['ranks'] = [(packet.utf(), packet.int()) for _ in range(packet.short())]
    assert not packet.rest()
    return tribe


class TribeTest(unittest.IsolatedAsyncioTestCase):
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

    async def connect(self, name: str, cheese: int = 0) -> Client:
        if not self.accounts.get(name):
            self.accounts.create(name, '', client_hash(PASSWORD))
        self.accounts.save_inventory(name, cheese, 0, {})
        client = await Client(self.port).__aenter__()
        self.clients.append(client)
        await client.send(Incoming.HANDSHAKE, b'')
        await client.send(Incoming.LOGIN, login_body(name))
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.settle()
        return client

    async def send(self, client: Client, code: int, sequence: int, *fields) -> None:
        await client.send(Incoming.TRIBULLE, request(code, sequence, *fields))
        await client.settle()

    def tribulle(self, client: Client, code: int):
        found = []
        for packet in client.received:
            if (packet[0], packet[1]) == Outgoing.TRIBULLE:
                reader = PacketReader(packet[2:])
                if reader.short() == code:
                    found.append(reader)
        return found

    def last(self, client: Client, code: int) -> PacketReader:
        packets = self.tribulle(client, code)
        self.assertTrue(packets, f'no tribulle {code}')
        return packets[-1]

    def outcome(self, client: Client, code: int) -> int:
        reply = self.last(client, code)
        reply.int()
        return reply.byte()

    def messages(self, client: Client) -> list:
        return [PacketReader(p[2:]).utf() for p in client.received if (p[0], p[1]) == Outgoing.MESSAGE]

    async def command(self, client: Client, text: str) -> None:
        await client.send(Incoming.COMMAND, utf(text))
        await client.settle()

    async def tribe_with_member(self):
        chief = await self.connect('Chief', cheese=CREATION_COST)
        await self.send(chief, Tribulle.CREATE_TRIBE, 1, 'Cheesers')
        mouse = await self.connect('Mouse')
        await self.send(chief, Tribulle.INVITE_TO_TRIBE, 2, 'Mouse')
        await self.send(mouse, Tribulle.ANSWER_TRIBE_INVITE, 3, 'Chief#1234', byte(1))
        return chief, mouse

    async def test_create(self):
        poor = await self.connect('Poor', cheese=CREATION_COST - 1)
        await self.send(poor, Tribulle.CREATE_TRIBE, 1, 'Cheesers')
        self.assertEqual(self.outcome(poor, Tribulle.CREATE_TRIBE_RESULT), Tribulle.NOT_ENOUGH_CHEESE)

        chief = await self.connect('Chief', cheese=CREATION_COST + 3)
        await self.send(chief, Tribulle.CREATE_TRIBE, 1, '<b>')
        self.assertEqual(self.outcome(chief, Tribulle.CREATE_TRIBE_RESULT), Tribulle.INVALID_NAME)
        await self.send(chief, Tribulle.CREATE_TRIBE, 2, ' Cheesers ')
        self.assertEqual(self.outcome(chief, Tribulle.CREATE_TRIBE_RESULT), Tribulle.SUCCESS)
        name, tribe_id, greeting, house, rank, rights = read_info(self.last(chief, Tribulle.TRIBE_INFO))
        self.assertEqual((name, greeting, house, rank, rights), ('Cheesers', '', 0, CHIEF_RANK, ALL_RIGHTS))
        self.assertEqual((await chief.wait_for(Outgoing.SHOP_CURRENCY)).int(), 3)
        self.assertEqual(self.accounts.get('Chief').shop_cheese, 3)
        await self.send(chief, Tribulle.CREATE_TRIBE, 3, 'Other')
        self.assertEqual(self.outcome(chief, Tribulle.CREATE_TRIBE_RESULT), Tribulle.ALREADY_IN_TRIBE)

        rich = await self.connect('Rich', cheese=CREATION_COST)
        await self.send(rich, Tribulle.CREATE_TRIBE, 1, 'cheesers')
        self.assertEqual(self.outcome(rich, Tribulle.CREATE_TRIBE_RESULT), Tribulle.NAME_TAKEN)

        await chief.__aexit__()
        self.clients.remove(chief)
        await rich.settle()
        again = await self.connect('Chief')
        self.assertEqual(read_connection_tribe(self.last(again, Tribulle.CONNECTION_INFO))[:2], ('Cheesers', tribe_id))

        await again.send(Incoming.COMMAND, utf('profil Chief'))
        profile = await again.wait_for(Outgoing.PROFILE)
        profile.utf(), profile.int(), profile.int(), profile.byte(), profile.byte()
        self.assertEqual(profile.utf(), 'Cheesers')

    async def test_invite_join_chat_and_window(self):
        chief, mouse = await self.tribe_with_member()
        self.assertEqual(self.last(mouse, Tribulle.TRIBE_INVITATION).utf(), 'Chief#1234')
        self.assertEqual(self.outcome(mouse, Tribulle.ANSWER_TRIBE_INVITE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4], '${trad#tribu.nouv}')
        self.assertEqual(self.last(chief, Tribulle.TRIBE_MEMBER_JOINED).utf(), 'Mouse#1234')
        answered = self.last(chief, Tribulle.TRIBE_INVITE_ANSWERED)
        self.assertEqual((answered.utf(), answered.byte()), ('Mouse#1234', 1))

        await self.send(chief, Tribulle.SEND_TRIBE_MESSAGE, 4, 'hello')
        self.assertEqual(self.outcome(chief, Tribulle.TRIBE_MESSAGE_RESULT), Tribulle.SUCCESS)
        said = self.last(mouse, Tribulle.TRIBE_MESSAGE)
        self.assertEqual((said.utf(), said.utf()), ('Chief#1234', 'hello'))

        outsider = await self.connect('Outsider')
        await self.send(outsider, Tribulle.SEND_TRIBE_MESSAGE, 1, 'hi')
        self.assertEqual(self.outcome(outsider, Tribulle.TRIBE_MESSAGE_RESULT), Tribulle.NOT_IN_TRIBE)
        await self.send(outsider, Tribulle.OPEN_TRIBE, 2, byte(1))
        self.assertEqual(self.outcome(outsider, Tribulle.OPEN_TRIBE_RESULT), Tribulle.NOT_IN_TRIBE)
        await self.send(mouse, Tribulle.INVITE_TO_TRIBE, 5, 'Outsider')
        self.assertEqual(self.outcome(mouse, Tribulle.INVITE_TO_TRIBE_RESULT), Tribulle.NO_RIGHTS)
        await self.send(chief, Tribulle.INVITE_TO_TRIBE, 6, 'Outsider')
        await self.send(chief, Tribulle.INVITE_TO_TRIBE, 7, 'Outsider')
        self.assertEqual(self.outcome(chief, Tribulle.INVITE_TO_TRIBE_RESULT), Tribulle.PROPOSAL_PENDING)
        await self.send(outsider, Tribulle.ANSWER_TRIBE_INVITE, 3, 'Chief#1234', byte(0))
        answered = self.last(chief, Tribulle.TRIBE_INVITE_ANSWERED)
        self.assertEqual((answered.utf(), answered.byte()), ('Outsider#1234', 0))
        await self.send(outsider, Tribulle.ANSWER_TRIBE_INVITE, 4, 'Chief#1234', byte(1))
        self.assertEqual(self.outcome(outsider, Tribulle.ANSWER_TRIBE_INVITE_RESULT), Tribulle.IMPOSSIBLE)

        await self.send(chief, Tribulle.OPEN_TRIBE, 8, byte(0))
        self.assertEqual(self.outcome(chief, Tribulle.OPEN_TRIBE_RESULT), Tribulle.SUCCESS)
        tribe = read_tribe(self.last(chief, Tribulle.TRIBE))
        self.assertEqual(tribe['name'], 'Cheesers')
        self.assertEqual(len(tribe['ranks']), 11)
        self.assertEqual([rights for _, rights in tribe['ranks']], [0, 0, 0, 0, 0, 32, 160, 416, 932, 2044, 2046])
        self.assertEqual(tribe['ranks'][0][0], '${trad#tribu.nouv}')
        self.assertEqual(tribe['ranks'][-1], (CHIEF_RANK, ALL_RIGHTS))
        self.assertEqual(
            {(m['name'], m['rank'], m['last'], m['service'], m['room']) for m in tribe['members']},
            {('Chief#1234', 10, 0, 4, 'en-1'), ('Mouse#1234', 0, 0, 4, 'en-1')},
        )

        await mouse.send(Incoming.JOIN_ROOM, utf('') + utf('cheese') + utf('') + b'\x00')
        await chief.settle()
        updated = self.last(chief, Tribulle.TRIBE_MEMBER_UPDATED)
        updated.int()
        self.assertEqual(updated.utf(), 'Mouse#1234')

        await mouse.__aexit__()
        self.clients.remove(mouse)
        await chief.settle()
        self.assertEqual(self.last(chief, Tribulle.TRIBE_MEMBER_DISCONNECTED).utf(), 'Mouse#1234')
        self.assertEqual(len(read_tribe(self.last(chief, Tribulle.TRIBE))['members']), 1)
        await self.send(chief, Tribulle.OPEN_TRIBE, 9, byte(1))
        offline = [m for m in read_tribe(self.last(chief, Tribulle.TRIBE))['members'] if m['name'] == 'Mouse#1234']
        self.assertEqual((offline[0]['service'], offline[0]['room']), (1, ''))
        self.assertGreater(offline[0]['last'], 0)
        mouse = await self.connect('Mouse')
        self.assertEqual(self.last(chief, Tribulle.TRIBE_MEMBER_CONNECTED).utf(), 'Mouse#1234')
        self.assertEqual(
            read_connection_tribe(self.last(mouse, Tribulle.CONNECTION_INFO))[:5],
            ('Cheesers', tribe['id'], '', 0, '${trad#tribu.nouv}'),
        )

    async def test_ranks_and_rights(self):
        chief, mouse = await self.tribe_with_member()
        await self.send(mouse, Tribulle.ASSIGN_TRIBE_RANK, 1, 'Chief#1234', byte(0))
        self.assertEqual(self.outcome(mouse, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.NO_RIGHTS)
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 4, 'Mouse#1234', byte(4))
        self.assertEqual(self.outcome(chief, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        changed = self.last(mouse, Tribulle.TRIBE_RANK_CHANGED)
        self.assertEqual((changed.utf(), changed.utf(), changed.utf()), ('Chief#1234', 'Mouse#1234', '${trad#TG_3}'))
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4:], ('${trad#TG_3}', 0))
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 5, 'Mouse#1234', byte(4))
        self.assertEqual(self.outcome(chief, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.RANK_UNCHANGED)
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 6, 'Mouse#1234', byte(10))
        self.assertEqual(self.outcome(chief, Tribulle.ASSIGN_TRIBE_RANK_RESULT), Tribulle.NO_RIGHTS)

        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 7, byte(4), integer(Right.INVITE), byte(0))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_RANK_PERMISSION_RESULT), Tribulle.SUCCESS)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[5], 1 << Right.INVITE)
        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 8, byte(10), integer(Right.INVITE), byte(1))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_RANK_PERMISSION_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 9, byte(0), integer(Right.INVITE), byte(0))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_RANK_PERMISSION_RESULT), Tribulle.IMPOSSIBLE)
        await self.connect('Friend')
        await self.send(mouse, Tribulle.INVITE_TO_TRIBE, 2, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.INVITE_TO_TRIBE_RESULT), Tribulle.SUCCESS)

        await self.send(chief, Tribulle.OPEN_TRIBE, 10, byte(1))
        await self.send(chief, Tribulle.ADD_TRIBE_RANK, 11, 'Elder')
        self.assertEqual(self.outcome(chief, Tribulle.ADD_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        ranks = read_tribe(self.last(chief, Tribulle.TRIBE))['ranks']
        self.assertEqual((len(ranks), ranks[1]), (12, ('Elder', 0)))
        await self.send(chief, Tribulle.ADD_TRIBE_RANK, 12, 'elder')
        self.assertEqual(self.outcome(chief, Tribulle.ADD_TRIBE_RANK_RESULT), Tribulle.NAME_TAKEN)
        await self.send(chief, Tribulle.RENAME_TRIBE_RANK, 13, byte(1), 'Wise')
        self.assertEqual(self.outcome(chief, Tribulle.RENAME_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        await self.send(chief, Tribulle.SWAP_TRIBE_RANKS, 14, byte(1), byte(2))
        self.assertEqual(self.outcome(chief, Tribulle.SWAP_TRIBE_RANKS_RESULT), Tribulle.SUCCESS)
        ranks = read_tribe(self.last(chief, Tribulle.TRIBE))['ranks']
        self.assertEqual([r[0] for r in ranks[:3]], ['${trad#tribu.nouv}', '${trad#TG_0}', 'Wise'])
        await self.send(chief, Tribulle.SWAP_TRIBE_RANKS, 15, byte(10), byte(11))
        self.assertEqual(self.outcome(chief, Tribulle.SWAP_TRIBE_RANKS_RESULT), Tribulle.IMPOSSIBLE)

        tribe = read_tribe(self.last(chief, Tribulle.TRIBE))
        position = next(m['rank'] for m in tribe['members'] if m['name'] == 'Mouse#1234')
        self.assertEqual(tribe['ranks'][position][0], '${trad#TG_3}')
        await self.send(chief, Tribulle.DELETE_TRIBE_RANK, 16, byte(position))
        self.assertEqual(self.outcome(chief, Tribulle.DELETE_TRIBE_RANK_RESULT), Tribulle.SUCCESS)
        tribe = read_tribe(self.last(chief, Tribulle.TRIBE))
        self.assertEqual(len(tribe['ranks']), 11)
        self.assertEqual(next(m['rank'] for m in tribe['members'] if m['name'] == 'Mouse#1234'), position - 1)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4], '${trad#TG_2}')

        await self.send(mouse, Tribulle.LEAVE_TRIBE, 3)
        await self.send(chief, Tribulle.DESIGNATE_TRIBE_CHIEF, 17, 'Nobody')
        self.assertEqual(self.outcome(chief, Tribulle.DESIGNATE_TRIBE_CHIEF_RESULT), Tribulle.IMPOSSIBLE)

    async def test_designate_chief_leave_kick_dissolve(self):
        chief, mouse = await self.tribe_with_member()
        await self.send(chief, Tribulle.LEAVE_TRIBE, 4)
        self.assertEqual(self.outcome(chief, Tribulle.LEAVE_TRIBE_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.KICK_TRIBE_MEMBER, 1, 'Chief#1234')
        self.assertEqual(self.outcome(mouse, Tribulle.KICK_TRIBE_MEMBER_RESULT), Tribulle.NO_RIGHTS)
        await self.send(chief, Tribulle.DESIGNATE_TRIBE_CHIEF, 5, 'Mouse#1234')
        self.assertEqual(self.outcome(chief, Tribulle.DESIGNATE_TRIBE_CHIEF_RESULT), Tribulle.SUCCESS)
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO))[4], CHIEF_RANK)
        self.assertEqual(read_info(self.last(chief, Tribulle.TRIBE_INFO))[4], '${trad#TG_8}')

        await self.send(chief, Tribulle.LEAVE_TRIBE, 6)
        self.assertEqual(self.outcome(chief, Tribulle.LEAVE_TRIBE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.TRIBE_MEMBER_LEFT).utf(), 'Chief#1234')
        self.assertIsNone(self.world.tribes.membership('Chief'))

        await self.send(mouse, Tribulle.INVITE_TO_TRIBE, 2, 'Chief')
        await self.send(chief, Tribulle.ANSWER_TRIBE_INVITE, 7, 'Mouse#1234', byte(1))
        await self.send(mouse, Tribulle.KICK_TRIBE_MEMBER, 3, 'Chief#1234')
        self.assertEqual(self.outcome(mouse, Tribulle.KICK_TRIBE_MEMBER_RESULT), Tribulle.SUCCESS)
        kicked = self.last(chief, Tribulle.TRIBE_MEMBER_KICKED)
        self.assertEqual((kicked.utf(), kicked.utf()), ('Chief#1234', 'Mouse#1234'))

        await self.send(mouse, Tribulle.TRIBE_HISTORY, 4, integer(0), integer(22))
        history = self.last(mouse, Tribulle.TRIBE_HISTORY_RESULT)
        self.assertEqual(history.int(), 4)
        entries = [(history.int(), history.int(), history.utf()) for _ in range(history.short())]
        self.assertEqual(history.int(), len(entries))
        self.assertEqual(
            [kind for _, kind, _ in entries],
            [
                History.KICKED,
                History.JOINED,
                History.LEFT,
                History.RANK_CHANGED,
                History.RANK_CHANGED,
                History.JOINED,
                History.CREATED,
            ],
        )
        self.assertEqual(entries[0][2], '{"auteur":"Mouse#1234","membreExclu":"Chief#1234"}')
        self.assertEqual(entries[-1][2], '{"auteur":"Chief#1234","tribu":"Cheesers"}')

        await self.send(mouse, Tribulle.DISSOLVE_TRIBE, 5)
        self.assertEqual(self.outcome(mouse, Tribulle.DISSOLVE_TRIBE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.TRIBE_MEMBER_LEFT).utf(), 'Mouse#1234')
        self.assertEqual(read_info(self.last(mouse, Tribulle.TRIBE_INFO)), ('', 0, '', 0, '', 0))
        self.assertIsNone(self.world.tribes.find('Cheesers'))

    async def test_greeting_and_several_chiefs(self):
        chief, mouse = await self.tribe_with_member()
        await self.send(chief, Tribulle.CHANGE_TRIBE_GREETING, 4, 'Welcome!')
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_GREETING_RESULT), Tribulle.SUCCESS)
        changed = self.last(mouse, Tribulle.TRIBE_GREETING_CHANGED)
        self.assertEqual((changed.utf(), changed.utf()), ('Chief#1234', 'Welcome!'))
        await self.send(chief, Tribulle.CHANGE_TRIBE_GREETING, 5, 'x' * 5001)
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_GREETING_RESULT), Tribulle.TOO_LONG)
        await self.send(mouse, Tribulle.CHANGE_TRIBE_GREETING, 1, 'mine')
        self.assertEqual(self.outcome(mouse, Tribulle.CHANGE_TRIBE_GREETING_RESULT), Tribulle.NO_RIGHTS)

        await self.send(chief, Tribulle.CHANGE_RANK_PERMISSION, 6, byte(5), integer(Right.CHIEF), byte(0))
        await self.send(chief, Tribulle.ASSIGN_TRIBE_RANK, 7, 'Mouse#1234', byte(5))
        await self.send(chief, Tribulle.DISSOLVE_TRIBE, 8)
        self.assertEqual(self.outcome(chief, Tribulle.DISSOLVE_TRIBE_RESULT), Tribulle.SEVERAL_CHIEFS)
        await self.send(chief, Tribulle.LEAVE_TRIBE, 9)
        self.assertEqual(self.outcome(chief, Tribulle.LEAVE_TRIBE_RESULT), Tribulle.SUCCESS)

    async def test_tribe_house(self):
        chief, mouse = await self.tribe_with_member()
        chief.received.clear()
        await chief.send(Incoming.ENTER_TRIBE_HOUSE)
        joined = await chief.wait_for(Outgoing.JOINED_ROOM)
        joined.bool()
        self.assertEqual(joined.utf(), '*\x03Cheesers')
        new_map = await chief.wait_for(Outgoing.NEW_MAP)
        self.assertEqual(new_map.int(), 0)
        new_map.short(), new_map.byte()
        self.assertGreater(len(new_map.take(new_map.int())), 0)
        new_map.utf()
        self.assertEqual(new_map.byte(), TRIBE_HOUSE)
        self.assertEqual((await chief.wait_for(Outgoing.ROUND_TIME)).short(), 0)

        stranger = await self.connect('Stranger')
        await stranger.send(Incoming.JOIN_ROOM, utf('') + utf('*\x03Cheesers') + utf('') + b'\x00')
        await stranger.settle()
        self.assertNotIn(self.world.find_player('Stranger'), self.world.rooms['*\x03Cheesers'].players)

        await self.command(mouse, 'inv Stranger')
        self.assertFalse([p for p in stranger.received if (p[0], p[1]) == Outgoing.TRIBE_HOUSE_INVITE])
        await self.command(chief, 'inv Stranger')
        invite = await stranger.wait_for(Outgoing.TRIBE_HOUSE_INVITE)
        self.assertEqual((invite.utf(), invite.utf()), ('Chief#1234', 'Cheesers'))
        self.assertIn('Stranger#1234', ''.join(self.messages(chief)))
        await stranger.send(Incoming.JOIN_TRIBE_HOUSE_INVITE, utf('Chief#1234'))
        self.assertEqual((await stranger.wait_for(Outgoing.JOINED_ROOM)).bool(), False)
        await stranger.settle()
        self.assertIn(self.world.find_player('Stranger'), self.world.rooms['*\x03Cheesers'].players)
        await self.command(chief, 'invkick Stranger')
        await stranger.settle()
        self.assertNotIn(self.world.find_player('Stranger'), self.world.rooms['*\x03Cheesers'].players)

        await self.command(chief, 'np @5')
        new_map = await chief.wait_for(Outgoing.NEW_MAP)
        self.assertEqual(new_map.int(), 5)
        await self.command(chief, 'np')
        self.assertEqual((await chief.wait_for(Outgoing.NEW_MAP)).int(), 0)
        await self.command(mouse, 'np @7')
        self.assertEqual(self.world.rooms['*\x03Cheesers'].map_code, 0)

        await self.send(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP, 9, integer(4321))
        legacy = [PacketReader(p[2:]).utf() for p in chief.received if (p[0], p[1]) == Outgoing.LEGACY]
        self.assertIn('\x10\x04\x0116', legacy)
        await self.send(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP, 10, integer(7))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP_RESULT), Tribulle.SUCCESS)
        await chief.settle()
        self.assertEqual(self.world.rooms['*\x03Cheesers'].map_code, 7)
        self.world.maps.by_code[4321] = CustomMap(4321, '<C><P /><Z><S /><D /><O /></Z></C>', 'Hockpond', 0)
        await self.send(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP, 10, integer(4321))
        self.assertEqual(self.outcome(chief, Tribulle.CHANGE_TRIBE_HOUSE_MAP_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.world.tribes.find('Cheesers').house_map, 4321)
        await chief.settle()
        self.assertEqual(self.world.rooms['*\x03Cheesers'].map_code, 4321)


if __name__ == '__main__':
    unittest.main()
