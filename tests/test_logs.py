import io
import logging
import unittest

from server.accounts.login import MAX_CLIENT_ERROR
from server.accounts.store import Accounts
from server.app import setup_logging, start
from server.game.player import LOG_BUDGET
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.shop.catalog import Catalog

import support
from support import Client, block, utf

CATALOG = Catalog.load()
GUEST_LOGIN = block(utf('Logmouse') + b'\x2e' + utf('') + utf('') + utf(''))


class Capture(logging.Handler):
    def __init__(self, *names: str):
        super().__init__(logging.DEBUG)
        self.lines = []
        self.loggers = [logging.getLogger(name) for name in names]
        for logger in self.loggers:
            logger.addHandler(self)

    def emit(self, record):
        self.lines.append(record.getMessage())

    def close(self):
        for logger in self.loggers:
            logger.removeHandler(self)
        super().close()


class PacketLogTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG)
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.capture = Capture('server.game.player', 'server.accounts.login', 'security')
        for name in ('server.game.player', 'server.accounts.login'):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.INFO)

    async def asyncTearDown(self):
        self.capture.close()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()

    async def play(self, client: Client) -> None:
        await client.send(Incoming.HANDSHAKE, b'')
        await client.send(Incoming.LOGIN, GUEST_LOGIN)
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.send(Incoming.CROUCH, b'\x01')
        await client.send(Incoming.CHAT, utf('secret words'))
        await client.settle()

    def packet_lines(self):
        return [line for line in self.capture.lines if line.startswith('<- ')]

    async def test_packets_not_logged_by_default(self):
        async with Client(self.port) as client:
            await self.play(client)
        self.assertEqual(self.packet_lines(), [])
        self.assertNotIn('736563726574', ''.join(self.capture.lines))

    async def test_debug_logs_only_logged_in_packets(self):
        logging.getLogger('server.game.player').setLevel(logging.DEBUG)
        async with Client(self.port) as client:
            await self.play(client)
        codes = [line.split()[2] for line in self.packet_lines()]
        self.assertIn('4,9', codes)
        self.assertNotIn('28,1', codes)

    async def test_client_errors_are_capped_and_truncated(self):
        async with Client(self.port) as client:
            for _ in range(LOG_BUDGET * 3):
                await client.send(Incoming.CLIENT_ERROR, b'\x01\x02__' + b'A' * 10_000)
            await client.settle()
        errors = [line for line in self.capture.lines if 'client error' in line]
        self.assertEqual(len(errors), LOG_BUDGET - 1)
        self.assertTrue(all(len(line) < MAX_CLIENT_ERROR + 100 for line in errors))
        self.assertEqual(sum('not logged' in line for line in self.capture.lines), 1)

    async def test_handler_crashes_are_capped(self):
        with self.assertLogs('server.game.player', logging.WARNING) as logs:
            async with Client(self.port) as client:
                await client.send(Incoming.HANDSHAKE, b'')
                await client.send(Incoming.LOGIN, GUEST_LOGIN)
                await client.wait_for(Outgoing.JOINED_ROOM)
                for _ in range(LOG_BUDGET * 3):
                    await client.send(Incoming.CHAT, b'\x00')
                await client.settle()
        self.assertEqual(sum('failed for' in line for line in logs.output), LOG_BUDGET - 1)
        self.assertEqual(sum('not logged' in line for line in logs.output), 1)

    async def test_refused_logins_audited_once_per_connection(self):
        security = logging.getLogger('security')
        self.addCleanup(security.setLevel, security.level)
        security.setLevel(logging.INFO)
        self.world.accounts.create('Locked', '', support.client_hash('right-password'))
        for _ in range(5):
            self.world.throttle.login_failed('127.0.0.1', 'locked')
        from test_security import login_body

        async with Client(self.port) as client:
            for _ in range(10):
                await client.send(Incoming.LOGIN, login_body('Locked', 'right-password'))
                await client.wait_for(Outgoing.LOGIN_RESULT)
        self.assertEqual(sum('login_refused' in line for line in self.capture.lines), 1)


class FormatTest(unittest.TestCase):
    def setUp(self):
        root = logging.getLogger()
        saved_handlers, saved_level = root.handlers[:], root.level
        root.handlers = []
        self.addCleanup(setattr, root, 'handlers', saved_handlers)
        self.addCleanup(root.setLevel, saved_level)
        player = logging.getLogger('server.game.player')
        self.addCleanup(player.setLevel, player.level)

    def test_lines_have_utc_time_level_and_source(self):
        setup_logging()
        stream = io.StringIO()
        logging.getLogger().handlers[0].setStream(stream)
        logging.getLogger('security').info('{"security": "x"}')
        self.assertRegex(stream.getvalue(), r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ INFO security \{"security": "x"\}\n$')

    def test_debug_packets_flag(self):
        setup_logging(debug_packets=True)
        self.assertTrue(logging.getLogger('server.game.player').isEnabledFor(logging.DEBUG))


if __name__ == '__main__':
    unittest.main()
