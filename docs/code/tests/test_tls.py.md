# tests/test_tls.py

What this file does: tests encrypted connections (TLS) end to end. It checks the certificate tool `tools/certs.py` (a private certificate authority that issues short-lived server certificates), the server's TLS setup in `server/net/tls.py` (TLS 1.2 minimum, certificate hot-reload without restart, refusing a broken certificate/key pair), that the real game protocol works over TLS 1.3 with the scripted client, that clients refuse the wrong authority or host name, that a plaintext client gets no game data, and that `server/app.py` refuses to start in plaintext on a non-loopback address.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `tools/certs.py` (`main`, `openssl`, `new_key`), `server/net/tls.py` (`ServerTLS`, `is_loopback`), `server/app.py` (`main` argument checks, `start(..., tls=...)`) |
| Also exercised | `server/game/player.py`, `server/accounts/login.py` (login over TLS) |
| Test helpers | `tests/support.py` (`Client` with a `tls` argument, `client_hash`, `utf`, `temp_db_path`), and `login_body` imported from `tests/test_security.py` |
| External requirement | the `openssl` command-line tool on `PATH`; the two certificate test classes are skipped without it |
| How it is run | `python3 -m unittest discover -s tests -p test_tls.py` from the repo root (the root must be importable for `from tools import certs`; `tools/` has no `__init__.py`, so it is imported as a namespace package) |

```mermaid
flowchart LR
    T[tests/test_tls.py] -->|CertsToolTest| CT[tools/certs.py]
    CT --> O[openssl CLI]
    T -->|TlsServerTest| ST[net/tls.py ServerTLS]
    ST --> A[app.py start tls=context]
    T --> SC[support.Client tls=context]
    SC -- TLS over TCP --> A
    T -->|PlaintextPolicyTest| M[app.py main]
    M --> L[net/tls.py is_loopback]
```

## Key ideas

- **TLS**: the encryption layer used by HTTPS. The server proves its identity with a **certificate** (a public key plus names, signed by an authority); the client checks the signature chain up to a **root CA** (certificate authority) it trusts, and checks that the certificate's names include the host it dialled.
- **Private CA**: `certs.py init` creates a root CA under a directory (`key.pem` private key, `cert.pem`/`root.pem` certificate, `cert.der`). `renew` issues the server certificate `server.pem` (plus `server.key`, `ca.pem`). `issuer` creates an intermediate CA limited by **name constraints** (it may only sign certificates for the listed DNS names).
- **Short-lived certificates**: server certificates last at most 7 days (`SERVER_DAYS`) and `renew` only reissues when the certificate is missing, expires within 2 days, has different names, or was signed by a different CA (or with `--force`).
- **Serial number**: a random number unique per certificate; the tests compare serials to see whether a new certificate was issued.
- **`ssl.SSLContext`**: Python's TLS configuration object. The server's context has `minimum_version = TLSv1_2`. Clients use `ssl.create_default_context(cafile=...)`, which verifies the chain and the host name.
- **Hot reload**: `ServerTLS.reload()` compares the files' modification time and size with the last load; if changed it first loads them into a throwaway context (so a mismatched pair raises without touching the live one), then into the live context. New handshakes use the new certificate; open connections are unaffected.
- **TLS alert**: if a non-TLS client sends garbage to a TLS server, the server may answer with a TLS alert record, whose first byte is `0x15`, or just close.
- **Loopback**: `127.0.0.1`, `::1`, `localhost`. The server only allows unencrypted connections when listening on loopback, unless `--plaintext` is passed.
- **`contextlib.redirect_stdout` / `redirect_stderr`**: temporarily capture what a function prints, to keep test output clean or to inspect error text.
- **`SystemExit`**: raised by `sys.exit()` and by `argparse`'s `parser.error()`; the tests catch it with `assertRaises`.

## Walkthrough

### Lines 1–21 — imports

```python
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
```

- Lines 1–10: stdlib: async sockets, output capture (`contextlib`, `io`), file permissions (`os`), temp directories and cleanup (`shutil`, `tempfile`, `Path`), TLS (`ssl`), and running `openssl` directly (`subprocess`).
- Line 13: `main` is the server's command-line entry point (tested for argument checks), `start` opens the listener.
- Line 16: the TLS wrapper and the loopback check.
- Line 18: the certificate tool, imported as a module so its `main()` can be called in-process.
- Line 21: reuse the login packet builder from the security tests (tests/ is on `sys.path`).

