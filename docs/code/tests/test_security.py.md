# tests/test_security.py

What this file does: tests the server's abuse protections and password storage. Unit tests drive `server/net/security.py`'s `Throttle` with a fake clock to prove the rules for failed logins (account lock with doubling duration, a 15-minute window, IP blocking after spraying many accounts), sign-up and connection limits per IP, the exemption for private/shared addresses, and bounded memory. Another unit test proves old, weaker password hashes are upgraded on login. End-to-end tests start a real server and prove that a locked account refuses even the right password, that every step writes a JSON audit log line without leaking the password hash, that idle unauthenticated connections are closed, that logged-in players are not, and that an oversized frame closes the connection.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `server/net/security.py` (`Limits`, `Throttle`, `is_public`, `audit` / logger `security`), `server/accounts/store.py` (`Accounts.authenticate`, `stretch`, `PBKDF2_ROUNDS`, `LEGACY_PBKDF2_ROUNDS`), `server/accounts/login.py` (`on_login`, `log_in` call the throttle and `audit`), `server/game/player.py` (`Player.run`: connection limit and login deadline), `server/net/protocol.py` (`read_frame` / `MAX_FRAME`) |
| Who else uses `Throttle` | `server/game/world.py` creates one per world (`World(..., throttle=...)`); `login.py` and `player.py` call it |
| Test helpers | `tests/support.py`: `Client`, `block`, `client_hash`, `utf`, `temp_db_path` |
| How it is run | `python3 -m unittest discover -s tests -p test_security.py` |

```mermaid
flowchart LR
    T[tests/test_security.py] -->|ThrottleTest| S[net/security.py Throttle]
    T -->|PasswordHashTest| A[accounts/store.py authenticate]
    T -->|SecurityServerTest| C[support.Client / raw sockets]
    C -- TCP --> P[game/player.py run]
    P --> S
    P --> L[accounts/login.py]
    L --> S
    L --> AU[audit -> logger 'security']
    AU --> H[test log handler]
```

## Key ideas

- **Throttle**: an in-memory rate limiter. It remembers recent failures per account and per IP in `deque`s (double-ended queues: fast append on the right, fast pop on the left) and drops entries older than a time window.
- **`Limits`**: a frozen dataclass (a class whose fields are declared with types and get an auto `__init__`; "frozen" means read-only) with the defaults: lock an account after 5 failures within 15 minutes for 60 s, doubling each time up to 1 hour; block a public IP after 20 failures within 15 minutes for 15 minutes; 3 sign-ups per public IP per hour; 10 simultaneous connections per public IP; close a connection that has not logged in after 10 minutes; remember at most 10 000 keys per table.
- **Fake clock**: `Throttle` takes a `clock` function (default `time.monotonic`). The test passes a callable object whose time it can move forward instantly.
- **Public vs private IP**: `is_public(ip)` is `ipaddress.ip_address(ip).is_global`. Loopback (`127.0.0.1`, `::1`), Docker (`172.17.0.1`), LAN (`192.168.x`, `10.x`) and invalid strings are not public. Per-IP limits only apply to public IPs, because behind Docker/NAT all players share one private address.
- **Audit log**: `audit(event, **fields)` writes one JSON object per event to the `security` logger, e.g. `{"security": "login_failed", "account": "mouse", "ip": "127.0.0.1", "at": ...}`.
- **PBKDF2**: a deliberately slow password hashing function (`hashlib.pbkdf2_hmac`) that runs SHA-256 many times ("rounds") with a salt (random bytes stored per account). The client already sends a salted SHA-256 (`client_hash`), which is as good as a password, so the server stretches it with 600 000 rounds. Accounts created with the old 200 000 rounds are re-hashed on their next good login.
- **Frame limit**: each client packet is prefixed by a varint length; `read_frame` refuses lengths over `MAX_FRAME` (1 MiB) by raising `ConnectionError`, which closes the connection.
- **Fake client**: `support.Client` opens a real socket, collects incoming packets in `received`, and `wait_for(code)` pops the first packet with that code. Two tests use raw `asyncio.open_connection` instead, to see the socket close.

## Walkthrough

### Lines 1–18 — imports

```python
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
```

