import os
import sqlite3
import struct
import tempfile
import unittest
import zlib
from contextlib import closing

from server.game.maps import Maps
from server.net.protocol import Packet, frame
from tools import extract_maps

SERVER, CLIENT = bytes([1, 2, 3, 4]), bytes([192, 168, 0, 2])
XML = '<C><P /><Z><S><S L="800" H="40" X="400" Y="380" T="0" P="0,0,0.3,0.2,0,0,0,0" /></S></Z></C>'


def new_map(code: int, xml: str, author: str, category: int) -> bytes:
    body = zlib.compress(xml.encode()) if xml else b''
    packet = Packet((5, 2)).int(code).short(3).byte(1).int(len(body)).raw(body).utf(author).byte(category)
    return frame(packet.bool(False).bool(False).bool(False).bool(False).int(0))


def ethernet_tcp(sequence: int, payload: bytes, source=SERVER, destination=CLIENT, ports=(11801, 50000)) -> bytes:
    tcp = struct.pack('>HHIIBBHHH', ports[0], ports[1], sequence, 0, 5 << 4, 0x18, 65535, 0, 0) + payload
    ip = struct.pack('>BBHHHBBH4s4s', 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0, source, destination) + tcp
    return b'\x00' * 12 + b'\x08\x00' + ip


def pcap(frames) -> bytes:
    out = struct.pack('<IHHiIII', 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for data in frames:
        out += struct.pack('<IIII', 0, 0, len(data), len(data)) + data
    return out


def pcapng(frames) -> bytes:
    def block(block_type, body):
        body += b'\x00' * (-len(body) % 4)
        return struct.pack('<II', block_type, len(body) + 12) + body + struct.pack('<I', len(body) + 12)

    out = block(0x0A0D0D0A, struct.pack('<IHHq', 0x1A2B3C4D, 1, 0, -1))
    out += block(1, struct.pack('<HHI', 1, 0, 65535))
    for data in frames:
        out += block(6, struct.pack('<IIIII', 0, 0, 0, len(data), len(data)) + data)
    return out


class ExtractMapsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        stream = (
            new_map(0, '', '', 0)
            + frame(Packet((6, 9)).utf('hello'))
            + new_map(7654321, XML, 'Hockpond#0000', 17)
            + new_map(123, XML.replace('800', '1600'), 'Tig', 1)
        )
        start, size = 1000000, 37
        pieces = [(start + i, stream[i : i + size]) for i in range(0, len(stream), size)]
        pieces = pieces[::-1] + pieces[3:6]
        self.frames = [ethernet_tcp(seq, data) for seq, data in pieces]
        self.frames.append(ethernet_tcp(5, new_map(999, XML, 'Client', 0), CLIENT, SERVER, (50000, 11801)))

    def capture(self, data: bytes) -> str:
        path = os.path.join(self.directory, 'capture')
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def test_reads_maps_from_pcap_and_pcapng(self):
        for make in (pcap, pcapng):
            maps = extract_maps.extract(self.capture(make(self.frames)))
            self.assertEqual(sorted(maps), [123, 999, 7654321])
            found = maps[7654321]
            self.assertEqual((found.xml, found.author, found.category), (XML, 'Hockpond#0000', 17))
            self.assertIn('1600', maps[123].xml)

    def test_saves_into_the_database(self):
        db = os.path.join(self.directory, 'server.db')
        maps = extract_maps.extract(self.capture(pcap(self.frames)))
        self.assertEqual(extract_maps.save(maps, db), [123, 999, 7654321])
        self.assertEqual(Maps.load(db).get(7654321).author, 'Hockpond#0001')
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE maps SET author = 'Someone#1234'")
        self.assertEqual(extract_maps.save(maps, db), [])
        loaded = Maps.load(db)
        self.assertEqual(sorted(loaded.by_code), [123, 999, 7654321])
        self.assertEqual(
            (loaded.get(7654321).xml, loaded.get(7654321).author, loaded.get(7654321).category),
            (XML, 'Hockpond#0001', 17),
        )
        extract_maps.save(maps, db, 'Other#0002')
        self.assertEqual(Maps.load(db).get(123).author, 'Other#0002')

    def test_gap_in_capture(self):
        stream = new_map(1, XML, 'A', 0) + new_map(2, XML, 'B', 0)
        half = len(stream) // 2
        frames = [ethernet_tcp(10, stream[: half - 30]), ethernet_tcp(10 + half, stream[half:])]
        self.assertEqual(sorted(extract_maps.extract(self.capture(pcap(frames)))), [2])

    def test_sequence_wraparound(self):
        stream = new_map(5, XML, 'A', 0)
        start = (1 << 32) - 20
        frames = [ethernet_tcp((start + 50) % (1 << 32), stream[50:]), ethernet_tcp(start, stream[:50])]
        self.assertEqual(sorted(extract_maps.extract(self.capture(pcapng(frames)))), [5])

    def test_pktmon_raw_ip_labelled_as_ethernet(self):
        frames = [ethernet_tcp(1, new_map(42, XML, 'A', 0))[14:]]
        self.assertEqual(sorted(extract_maps.extract(self.capture(pcapng(frames)))), [42])

    def test_not_a_capture(self):
        with self.assertRaises(ValueError):
            extract_maps.extract(self.capture(b'hello world'))


if __name__ == '__main__':
    unittest.main()
