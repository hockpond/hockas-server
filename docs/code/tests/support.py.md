# tests/support.py

## What this file does

Shared helpers for the test suites. It gives tests a scripted **fake game client** (`Client`) that opens a real TCP
(or TLS) socket to a server started on a random port, sends packets the way the Flash client does and collects the
packets the server sends back. It also has small byte builders (`utf`, `block`), the client-side password hash
(`client_hash`), a throw-away database path (`temp_db_path`), a writer stub (`FakeWriter`) and a CAPTCHA "reader"
(`read_captcha`) that decodes the registration image back into letters. Importing it also pins every new account's
`#0000` tag to `#1234`, so test expectations can hard-code names like `Mouse#1234`.

## Where it fits

`support.py` is not a test itself (its name does not start with `test_`), so `unittest discover` never runs it; tests
import it as a plain module because `python -m unittest discover -s tests` puts `tests/` on `sys.path`.

| Imported by | Uses |
|---|---|
| `tests/test_accounts.py` | `temp_db_path`, and the `TAG` patch (expects `Old#1234`) |
| `tests/test_commands.py`, `test_fashion.py`, `test_gift_codes.py`, `test_inventory.py` | `Client`, `client_hash`, `utf`, `block`, `temp_db_path` |
| `tests/test_communities.py`, `test_logs.py` | `Client`, `block`, `utf`, `temp_db_path`, `client_hash` |
| `tests/test_login_rules.py` | `read_captcha` |
| `tests/test_mode_stats.py`, `test_racing.py`, `test_room_list.py`, `test_rotation.py`, `test_security.py`, `test_server.py`, `test_social.py`, `test_tls.py`, `test_tribes.py` | same helpers (`test_tls.py` passes an `ssl.SSLContext` as the second argument of `Client`) |

It depends on:

- `server/accounts/store.py` — it overwrites `store.random_tag`.
- `server/accounts/captcha.py` — constants (`SCALE`, `INK`, `LETTERS`, `LETTER_WIDTH`, `GLYPH_WIDTH`, `FONT`) used to read
  the image.
- `server/net/protocol.py` — `PacketReader` (reads big-endian fields) and `encode_varint`.

```mermaid
flowchart LR
    T[tests/test_*.py] -->|import support| S[tests/support.py]
    S --> P[server/net/protocol.py]
    S --> C[server/accounts/captcha.py]
    S -. patches random_tag .-> ST[server/accounts/store.py]
    S -->|TCP 127.0.0.1:port| SRV[server started by server.app.start]
```

## Key ideas

