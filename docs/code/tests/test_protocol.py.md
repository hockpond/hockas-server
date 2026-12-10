# tests/test_protocol.py

What this file does: pure unit tests for the wire format in `server/net/protocol.py` — how numbers and strings are turned into bytes and back, how the old "legacy" text packets look, and how each packet is framed (length-prefixed) on the TCP stream. It also proves the two safety limits that stop a malicious client from sending a never-ending length number. No server is started; one test uses an in-memory `asyncio.StreamReader`.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `server/net/protocol.py`: `Packet`, `PacketReader`, `encode_varint`, `frame`, `legacy_packet`, `read_frame` |
| Other imports | `server/net/opcodes.py` (`Outgoing.LEGACY = (1, 1)`, `Outgoing.LEGACY_PLAYER_DIED = (8, 5)`) |
| Real users of the tested code | Almost every handler: `server/game/player.py` (uses `frame`/`read_frame` for every connection), `server/game/room.py`, `server/game/gameplay.py`, `server/accounts/login.py`, `server/social/*`, `server/tribes/*`, `server/shop/handlers.py`, `server/commands/*`, ... Tests use it too: `tests/support.py` imports `PacketReader` and `encode_varint` |
| How it is run | `python3 -m unittest discover -s tests -p test_protocol.py` |

```mermaid
flowchart LR
    T[tests/test_protocol.py] --> P[server/net/protocol.py]
    T --> O[server/net/opcodes.py]
    P --> O
    PL[server/game/player.py] --> P
    S[tests/support.py] --> P
```

## Key ideas

- **Byte / short / int**: fixed-size big-endian integers of 1, 2 and 4 bytes (`struct` formats `>b`, `>h`, `>i`; upper-case letters are the unsigned versions). Big-endian means the most significant byte comes first.
- **varint (signed LEB128)**: a variable-length integer. Each byte carries 7 bits of the number; the top bit (`0x80`) means "another byte follows". "Signed" means the last byte's bit `0x40` is the sign bit, so small negative numbers are also short (`-1` is one byte `0x7f`). LEB128 = "Little Endian Base 128": the lowest 7 bits come first.
- **utf**: a 2-byte unsigned length followed by that many UTF-8 bytes (the Flash `writeUTF` format).
- **block**: a 2-byte count of 4-byte ints followed by `count * 4` bytes. The real client can XXTEA-encrypt this block; the build this server targets has that off, so it is raw bytes.
- **Packet code**: every packet starts with two bytes `(category, code)`, e.g. `(8, 16)`.
- **Frame**: how packets are separated on the TCP stream. Server to client: `varint length + packet`. Client to server: `varint length + 1 sequence byte + packet` (the sequence byte is read and thrown away).
- **Legacy packet**: the game's old text protocol. Sent as packet `(1, 1)` whose body is one utf string: the two code characters, then fields, all joined by `\x01`.
- **`asyncio.StreamReader`**: the object asyncio gives you to read bytes from a connection. `feed_data` lets a test push bytes into it without a socket. `asyncio.run(coro)` runs one coroutine to completion on a fresh event loop.
- **`subTest`**: lets one test loop over many inputs and report which one failed.

## Walkthrough

### Lines 1–5 — imports

```python
import asyncio
import unittest

from server.net.opcodes import Outgoing
from server.net.protocol import Packet, PacketReader, encode_varint, frame, legacy_packet, read_frame
```

- Line 1: needed for the `StreamReader` framing tests.
- Line 2: test framework.
- Line 4: the `Outgoing` enum of packet codes (used for the legacy test).
- Line 5: everything under test.

### Lines 8–12 — varint round trip

```python
class VarintTest(unittest.TestCase):
    def test_round_trip(self):
        for n in (0, 1, 63, 64, -1, -64, -65, 1234567, -1234567):
            with self.subTest(n=n):
                self.assertEqual(PacketReader(encode_varint(n)).varint(), n)
```

