# tests/test_logs.py

## What this file does

Tests for what the server writes to its log. A real server is started and fake clients connect; a custom logging
handler captures the log messages. The tests prove that packets are **not** logged by default (so chat text never
reaches the log), that `--debug-packets` logs only packets of logged-in players, that client error reports and handler
crashes are capped per connection and truncated, that a refused login is audited only once per connection, and that log
lines have the expected `UTC time LEVEL source message` format.

## Where it fits

- Tests: `server/game/player.py` (`Player.handle` debug line, `may_log`, `LOG_BUDGET`), `server/accounts/login.py`
  (`on_client_error`, `MAX_CLIENT_ERROR`, `on_login` refusal audit), `server/net/security.py` (`audit` on the
  `security` logger, `Throttle.login_failed`), `server/app.py` (`setup_logging`, `PACKET_LOGGERS`).
- Helpers: `tests/support.py` (`Client`, `block`, `utf`, `temp_db_path`, `client_hash`) and `login_body` from
  `tests/test_security.py`.

```mermaid
flowchart LR
    C[support.Client] -->|packets| P[Player.handle / handlers]
    P -->|log.debug / log.warning / log.exception| LG[logging: server.game.player, server.accounts.login]
    P -->|audit| SEC[logging: security]
    LG --> CAP[Capture handler in the test]
    SEC --> CAP
```

## Key ideas

| Term | Meaning |
|---|---|
| Logger | A named channel from the `logging` module, e.g. `logging.getLogger('server.game.player')`. Modules use `logging.getLogger(__name__)`, so the name is the module path. |
| Level | Severity filter: DEBUG < INFO < WARNING < ERROR. A logger drops records below its level. |
| Handler | Receives the records a logger accepts and outputs them (to a stream, a file, or here, a list). |
| `record.getMessage()` | The final text after `%` formatting of the message and its arguments. |
| `assertLogs(name, level)` | `unittest` context manager that captures records of that logger at or above the level and fails if there are none. `logs.output` holds `LEVEL:name:message` strings. |
| Log budget | Each connection may cause at most `LOG_BUDGET` (5) error lines. `may_log()` subtracts one per call; on reaching 0 it logs one "further errors ... are not logged" warning and stops. So at most 4 errors + 1 notice appear. |
| Audit log | One JSON line per security event (`login_refused`, `account_locked`, ...) on the `security` logger. |
| Throttle | `server/net/security.py`: counts failed logins; 5 failures lock an account for a while. |

## Walkthrough

### Lines 1–3 — standard imports

```python
import io
import logging
import unittest
```

- `io`: an in-memory text stream to capture formatted output. `logging`: the logging system. `unittest`: tests.

### Lines 5–11 — server imports

```python
from server.accounts.login import MAX_CLIENT_ERROR
from server.accounts.store import Accounts
from server.app import setup_logging, start
from server.game.player import LOG_BUDGET
from server.game.world import World
from server.net.opcodes import Incoming, Outgoing
from server.shop.catalog import Catalog
```

- `MAX_CLIENT_ERROR` (2000): the longest client error report kept. `LOG_BUDGET` (5): error lines per connection.
- `setup_logging` configures the root logger like `python -m server` does; `start` opens the listener.

### Lines 13–14 — shared helpers

```python
import support
from support import Client, block, utf
```

- `support` and its packet builders.

### Lines 16–17 — module constants

```python
CATALOG = Catalog.load()
GUEST_LOGIN = block(utf('Logmouse') + b'\x2e' + utf('') + utf('') + utf(''))
```

- The shop catalog, loaded once.
- `GUEST_LOGIN`: a login form for guest `Logmouse` (empty password hash, empty loader URL, empty room = default room).

### Lines 20–34 — Capture: a handler that stores messages

```python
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
```

- Line 22: the handler itself accepts everything from DEBUG up (the loggers still filter by their own level).
- Lines 24–26: attaches itself to each named logger.
- Lines 28–29: `emit` is called for every record; it stores only the formatted message text.
- Lines 31–34: `close` detaches from the loggers, so later tests are not affected.

### Lines 37–46 — PacketLogTest.asyncSetUp

```python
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
```

