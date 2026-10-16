"""Wire format: varints, packet reader/writer, connection framing and the legacy text protocol."""
from __future__ import annotations

import asyncio
import struct

from server.net.opcodes import Outgoing


def encode_varint(n: int) -> bytes:
    """Signed LEB128, same as the client's OutPacket.writeVarInt / VarIntReader.readVarInt."""
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        done = (n == 0 and not byte & 0x40) or (n == -1 and byte & 0x40)
        out.append(byte | (0 if done else 0x80))
        if done:
            return bytes(out)


class PacketReader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, n: int) -> bytes:
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def rest(self) -> bytes:
        return self.data[self.pos:]

    def byte(self) -> int:
        return struct.unpack('>b', self.take(1))[0]

    def bool(self) -> bool:
        return self.take(1) != b'\x00'

    def short(self) -> int:
        return struct.unpack('>h', self.take(2))[0]

    def int(self) -> int:
        return struct.unpack('>i', self.take(4))[0]

    def utf(self) -> str:
        return self.take(struct.unpack('>H', self.take(2))[0]).decode('utf8', 'replace')

    def varint(self) -> int:
        n = shift = 0
        while True:
            byte = self.take(1)[0]
            n |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return n - (1 << shift) if byte & 0x40 else n

    def block(self) -> PacketReader:
        """Payload of OutPacket.writeXxteaBlock: short count + count ints (XXTEA is off in the run build)."""
        return PacketReader(self.take(self.short() * 4))


class Packet:
    """Outgoing packet builder; writers return self so fields chain in wire order."""

    def __init__(self, code: tuple = ()):
        self.data = bytearray(code)

    def byte(self, v: int) -> Packet:
        self.data += struct.pack('>b' if v < 0 else '>B', v)
        return self

    def bool(self, v: bool) -> Packet:
        self.data += b'\x01' if v else b'\x00'
        return self

    def short(self, v: int) -> Packet:
        self.data += struct.pack('>h' if v < 0 else '>H', v)
        return self

    def int(self, v: int) -> Packet:
        self.data += struct.pack('>i', v)
        return self

    def varint(self, v: int) -> Packet:
        self.data += encode_varint(int(v))
        return self

    def utf(self, s: str) -> Packet:
        encoded = s.encode('utf8')
        self.data += struct.pack('>H', len(encoded)) + encoded
        return self

    def raw(self, data: bytes) -> Packet:
        self.data += data
        return self

    def __bytes__(self) -> bytes:
        return bytes(self.data)


def legacy_packet(code: tuple, *fields) -> Packet:
    """Old text protocol (client: LegacyPacketHandler): packet 1,1 with a UTF string of \\x01-separated fields."""
    return Packet(Outgoing.LEGACY).utf('\x01'.join([chr(code[0]) + chr(code[1])] + [str(f) for f in fields]))


def frame(packet: Packet) -> bytes:
    """Server -> client: varint length, packet."""
    data = bytes(packet)
    return encode_varint(len(data)) + data


MAX_FRAME = 1 << 20


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    """Client -> server: varint length, sequence byte (unused), packet."""
    length = shift = 0
    while True:
        byte = (await reader.readexactly(1))[0]
        length |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            break
    if length > MAX_FRAME:
        raise ConnectionError(f'frame of {length} bytes')
    await reader.readexactly(1)
    return await reader.readexactly(length)
