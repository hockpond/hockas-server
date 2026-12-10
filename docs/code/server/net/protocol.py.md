# server/net/protocol.py

**What this file does.** This is the "wire format" of the server: the exact way bytes travel between the Transformice client and the server. It knows how to encode and decode *varints* (variable-length integers), how to read fields out of an incoming packet (`PacketReader`), how to build an outgoing packet field by field (`Packet`), how to wrap a packet in a length-prefixed *frame* before sending it, how to read one frame from the socket, and how to build packets for the game's old text-based "legacy" protocol. Every other part of the server that talks to the client goes through these few classes and functions.

## Where it fits

| Direction | Files (verified with grep) |
|---|---|
| Depends on | `asyncio`, `struct` (stdlib); `server/net/opcodes.py` (only for `Outgoing.LEGACY`) |
| `frame`, `read_frame`, `PacketReader` used by the connection loop | `server/game/player.py` (`Player.run`, `Player.handle`, `Player.send`) |
| `Packet` / `PacketReader` / `legacy_packet` used by handlers | `server/accounts/login.py`, `server/commands/*.py`, `server/consumables/{handlers,items,trade}.py`, `server/fashion/handlers.py`, `server/funcorp/{effects,handlers}.py`, `server/game/{gameplay,messages,room,room_list}.py`, `server/progression/{handlers,rewards}.py`, `server/shop/handlers.py`, `server/social/{friends,handlers,tribulle}.py`, `server/tribes/{house,requests}.py` |
| Tests | `tests/test_protocol.py` (unit tests of this file), `tests/support.py` (the fake client builds and parses packets with it), `tests/test_security.py` (uses `MAX_FRAME`, `encode_varint`), and most other `tests/test_*.py` |

```mermaid
flowchart LR
    Socket[(TCP / TLS socket)] -->|bytes| RF[read_frame]
    RF -->|packet bytes| H[Player.handle]
    H -->|PacketReader| Handler["@handles handler"]
    Handler -->|Packet| S[Player.send]
    S -->|frame| Socket
```

## Key ideas

| Term | Meaning |
|---|---|
| Packet | One message. Its first two bytes are the **code**: a `(category, code)` pair such as `(26, 8)` for "login". The rest is the **payload**. |
| Frame | A packet with a length in front of it, so the reader knows where one packet ends and the next begins on a TCP stream (TCP has no message boundaries; it is just a stream of bytes). |
| Big-endian | Multi-byte numbers are sent most significant byte first. In `struct` format strings this is the `>` prefix. |
| `struct` | Stdlib module that converts between Python numbers and raw bytes. `'>h'` = signed 16-bit big-endian, `'>H'` = unsigned 16-bit, `'>b'`/`'>B'` = signed/unsigned 8-bit, `'>i'` = signed 32-bit. |
| Varint / LEB128 | "Little Endian Base 128": a way to store an integer in as few bytes as needed. Each byte carries 7 bits of the number (lowest bits first); the top bit (`0x80`) says "another byte follows". *Signed* LEB128 also uses bit `0x40` of the last byte as the sign. Small numbers (−64…63) take one byte. |
| Bit mask | A number used with `&` to keep only some bits. `byte & 0x7F` keeps the low 7 bits; `byte & 0x80` tests the top bit. |
| UTF string | The client's `writeUTF` format: an unsigned 16-bit byte length, then that many UTF-8 bytes. Max 65 535 bytes. |
| Legacy protocol | The game's older text protocol. A legacy message travels inside packet `(1, 1)` as one UTF string whose fields are separated by the character `\x01`. |
| `asyncio.StreamReader` | asyncio's object for reading from a socket without blocking other connections. `await reader.readexactly(n)` waits until exactly `n` bytes have arrived. |
| XXTEA | A small encryption algorithm. The official client can encrypt some blocks with it; in the build this server targets it is off, so a "block" is just plain ints. |

## Walkthrough

### Line 1 — module docstring

```python
"""Wire format: varints, packet reader/writer, connection framing and the legacy text protocol."""
```

- Describes the four jobs of the file: varints, packet reader/writer, framing, and the legacy text protocol.

### Lines 3–8 — imports

```python
from __future__ import annotations

import asyncio
import struct

from server.net.opcodes import Outgoing
```

- `from __future__ import annotations` makes type hints lazy strings. That is what lets methods say they return `PacketReader` or `Packet` while the class is still being defined.
- `asyncio` is needed for the type of `read_frame`'s argument (`asyncio.StreamReader`).
- `struct` packs/unpacks fixed-size numbers.
- `Outgoing` is the table of outgoing packet codes; only `Outgoing.LEGACY` (`(1, 1)`) is used here.