### Line 23 — catalog

```python
CATALOG = Catalog.load()
```

- Needed to build a `World`.

### Lines 26–28 — run the cert tool quietly

```python
def run_certs(*args: str) -> None:
    with contextlib.redirect_stdout(io.StringIO()):
        certs.main(list(args))
```

- Calls `certs.main([...])` like the command line would, discarding its progress messages.

### Lines 31–37 — cert tool tests: a fresh CA per test

```python
@unittest.skipUnless(shutil.which('openssl'), 'needs the openssl CLI')
class CertsToolTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.ca, self.out = self.dir / 'ca', self.dir / 'out'
        run_certs('--ca', str(self.ca), 'init')
```

- Line 31: skip the whole class when `openssl` is not installed (`shutil.which` returns `None`).
- Lines 34–35: a temp directory, deleted after the test (`True` = ignore errors).
- Line 36: where the root CA and the server certificate go.
- Line 37: create the root CA.

### Lines 39–40 — read the serial

```python
    def serial(self) -> bytes:
        return certs.openssl('x509', '-in', str(self.out / 'server.pem'), '-noout', '-serial')
```

- Asks openssl for the server certificate's serial (`serial=...`), as raw bytes.

### Lines 42–48 — renew only when due

```python
    def test_renew_only_when_due(self):
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        first = self.serial()
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        self.assertEqual(self.serial(), first)
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--name', 'tfm.test', '--out', str(self.out))
        self.assertNotEqual(self.serial(), first)
```

- Lines 43–44: first renew issues a certificate for `localhost`.
- Lines 45–46: a second renew with the same name does nothing (still valid): same serial. This makes `renew` safe to run from a cron job.
- Lines 47–48: adding the name `tfm.test` ("names changed") issues a new certificate.

### Lines 50–62 — server certs are short-lived and server-only

```python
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
```

- Line 52: the human-readable dump of the certificate.
- Line 53: extended key usage is `serverAuth` (shown as "TLS Web Server Authentication"): it cannot be used as a client certificate.
- Line 54: it is not a CA, so it cannot sign other certificates.
- Line 55: its subject alternative name is `localhost`.
- Lines 56–57: asking for 8 days is refused by `parser.error` (limit 7), which raises `SystemExit`; stderr is hidden.
- Lines 58–62: `openssl x509 -checkend N` exits 1 if the certificate expires within N seconds. With N = 7 days + 60 s it returns 1, proving validity is at most 7 days.

### Lines 64–73 — a name-constrained issuer takes over

```python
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
```

- Lines 65–66: a certificate signed directly by the root.
- Lines 67–68: create an intermediate CA allowed to sign only `tfm.test`. The idea (see the module docstring of `certs.py`): the root key never needs to live on the game host; the host only has a limited issuer.
- Lines 69–70: renewing with `--issuer` reissues because the current one was "issued by another CA".
- Line 71: `server.pem` is now a chain: the server certificate followed by the intermediate, so clients that only trust the root can verify it.
- Lines 72–73: the issuer certificate carries the `nameConstraints` extension permitting `DNS:tfm.test`.

### Lines 74–93 — the issuer cannot be abused for other names

```python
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
```

- Lines 74–84: the tool will still sign `evil.test` with the issuer (openssl does not check name constraints when signing).
- Lines 85–93: but verifying it against the root, with the issuer as the intermediate (`-untrusted` means "use this to build the chain, do not trust it on its own"), fails. `certs.openssl` turns the non-zero exit code into `sys.exit`, hence `SystemExit`. So a stolen issuer key cannot impersonate other hosts.

### Lines 95–100 — private keys are owner-only

```python
    def test_private_keys_are_not_world_readable(self):
        if os.name == 'nt':
            self.skipTest('POSIX permissions')
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out))
        for key in (self.ca / 'key.pem', self.out / 'server.key'):
            self.assertEqual(key.stat().st_mode & 0o077, 0)
```

- Lines 96–97: Windows has no Unix permission bits.
- Lines 99–100: `0o077` masks the group and other permission bits; they must all be zero (the tool writes keys with mode `0o600`).

### Lines 103–115 — TLS server tests: shared CA built once

```python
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
```

- Lines 105–111: `setUpClass` runs once for the class (openssl calls are slow): a root CA, a `localhost` server certificate, and a second unrelated CA `other`.
- Lines 113–115: delete it all after the last test.

### Lines 117–126 — per-test TLS server

```python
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
```