- Line 10: chosen edge values. `63`/`64` and `-64`/`-65` are exactly the boundary where a signed varint needs one more byte (one byte holds -64..63).
- Line 11: each value reported separately if it fails.
- Line 12: encode, then decode with `PacketReader.varint`; the result must be the original number. Proves encoder and decoder agree, including sign handling.

### Lines 14–17 — small values are one byte

```python
    def test_small_values_take_one_byte(self):
        self.assertEqual(encode_varint(63), b'\x3f')
        self.assertEqual(encode_varint(-1), b'\x7f')
        self.assertEqual(len(encode_varint(64)), 2)
```

- Line 15: 63 fits in 7 bits with the sign bit (`0x40`) clear, so it is one byte `0x3f`.
- Line 16: -1 is one byte `0x7f` (all 7 bits set; sign bit set means negative).
- Line 17: 64 is `0x40`, which would look negative in one byte, so the encoder must add a second byte. This pins the exact client-compatible format, not just "round trips".

### Lines 20–33 — writer and reader agree on every field type

```python
class PacketTest(unittest.TestCase):
    def test_writer_and_reader_agree(self):
        packet = Packet((8, 16)).byte(-3).byte(200).bool(True).short(-2).short(60000).int(-5).varint(300).utf('Ãé')
        reader = PacketReader(bytes(packet)[2:])
        self.assertEqual(bytes(packet)[:2], b'\x08\x10')
        self.assertEqual(reader.byte(), -3)
        self.assertEqual(reader.byte() & 0xFF, 200)
        self.assertTrue(reader.bool())
        self.assertEqual(reader.short(), -2)
        self.assertEqual(reader.short() & 0xFFFF, 60000)
        self.assertEqual(reader.int(), -5)
        self.assertEqual(reader.varint(), 300)
        self.assertEqual(reader.utf(), 'Ãé')
        self.assertEqual(reader.rest(), b'')
```

- Line 22: builds a packet with code `(8, 16)` by chaining writers (each returns the same `Packet`). It writes a negative byte, an unsigned byte (200), a bool, a negative and an unsigned short, an int, a varint and a non-ASCII string.
- Line 23: `bytes(packet)` calls `Packet.__bytes__`; `[2:]` skips the 2 code bytes so the reader starts at the first field.
- Line 24: the code bytes are written first, as raw bytes `0x08 0x10`.
- Line 25: signed byte comes back as -3.
- Line 26: the writer stored 200 as unsigned (`>B`), but the reader always reads signed (`>b`) and gets -56; `& 0xFF` turns it back into 200. This documents the "write accepts both, read is signed" behaviour.
- Line 27: bool is one byte, non-zero means true.
- Lines 28–29: same signed/unsigned story for shorts (`& 0xFFFF`).
- Line 30: 4-byte signed int.
- Line 31: varint 300 (two bytes).
- Line 32: UTF-8 string with accented letters survives (length is in bytes, not characters).
- Line 33: nothing is left over, so no field wrote extra bytes.

### Lines 35–38 — block reads whole ints

```python
    def test_block_reads_whole_ints(self):
        reader = PacketReader(b'\x00\x02' + b'abcdefgh' + b'tail')
        self.assertEqual(reader.block().rest(), b'abcdefgh')
        self.assertEqual(reader.rest(), b'tail')
```

- Line 36: a count of 2 (`0x0002`), then 8 bytes, then 4 extra bytes.
- Line 37: `block()` returns a new reader over exactly `2 * 4 = 8` bytes. The count is in ints, not bytes.
- Line 38: the outer reader moved past the block and the trailing bytes are still there.

### Lines 40–43 — legacy text packet format

```python
    def test_legacy_packet(self):
        packet = legacy_packet(Outgoing.LEGACY_PLAYER_DIED, 7, 1, 16, 0)
        self.assertEqual(bytes(packet)[:2], bytes(Outgoing.LEGACY))
        self.assertEqual(PacketReader(bytes(packet)[2:]).utf(), '\x08\x05\x017\x011\x0116\x010')
```

