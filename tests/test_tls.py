import asyncio
import contextlib
import io
import os
import shutil
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path

from server.accounts.store import Accounts
from server.app import main, start
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.net.tls import ServerTLS, is_loopback
from server.shop.catalog import Catalog
from tools import certs

import support
from test_security import login_body

CATALOG = Catalog.load()


def run_certs(*args: str) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        certs.main(list(args))


@unittest.skipUnless(shutil.which('openssl'), 'needs the openssl CLI')
class CertsToolTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ca, self.out = self.dir / 'ca', self.dir / 'out'
        run_certs('--ca', str(self.ca), 'init')

    def serial(self) -> bytes:
        return certs.openssl('x509', '-in', str(self.out / 'server.pem'), '-noout', '-serial')

    def test_renew_only_when_due(self):
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        first = self.serial()
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        self.assertEqual(self.serial(), first)
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--name', 'tfm.test', '--out', str(self.out))
        self.assertNotEqual(self.serial(), first)

    def test_server_cert_is_short_lived_and_for_tls_servers(self):
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        text = certs.openssl('x509', '-in', str(self.out / 'server.pem'), '-noout', '-text').decode()
        self.assertIn('TLS Web Server Authentication', text)
        self.assertIn('CA:FALSE', text)
        self.assertIn('DNS:localhost', text)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            certs.main(['--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out), '--days', '8'])
        expiry = subprocess.run(
            ['openssl', 'x509', '-in', str(self.out / 'server.pem'), '-noout', '-checkend', str(7 * 86400 + 60)],
            capture_output=True,
        )
        self.assertEqual(expiry.returncode, 1)

    def test_issuer_is_name_constrained_and_takes_over(self):
        run_certs('--ca', str(self.ca), 'renew', '--name', 'tfm.test', '--out', str(self.out))
        first = self.serial()
        issuer = self.dir / 'issuer'
        run_certs('--ca', str(self.ca), 'issuer', str(issuer), '--name', 'tfm.test')
        run_certs('--ca', str(self.ca), 'renew', '--issuer', str(issuer), '--name', 'tfm.test', '--out', str(self.out))
        self.assertNotEqual(self.serial(), first)
        self.assertEqual((self.out / 'server.pem').read_text().count('BEGIN CERTIFICATE'), 2)
        constraints = certs.openssl('x509', '-in', str(issuer / 'cert.pem'), '-noout', '-ext', 'nameConstraints')
        self.assertIn(b'DNS:tfm.test', constraints)
        run_certs(
            '--ca',
            str(self.ca),
            'renew',
            '--issuer',
            str(issuer),
            '--name',
            'evil.test',
            '--out',
            str(self.dir / 'evil'),
        )
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            certs.openssl(
                'verify',
                '-CAfile',
                str(self.ca / 'root.pem'),
                '-untrusted',
                str(issuer / 'cert.pem'),
                str(self.dir / 'evil' / 'server.pem'),
            )

    def test_private_keys_are_not_world_readable(self):
        if os.name == 'nt':
            self.skipTest('POSIX permissions')
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        for key in (self.ca / 'key.pem', self.out / 'server.key'):
            self.assertEqual(key.stat().st_mode & 0o077, 0)


@unittest.skipUnless(shutil.which('openssl'), 'needs the openssl CLI')
class TlsServerTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = Path(tempfile.mkdtemp())
        cls.ca = cls.shared / 'ca'
        run_certs('--ca', str(cls.ca), 'init')
        run_certs('--ca', str(cls.ca), 'renew', '--name', 'localhost', '--out', str(cls.shared / 'out'))
        run_certs('--ca', str(cls.shared / 'other'), 'init')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.shared, True)

    async def asyncSetUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = self.dir / 'out'
        shutil.copytree(self.shared / 'out', self.out)
        self.writers = []
        self.tls = ServerTLS(str(self.out / 'server.pem'), str(self.out / 'server.key'))
        self.world = World(Accounts(support.temp_db_path(self)), CATALOG)
        self.server = await start(self.world, port=0, tls=self.tls.context)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for writer in self.writers:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        self.server.close()
        await self.server.wait_closed()

    def client_context(self, ca: Path = None) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(ca or self.ca / 'root.pem'))

    async def handshake(self, context: ssl.SSLContext, hostname: str = 'localhost'):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port, ssl=context, server_hostname=hostname)
        self.writers.append(writer)
        return reader, writer

    async def test_game_protocol_over_tls_1_3(self):
        self.world.accounts.create('Tlsmouse', '', support.client_hash('not-a-real-password'))
        async with support.Client(self.port, self.client_context()) as client:
            self.assertEqual(client.writer.get_extra_info('ssl_object').version(), 'TLSv1.3')
            await client.send(Incoming.HANDSHAKE, b'')
            await client.send(Incoming.LOGIN, login_body('Tlsmouse', 'not-a-real-password'))
            await client.wait_for(Outgoing.JOINED_ROOM)
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()

    async def test_tls_1_2_is_the_minimum(self):
        context = self.client_context()
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        _, writer = await self.handshake(context)
        self.assertEqual(writer.get_extra_info('ssl_object').version(), 'TLSv1.2')
        self.assertEqual(self.tls.context.minimum_version, ssl.TLSVersion.TLSv1_2)

    async def test_other_ca_and_wrong_name_refused(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            await self.handshake(self.client_context(self.shared / 'other' / 'root.pem'))
        with self.assertRaises(ssl.SSLCertVerificationError):
            await self.handshake(self.client_context(), hostname='tfm.test')

    async def test_plaintext_client_gets_no_game_packet(self):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        self.writers.append(writer)
        writer.write(b'\x08\x00\x1c\x01' + support.utf('') + b'\x00\x00\x00\x00')
        await writer.drain()
        data = await asyncio.wait_for(reader.read(100), 5)
        self.assertTrue(data == b'' or data[0] == 0x15, data)
        self.assertFalse(self.world.rooms)

    async def test_renewed_cert_served_without_restart(self):
        _, writer = await self.handshake(self.client_context())
        before = writer.get_extra_info('ssl_object').getpeercert()['serialNumber']
        self.assertFalse(self.tls.reload())
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out), '--force')
        self.assertTrue(self.tls.reload())
        _, writer = await self.handshake(self.client_context())
        self.assertNotEqual(writer.get_extra_info('ssl_object').getpeercert()['serialNumber'], before)

    async def test_mismatched_files_keep_the_old_cert(self):
        _, writer = await self.handshake(self.client_context())
        before = writer.get_extra_info('ssl_object').getpeercert()['serialNumber']
        (self.out / 'server.key').write_bytes(certs.new_key())
        with self.assertRaises(ssl.SSLError):
            self.tls.reload()
        _, writer = await self.handshake(self.client_context())
        self.assertEqual(writer.get_extra_info('ssl_object').getpeercert()['serialNumber'], before)


class PlaintextPolicyTest(unittest.TestCase):
    def test_loopback(self):
        self.assertTrue(is_loopback('127.0.0.1'))
        self.assertTrue(is_loopback('localhost'))
        self.assertTrue(is_loopback('::1'))
        self.assertFalse(is_loopback('0.0.0.0'))
        self.assertFalse(is_loopback('tfm.example.com'))

    def test_plaintext_refused_off_loopback(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            main(['--host', '0.0.0.0', '--port', '0'])
        self.assertIn('refusing plaintext', err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(['--tls-cert', 'server.pem'])


if __name__ == '__main__':
    unittest.main()