- Line 1: raw sockets and sleeps.
- Line 2: `contextlib.closing` closes a SQLite connection at the end of a `with` block (a SQLite connection used as a context manager only commits/rolls back, it does not close).
- Line 3: to compute an old-style hash by hand.
- Lines 4–5: parse audit log lines and attach a log handler.
- Line 6: edit the database directly.
- Line 9: round counts (`600_000` and `200_000`) and the account store.
- Line 13: frame limit and varint encoder, to build an oversized frame.
- Line 14: the throttle pieces under test.

### Lines 20–23 — constants

```python
CATALOG = Catalog.load()
PASSWORD = 'not-a-real-password'
PUBLIC = '8.8.4.4'
OTHER_PUBLIC = '1.1.1.1'
```

- Lines 22–23: two well-known public DNS addresses used as "attacker" and "someone else". No network traffic goes to them; they are only strings.

### Lines 26–27 — login body

```python
def login_body(name: str, password: str) -> bytes:
    return block(utf(name) + b'\x2e' + utf(client_hash(password)) + utf('') + utf(''))
```

- The `LOGIN` form: name, an ignored byte, the client password hash, empty loader URL, empty room (default). Wrapped in a `block` (2-byte word count + padded data).

### Lines 30–35 — fake clock

```python
class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now
```

- An object that can be called like a function (`__call__`), returning `now`. Tests change `self.clock.now` to jump ahead in time. Starts at 1000 so "now minus window" stays positive.

### Lines 38–45 — throttle test setup

```python
class ThrottleTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.throttle = Throttle(Limits(), self.clock)

    def fail_logins(self, times: int, ip: str = PUBLIC, account: str = 'mouse') -> None:
        for _ in range(times):
            self.throttle.login_failed(ip, account)
```

- Line 41: a throttle with default limits and the fake clock.
- Lines 43–45: record `times` failed logins for an account from an IP.

### Lines 47–58 — account lock after 5 failures, doubling

```python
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
```

- Lines 48–49: 4 failures: not locked. `login_refusal` returns `''` for "allowed".
- Lines 50–51: the 5th failure locks the account, for everyone (checked from a different IP) and case-insensitively (`Mouse` vs `mouse`).
- Lines 52–53: after 61 s the first 60 s lock has expired.
- Lines 54–56: 5 more failures lock it again, now for 120 s (60 × 2¹), so after 61 s it is still locked.
- Lines 57–58: after 121 s in total the second lock has expired.

### Lines 60–66 — success resets the doubling

```python
    def test_success_resets_the_backoff(self):
        self.fail_logins(5)
        self.clock.now += 61
        self.throttle.login_succeeded('mouse')
        self.fail_logins(5)
        self.clock.now += 61
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), '')
```

- A good login clears the failure list and the lock level, so the next lock is 60 s again (expired after 61 s), not 120 s.

### Lines 68–72 — old failures are forgotten

```python
    def test_failures_outside_the_window_are_forgotten(self):
        self.fail_logins(4)
        self.clock.now += 15 * 60 + 1
        self.fail_logins(1)
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'mouse'), '')
```

- 4 failures, then 15 minutes and 1 s later one more: the first 4 fell out of the 15-minute window, so there is only 1 recent failure and no lock.

### Lines 74–78 — spraying many accounts blocks the IP

```python
    def test_public_ip_blocked_after_spraying_many_accounts(self):
        for index in range(20):
            self.throttle.login_failed(PUBLIC, f'victim{index}')
        self.assertEqual(self.throttle.login_refusal(PUBLIC, 'someone'), 'ip_blocked')
        self.assertEqual(self.throttle.login_refusal(OTHER_PUBLIC, 'someone'), '')
```

- One failure on each of 20 different accounts (no account reaches 5) still adds up to 20 failures for the IP, which gets blocked for any account.
- Other IPs are unaffected.

### Lines 80–87 — shared private address is never blocked

```python
    def test_shared_private_address_is_never_blocked(self):
        for index in range(50):
            self.throttle.login_failed('172.17.0.1', f'victim{index}')
        self.assertEqual(self.throttle.login_refusal('172.17.0.1', 'someone'), '')
        self.assertTrue(all(self.throttle.connect('172.17.0.1') for _ in range(50)))
        for _ in range(5):
            self.throttle.signed_up('127.0.0.1')
        self.assertTrue(self.throttle.signup_allowed('127.0.0.1'))
```