- Line 41: builds the old-style "player died" message (legacy code `(8, 5)`) with fields 7, 1, 16, 0.
- Line 42: the real packet code on the wire is always `Outgoing.LEGACY = (1, 1)`.
- Line 43: the body is one utf string: `chr(8) chr(5)` (the legacy code as two characters), then each field converted with `str()` and separated by `\x01`. Read carefully: `\x017` is `\x01` followed by `7`.

### Lines 46–48 — server frames are length-prefixed

```python
class FramingTest(unittest.TestCase):
    def test_server_frame_is_length_prefixed(self):
        self.assertEqual(frame(Packet((1, 2)).raw(b'x' * 200)), encode_varint(202) + b'\x01\x02' + b'x' * 200)
```

- Line 48: a 202-byte packet (2 code bytes + 200 payload bytes). `frame` must prefix it with `varint(202)` (two bytes, since 202 > 63) and nothing else. No sequence byte in this direction.

### Lines 50–56 — client frames carry a sequence byte that is skipped

```python
    def test_client_frame_skips_sequence_byte(self):
        async def read():
            reader = asyncio.StreamReader()
            reader.feed_data(encode_varint(3) + b'\x09' + b'abc')
            return await read_frame(reader)

        self.assertEqual(asyncio.run(read()), b'abc')
```

- Lines 51–54: an inner coroutine. It creates a stream reader with no socket, feeds `length 3`, a sequence byte `0x09`, and 3 payload bytes, then calls `read_frame`. A `StreamReader` must be created inside a running loop, hence the inner function.
- Line 56: `read_frame` returns only `abc`; the sequence byte was consumed and dropped. Note the length counts the packet only, not the sequence byte.

### Lines 58–67 — endless varints are refused

```python
    def test_endless_varints_are_refused(self):
        async def read():
            reader = asyncio.StreamReader()
            reader.feed_data(b'\xff' * 10_000)
            return await read_frame(reader)

        with self.assertRaises(ConnectionError):
            asyncio.run(read())
        with self.assertRaises(ValueError):
            PacketReader(b'\xff' * 10_000).varint()
```

- Lines 59–62: feeds 10 000 bytes of `0xff`. Every byte has the "more follows" bit set, so the length never ends.
- Lines 64–65: `read_frame` must raise `ConnectionError`. It checks `length > MAX_FRAME` (1 MiB, `1 << 20`) after every byte; after 3 bytes the length is already about 2 MiB, so it stops early instead of reading forever or allocating huge buffers.
- Lines 66–67: `PacketReader.varint` must raise `ValueError` once it has read 70 bits (`MAX_VARINT_BITS`), i.e. after 10 bytes. This protects handlers that read varints from packet bodies.

### Lines 70–71 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows `python3 tests/test_protocol.py`.

## How it behaves at runtime

Example: what `test_client_frame_skips_sequence_byte` mimics in production.

```mermaid
sequenceDiagram
    participant C as Client socket
    participant R as read_frame (protocol.py)
    participant P as Player loop (game/player.py)
    C->>R: 0x03 (length varint)
    C->>R: 0x09 (sequence byte, ignored)
    C->>R: a b c (packet: 2 code bytes + body)
    R->>P: b"abc"
    P->>P: dispatch on (category, code) = (ord a, ord b)
```

The server's reply goes the other way through `frame(packet)`: just a varint length and the packet.

## Gotchas

- Readers are always signed (`>b`, `>h`, `>i`); mask with `& 0xFF` / `& 0xFFFF` to get unsigned values. Writers pick signed or unsigned format automatically by the sign of the value.
- Client-to-server frames have one extra sequence byte; server-to-client frames do not. `tests/support.py` mirrors this: `Client.send` adds `b'\x00'`, and `FakeWriter.packets` / `Client._read` do not expect one.
- `PacketReader.take` never raises on short data; it just returns fewer bytes. Struct unpacking of a too-short chunk is what raises (`struct.error`), and `varint()` on empty data raises `IndexError`.
- Legacy fields are converted with `str()`, so a Python `True` would become the text `"True"`; pass ints when the client expects digits.