### Lines 10–11 — limits

```python
MAX_FRAME = 1 << 20
MAX_VARINT_BITS = 70
```

- `MAX_FRAME = 1 << 20` is 1 048 576 bytes (1 MiB). A client frame that announces a bigger length is refused. This stops a client from making the server wait for (and buffer) a gigantic packet.
- `MAX_VARINT_BITS = 70`: a varint inside a packet may use at most 10 bytes (10 × 7 bits). A 64-bit number never needs more, so anything longer is garbage or an attack.

### Lines 14–23 — `encode_varint`

```python
def encode_varint(value: int) -> bytes:
    """Signed LEB128, same as the client's OutPacket.writeVarInt / VarIntReader.readVarInt."""
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        done = (value == 0 and not byte & 0x40) or (value == -1 and byte & 0x40)
        out.append(byte | (0 if done else 0x80))
        if done:
            return bytes(out)
```

- Line 14: takes any Python `int` (positive or negative) and returns its signed LEB128 bytes.
- Line 15: the docstring says the format must match the client's `OutPacket.writeVarInt` / `VarIntReader.readVarInt`.
- Line 16: `bytearray` is a mutable list of bytes we can append to.
- Line 17: loop until we decide the number is fully written.
- Line 18: take the lowest 7 bits of what is left.
- Line 19: shift them away. Python's `>>` on a negative number keeps it negative (arithmetic shift), so a negative value eventually becomes `-1`, never `0`.
- Line 20: we are done when the remaining value is all sign bits *and* the sign bit (`0x40`) of the byte we just took already says the same thing. For positive numbers: remaining is `0` and bit 6 is clear. For negative numbers: remaining is `-1` and bit 6 is set. Without the `0x40` check, `64` would encode as one byte `0x40`, which a reader would decode as `-64`.
- Line 21: append the 7 bits, plus the continuation bit `0x80` if more bytes follow.
- Lines 22–23: when done, return immutable `bytes`.
- Examples (checked by running the code): `63 → 3f`, `-1 → 7f`, `64 → c0 00`, `300 → ac 02`, `-65 → bf 7f`.

### Lines 26–28 — `PacketReader` constructor

```python
class PacketReader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0
```

- A cursor over the payload of one incoming packet. `data` is the bytes, `pos` is how far we have read.
- Handlers receive a `PacketReader` that already starts *after* the 2-byte code (see `Player.handle` in `server/game/player.py`).

### Lines 30–36 — `take` and `rest`

```python
    def take(self, size: int) -> bytes:
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def rest(self) -> bytes:
        return self.data[self.pos :]
```

- `take(size)` returns the next `size` bytes and moves the cursor forward.
- Edge case: slicing past the end does **not** raise; it returns fewer bytes. The error appears one step later, when `struct.unpack` gets too few bytes (`struct.error`) or `[0]` is applied to an empty slice (`IndexError`). `Player.handle` catches any exception from a handler, so a truncated packet just aborts that one handler.
- `rest()` returns everything not read yet, without moving the cursor. Used for "the remainder of the packet" fields.

### Lines 38–48 — fixed-size number readers

```python
    def byte(self) -> int:
        return struct.unpack('>b', self.take(1))[0]

    def bool(self) -> bool:
        return self.take(1) != b'\x00'

    def short(self) -> int:
        return struct.unpack('>h', self.take(2))[0]

    def int(self) -> int:
        return struct.unpack('>i', self.take(4))[0]
```

- `byte()` reads 1 signed byte (−128…127). If you need the unsigned value, do `reader.byte() & 0xFF` (the tests do exactly this).
- `bool()` reads 1 byte; anything other than zero is `True`.
- `short()` reads a signed 16-bit big-endian integer.
- `int()` reads a signed 32-bit big-endian integer.
- The method names shadow the built-ins `bool` and `int` *only inside the class namespace*; it reads like the client's ActionScript API (`readByte`, `readShort`, …).

### Lines 50–51 — `utf`

```python
    def utf(self) -> str:
        return self.take(struct.unpack('>H', self.take(2))[0]).decode('utf8', 'replace')
```

- Reads the 2-byte unsigned length (`'>H'`), then that many bytes, and decodes them as UTF-8.
- `'replace'` means invalid UTF-8 becomes `�` instead of raising. A broken string from a client therefore never crashes a handler.

### Lines 53–62 — `varint` (reader side)

```python
    def varint(self) -> int:
        value = shift = 0
        while True:
            byte = self.take(1)[0]
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value - (1 << shift) if byte & 0x40 else value
            if shift >= MAX_VARINT_BITS:
                raise ValueError('varint too long')
```