- Lines 81–83: 50 failures from the Docker gateway address do not block it (only per-account locks apply).
- Line 84: 50 simultaneous connections are allowed (limit is 10 only for public IPs).
- Lines 85–87: loopback can sign up any number of times.

### Lines 89–99 — sign-ups and connections per public IP

```python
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
```

- Lines 90–93: 3 sign-ups allowed, the 4th refused.
- Lines 94–95: after an hour the window is clear again.
- Lines 96–97: 10 open connections are allowed, the 11th refused.
- Lines 98–99: closing one frees a slot.

### Lines 101–105 — memory is bounded

```python
    def test_tracking_is_bounded(self):
        throttle = Throttle(Limits(tracked_keys=100), self.clock)
        for index in range(1000):
            throttle.login_failed('10.0.0.1', f'random{index}')
        self.assertLessEqual(len(throttle.account_failures), 100)
```

- An attacker trying random names must not grow the table forever. With a cap of 100 keys, adding a new key evicts the oldest one (`del table[next(iter(table))]`; Python dicts keep insertion order).

### Lines 107–110 — what counts as public

```python
    def test_is_public(self):
        self.assertTrue(is_public(PUBLIC))
        for ip in ('127.0.0.1', '::1', '172.17.0.1', '192.168.0.10', '10.1.2.3', '', 'garbage'):
            self.assertFalse(is_public(ip), ip)
```

- Public DNS is public. Loopback (v4 and v6), Docker, LAN ranges, empty and invalid strings are not; invalid input never raises.

### Lines 113–127 — legacy password hashes are upgraded

```python
class PasswordHashTest(unittest.TestCase):
    def test_legacy_hash_is_upgraded_on_login(self):
        path = support.temp_db_path(self)
        accounts = Accounts(path)
        accounts.create('Mouse', '', client_hash(PASSWORD))
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            (salt,) = conn.execute('SELECT salt FROM accounts').fetchone()
            legacy = hashlib.pbkdf2_hmac('sha256', client_hash(PASSWORD).encode(), salt, LEGACY_PBKDF2_ROUNDS)
            conn.execute('UPDATE accounts SET password = ?, pbkdf2_rounds = ?', (legacy, LEGACY_PBKDF2_ROUNDS))
        self.assertIsNone(accounts.authenticate('Mouse', client_hash('wrong')))
        self.assertEqual(accounts.authenticate('Mouse', client_hash(PASSWORD)), 'Mouse')
        with contextlib.closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute('SELECT pbkdf2_rounds FROM accounts').fetchone()[0], PBKDF2_ROUNDS)
        self.assertEqual(accounts.authenticate('Mouse', client_hash(PASSWORD)), 'Mouse')
        self.assertIsNone(accounts.authenticate('Nobody', client_hash(PASSWORD)))
```

- Lines 115–117: a new account (stored with 600 000 rounds).
- Line 118: open the DB directly. `closing(...)` closes it at the end; the second `conn` in the `with` makes the block a transaction (commit on success).
- Lines 119–121: read the account's salt, compute the same hash with the old 200 000 rounds, and overwrite the stored hash and round count, simulating an account from before the upgrade.
- Line 122: a wrong password still fails.
- Line 123: the right password works with the old hash.
- Lines 124–125: and the stored round count is now 600 000 (re-hashed).
- Line 126: logging in again works with the new hash.
- Line 127: unknown accounts return `None` (the code still runs one PBKDF2 so timing does not reveal whether a name exists).

### Lines 130–145 — server test setup with audit capture

```python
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
```

- Lines 132–133: database with one account `Mouse`.
- Lines 134–135: the world uses a throttle with the fake clock, so the test can expire locks instantly.
- Lines 136–137: server on a random port.
- Lines 138–140: a bare `logging.Handler` whose `emit` is replaced to parse each audit line as JSON and store it.
- Lines 141–142: attach it to the `security` logger.
- Lines 143–145: undo both changes after the test (cleanups run in reverse order), and set the level to INFO so `audit` lines are not filtered out.

### Lines 147–151 — teardown

