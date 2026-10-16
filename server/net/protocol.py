"""Wire format: varints, packet reader/writer, connection framing and the legacy text protocol."""

from __future__ import annotations

import asyncio
import struct

from server.net.opcodes import Outgoing

MAX_FRAME = 1 << 20
MAX_VARINT_BITS = 70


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


class PacketReader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def take(self, size: int) -> bytes:
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def rest(self) -> bytes:
        return self.data[self.pos :]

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
        value = shift = 0
        while True:
            byte = self.take(1)[0]
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value - (1 << shift) if byte & 0x40 else value
            if shift >= MAX_VARINT_BITS:
                raise ValueError('varint too long')

    def block(self) -> PacketReader:
        """Payload of OutPacket.writeXxteaBlock: short count + count ints (XXTEA is off in the run build)."""
        return PacketReader(self.take(self.short() * 4))


class Packet:
    """Outgoing packet builder; writers return self so fields chain in wire order."""

    def __init__(self, code: tuple = ()):
        self.data = bytearray(code)

    def byte(self, value: int) -> Packet:
        self.data += struct.pack('>b' if value < 0 else '>B', value)
        return self

    def bool(self, value: bool) -> Packet:
        self.data += b'\x01' if value else b'\x00'
        return self

    def short(self, value: int) -> Packet:
        self.data += struct.pack('>h' if value < 0 else '>H', value)
        return self

    def int(self, value: int) -> Packet:
        self.data += struct.pack('>i', value)
        return self

    def varint(self, value: int) -> Packet:
        self.data += encode_varint(int(value))
        return self

    def utf(self, text: str) -> Packet:
        encoded = text.encode('utf8')
        self.data += struct.pack('>H', len(encoded)) + encoded
        return self

    def raw(self, data: bytes) -> Packet:
        self.data += data
        return self

    def __bytes__(self) -> bytes:
        return bytes(self.data)


def legacy_packet(code: tuple, *fields) -> Packet:
    """Old text protocol (client: LegacyPacketHandler): packet 1,1 with a UTF string of \\x01-separated fields."""
    return Packet(Outgoing.LEGACY).utf('\x01'.join([chr(code[0]) + chr(code[1])] + [str(field) for field in fields]))


def frame(packet: Packet) -> bytes:
    """Server -> client: varint length, packet."""
    data = bytes(packet)
    return encode_varint(len(data)) + data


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