- Line 54: `value` collects the bits; `shift` is how many bits we have placed so far.
- Line 56: read one byte (`[0]` turns a 1-byte `bytes` into an `int`).
- Line 57: put its low 7 bits at the current position.
- Line 58: next byte goes 7 bits higher.
- Lines 59–60: if the continuation bit is clear, this is the last byte. If its sign bit (`0x40`) is set the number is negative, so subtract `2**shift` (two's complement). Otherwise return as is.
- Lines 61–62: after 70 bits without an end, raise `ValueError('varint too long')`. `tests/test_protocol.py::test_endless_varints_are_refused` checks this.

### Lines 64–66 — `block`

```python
    def block(self) -> PacketReader:
        """Payload of OutPacket.writeXxteaBlock: short count + count ints (XXTEA is off in the run build)."""
        return PacketReader(self.take(self.short() * 4))
```

- Reads a "block" as written by the client's `OutPacket.writeXxteaBlock`: a signed short `count`, then `count` 32-bit ints (so `count * 4` bytes).
- Returns a **new** `PacketReader` over just those bytes, so the caller can parse the block's fields separately. The outer reader has moved past the block.
- XXTEA encryption is off in the client build this server targets, so no decryption happens. `server/accounts/login.py` (`on_login`) uses it for the login form.

### Lines 69–73 — `Packet` constructor

```python
class Packet:
    """Outgoing packet builder; writers return self so fields chain in wire order."""

    def __init__(self, code: tuple = ()):
        self.data = bytearray(code)
```

- The outgoing packet builder. Every writer method returns `self`, so you can chain: `Packet(Outgoing.MESSAGE).utf('hi')`.
- `code` is a tuple like `(6, 9)`; `bytearray((6, 9))` turns it into the two code bytes. The default `()` gives an empty packet, used to build a *piece* of a packet (e.g. one player entry in `Player.player_info`).

### Lines 75–81 — `byte` and `bool` writers

```python
    def byte(self, value: int) -> Packet:
        self.data += struct.pack('>b' if value < 0 else '>B', value)
        return self

    def bool(self, value: bool) -> Packet:
        self.data += b'\x01' if value else b'\x00'
        return self
```

- `byte` packs signed (`'>b'`) for negatives, unsigned (`'>B'`) otherwise. So it accepts −128…255. Anything outside raises `struct.error`.
- `bool` writes `01` or `00`.

### Lines 83–89 — `short` and `int` writers

```python
    def short(self, value: int) -> Packet:
        self.data += struct.pack('>h' if value < 0 else '>H', value)
        return self

    def int(self, value: int) -> Packet:
        self.data += struct.pack('>i', value)
        return self
```

- `short` uses the same trick: −32 768…65 535 are accepted (checked: `70000` raises `'H' format requires 0 <= number <= 65535`).
- `int` is always signed 32-bit (`'>i'`), so values ≥ 2³¹ raise. There is no unsigned branch here.

### Lines 91–93 — `varint` writer

```python
    def varint(self, value: int) -> Packet:
        self.data += encode_varint(int(value))
        return self
```

- Appends `encode_varint(...)`. The `int(value)` call lets callers pass a `bool` or an `IntEnum` member safely.

### Lines 95–98 — `utf` writer

```python
    def utf(self, text: str) -> Packet:
        encoded = text.encode('utf8')
        self.data += struct.pack('>H', len(encoded)) + encoded
        return self
```

- Encodes the text to UTF-8, writes its length as an unsigned short, then the bytes.
- Strings longer than 65 535 **bytes** (not characters) raise `struct.error`. Large text (e.g. the info window HTML in `server/game/messages.py`) uses `raw` with its own length instead.

### Lines 100–105 — `raw` and `__bytes__`

```python
    def raw(self, data: bytes) -> Packet:
        self.data += data
        return self

    def __bytes__(self) -> bytes:
        return bytes(self.data)
```

- `raw(data)` appends bytes as they are: pre-built sub-packets, compressed map XML, padding bytes.
- `__bytes__` lets you call `bytes(packet)` to get the final immutable bytes (used by `frame`).

### Lines 108–110 — `legacy_packet`

```python
def legacy_packet(code: tuple, *fields) -> Packet:
    """Old text protocol (client: LegacyPacketHandler): packet 1,1 with a UTF string of \\x01-separated fields."""
    return Packet(Outgoing.LEGACY).utf('\x01'.join([chr(code[0]) + chr(code[1])] + [str(field) for field in fields]))
```

- Builds an old-protocol message. `code` is the *legacy* code, e.g. `Outgoing.LEGACY_PLAYER_DIED = (8, 5)`.
- The UTF string is: `chr(8) + chr(5)` (the legacy code as two characters), then each field converted with `str()`, all joined by `\x01`.
- The result is wrapped in a normal packet with code `(1, 1)` (`Outgoing.LEGACY`).
- Example (checked by running it): `legacy_packet((8, 5), 7, 1)` → bytes `01 01 | 00 06 | 08 05 01 37 01 31` = code 1,1; string length 6; `"\x08\x05" + "\x01" + "7" + "\x01" + "1"`.

### Lines 113–116 — `frame` (server → client)

```python
def frame(packet: Packet) -> bytes:
    """Server -> client: varint length, packet."""
    data = bytes(packet)
    return encode_varint(len(data)) + data
```

- Server-to-client framing: varint of the packet length, then the packet. That is all.
- `Player.send` in `server/game/player.py` does `self.writer.write(frame(packet))`.

### Lines 119–131 — `read_frame` (client → server)

```python
async def read_frame(reader: asyncio.StreamReader) -> bytes:
    """Client -> server: varint length, sequence byte (unused), packet."""
    length = shift = 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        shift += 7
        if length > MAX_FRAME:
            raise ConnectionError(f'frame of {length} bytes')
        if not byte & 0x80:
            break
    await reader.readexactly(1)
    return await reader.readexactly(length)
```

- Line 119: an *async* function: it pauses (without blocking other players) until enough bytes arrive.
- Lines 121–129: read the length varint one byte at a time, the same way as `PacketReader.varint`, but unsigned (no `0x40` sign handling) and on the live socket.
- Lines 126–127: as soon as the length so far exceeds `MAX_FRAME`, raise `ConnectionError`. This happens *before* reading the payload, so the server never buffers the oversized frame. `Player.run` catches `ConnectionError` and closes the connection (`tests/test_security.py::test_oversized_frame_closes_the_connection`).
- Line 130: the client puts one extra **sequence byte** after the length (a counter the official server uses; this server ignores it). It is read and thrown away.
- Line 131: read exactly `length` bytes: the packet (2 code bytes + payload).
- `readexactly` raises `asyncio.IncompleteReadError` if the client disconnects mid-frame; `Player.run` treats that as a normal disconnect.
- Asymmetry to remember: **client → server frames have the sequence byte, server → client frames do not.**

## How it behaves at runtime

A player types "hello" in chat:

```mermaid
sequenceDiagram
    participant C as Client
    participant R as read_frame
    participant P as Player.handle
    participant H as chat handler
    C->>R: varint(len) + seq byte + 06 06 + utf("hello")
    R->>P: b"\x06\x06" + payload
    P->>H: handler(player, PacketReader(payload))
    H->>H: packet.utf() -> "hello"
    H->>C: frame(Packet((6, 6)).utf(...)...) via Player.send
```

1. `Player.run` awaits `read_frame(self.reader)`; it reads the length varint, skips the sequence byte, returns the packet bytes.
2. `Player.handle` splits off the code `(6, 6)`, finds the route, and gives the handler a `PacketReader` over the payload.
3. The handler reads fields in the same order the client wrote them (`utf()`, `byte()`, …).
4. Replies are built with `Packet(code).field(...).field(...)` and sent with `player.send`, which calls `frame()`.

## Gotchas

- **Field order is the protocol.** There are no field names on the wire. Reading or writing one field in the wrong order or size shifts everything after it, and the client usually fails silently.
- **Sequence byte only one way.** `read_frame` skips one byte after the length; `frame` does not add one.
- **`PacketReader` does not bounds-check.** Reading past the end gives `struct.error`/`IndexError`, caught by `Player.handle`. Handlers that must tolerate optional trailing fields should check `rest()` first.
- **Signed vs unsigned.** `PacketReader.byte()/short()` are always signed; `Packet.byte()/short()` accept both ranges. A value written as 200 reads back as −56.
- **`int()` writer is signed only**: values ≥ 2³¹ raise.
- **`utf` caps at 65 535 bytes**, measured after UTF-8 encoding (accented letters take 2 bytes, emoji 4).
- **Frame length varint has no byte cap, only a value cap.** A stream of `0x80` bytes keeps the length at 0 forever, so `read_frame` keeps reading (verified: 100 000 such bytes just end in `IncompleteReadError` at EOF). It costs the server little, and the 10-minute login deadline (`server/net/security.py`, `Limits.login_deadline`) closes such a connection if it never logs in. `MAX_VARINT_BITS` applies only to varints *inside* packets.
- **`legacy_packet` uses `str()` on every field**, so `True` becomes `"True"`, not `"1"`. Pass ints when the client expects numbers.