```python
    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Stop the server and cancel room loops.

### Lines 153–168 — locked account refuses even the right password

```python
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
```

- Lines 155–157: five wrong passwords, each answered `WRONG_LOGIN`. The test waits for each answer because the server ignores a new login while a password check is running.
- Lines 158–159: the right password is refused while locked, with the same `WRONG_LOGIN` code (an attacker cannot tell "locked" from "wrong").
- Lines 160–162: one fake minute later it works.

```python
        events = [entry['security'] for entry in self.audit]
        self.assertEqual(
            events, ['login_failed'] * 4 + ['account_locked', 'login_failed', 'login_refused', 'login_succeeded']
        )
        self.assertTrue(all(entry['ip'] == '127.0.0.1' and 'account' in entry for entry in self.audit))
        self.assertNotIn(client_hash(PASSWORD), json.dumps(self.audit))
```

- Lines 163–166: the exact audit sequence. On the 5th failure the throttle logs `account_locked` before `log_in` logs `login_failed`. The refused attempt logs `login_refused`; the last one `login_succeeded`.
- Line 167: every entry has the client's IP (loopback in tests) and an account.
- Line 168: the password hash never appears in the logs.

### Lines 170–174 — idle connection is closed

```python
    async def test_idle_connection_that_never_logs_in_is_closed(self):
        self.world.throttle = Throttle(Limits(login_deadline=0.3), self.clock)
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b'')
        writer.close()
```

- Line 171: replace the throttle with a 0.3 s login deadline. `Player.run` reads `world.throttle` when the connection starts, so the new one applies. The deadline uses the real event loop timer, not the fake clock.
- Line 172: open a raw socket and send nothing.
- Line 173: `reader.read()` with no size reads until end of stream; `b''` means the server closed it. `wait_for(..., 3)` fails the test if that takes over 3 s.

### Lines 176–182 — logged-in players are kept

```python
    async def test_logged_in_player_is_kept_past_the_deadline(self):
        self.world.throttle = Throttle(Limits(login_deadline=1.5), self.clock)
        async with Client(self.port) as client:
            await client.send(Incoming.LOGIN, login_body('Mouse', PASSWORD))
            await client.wait_for(Outgoing.LOGIN_OK)
            await asyncio.sleep(2)
            self.assertIsNotNone(self.world.find_player('Mouse'))
```

- With a 1.5 s deadline, log in, wait 2 s: the player is still online (`close_if_not_logged_in` only closes when `logged_in` is false). The deadline is 1.5 s here rather than 0.3 s, presumably so the slow PBKDF2 login check has time to finish first.

### Lines 184–189 — oversized frame closes the connection

```python
    async def test_oversized_frame_closes_the_connection(self):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.port)
        writer.write(encode_varint(MAX_FRAME + 1) + b'\x00')
        await writer.drain()
        self.assertEqual(await asyncio.wait_for(reader.read(), 3), b'')
        writer.close()
```

- Line 186: announce a frame of 1 MiB + 1 byte, plus a sequence byte; no payload is sent.
- Line 188: the server refuses as soon as it has decoded the length (before trying to read the body) and closes the socket.

### Lines 192–193 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

`test_locked_account_refuses_even_the_right_password`:

```mermaid
sequenceDiagram
    participant C as Client
    participant L as login.on_login / log_in
    participant T as Throttle (fake clock)
    participant A as audit log
    loop 5 times
        C->>L: LOGIN wrong password
        L->>T: login_refusal -> ''
        L->>L: authenticate (thread) -> None
        L->>T: login_failed (5th: lock 60 s)
        T-->>A: account_locked (5th only)
        L-->>A: login_failed
        L-->>C: LOGIN_RESULT WRONG_LOGIN
    end
    C->>L: LOGIN right password
    L->>T: login_refusal -> 'account_locked'
    L-->>A: login_refused
    L-->>C: LOGIN_RESULT WRONG_LOGIN
    Note over T: test moves clock +61 s
    C->>L: LOGIN right password
    L-->>A: login_succeeded
    L-->>C: LOGIN_OK
```

## Gotchas

- Tests connect from `127.0.0.1`, which is not public, so IP-level blocks and connection limits never trigger in the server tests; only account locks do.
- `login_refused` is logged once per connection (`player.refusal_logged`), not on every refused attempt.
- The fake clock only drives the `Throttle`; the login deadline is a real `call_later` timer.
- Account keys are lower-cased in the throttle, so locks are case-insensitive.
- Replacing `world.throttle` after start only affects connections opened afterwards.