- Fresh world and server on a random port.
- Line 42: captures the player, login and security loggers.
- Lines 43–46: sets the player and login loggers to INFO (so DEBUG packet lines are off) and registers a cleanup that restores their previous level.

### Lines 48–53 — PacketLogTest.asyncTearDown

```python
    async def asyncTearDown(self):
        self.capture.close()
        self.server.close()
        await self.server.wait_closed()
        for room in list(self.world.rooms.values()):
            room.round_task.cancel()
```

- Detaches the capture, stops the server and cancels room round tasks.

### Lines 55–61 — play: a short session

```python
    async def play(self, client: Client) -> None:
        await client.send(Incoming.HANDSHAKE, b'')
        await client.send(Incoming.LOGIN, GUEST_LOGIN)
        await client.wait_for(Outgoing.JOINED_ROOM)
        await client.send(Incoming.CROUCH, b'\x01')
        await client.send(Incoming.CHAT, utf('secret words'))
        await client.settle()
```

- Sends `HANDSHAKE` (28,1) before login, logs in as a guest, waits to be in a room.
- Then sends `CROUCH` (4,9) with byte 1 and a `CHAT` message `secret words`, and waits for them to be handled.

### Lines 63–64 — packet_lines

```python
    def packet_lines(self):
        return [line for line in self.capture.lines if line.startswith('<- ')]
```

- The debug line format is `<- name category,code hex`, so packet lines start with `<- `.

### Lines 66–70 — test_packets_not_logged_by_default

```python
    async def test_packets_not_logged_by_default(self):
        async with Client(self.port) as client:
            await self.play(client)
        self.assertEqual(self.packet_lines(), [])
        self.assertNotIn('736563726574', ''.join(self.capture.lines))
```

- At INFO level there are no packet lines.
- `736563726574` is the hex of `secret`: the chat text must not appear in any captured line, hex or otherwise.

### Lines 72–78 — test_debug_logs_only_logged_in_packets

```python
    async def test_debug_logs_only_logged_in_packets(self):
        logging.getLogger('server.game.player').setLevel(logging.DEBUG)
        async with Client(self.port) as client:
            await self.play(client)
        codes = [line.split()[2] for line in self.packet_lines()]
        self.assertIn('4,9', codes)
        self.assertNotIn('28,1', codes)
```

- Turns on DEBUG for the player logger (what `--debug-packets` does).
- `line.split()[2]` is the `category,code` part of `<- *Logmouse 4,9 01`.
- The crouch packet `4,9` (sent after login) is logged; the handshake `28,1` (sent before login) is not, because `handle` only logs when `self.logged_in` is true.

### Lines 80–88 — test_client_errors_are_capped_and_truncated

```python
    async def test_client_errors_are_capped_and_truncated(self):
        async with Client(self.port) as client:
            for _ in range(LOG_BUDGET * 3):
                await client.send(Incoming.CLIENT_ERROR, b'\x01\x02__' + b'A' * 10_000)
            await client.settle()
        errors = [line for line in self.capture.lines if 'client error' in line]
        self.assertEqual(len(errors), LOG_BUDGET - 1)
        self.assertTrue(all(len(line) < MAX_CLIENT_ERROR + 100 for line in errors))
        self.assertEqual(sum('not logged' in line for line in self.capture.lines), 1)
```

- Sends 15 `CLIENT_ERROR` packets, each with two bytes `01 02`, the marker `__` and 10 000 `A`s. No login is needed.
- Only `LOG_BUDGET - 1` = 4 lines contain `client error`.
- Each line is shorter than `MAX_CLIENT_ERROR + 100`: the report is cut to 2000 bytes starting at `__`.
- Exactly one "further errors ... not logged" line is written.

### Lines 90–100 — test_handler_crashes_are_capped

```python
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
```

- Logs in, then sends 15 `CHAT` packets whose body is a single byte. `packet.utf()` needs 2 length bytes, so the chat handler raises `struct.error`.
- `Player.handle` catches it and calls `log.exception('   %s failed for %s', ...)` while the budget lasts.
- `assertLogs` captures WARNING and above: 4 "failed for" records (ERROR level from `log.exception`) and 1 "not logged" warning.
- The connection stays open: a crashing handler does not disconnect the player.

