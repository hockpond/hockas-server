import unittest

import support
from support import Client, client_hash, utf
from accounts import Accounts
from catalog import Catalog
from opcodes import Incoming, Outgoing, Tribulle
from protocol import PacketReader
from server import start
from social import FRIENDS, IGNORES, MUTUAL
from world import World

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
    return dict(id=packet.int(), avatar=packet.int(), name=packet.utf(), mask=packet.int(), last_seen=packet.int(),
                service=packet.int(), location=packet.utf(), online=packet.byte())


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

    async def test_lists_are_sent_at_login(self):
        self.accounts.create('Friend', '', client_hash(PASSWORD))
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.accounts.add_contact(FRIENDS, 'Mouse', 'Friend')
        self.accounts.add_contact(IGNORES, 'Mouse', 'Friend')
        mouse = await self.connect('Mouse')
        friends = self.last(mouse, Tribulle.FRIEND_LIST_RESULT)
        self.assertEqual((friends.int(), friends.short()), (0, 1))
        self.assertEqual(read_friend(friends)['name'], 'Friend')
        ignores = self.last(mouse, Tribulle.IGNORE_LIST_RESULT)
        self.assertEqual((ignores.int(), ignores.short()), (0, 1))
        self.assertEqual(ignores.take(20), b'Friend'.ljust(20, b'\0'))

    async def test_friends(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.ADD_FRIEND, 3, 'friend')
        result = self.last(mouse, Tribulle.ADD_FRIEND_RESULT)
        self.assertEqual((result.int(), result.byte()), (3, Tribulle.SUCCESS))
        added = read_friend(self.last(mouse, Tribulle.FRIEND_ADDED))
        self.assertEqual((added['name'], added['mask'] & MUTUAL, added['online']), ('Friend', 0, 0))

        await self.send(mouse, Tribulle.ADD_FRIEND, 4, 'Friend')
        self.assertEqual(self.last(mouse, Tribulle.ADD_FRIEND_RESULT).rest()[-1], Tribulle.ALREADY_FRIEND)
        await self.send(mouse, Tribulle.ADD_FRIEND, 5, 'Nobody')
        self.assertEqual(self.last(mouse, Tribulle.ADD_FRIEND_RESULT).rest()[-1], Tribulle.INVALID_NAME)

        await self.send(friend, Tribulle.ADD_FRIEND, 1, 'Mouse')
        mutual = read_friend(self.last(mouse, Tribulle.FRIEND_NOW_MUTUAL))
        self.assertEqual((mutual['name'], mutual['mask'] & MUTUAL, mutual['online']), ('Friend', MUTUAL, 1))
        self.assertEqual(mutual['location'], 'en-1')

        await self.send(mouse, Tribulle.FRIEND_LIST, 9)
        friends = self.last(mouse, Tribulle.FRIEND_LIST_RESULT)
        self.assertEqual((friends.int(), friends.short()), (9, 1))
        self.assertEqual(read_friend(friends)['online'], 1)

        await mouse.send(Incoming.JOIN_ROOM, utf('') + utf('cheese') + utf('') + b'\x00')
        await mouse.settle()
        await friend.settle()
        location = self.last(friend, Tribulle.FRIEND_LOCATION)
        self.assertEqual((location.int(), location.int(), location.utf()),
                         (self.accounts.contact_info('Mouse').id, 4, 'en-cheese'))

        await self.send(friend, Tribulle.REMOVE_FRIEND, 2, 'Mouse')
        self.assertEqual(self.last(friend, Tribulle.FRIEND_REMOVED).utf(), 'Mouse')
        self.assertEqual(self.last(mouse, Tribulle.FRIEND_NO_LONGER_MUTUAL).int(),
                         self.accounts.contact_info('Friend').id)

    async def test_friend_connection_notices(self):
        mouse = await self.connect('Mouse')
        self.accounts.create('Friend', '', client_hash(PASSWORD))
        self.accounts.add_contact(FRIENDS, 'Mouse', 'Friend')
        self.accounts.add_contact(FRIENDS, 'Friend', 'Mouse')
        friend = await self.connect('Friend')
        self.assertEqual(read_friend(self.last(mouse, Tribulle.FRIEND_CONNECTED))['name'], 'Friend')
        await friend.__aexit__()
        self.clients.remove(friend)
        await mouse.settle()
        disconnected = self.last(mouse, Tribulle.FRIEND_DISCONNECTED)
        self.assertEqual((disconnected.int(), disconnected.int()), (4, self.accounts.contact_info('Friend').id))
        self.assertGreater(self.accounts.contact_info('Friend').last_seen, 0)

    async def test_whispers(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.SEND_WHISPER, 1, 'friend', 'hello')
        self.assertEqual(self.last(mouse, Tribulle.WHISPER_RESULT).rest()[-1], Tribulle.SUCCESS)
        received = self.last(friend, Tribulle.WHISPER)
        self.assertEqual((received.utf(), received.utf(), received.byte(), received.byte()), ('Mouse', 'hello', 0, 0))
        echo = self.last(mouse, Tribulle.WHISPER)
        self.assertEqual((echo.utf(), echo.utf(), echo.byte(), echo.byte()), ('Friend', 'hello', 0, 1))

        self.accounts.create('Away', '', client_hash(PASSWORD))
        await self.send(mouse, Tribulle.SEND_WHISPER, 2, 'Away', 'hi')
        self.assertEqual(self.last(mouse, Tribulle.WHISPER_RESULT).rest()[-1], Tribulle.NOT_CONNECTED)
        await self.send(mouse, Tribulle.SEND_WHISPER, 3, 'Nobody', 'hi')
        self.assertEqual(self.last(mouse, Tribulle.WHISPER_RESULT).rest()[-1], Tribulle.INVALID_RECIPIENT)

        await self.send(friend, Tribulle.SET_SILENCE, 4, b'\x01', 'busy')
        friend.received.clear()
        await self.send(mouse, Tribulle.SEND_WHISPER, 5, 'Friend', 'are you there')
        system = self.last(mouse, Tribulle.SYSTEM_WHISPER)
        self.assertEqual((system.utf(), system.utf()), ('Friend', '${trad#erreur.tribulle.23} : busy'))
        self.assertFalse(self.tribulle(friend, Tribulle.WHISPER))
        await self.send(friend, Tribulle.ADD_FRIEND, 6, 'Mouse')
        await self.send(mouse, Tribulle.SEND_WHISPER, 7, 'Friend', 'friends can')
        whisper = self.last(friend, Tribulle.WHISPER)
        self.assertEqual((whisper.utf(), whisper.utf()), ('Mouse', 'friends can'))

        await self.send(friend, Tribulle.ADD_IGNORE, 8, 'Mouse')
        self.assertEqual(self.last(friend, Tribulle.IGNORE_ADDED).utf(), 'Mouse')
        friend.received.clear()
        await self.send(mouse, Tribulle.SEND_WHISPER, 9, 'Friend', 'ignored')
        self.assertFalse(self.tribulle(friend, Tribulle.WHISPER))
        await self.send(friend, Tribulle.REMOVE_IGNORE, 10, 'Mouse')
        self.assertEqual(self.last(friend, Tribulle.IGNORE_REMOVED).utf(), 'Mouse')
        await self.send(friend, Tribulle.REMOVE_IGNORE, 11, 'Mouse')
        self.assertEqual(self.last(friend, Tribulle.REMOVE_IGNORE_RESULT).rest()[-1], Tribulle.NOT_IGNORED)

        self.accounts.add_sanction('Mouse', 'mute', 1, 'flood', 'Modo')
        await self.send(mouse, Tribulle.SEND_WHISPER, 12, 'Friend', 'muted')
        self.assertEqual(self.last(mouse, Tribulle.WHISPER_RESULT).rest()[-1], Tribulle.MUTED)

    async def test_channels(self):
        mouse = await self.connect('Mouse')
        friend = await self.connect('Friend')
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 1, '#Cheese')
        self.assertEqual(self.last(mouse, Tribulle.JOIN_CHANNEL_RESULT).rest()[-1], Tribulle.SUCCESS)
        joined = self.last(mouse, Tribulle.CHANNEL_JOINED)
        channel_id = joined.int()
        self.assertEqual((joined.utf(), joined.byte(), joined.short()), ('#Cheese', 1, 1))
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 2, '#cheese')
        self.assertEqual(self.last(mouse, Tribulle.JOIN_CHANNEL_RESULT).rest()[-1], Tribulle.ALREADY_IN_CHANNEL)
        await self.send(mouse, Tribulle.JOIN_CHANNEL, 3, '#bad<name>')
        self.assertEqual(self.last(mouse, Tribulle.JOIN_CHANNEL_RESULT).rest()[-1], Tribulle.INVALID_CHANNEL)

        await self.send(friend, Tribulle.JOIN_CHANNEL, 1, '#cheese')
        member = self.last(mouse, Tribulle.CHANNEL_MEMBER_JOINED)
        self.assertEqual((member.int(), member.int(), member.utf()),
                         (channel_id, self.world.find_player('Friend').id, 'Friend'))

        await self.send(friend, Tribulle.SEND_CHANNEL_MESSAGE, 2, channel_id.to_bytes(4, 'big'), 'hi all')
        for client in (mouse, friend):
            message = self.last(client, Tribulle.CHANNEL_MESSAGE)
            self.assertEqual((message.int(), message.utf(), message.utf()), (channel_id, 'Friend', 'hi all'))

        await self.send(mouse, Tribulle.CHANNEL_MEMBERS, 4, channel_id.to_bytes(4, 'big'))
        members = self.last(mouse, Tribulle.CHANNEL_MEMBERS_RESULT)
        members.int()
        ids = [members.int() for _ in range(members.short())]
        self.assertEqual(([members.utf() for _ in range(members.short())], len(ids)), (['Mouse', 'Friend'], 2))

        await self.send(friend, Tribulle.LEAVE_CHANNEL, 5, channel_id.to_bytes(4, 'big'))
        self.assertEqual(self.last(friend, Tribulle.CHANNEL_LEFT).int(), channel_id)
        left = self.last(mouse, Tribulle.CHANNEL_MEMBER_LEFT)
        self.assertEqual((left.int(), left.int()), (channel_id, self.world.find_player('Friend').id))

        await mouse.__aexit__()
        self.clients.remove(mouse)
        await friend.settle()
        self.assertFalse(self.world.channels.by_name)


if __name__ == '__main__':
    unittest.main()
