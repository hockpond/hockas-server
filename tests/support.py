"""Shared test helpers: a fake client connection and a captcha reader."""

import asyncio
import base64
import hashlib
import os
import struct
import tempfile
import zlib

from server.accounts import captcha, store
from server.net.protocol import PacketReader, encode_varint

TAG = 1234
store.random_tag = lambda: TAG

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


def client_hash(password: str) -> str:
    """What the client sends for a password (client: PasswordHasher.hashPasswordForLogin)."""
    hex_digest = hashlib.sha256(password.encode()).hexdigest().encode()
    return base64.b64encode(hashlib.sha256(hex_digest + CLIENT_SALT).digest()).decode()


def temp_db_path(test_case) -> str:
    handle, path = tempfile.mkstemp(suffix='.db')
    os.close(handle)
    os.remove(path)
    test_case.addCleanup(lambda: os.path.exists(path) and os.remove(path))
    return path


def utf(text: str) -> bytes:
    encoded = text.encode()
    return struct.pack('>H', len(encoded)) + encoded


def block(body: bytes) -> bytes:
    body += b'\x00' * (-len(body) % 4)
    return struct.pack('>H', len(body) // 4) + body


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


class FakeWriter:
    """Collects what the server writes to one client, split back into packets."""

    def __init__(self):
        self.buffer = bytearray()

    def write(self, data: bytes) -> None:
        self.buffer += data

    async def drain(self) -> None:
        pass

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


class Client:
    """A scripted game client over a real socket."""

    def __init__(self, port: int, tls=None):
        self.port, self.tls = port, tls
        self.received = []

    async def __aenter__(self):
        self.reader, self.writer = await asyncio.open_connection(
            '127.0.0.1', self.port, ssl=self.tls, server_hostname='localhost' if self.tls else None
        )
        self.task = asyncio.ensure_future(self._read())
        return self

    async def __aexit__(self, *exc):
        self.writer.close()
        self.task.cancel()
        await asyncio.sleep(0.05)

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

    async def send(self, code, body: bytes = b'') -> None:
        data = bytes(code) + body
        self.writer.write(encode_varint(len(data)) + b'\x00' + data)
        await self.writer.drain()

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

    async def settle(self) -> None:
        await asyncio.sleep(0.15)