### Lines 102–108 — test_refused_logins_audited_once_per_connection: setup

```python
    async def test_refused_logins_audited_once_per_connection(self):
        security = logging.getLogger('security')
        self.addCleanup(security.setLevel, security.level)
        security.setLevel(logging.INFO)
        self.world.accounts.create('Locked', '', support.client_hash('right-password'))
        for _ in range(5):
            self.world.throttle.login_failed('127.0.0.1', 'locked')
```

- Turns on INFO for the `security` logger (restored after the test).
- Creates account `Locked` and records 5 failed logins for it from `127.0.0.1`: that locks the account.
- Imports `login_body` from `test_security.py` (a sibling test module, importable because `tests/` is on `sys.path`).

### Lines 109–115 — test_refused_logins_audited_once_per_connection: ten tries

```python
        from test_security import login_body

        async with Client(self.port) as client:
            for _ in range(10):
                await client.send(Incoming.LOGIN, login_body('Locked', 'right-password'))
                await client.wait_for(Outgoing.LOGIN_RESULT)
        self.assertEqual(sum('login_refused' in line for line in self.capture.lines), 1)
```

- On one connection, sends the correct password 10 times; each time the server answers `LOGIN_RESULT` (wrong login) because the account is locked.
- Only one `login_refused` audit line is written: `player.refusal_logged` is set after the first, so an attacker cannot flood the log by retrying on one connection.

### Lines 118–126 — FormatTest.setUp: isolate the root logger

```python
class FormatTest(unittest.TestCase):
    def setUp(self):
        root = logging.getLogger()
        saved_handlers, saved_level = root.handlers[:], root.level
        root.handlers = []
        self.addCleanup(setattr, root, 'handlers', saved_handlers)
        self.addCleanup(root.setLevel, saved_level)
        player = logging.getLogger('server.game.player')
        self.addCleanup(player.setLevel, player.level)
```

- Saves the root logger's handlers and level, empties its handlers (so `basicConfig` in `setup_logging` will install a new one) and restores everything after the test.
- Also restores the player logger level, which `setup_logging(debug_packets=True)` changes.

### Lines 128–133 — test_lines_have_utc_time_level_and_source

```python
    def test_lines_have_utc_time_level_and_source(self):
        setup_logging()
        stream = io.StringIO()
        logging.getLogger().handlers[0].setStream(stream)
        logging.getLogger('security').info('{"security": "x"}')
        self.assertRegex(stream.getvalue(), r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ INFO security \{"security": "x"\}\n$')
```

- Calls `setup_logging()`, then redirects its stdout handler into a `StringIO`.
- Logs one INFO line on `security`.
- The regex checks the whole line: ISO date and time ending in `Z` (UTC, because `formatter.converter = time.gmtime`), level, logger name, message, newline.

### Lines 135–137 — test_debug_packets_flag

```python
    def test_debug_packets_flag(self):
        setup_logging(debug_packets=True)
        self.assertTrue(logging.getLogger('server.game.player').isEnabledFor(logging.DEBUG))
```

- `setup_logging(debug_packets=True)` sets the packet loggers (`server.game.player`, `server.social.handlers`) to DEBUG.

### Lines 140–141 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

`test_handler_crashes_are_capped`, packet by packet:

| Bad CHAT # | `log_budget` after `may_log()` | Logged |
|---|---|---|
| 1–4 | 4, 3, 2, 1 | `   on_chat failed for *Logmouse` with traceback |
| 5 | 0 | warning `*Logmouse (127.0.0.1): further errors from this connection are not logged` |
| 6–15 | negative | nothing |

The same budget is shared by client error reports, so a mix of both is capped together.

## Gotchas

- Logger levels and handlers are global; every test here restores what it changes (via `addCleanup` or `Capture.close`).
  Forgetting that would make other test files noisy or flaky.
- Packet debug lines include chat text in hex; they are meant only for local debugging.
- The budget is per connection, not per IP: reconnecting gives a new budget (connection limits are handled elsewhere).
- `assertLogs` fails if *nothing* is logged at the level, so it doubles as a check that crashes are logged at all.
- `test_refused_logins_audited_once_per_connection` imports from another test module; renaming `login_body` in
  `test_security.py` breaks this file.