| Term | Meaning |
|---|---|
| Packet code | Every packet starts with two bytes `(category, code)`, e.g. `(26, 8)` = login. `Incoming`/`Outgoing` in `server/net/opcodes.py` name them. |
| Frame | How a packet travels on TCP. Client to server: `varint length` + one unused "sequence" byte + packet. Server to client: `varint length` + packet (no extra byte). |
| varint / LEB128 | A variable-length integer: 7 bits of value per byte, the high bit (`0x80`) means "another byte follows". Small numbers take one byte. The server's `encode_varint` is the *signed* variant; lengths are never negative, so the readers here decode the unsigned form. |
| `utf` string | A 2-byte big-endian length followed by the UTF-8 bytes (Java/ActionScript `writeUTF` style). |
| block | The login form is wrapped in a "block": a 2-byte count of 4-byte words, then the bytes padded to a multiple of 4 (the client could encrypt it with XXTEA; the run build doesn't). |
| `struct.pack('>H', n)` | Packs `n` as a big-endian (`>`) unsigned 16-bit (`H`) integer. `I` = unsigned 32-bit. |
| asyncio | Python's single-threaded concurrency library. `async def` functions are coroutines; `await` pauses one until I/O is ready. |
| asyncio task | A coroutine scheduled to run "in the background" on the event loop (`asyncio.ensure_future`). |
| async context manager | An object usable with `async with`; Python calls `__aenter__` on entry and `__aexit__` on exit. |
| `addCleanup` | `unittest` method that registers a function to run after the test, even when it fails. |
| CAPTCHA | The picture of 4 letters shown when creating an account; drawn by `server/accounts/captcha.py` from a tiny 5x7 bitmap font. |
| Tag | The `#1234` part of `Name#1234`; normally random per account. |

## Walkthrough

### Line 1 — module docstring

```python
"""Shared test helpers: a fake client connection and a captcha reader."""
```

- One-line description: the file holds shared helpers, mainly a fake client connection and a captcha reader.

### Lines 3–9 — standard library imports

```python
import asyncio
import base64
import hashlib
import os
import struct
import tempfile
import zlib
```

- `asyncio`: sockets and timing for the fake client.
- `base64`, `hashlib`: rebuild the password hash the real client sends.
- `os`, `tempfile`: create and delete temporary database files.
- `struct`: pack and unpack big-endian numbers.
- `zlib`: decompress the CAPTCHA image.

### Lines 11–12 — server imports

```python
from server.accounts import captcha, store
from server.net.protocol import PacketReader, encode_varint
```

- `captcha` gives the image constants and font; `store` is imported so its `random_tag` can be replaced.
- `PacketReader` reads fields from received packets; `encode_varint` builds the frame length when sending.

### Lines 14–15 — fixed account tag

```python
TAG = 1234
store.random_tag = lambda: TAG
```

- `TAG = 1234` is the tag every account created during tests gets.
- `store.random_tag = lambda: TAG` replaces the function *inside the `store` module*. `store.py` did `from server.accounts.nicknames import random_tag`, so its calls look up the name `random_tag` in `store`'s own namespace — that is exactly the name being replaced. `nicknames.random_tag` itself is untouched.
- This runs once, at import time, and affects every test in the same process (all test modules import `support`).

### Lines 17–53 — CLIENT_SALT: the client's fixed 32-byte salt

```python
CLIENT_SALT = bytes(
    b & 0xFF
    for b in [
        -9,
        26,
        -90,
        -34,
        -113,
        23,
        118,
        -88,
        3,
        -99,
        50,
        -72,
        -95,
        86,
        -78,
        -87,
        62,
        -35,
        67,
        -99,
        -59,
        -35,
        -50,
        86,
        -45,
        -73,
        -92,
        5,
        74,
        13,
        8,
        -80,
    ]
)
```

- A list of 32 signed byte values (-128..127), as they appear in the decompiled ActionScript client.
- `b & 0xFF` turns each signed value into the unsigned 0..255 value Python `bytes` needs (e.g. `-9 & 0xFF == 247`).
- `bytes(... for b in [...])` builds an immutable 32-byte string from the generator.
- The values are not secret: they are the same in every copy of the game client.

### Lines 56–59 — client_hash: what the client sends instead of the password

```python
def client_hash(password: str) -> str:
    """What the client sends for a password (client: PasswordHasher.hashPasswordForLogin)."""
    hex_digest = hashlib.sha256(password.encode()).hexdigest().encode()
    return base64.b64encode(hashlib.sha256(hex_digest + CLIENT_SALT).digest()).decode()
```

- The docstring names the client function this mirrors: `PasswordHasher.hashPasswordForLogin`.
- Line 58: SHA-256 of the password, as a lowercase **hex string**, then encoded back to bytes (64 ASCII bytes).
- Line 59: SHA-256 again over `hex digest + CLIENT_SALT`, then Base64 of the 32-byte result, as `str`.
- Tests pass this string in the login packet and to `Accounts.create`, just like the real client and server do. The server never sees the plain password; it stores a PBKDF2 stretch of this value.

### Lines 62–67 — temp_db_path: a fresh SQLite path per test

```python
def temp_db_path(test_case) -> str:
    handle, path = tempfile.mkstemp(suffix='.db')
    os.close(handle)
    os.remove(path)
    test_case.addCleanup(lambda: os.path.exists(path) and os.remove(path))
    return path
```

- `tempfile.mkstemp(suffix='.db')` creates an empty file with a unique name and returns an OS file handle and the path.
- `os.close(handle)` closes that low-level handle (otherwise it leaks).
- `os.remove(path)` deletes the file: only the unique *name* is wanted, so SQLite creates the database itself.
- `test_case.addCleanup(...)` deletes the database after the test. The `os.path.exists(path) and os.remove(path)` trick avoids an error when the test never created the file.
- Returns the path; tests pass it to `Accounts(...)`, `GiftCodes(...)` and so on.

### Lines 70–72 — utf: encode a string field

```python
def utf(text: str) -> bytes:
    encoded = text.encode()
    return struct.pack('>H', len(encoded)) + encoded
```

- Encodes `text` as UTF-8 and prefixes its byte length as a big-endian unsigned short (`>H`).
- This is the same layout `PacketReader.utf()` reads on the server. The length counts bytes, not characters.

### Lines 75–77 — block: wrap the login form

```python
def block(body: bytes) -> bytes:
    body += b'\x00' * (-len(body) % 4)
    return struct.pack('>H', len(body) // 4) + body
```

- Line 76: pads the body with zero bytes up to a multiple of 4. `-len(body) % 4` is "how many bytes are missing to the next multiple of 4" (0 when already aligned).
- Line 77: prefixes the number of 4-byte words as a big-endian short. The server's `PacketReader.block()` reads that count and takes `count * 4` bytes.

### Lines 80–92 — read_captcha: decode the image into ink cells

```python
def read_captcha(payload: bytes) -> str:
    """Reads the letters back from a CAPTCHA packet payload, the way a person would."""
    reader = PacketReader(payload)
    image = PacketReader(zlib.decompress(reader.take(reader.int())))
    image.byte()
    width, height, count = image.short(), image.short(), image.short()
    pixels = struct.unpack(f'>{count}I', image.rest())
    ink = {
        (x // captcha.SCALE, y // captcha.SCALE)
        for y in range(height)
        for x in range(width)
        if pixels[y * width + x] == captcha.INK
    }
```

- The docstring says the goal: read the letters "the way a person would" — by looking at the pixels, not by peeking at server state.
- Line 82: the payload of the CAPTCHA packet is `int length` + zlib data (see `send_new_captcha` in `server/accounts/login.py`).
- Line 83: reads the length, takes that many bytes, decompresses them and wraps the result in a new reader.
- Line 84: skips the first byte (colour mode 0).
- Line 85: width, height and pixel count, each a 16-bit short.
- Line 86: the rest is `count` 32-bit ARGB pixels; `struct.unpack(f'>{count}I', ...)` turns them into a tuple of ints.
- Lines 87–92: a set comprehension that collects every **grid cell** containing ink. The server draws each font cell as a `SCALE x SCALE` (3x3) square, so dividing pixel coordinates by `SCALE` gives the cell. `pixels[y * width + x]` is row-major indexing. `captcha.INK` is opaque black `0xFF000000`.

### Lines 93–107 — read_captcha: match each letter against the font

```python
    text = ''
    for i in range(captcha.LETTERS):
        left = 2 + i * captcha.LETTER_WIDTH
        cells = {cell for cell in ink if left <= cell[0] < left + captcha.GLYPH_WIDTH}
        for letter, rows in captcha.FONT.items():
            for top in (1, 2, 3):
                glyph = {
                    (left + x, top + y)
                    for y, row in enumerate(rows)
                    for x in range(captcha.GLYPH_WIDTH)
                    if row >> (4 - x) & 1
                }
                if glyph == cells:
                    text += letter
    return text
```

- Line 93: the answer is built letter by letter.
- Line 94: there are `captcha.LETTERS` (4) letters.
- Line 95: letter `i` starts at column `2 + i * LETTER_WIDTH` (2 is the left margin, `LETTER_WIDTH` is 6: a 5-wide glyph plus a gap).
- Line 96: keeps only the ink cells inside this letter's 5 columns.
- Line 97: tries every letter of the font. `FONT` maps a letter to 7 row bit masks.
- Line 98: the server draws each letter at a random top row between 1 and 3, so all three are tried.
- Lines 99–104: builds the set of cells the glyph would ink. A **bit mask** stores 5 pixels in one int: `row >> (4 - x) & 1` is 1 when pixel `x` (0 = leftmost, the highest of 5 bits) is set.
- Lines 105–106: an exact set match means the letter is found and appended.
- Line 107: returns the decoded text, e.g. `'ZAPW'`.
- Edge case: if two (letter, top) pairs matched the same cells, both would be appended; the font has no such pairs, so in practice one letter is added per position. If nothing matches, that position is silently skipped and the result is shorter than 4.

### Lines 110–120 — FakeWriter: a stand-in for an asyncio StreamWriter

```python
class FakeWriter:
    """Collects what the server writes to one client, split back into packets."""

    def __init__(self):
        self.buffer = bytearray()

    def write(self, data: bytes) -> None:
        self.buffer += data

    async def drain(self) -> None:
        pass
```

- A tiny object with the two methods the server calls on a writer: `write(data)` and `await drain()`.
- `write` appends to an in-memory `bytearray` instead of a socket.
- `drain` does nothing (there is no real buffer to flush).
- Searching `tests/` shows no current user of `FakeWriter`; it is kept for tests that build a `Player` without a socket.

### Lines 122–136 — FakeWriter.packets: split the written bytes back into packets

```python
    def packets(self):
        out, data, pos = [], bytes(self.buffer), 0
        while pos < len(data):
            length = shift = 0
            while True:
                byte = data[pos]
                pos += 1
                length |= (byte & 0x7F) << shift
                shift += 7
                if not byte & 0x80:
                    break
            out.append(data[pos : pos + length])
            pos += length
        self.buffer.clear()
        return out
```

- Line 123: `out` is the result list, `data` a snapshot of the buffer, `pos` the read position.
- Lines 125–132: decode one unsigned varint length: take the low 7 bits of each byte (`byte & 0x7F`), shift them into place (`<< shift`), and stop at the first byte without the continuation bit `0x80`.
- Line 133: the next `length` bytes are one server-to-client packet (code bytes + body).
- Line 134: moves past it.
- Line 135: empties the buffer so the next call only returns new packets.
- This is the **server-to-client** framing: no sequence byte after the length.

### Lines 139–144 — Client: constructor

```python
class Client:
    """A scripted game client over a real socket."""

    def __init__(self, port: int, tls=None):
        self.port, self.tls = port, tls
        self.received = []
```

- A scripted client talking to a real server over a real socket.
- `port` is the random port the test server got; `tls` is an optional `ssl.SSLContext` (used by `test_tls.py`).
- `received` is the list of raw packets read so far (each starts with its two code bytes).

### Lines 146–151 — Client.__aenter__: connect and start reading

```python
    async def __aenter__(self):
        self.reader, self.writer = await asyncio.open_connection(
            '127.0.0.1', self.port, ssl=self.tls, server_hostname='localhost' if self.tls else None
        )
        self.task = asyncio.ensure_future(self._read())
        return self
```

- Line 147–149: `asyncio.open_connection` opens a TCP connection to `127.0.0.1:port` and returns a reader and a writer. With TLS, `server_hostname='localhost'` is the name checked against the certificate; without TLS it must be `None`.
- Line 150: starts `_read()` as a background **asyncio task**, so packets are collected while the test sends.
- Line 151: returns the client itself, so `async with Client(port) as client:` works. Many tests instead call `await Client(port).__aenter__()` directly and keep the client in a list for `asyncTearDown`.

### Lines 153–156 — Client.__aexit__: disconnect

```python
    async def __aexit__(self, *exc):
        self.writer.close()
        self.task.cancel()
        await asyncio.sleep(0.05)
```

- Closes the socket, cancels the reader task, then sleeps 50 ms so the server notices the disconnect (and runs its logout code) before the test continues or the server shuts down.
- `*exc` accepts the exception details `async with` passes; they are ignored, so exceptions still propagate.

### Lines 158–170 — Client._read: the receive loop

```python
    async def _read(self):
        try:
            while True:
                length = shift = 0
                while True:
                    byte = (await self.reader.readexactly(1))[0]
                    length |= (byte & 0x7F) << shift
                    shift += 7
                    if not byte & 0x80:
                        break
                self.received.append(await self.reader.readexactly(length))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
```

- Lines 161–167: the same unsigned varint decoding as `FakeWriter.packets`, one byte at a time with `readexactly(1)` (waits until exactly one byte arrives).
- Line 168: reads the whole packet and appends it to `received`.
- Lines 169–170: when the server closes the connection (`IncompleteReadError`) or the socket errors, the loop ends quietly.
- Cancellation (from `__aexit__`) raises `CancelledError`, which is not caught here, so the task simply stops.

### Lines 172–175 — Client.send: send one packet

```python
    async def send(self, code, body: bytes = b'') -> None:
        data = bytes(code) + body
        self.writer.write(encode_varint(len(data)) + b'\x00' + data)
        await self.writer.drain()
```

- `code` is a tuple like `(26, 8)`; `bytes(code)` turns it into two bytes. `body` is the already-encoded payload.
- Line 174: **client-to-server** framing: varint length of `code + body`, then one `\x00` sequence byte (the server reads and ignores it in `read_frame`), then the packet. Note the length does not count the sequence byte.
- Line 175: `drain()` waits until the bytes are handed to the OS.

### Lines 177–187 — Client.wait_for: wait for a packet with a given code

```python
    async def wait_for(self, code, timeout: float = 5.0) -> PacketReader:
        """Next received packet with `code` (consumed), as a reader positioned after the code."""
        deadline = asyncio.get_event_loop().time() + timeout
        while True:
            for i, packet in enumerate(self.received):
                if (packet[0], packet[1]) == tuple(code):
                    del self.received[i]
                    return PacketReader(packet[2:])
            if asyncio.get_event_loop().time() > deadline:
                raise AssertionError(f'no {code} packet; got {[(p[0], p[1]) for p in self.received]}')
            await asyncio.sleep(0.01)
```

- The docstring: returns the next packet with `code`, removes it from `received`, and returns a `PacketReader` positioned just after the two code bytes.
- Line 179: computes a deadline (`timeout` seconds, default 5) on the event loop's clock.
- Lines 181–184: scans the received packets **in arrival order**; the first match is deleted and returned. Packets with other codes stay in the list for later checks.
- Lines 185–186: after the deadline, fails the test with an `AssertionError` that lists the codes that did arrive — handy when debugging.
- Line 187: otherwise polls again every 10 ms (`asyncio.sleep` lets the reader task run).

### Lines 189–190 — Client.settle: let things happen

```python
    async def settle(self) -> None:
        await asyncio.sleep(0.15)
```

- Sleeps 150 ms so the server can handle what was sent and its answers can arrive. Used when a test checks for the *absence* of a packet or reads server state directly, where `wait_for` cannot be used.

## How it behaves at runtime

A typical test using these helpers:

```mermaid
sequenceDiagram
    participant T as test
    participant C as support.Client
    participant S as server (start(world, port=0))
    T->>C: await Client(port).__aenter__()
    C->>S: TCP connect 127.0.0.1:port
    C-->>C: _read() task starts
    T->>C: send(Incoming.LOGIN, block(utf(name)+b'\x2e'+utf(client_hash(pw))+utf('')+utf('')))
    C->>S: varint(len) + 0x00 + (26,8) + body
    S->>C: varint(len) + (5,21) JOINED_ROOM ...
    C-->>C: received.append(packet)
    T->>C: await wait_for(Outgoing.JOINED_ROOM)
    C-->>T: PacketReader after the code bytes
    T->>C: await __aexit__()
    C->>S: close socket
```

1. The test builds a world and starts a server on port 0 (the OS picks a free port).
2. `Client.__aenter__` connects and starts collecting packets in the background.
3. `send` frames a packet exactly as the Flash client does.
4. `wait_for` returns the first matching packet (consuming it) or fails after 5 s with the list of codes seen.
5. `settle` is used before asserting on server state or on packets that must *not* arrive.

## Gotchas

- **Import side effect:** importing `support` fixes every new account tag to `#1234` for the whole test process. A test
  that wants random tags must undo the patch itself.
- **Two framings:** client-to-server frames carry an extra `\x00` byte after the length; server-to-client frames do
  not. `Client.send` and `Client._read` each implement their own side; mixing them up gives garbage codes.
- **Unsigned varints only:** `_read`/`FakeWriter.packets` decode lengths as unsigned. That is fine for lengths, but they
  are not a general replacement for `PacketReader.varint()`, which is signed.
- **`wait_for` consumes:** a packet returned by `wait_for` is removed from `received`. Tests that scan `received`
  afterwards (e.g. a `messages()` helper) will no longer see it.
- **Timing based:** `settle()` is a fixed 150 ms sleep and `__aexit__` a 50 ms sleep. On a very slow machine a test that
  checks for absence after `settle()` could pass even though the packet would arrive later.
- **`read_captcha` depends on the font layout:** it hard-codes the left margin (2) and the top rows (1–3) that
  `captcha.py` uses (`LEFT_MARGIN`, `MIN_TOP`, `MAX_TOP`). Changing those constants in the server needs the same change here.
- **`FakeWriter` is unused** by the current tests (verified with a search of `tests/`).