- Lines 118–121: copy the certificate files per test, because some tests overwrite them.
- Line 122: raw connections to close in teardown.
- Line 123: load the certificate into a server TLS context.
- Lines 124–126: a world and a TLS listener on a random port.

### Lines 128–134 — teardown

```python
    async def asyncTearDown(self):
        for writer in self.writers:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        self.server.close()
        await self.server.wait_closed()
```

- Close every raw connection; errors during closing (e.g. TLS shutdown on a broken connection) are ignored with `suppress`. Then stop the server. This class does not cancel room tasks here; the one test that creates rooms does it itself.

### Lines 136–142 — client context and handshake

```python
    def client_context(self, ca: Path = None) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(ca or self.ca / 'root.pem'))

    async def handshake(self, context: ssl.SSLContext, hostname: str = 'localhost'):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port, ssl=context, server_hostname=hostname)
        self.writers.append(writer)
        return reader, writer
```

- Lines 136–137: a client context that trusts only the given root (default: the test CA) and checks host names.
- Lines 139–142: open a TLS connection to `127.0.0.1` but verify the certificate against `hostname`. The TLS handshake runs inside `open_connection`, so verification errors are raised here.

### Lines 144–152 — the game protocol over TLS 1.3

```python
    async def test_game_protocol_over_tls_1_3(self):
        self.world.accounts.create('Tlsmouse', '', support.client_hash('not-a-real-password'))
        async with support.Client(self.port, self.client_context()) as client:
            self.assertEqual(client.writer.get_extra_info('ssl_object').version(), 'TLSv1.3')
            await client.send(Incoming.HANDSHAKE, b'')
            await client.send(Incoming.LOGIN, login_body('Tlsmouse', 'not-a-real-password'))
            await client.wait_for(Outgoing.JOINED_ROOM)
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Line 145: an account to log in with.
- Line 146: `support.Client` with a TLS context connects with `ssl=...` and `server_hostname='localhost'`.
- Line 147: by default both sides pick the newest version, TLS 1.3.
- Lines 148–150: the normal handshake and login packets work unchanged inside TLS, ending with a room join.
- Lines 151–152: cancel the room loops this test created.

### Lines 154–159 — TLS 1.2 is the minimum

```python
    async def test_tls_1_2_is_the_minimum(self):
        context = self.client_context()
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        _, writer = await self.handshake(context)
        self.assertEqual(writer.get_extra_info('ssl_object').version(), 'TLSv1.2')
        self.assertEqual(self.tls.context.minimum_version, ssl.TLSVersion.TLSv1_2)
