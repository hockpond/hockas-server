"""Wire format shared by every module: varints, packet reader/writer, the legacy text protocol."""
import struct

LEGACY = (1, 1)


def encode_varint(n):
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
    def __init__(self, data):
        self.data, self.pos = data, 0

    def take(self, n):
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def rest(self): return self.data[self.pos:]
    def byte(self): return struct.unpack('>b', self.take(1))[0]
    def bool(self): return self.take(1) != b'\x00'
    def short(self): return struct.unpack('>h', self.take(2))[0]
    def int(self): return struct.unpack('>i', self.take(4))[0]
    def utf(self): return self.take(struct.unpack('>H', self.take(2))[0]).decode('utf8', 'replace')

    def varint(self):
        n = shift = 0
        while True:
            byte = self.take(1)[0]
            n |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return n - (1 << shift) if byte & 0x40 else n

    def block(self):
        """Payload written by OutPacket.writeXxteaBlock: short count + count ints (XXTEA is disabled in the run build)."""
        return PacketReader(self.take(self.short() * 4))


class Packet:
    def __init__(self, code):
        self.data = bytearray(code)

    def byte(self, v): self.data += struct.pack('>b' if v < 0 else '>B', v); return self
    def bool(self, v): self.data += b'\x01' if v else b'\x00'; return self
    def short(self, v): self.data += struct.pack('>h' if v < 0 else '>H', v); return self
    def int(self, v): self.data += struct.pack('>i', v); return self
    def varint(self, v): self.data += encode_varint(int(v)); return self
    def utf(self, s): e = s.encode('utf8'); self.data += struct.pack('>H', len(e)) + e; return self
    def raw(self, d): self.data += d; return self


def legacy_packet(code, *fields):
    """Old text protocol (client: LegacyPacketHandler): packet 1,1 carrying a UTF string of \\x01-separated fields."""
    return Packet(LEGACY).utf('\x01'.join([chr(code[0]) + chr(code[1])] + [str(f) for f in fields]))
