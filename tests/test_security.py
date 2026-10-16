import asyncio
import contextlib
import hashlib
import json
import logging
import sqlite3
import unittest

from server.accounts.store import LEGACY_PBKDF2_ROUNDS, PBKDF2_ROUNDS, Accounts
from server.app import start
from server.game.world import World
from server.net.opcodes import Incoming, LoginResult, Outgoing
from server.net.protocol import MAX_FRAME, encode_varint
from server.net.security import Limits, Throttle, is_public
from server.shop.catalog import Catalog

import support
from support import Client, block, client_hash, utf

CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
PUBLIC = '8.8.4.4'
OTHER_PUBLIC = '1.1.1.1'


def login_body(name: str, password: str) -> bytes:
    return block(utf(name) + b'\x2e' + utf(client_hash(password)) + utf('') + utf(''))


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class ThrottleTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.throttle = Throttle(Limits(), self.clock)

    def fail_logins(self, times: int, ip: str = PUBLIC, account: str = 'mouse') -> None:
        for _ in range(times):
            self.throttle.login_failed(ip, account)

    def test_account_locks_after_five_failures_with_doubling_lock(self):
        self.fail_logins(4)
        self.assertEqual(self.throttle.login_refusal(OTHER_PUBLIC, 'Mouse'), '')
        self.fail_logins(1)
        self.assertEqual(self.throttle.login_refusal(OTHER_PUBLIC, 'Mouse'), 'account_locked')
        self.clock.now += 61
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), '')
        self.fail_logins(5)
        self.clock.now += 61
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), 'account_locked')
        self.clock.now += 60
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), '')

    def test_success_resets_the_backoff(self):
        self.fail_logins(5)
        self.clock.now += 61
        self.throttle.login_succeeded('mouse')
        self.fail_logins(5)
        self.clock.now += 61
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), '')

    def test_failures_outside_the_window_are_forgotten(self):
        self.fail_logins(4)
        self.clock.now += 15 * 60 + 1
        self.fail_logins(1)
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), '')

    def test_public_ip_blocked_after_spraying_many_accounts(self):
        for index in range(20):
            self.throttle.login_failed(PUBLIC, f'victim{index}')
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'someone'), 'ip_blocked')
        self.assertEqual(self.throttle.login_refusal(OTHER_PUBLIC, 'someone'), '')

    def test_shared_private_address_is_never_blocked(self):
        for index in range(50):
            self.throttle.login_failed('172.17.0.1', f'victim{index}')
        self.assertEqual(self.throttle.login_refusal('172.17.0.1', 'someone'), '')
        self.assertTrue(all(self.throttle.connect('172.17.0.1') for _ in range(50)))
        for _ in range(5):
            self.throttle.signed_up('127.0.0.1')
        self.assertTrue(self.throttle.signup_allowed('127.0.0.1'))

    def test_signups_and_connections_per_public_ip(self):
        for _ in range(3):
            self.assertTrue(self.throttle.signup_allowed(PUBLIC))
            self.throttle.signed_up(PUBLIC)
        self.assertFalse(self.throttle.signup_allowed(PUBLIC))
        self.clock.now += 3601
        self.assertTrue(self.throttle.signup_allowed(PUBLIC))
        self.assertTrue(all(self.throttle.connect(PUBLIC) for _ in range(10)))
        self.assertFalse(self.throttle.connect(PUBLIC))
        self.throttle.disconnect(PUBLIC)
        self.assertTrue(self.throttle.connect(PUBLIC))

    def test_tracking_is_bounded(self):
        throttle = Throttle(Limits(tracked_keys=100), self.clock)
        for index in range(1000):
            throttle.login_failed('10.0.0.1', f'random{index}')
        self.assertLessEqual(len(throttle.account_failures), 100)

    def test_is_public(self):
        self.assertTrue(is_public(PUBLIC))
        for ip in ('127.0.0.1', '::1', '172.17.0.1', '192.168.0.10', '10.1.2.3', '', 'garbage'):
            self.assertFalse(is_public(ip), ip)


class PasswordHashTest(unittest.TestCase):
    def test_legacy_hash_is_upgraded_on_login(self):
        path = support.temp_db_path(self)
        accounts = Accounts(path)
        accounts.create('Mouse', '', client_hash(PASSWORD))
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            salt, = conn.execute('SELECT salt FROM accounts').fetchone()
            legacy = hashlib.pbkdf2_hmac('sha256', client_hash(PASSWORD).encode(), salt, LEGACY_PBKDF2_ROUNDS)
            conn.execute('UPDATE accounts SET password = ?, pbkdf2_rounds = ?', (legacy, LEGACY_PBKDF2_ROUNDS))
        self.assertIsNone(accounts.authenticate('Mouse', client_hash('wrong')))
        self.assertEqual(accounts.authenticate('Mouse', client_hash(PASSWORD)), 'Mouse')
        with contextlib.closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute('SELECT pbkdf2_rounds FROM accounts').fetchone()[0], PBKDF2_ROUNDS)
        self.assertEqual(accounts.authenticate('Mouse', client_hash(PASSWORD)), 'Mouse')
        self.assertIsNone(accounts.authenticate('Nobody', client_hash(PASSWORD)))


class SecurityServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.accounts.create('Mouse', '', client_hash(PASSWORD))
        self.clock = FakeClock()
        self.world = World(self.accounts, CATALOG, throttle=Throttle(Limits(), self.clock))
        self.server = await start(self.world, port=0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.audit = []
        handler = logging.Handler()
        handler.emit = lambda record: self.audit.append(json.loads(record.getMessage()))
        logger = logging.getLogger('security')
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()

    async def test_locked_account_refuses_even_the_right_password(self):
        async with Client(self.port) as client:
            for _ in range(5):
                await client.send(Incoming.LOGIN, login_body('Mouse', 'wrong'))
                self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.WRONG_LOGIN)
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            self.assertEqual((await client.wait_for(Outgoing.LOGIN_RESULT)).byte(), LoginResult.WRONG_LOGIN)
            self.clock.now += 61
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            await client.wait_for(Outgoing.LOGIN_OK)
        events = [entry['security'] for entry in self.audit]
        self.assertEqual(events, ['login_failed'] * 4 + ['account_locked', 'login_failed', 'login_refused',
                                                         'login_succeeded'])
        self.assertTrue(all(entry['ip'] == '127.0.0.1' and 'account' in entry for entry in self.audit))
        self.assertNotIn(client_hash(PASSWORD), json.dumps(self.audit))

    async def test_idle_connection_that_never_logs_in_is_closed(self):
        self.world.throttle = Throttle(Limits(login_deadline=0.3), self.clock)
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b'')
        writer.close()

    async def test_logged_in_player_is_kept_past_the_deadline(self):
        self.world.throttle = Throttle(Limits(login_deadline=1.5), self.clock)
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            await client.wait_for(Outgoing.LOGIN_OK)
            await asyncio.sleep(2)
            self.assertIsNotNone(self.world.find_player('Mouse'))

    async def test_oversized_frame_closes_the_connection(self):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(encode_varint(MAX_FRAME + 1) + b'\x00')
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b'')
        writer.close()


if __name__ == '__main__':
    unittest.main()