```

- Lines 155–158: a client limited to TLS 1.2 still connects (with 1.2).
- Line 159: the server context refuses anything older; the test checks this setting directly rather than connecting with an older client.

### Lines 161–165 — wrong CA or wrong name is refused

```python
    async def test_other_ca_and_wrong_name_refused(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            await self.handshake(self.client_context(self.shared / 'other' / 'root.pem'))
        with self.assertRaises(ssl.SSLCertVerificationError):
            await self.handshake(self.client_context(), hostname='tfm.test')
```

- Lines 162–163: a client that trusts a different root rejects the server.
- Lines 164–165: a client that trusts the right root but expects host `tfm.test` rejects a certificate made for `localhost`.

### Lines 167–174 — a plaintext client gets no game packet

```python
    async def test_plaintext_client_gets_no_game_packet(self):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        self.writers.append(writer)
        writer.write(b'\x08\x00\x1c\x01' + support.utf('') + b'\x00\x00\x00\x00')
        await writer.drain()
        data = await asyncio.wait_for(reader.read(100), 5)
        self.assertTrue(data == b'' or data[0] == 0x15, data)
        self.assertFalse(self.world.rooms)
```

- Line 168: a normal unencrypted socket.
- Line 170: a hand-made game frame: length 8, sequence byte 0, code `(0x1c, 0x01)` = `HANDSHAKE (28, 1)`, then an empty utf and 4 zero bytes (8 bytes after the sequence byte).
- Lines 172–173: the server treats this as a broken TLS hello: it either closes (`b''`) or replies with a TLS alert record (`0x15`). Either way it is not a game packet. The `data` argument is printed if the assertion fails.
- Line 174: no player got far enough to create a room.

### Lines 176–183 — renewed certificate served without restart

```python
    async def test_renewed_cert_served_without_restart(self):
        _, writer = await self.handshake(self.client_context())
        before = writer.get_extra_info('ssl_object').getpeercert()['serialNumber']
        self.assertFalse(self.tls.reload())
        run_certs('--ca', str(self.ca), 'renew', '--name', 'localhost', '--out', str(self.out), '--force')
        self.assertTrue(self.tls.reload())
        _, writer = await self.handshake(self.client_context())
        self.assertNotEqual(writer.get_extra_info('ssl_object').getpeercert()['serialNumber'], before)
```

- Lines 177–178: connect and note the serial the server presented.
- Line 179: nothing changed on disk, so `reload()` returns `False` (no work done).
- Line 180: force a new certificate into this test's copy of the files.
- Line 181: now `reload()` loads it and returns `True`. In production `ServerTLS.watch()` calls `reload()` every 30 s.
- Lines 182–183: a new connection gets the new serial; the server was never restarted.

### Lines 185–192 — mismatched files keep the old certificate

```python
    async def test_mismatched_files_keep_the_old_cert(self):
        _, writer = await self.handshake(self.client_context())
        before = writer.get_extra_info('ssl_object').getpeercert()['serialNumber']
        (self.out / 'server.key').write_bytes(certs.new_key())
        with self.assertRaises(ssl.SSLError):
            self.tls.reload()
        _, writer = await self.handshake(self.client_context())
        self.assertEqual(writer.get_extra_info('ssl_object').getpeercert()['serialNumber'], before)
```

- Line 188: replace only the key with an unrelated new key, as if a renewal stopped half-way.
- Lines 189–190: `reload()` raises `ssl.SSLError` because the key does not match the certificate. The check happens on a throwaway context first.
- Lines 191–192: new connections still work and get the old certificate: the live context was never touched.

### Lines 195–201 — what counts as loopback

```python
class PlaintextPolicyTest(unittest.TestCase):
    def test_loopback(self):
        self.assertTrue(is_loopback('127.0.0.1'))
        self.assertTrue(is_loopback('localhost'))
        self.assertTrue(is_loopback('::1'))
        self.assertFalse(is_loopback('0.0.0.0'))
        self.assertFalse(is_loopback('tfm.example.com'))
```

- `0.0.0.0` means "all interfaces", so it is not loopback. Host names other than `localhost` are not resolved and count as non-loopback. This class needs no openssl and is never skipped.

### Lines 203–208 — plaintext refused off loopback

```python
    def test_plaintext_refused_off_loopback(self):
        with contextlib.redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            main(['--host', '0.0.0.0', '--port', '0'])
        self.assertIn('refusing plaintext', err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(['--tls-cert', 'server.pem'])
```

- Lines 204–206: starting on all interfaces without TLS or `--plaintext` stops with an argparse error containing "refusing plaintext". The server never starts listening.
- Lines 207–208: `--tls-cert` without `--tls-key` is also an error ("go together").

### Lines 211–212 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

Certificate renewal without downtime (`test_renewed_cert_served_without_restart`):

```mermaid
sequenceDiagram
    participant Tool as tools/certs.py renew --force
    participant Files as server.pem / server.key
    participant TLS as ServerTLS
    participant C as New client
    Tool->>Files: write new key + chain (atomic replace)
    TLS->>Files: reload(): mtime/size changed?
    TLS->>TLS: test-load on throwaway context
    TLS->>TLS: load into live context
    C->>TLS: TLS handshake
    TLS-->>C: new certificate (new serial)
```

## Gotchas

- Without `openssl` on `PATH`, `CertsToolTest` and `TlsServerTest` are skipped silently (reported as "skipped"), not failed.
- The skip only checks that *an* `openssl` exists. `tools/certs.py` needs OpenSSL 3.4+ (it passes `-not_before`/`-not_after`); on macOS's default LibreSSL 3.3.6 the class setup fails with `unknown option -not_before` and these tests show as errors, not skips (observed when running this file locally).
- `certs.openssl` calls `sys.exit` on any openssl failure, so failures show up as `SystemExit`, not `CalledProcessError`.
- `ServerTLS.reload` detects changes by modification time and size only; rewriting identical bytes within the same nanosecond timestamp would not be noticed.
- `TlsServerTest.asyncTearDown` does not cancel room tasks; tests that log in must do it themselves (as `test_game_protocol_over_tls_1_3` does).
- `test_plaintext_client_gets_no_game_packet` accepts two outcomes because OpenSSL versions differ in whether they send an alert before closing.
- The test imports `login_body` from `test_security`, so renaming that helper breaks this file too.
