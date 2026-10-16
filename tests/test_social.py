import unittest

from server.accounts.store import Accounts
from server.app import start
from server.game.room import soulmates_first
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing, Tribulle
from server.net.protocol import PacketReader
from server.shop.catalog import Catalog
from server.social.chat import SILENCE_FRIENDS
from server.social.friends import FRIENDS, IGNORES

import support
from support import Client, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'


def login_body(name: str) -> bytes:
    return support.block(utf(name) + b'\x2e' + utf(client_hash(PASSWORD)) + utf('') + utf(''))


def request(code: int, sequence: int, *fields) -> bytes:
    body = code.to_bytes(2, 'big') + sequence.to_bytes(4, 'big')
    for value in fields:
        body += utf(value) if isinstance(value, str) else value
    return body


def read_friend(packet: PacketReader) -> dict:
    return dict(
        id=packet.int(),
        name=packet.utf(),
        gender=packet.byte(),
        avatar=packet.int(),
        mutual=packet.byte(),
        online=packet.byte(),
        service=packet.int(),
        location=packet.utf(),
        last_seen=packet.int(),
    )


def read_names(packet: PacketReader) -> list:
    return [packet.utf() for _ in range(packet.short())]


class SocialTest(unittest.IsolatedAsyncioTestCase):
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

    async def test_tribulle_2_and_connection_info_at_login(self):
        self.accounts.create('Friend', '', client_hash(PASSWORD))
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.accounts.set_gender('Mouse', 1)
        self.accounts.add_contact(FRIENDS, 'Mouse', 'Friend')
        self.accounts.add_contact(IGNORES, 'Mouse', 'Other')
        self.accounts.create('Other', '', client_hash(PASSWORD))
        self.accounts.add_contact(IGNORES, 'Mouse', 'Other')
        mouse = await self.connect('Mouse')
        self.assertIn(b'\x01', [p[2:] for p in mouse.received if (p[0], p[1]) == Outgoing.TRIBULLE_VERSION])
        info = self.last(mouse, Tribulle.CONNECTION_INFO)
        self.assertEqual((info.byte(), info.int()), (1, 0))
        self.assertEqual(read_friend(info)['name'], '')
        friends = [read_friend(info) for _ in range(info.short())]
        self.assertEqual([(f['name'], f['mutual'], f['online']) for f in friends], [('Friend#1234', 0, 0)])
        self.assertEqual(read_names(info), ['Other#1234'])
        self.assertEqual(
            (info.utf(), info.int(), info.utf(), info.int(), info.utf(), info.int()), ('', 0, '', 0, '', 0)
        )
        self.assertFalse(info.rest())

    async def test_friends(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.ADD_FRIEND, 3, 'friend')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_FRIEND_RESULT), Tribulle.SUCCESS)
        added = read_friend(self.last(mouse, Tribulle.FRIEND_ADDED))
        self.assertEqual((added['name'], added['mutual'], added['online']), ('Friend#1234', 0, 0))
        await self.send(mouse, Tribulle.ADD_FRIEND, 4, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_FRIEND_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.ADD_FRIEND, 5, 'Nobody')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_FRIEND_RESULT), Tribulle.UNKNOWN_PLAYER)

        await self.send(friend, Tribulle.ADD_FRIEND, 1, 'Mouse')
        updated = read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))
        self.assertEqual(
            (updated['name'], updated['mutual'], updated['online'], updated['service'], updated['location']),
            ('Friend#1234', 1, 1, 4, 'en-1'),
        )

        await self.send(mouse, Tribulle.OPEN_FRIEND_LIST, 9)
        self.assertEqual(self.outcome(mouse, Tribulle.OPEN_FRIEND_LIST_RESULT), Tribulle.SUCCESS)
        listed = self.last(mouse, Tribulle.FRIEND_LIST)
        read_friend(listed)
        self.assertEqual(listed.short(), 1)
        self.assertEqual(read_friend(listed)['online'], 1)
        await self.send(mouse, Tribulle.CLOSE_FRIEND_LIST, 10)
        self.assertEqual(self.outcome(mouse, Tribulle.CLOSE_FRIEND_LIST_RESULT), Tribulle.SUCCESS)

        await mouse.send(Incoming.JOIN_ROOM, utf('') + utf('cheese') + utf('') + b'\x00')
        await mouse.settle()
        await friend.settle()
        self.assertEqual(read_friend(self.last(friend, Tribulle.FRIEND_UPDATED))['location'], 'en-cheese')

        await self.send(friend, Tribulle.REMOVE_FRIEND, 2, 'Mouse')
        self.assertEqual(self.outcome(friend, Tribulle.REMOVE_FRIEND_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(friend, Tribulle.FRIEND_REMOVED).int(), self.accounts.contact_info('Mouse').id)
        updated = read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))
        self.assertEqual((updated['mutual'], updated['online'], updated['location']), (0, 0, ''))

    async def test_friend_connection_notices(self):
        mouse = await self.connect('Mouse')
        self.accounts.create('Friend', '', client_hash(PASSWORD))
        self.accounts.add_contact(FRIENDS, 'Mouse', 'Friend')
        self.accounts.add_contact(FRIENDS, 'Friend', 'Mouse')
        friend = await self.connect('Friend')
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_CONNECTED).utf(), 'Friend#1234')
        self.assertEqual(read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))['online'], 1)
        await friend.__aexit__()
        self.clients.remove(friend)
        await mouse.settle()
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_DISCONNECTED).utf(), 'Friend#1234')
        self.assertEqual(read_friend(self.last(mouse, Tribulle.FRIEND_UPDATED))['online'], 0)
        self.assertGreater(self.accounts.contact_info('Friend').last_seen, 0)

    async def test_blacklist(self):
        mouse = await self.connect('Mouse')
        self.accounts.create('Other', '', client_hash(PASSWORD))
        await self.send(mouse, Tribulle.ADD_IGNORE, 1, 'other')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_IGNORE_RESULT), Tribulle.SUCCESS)
        await self.send(mouse, Tribulle.ADD_IGNORE, 2, 'Mouse')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_IGNORE_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.ADD_IGNORE, 3, 'Nobody')
        self.assertEqual(self.outcome(mouse, Tribulle.ADD_IGNORE_RESULT), Tribulle.UNKNOWN_PLAYER)
        await self.send(mouse, Tribulle.REQUEST_IGNORE_LIST, 4)
        listed = self.last(mouse, Tribulle.IGNORE_LIST)
        self.assertEqual((listed.int(), read_names(listed)), (4, ['Other#1234']))
        await self.send(mouse, Tribulle.REMOVE_IGNORE, 5, 'Other')
        self.assertEqual(self.outcome(mouse, Tribulle.REMOVE_IGNORE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.accounts.contacts(IGNORES, 'Mouse'), [])

    async def test_whispers(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.SEND_WHISPER, 1, 'friend', 'hello')
        self.assertEqual(self.outcome(mouse, Tribulle.WHISPER_RESULT), Tribulle.SUCCESS)
        for client in (mouse, friend):
            whisper = self.last(client, Tribulle.WHISPER)
            self.assertEqual(
                (whisper.utf(), whisper.int(), whisper.utf(), whisper.utf()), ('Mouse#1234', 1, 'Friend#1234', 'hello')
            )

        self.accounts.create('Away', '', client_hash(PASSWORD))
        await self.send(mouse, Tribulle.SEND_WHISPER, 2, 'Away', 'hi')
        self.assertEqual(self.outcome(mouse, Tribulle.WHISPER_RESULT), Tribulle.UNKNOWN_PLAYER)

        await self.send(friend, Tribulle.SET_SILENCE, 3, bytes([SILENCE_FRIENDS]), 'busy')
        self.assertEqual(self.outcome(friend, Tribulle.SILENCE_RESULT), Tribulle.SUCCESS)
        friend.received.clear()
        await self.send(mouse, Tribulle.SEND_WHISPER, 4, 'Friend', 'are you there')
        result = self.last(mouse, Tribulle.WHISPER_RESULT)
        self.assertEqual((result.int(), result.byte(), result.utf()), (4, Tribulle.SILENCED, 'busy'))
        self.assertFalse(self.tribulle(friend, Tribulle.WHISPER))
        await self.send(friend, Tribulle.ADD_FRIEND, 5, 'Mouse')
        await self.send(mouse, Tribulle.SEND_WHISPER, 6, 'Friend', 'friends can')
        whisper = self.last(friend, Tribulle.WHISPER)
        self.assertEqual(
            (whisper.utf(), whisper.int(), whisper.utf(), whisper.utf()),
            ('Mouse#1234', 1, 'Friend#1234', 'friends can'),
        )

        await self.send(friend, Tribulle.ADD_IGNORE, 7, 'Mouse')
        friend.received.clear()
        await self.send(mouse, Tribulle.SEND_WHISPER, 8, 'Friend', 'ignored')
        self.assertFalse(self.tribulle(friend, Tribulle.WHISPER))
        await self.send(friend, Tribulle.SEND_WHISPER, 9, 'Mouse', 'hi')
        self.assertEqual(self.outcome(friend, Tribulle.WHISPER_RESULT), Tribulle.BLACKLISTED)

        self.accounts.add_sanction('Mouse', 'mute', 1, 'flood', 'Modo')
        await self.send(mouse, Tribulle.SEND_WHISPER, 10, 'Friend', 'muted')
        self.assertEqual(self.outcome(mouse, Tribulle.WHISPER_RESULT), Tribulle.MUTED)

    async def test_channels(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 1, 'Cheese', b'\x01')
        self.assertEqual(self.outcome(mouse, Tribulle.JOIN_CHANNEL_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.CHANNEL_JOINED).utf(), 'Cheese')
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 2, 'bad<name>', b'\x01')
        self.assertEqual(self.outcome(mouse, Tribulle.JOIN_CHANNEL_RESULT), Tribulle.INVALID_NAME)
        await self.send(friend, Tribulle.JOIN_CHANNEL, 1, 'cheese', b'\x01')

        await self.send(friend, Tribulle.SEND_CHANNEL_MESSAGE, 2, 'cheese', 'hi all')
        self.assertEqual(self.outcome(friend, Tribulle.CHANNEL_MESSAGE_RESULT), Tribulle.SUCCESS)
        for client in (mouse, friend):
            message = self.last(client, Tribulle.CHANNEL_MESSAGE)
            self.assertEqual(
                (message.utf(), message.int(), message.utf(), message.utf()), ('Friend#1234', 1, 'cheese', 'hi all')
            )

        await self.send(mouse, Tribulle.CHANNEL_MEMBERS, 3, 'Cheese')
        members = self.last(mouse, Tribulle.CHANNEL_MEMBERS_RESULT)
        self.assertEqual(
            (members.int(), members.byte(), read_names(members)), (3, Tribulle.SUCCESS, ['Mouse#1234', 'Friend#1234'])
        )

        await self.send(friend, Tribulle.LEAVE_CHANNEL, 4, 'cheese')
        self.assertEqual(self.last(friend, Tribulle.CHANNEL_LEFT).utf(), 'cheese')
        await self.send(friend, Tribulle.SEND_CHANNEL_MESSAGE, 5, 'cheese', 'still here?')
        self.assertEqual(self.outcome(friend, Tribulle.CHANNEL_MESSAGE_RESULT), Tribulle.IMPOSSIBLE)

        await mouse.__aexit__()
        self.clients.remove(mouse)
        await friend.settle()
        self.assertFalse(self.world.channels.members)

    async def test_no_tribe_yet(self):
        mouse = await self.connect('Mouse')
        await self.send(mouse, Tribulle.SEND_TRIBE_MESSAGE, 1, 'hi tribe')
        self.assertEqual(self.outcome(mouse, Tribulle.TRIBE_MESSAGE_RESULT), Tribulle.NOT_IN_TRIBE)

    async def test_marriage(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 1, 'Nobody')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.NOT_CONNECTED)
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 2, 'mouse')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.IMPOSSIBLE)
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 3, 'friend')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(friend, Tribulle.MARRIAGE_PROPOSED).utf(), 'Mouse#1234')
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 4, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.PROPOSAL_PENDING)

        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 1, 'Mouse#1234', b'\x01')
        await mouse.settle()
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.MARRIED).utf(), 'Friend#1234')
        self.assertEqual(self.last(friend, Tribulle.MARRIED).utf(), 'Mouse#1234')
        soulmate = read_friend(self.last(mouse, Tribulle.FRIEND_LIST))
        self.assertEqual((soulmate['name'], soulmate['mutual'], soulmate['online']), ('Friend#1234', 1, 1))
        self.assertEqual(self.accounts.soulmate('Friend'), 'Mouse#1234')

        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 2, 'Mouse', b'\x01')
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.NOT_CONNECTED)
        third = await self.connect('Third')
        await self.send(third, Tribulle.PROPOSE_MARRIAGE, 1, 'Mouse')
        self.assertEqual(self.outcome(third, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.ALREADY_MARRIED)

        await mouse.send(Incoming.COMMAND, utf('profil'))
        profile = await mouse.wait_for(Outgoing.PROFILE)
        profile.utf(), profile.int(), profile.int(), profile.byte(), profile.byte(), profile.utf()
        self.assertEqual(profile.utf(), 'Friend#1234')

        await mouse.__aexit__()
        self.clients.remove(mouse)
        mouse = await self.connect('Mouse')
        info = self.last(mouse, Tribulle.CONNECTION_INFO)
        info.byte(), info.int()
        self.assertEqual(read_friend(info)['name'], 'Friend#1234')

        friend_id = self.accounts.contact_info('Friend').id
        await self.send(mouse, Tribulle.REQUEST_DIVORCE, 5)
        await friend.settle()
        self.assertEqual(self.outcome(mouse, Tribulle.DIVORCE_RESULT), Tribulle.SUCCESS)
        notice = self.last(mouse, Tribulle.DIVORCED)
        self.assertEqual((notice.utf(), notice.byte()), ('Friend#1234', 1))
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_REMOVED).int(), friend_id)
        notice = self.last(friend, Tribulle.DIVORCED)
        self.assertEqual((notice.utf(), notice.byte()), ('Mouse#1234', 0))
        self.assertIsNone(self.accounts.soulmate('Friend'))
        await self.send(mouse, Tribulle.REQUEST_DIVORCE, 6)
        self.assertEqual(self.outcome(mouse, Tribulle.DIVORCE_RESULT), Tribulle.IMPOSSIBLE)

    async def test_marriage_refused_and_expired(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 1, 'Friend')
        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 1, 'Mouse', b'\x00')
        await mouse.settle()
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.SUCCESS)
        self.assertEqual(self.last(mouse, Tribulle.MARRIAGE_REFUSED).utf(), 'Friend#1234')
        self.assertIsNone(self.accounts.soulmate('Mouse'))

        await self.send(mouse, Tribulle.PROPOSE_MARRIAGE, 2, 'Friend')
        self.assertEqual(self.outcome(mouse, Tribulle.PROPOSE_MARRIAGE_RESULT), Tribulle.SUCCESS)
        await mouse.__aexit__()
        self.clients.remove(mouse)
        await friend.settle()
        self.assertFalse(self.world.proposals)
        await self.send(friend, Tribulle.ANSWER_MARRIAGE, 2, 'Mouse', b'\x01')
        self.assertEqual(self.outcome(friend, Tribulle.ANSWER_MARRIAGE_RESULT), Tribulle.NOT_CONNECTED)

    def test_soulmates_come_first_in_player_list(self):
        class Mouse:
            def __init__(self, name, soulmate=''):
                self.name, self.soulmate = name, soulmate

        a, b, c, d = Mouse('A#1'), Mouse('B#1', 'D#1'), Mouse('C#1'), Mouse('D#1', 'B#1')
        self.assertEqual(soulmates_first([a, b, c, d]), [b, d, a, c])
        self.assertEqual(soulmates_first([a, b, c]), [a, b, c])


if __name__ == '__main__':
    unittest.main()
