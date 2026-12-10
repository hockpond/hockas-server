# tests/test_extract_maps.py

## What this file does

Tests for `tools/extract_maps.py`, which pulls custom maps out of a **network capture** (a `.pcap` or `.pcapng` file
recorded with Wireshark, tcpdump or Windows pktmon) of the official game and saves them in the server's `maps` table.
The test builds fake captures entirely in memory: it encodes new-map packets, cuts the byte stream into TCP segments
(out of order, duplicated, with gaps, across the 32-bit sequence wrap-around), wraps them in IPv4 + Ethernet headers and
writes classic pcap and pcapng files. It proves the maps are found, saved with the right owner, and that broken or
non-capture files are handled.

## Where it fits

- Tests: `tools/extract_maps.py` (`extract`, `save`; internally `pcap_frames`, `ip_packet`, `tcp_segment`,
  `reassemble`, `find_maps`, `new_map_at`).
- Uses `server/net/protocol.py` (`Packet`, `frame`) to build packets exactly as the server sends them, and
  `server/game/maps.py` (`Maps.load`) to read the database back. `save` calls `save_maps` in the same module.
- The new-map layout mirrors `Room.new_map_packet` in `server/game/room.py`.

```mermaid
flowchart LR
    T[test builds bytes] --> P[pcap / pcapng file]
    P --> E[extract: frames -> IP -> TCP -> reassembled streams]
    E --> F[find (5,2) packets -> Map]
    F --> S[save -> maps table]
```

## Key ideas

| Term | Meaning |
|---|---|
| pcap | Classic capture format: a 24-byte file header (magic `0xA1B2C3D4`, version, snap length, link type) then, per packet, a 16-byte record header (timestamps, captured length, original length) and the bytes. |
| pcapng | Newer format made of blocks: Section Header (`0x0A0D0D0A`), Interface Description (type 1, gives the link type) and Enhanced Packet blocks (type 6). Each block is `type, total length, body, total length`, padded to 4 bytes. |
| Link type | What the captured bytes start with. 1 = Ethernet (14-byte header). |
| Ethernet frame | 6-byte destination MAC + 6-byte source MAC + 2-byte EtherType (`0x0800` = IPv4) + payload. |
| IPv4 header | 20 bytes here: `0x45` (version 4, 5 words), length, TTL, protocol 6 (TCP), source and destination addresses. |
| TCP header | Ports, **sequence number** (byte offset of this segment in the stream), ack, data offset (`5 << 4` = 20-byte header), flags (`0x18` = PSH+ACK), window. |
| Reassembly | TCP may deliver segments out of order or twice; sorting by sequence number and dropping overlaps rebuilds the stream. A missing range is a **gap**. |
| Wrap-around | Sequence numbers are 32-bit and roll over from `2**32 - 1` to 0. |
| New-map packet `(5, 2)` | `int code, short players, byte round, int length, zlib(XML), utf author, byte category, 4 bools, int`. Vanilla maps have length 0 and no XML. |
| Server frame | `varint length + packet` (`protocol.frame`). |

## Walkthrough

### Lines 1–11 — imports

```python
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
```

- `struct`: pack binary headers. `zlib`: compress map XML. `sqlite3`/`closing`: edit the database by hand.
- `Maps` reads the saved maps; `Packet` and `frame` build real server packets; `extract_maps` is the tool under test.

### Lines 13–14 — constants

```python
SERVER, CLIENT = bytes([1, 2, 3, 4]), bytes([192, 168, 0, 2])
XML = '<C><P /><Z><S><S L="800" H="40" X="400" Y="380" T="0" P="0,0,0.3,0.2,0,0,0,0" /></S></Z></C>'
```

- `SERVER` is the fake server IP 1.2.3.4, `CLIENT` the fake player IP 192.168.0.2, as 4 raw bytes each.
- `XML`: a small map with one ground (`S`) 800 wide; tests replace `800` to make a second, different map.

### Lines 17–20 — new_map: one framed new-map packet

```python
def new_map(code: int, xml: str, author: str, category: int) -> bytes:
    body = zlib.compress(xml.encode()) if xml else b''
    packet = Packet((5, 2)).int(code).short(3).byte(1).int(len(body)).raw(body).utf(author).byte(category)
    return frame(packet.bool(False).bool(False).bool(False).bool(False).int(0))
```

- Line 18: the XML is zlib-compressed; an empty XML gives an empty body (like a vanilla map).
- Line 19: `Packet((5, 2))` + map code (int), player count 3 (short), round code 1 (byte), body length (int), body, author (utf), category (byte).
- Line 20: the 4 trailing bools and the final int the server always sends, then `frame()` adds the varint length.

### Lines 23–26 — ethernet_tcp: wrap a payload in TCP, IPv4 and Ethernet

```python
def ethernet_tcp(sequence: int, payload: bytes, source=SERVER, destination=CLIENT, ports=(11801, 50000)) -> bytes:
    tcp = struct.pack('>HHIIBBHHH', ports[0], ports[1], sequence, 0, 5 << 4, 0x18, 65535, 0, 0) + payload
    ip = struct.pack('>BBHHHBBH4s4s', 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0, source, destination) + tcp
    return b'\x00' * 12 + b'\x08\x00' + ip
```

- Line 24: a 20-byte TCP header — source port 11801 (a game port), destination 50000, the given sequence number, ack 0, data offset `5 << 4`, flags `0x18`, window 65535, checksum 0, urgent pointer 0 — then the payload.
- Line 25: a 20-byte IPv4 header — `0x45`, TOS 0, total length `20 + len(tcp)`, id 0, fragment 0, TTL 64, protocol 6, checksum 0, source, destination.
- Line 26: 12 zero bytes for the two MAC addresses and EtherType `0x0800` (IPv4).
- Checksums are left at 0; the extractor never checks them.

### Lines 29–33 — pcap: classic capture file

```python
def pcap(frames) -> bytes:
    out = struct.pack('<IHHiIII', 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for data in frames:
        out += struct.pack('<IIII', 0, 0, len(data), len(data)) + data
    return out
```

- Header `<IHHiIII` in little-endian: magic `0xA1B2C3D4` (written as `d4 c3 b2 a1`), version 2.4, time zone 0, accuracy 0, snap length 65535, link type 1 (Ethernet).
- Each record: two zero timestamps, captured length, original length, then the frame.

### Lines 36–45 — pcapng: block-based capture file

```python
def pcapng(frames) -> bytes:
    def block(block_type, body):
        body += b'\x00' * (-len(body) % 4)
        return struct.pack('<II', block_type, len(body) + 12) + body + struct.pack('<I', len(body) + 12)

    out = block(0x0A0D0D0A, struct.pack('<IHHq', 0x1A2B3C4D, 1, 0, -1))
    out += block(1, struct.pack('<HHI', 1, 0, 65535))
    for data in frames:
        out += block(6, struct.pack('<IIIII', 0, 0, 0, len(data), len(data)) + data)
    return out
```

- Inner `block()`: pads the body to 4 bytes, then writes `type, total length, body, total length` (total = body + 12).
- Line 41: Section Header Block — byte-order magic `0x1A2B3C4D`, version 1.0, section length -1 (unknown).
- Line 42: Interface Description Block — link type 1, reserved 0, snap length 65535.
- Line 44: one Enhanced Packet Block per frame — interface 0, timestamp high/low 0, captured and original length, data.

### Lines 48–61 — setUp: a messy server-to-client stream

```python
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
```

- Line 50: a temporary directory for capture and database files.
- Lines 51–56: the server stream contains a vanilla map (code 0, no XML), an unrelated `(6, 9)` packet, map 7654321 by `Hockpond#0000` in category 17, and map 123 with a 1600-wide ground.
- Lines 57–58: the stream is cut into 37-byte segments; each gets sequence number `1000000 + offset`.
- Line 59: segments are **reversed** and segments 3–5 are added a second time, so reassembly must sort and deduplicate.
- Line 60: every segment becomes an Ethernet frame (server to client).
- Line 61: one more frame in the **other direction** (client to server, swapped addresses and ports) carrying map 999. The extractor scans every TCP direction, so this map is found too.

### Lines 63–67 — capture: write bytes to a file

```python
    def capture(self, data: bytes) -> str:
        path = os.path.join(self.directory, 'capture')
        with open(path, 'wb') as f:
            f.write(data)
        return path
```

- Writes the capture bytes to `capture` in the temp directory and returns the path (the tool takes a path).

### Lines 69–75 — test_reads_maps_from_pcap_and_pcapng

```python
    def test_reads_maps_from_pcap_and_pcapng(self):
        for make in (pcap, pcapng):
            maps = extract_maps.extract(self.capture(make(self.frames)))
            self.assertEqual(sorted(maps), [123, 999, 7654321])
            found = maps[7654321]
            self.assertEqual((found.xml, found.author, found.category), (XML, 'Hockpond#0000', 17))
            self.assertIn('1600', maps[123].xml)
```

- Runs once with each file format.
- Exactly maps 123, 999 and 7654321 are found; the vanilla map (empty XML) and the chat packet are ignored.
- Map 7654321 keeps its XML, original author and category.
- Map 123 has the modified XML (`1600`), proving maps are not mixed up.

### Lines 77–81 — test_saves_into_the_database: first save

```python
    def test_saves_into_the_database(self):
        db = os.path.join(self.directory, 'server.db')
        maps = extract_maps.extract(self.capture(pcap(self.frames)))
        self.assertEqual(extract_maps.save(maps, db), [123, 999, 7654321])
        self.assertEqual(Maps.load(db).get(7654321).author, 'Hockpond#0001')
```

- `save(maps, db)` returns the codes that are new in the database, sorted.
- The saved author is `Hockpond#0001` (the tool's default `OWNER`), not the captured `Hockpond#0000`.

### Lines 82–90 — test_saves_into_the_database: saving again

```python
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE maps SET author = 'Someone#1234'")
        self.assertEqual(extract_maps.save(maps, db), [])
        loaded = Maps.load(db)
        self.assertEqual(sorted(loaded.by_code), [123, 999, 7654321])
        self.assertEqual(
            (loaded.get(7654321).xml, loaded.get(7654321).author, loaded.get(7654321).category),
            (XML, 'Hockpond#0001', 17),
        )
```

- Lines 82–83: changes every author by hand.
- Line 84: saving the same maps again returns `[]` (nothing new).
- Lines 85–90: all three maps are still there, and the author is back to `Hockpond#0001`: `save` uses `keep_author=False`, so the owner is overwritten on update.

### Lines 91–92 — test_saves_into_the_database: custom owner

```python
        extract_maps.save(maps, db, 'Other#0002')
        self.assertEqual(Maps.load(db).get(123).author, 'Other#0002')
```

- A third argument sets another owner (`--owner` on the command line).

### Lines 94–98 — test_gap_in_capture

```python
    def test_gap_in_capture(self):
        stream = new_map(1, XML, 'A', 0) + new_map(2, XML, 'B', 0)
        half = len(stream) // 2
        frames = [ethernet_tcp(10, stream[: half - 30]), ethernet_tcp(10 + half, stream[half:])]
        self.assertEqual(sorted(extract_maps.extract(self.capture(pcap(frames)))), [2])
```

- Two maps in one stream. The first segment stops 30 bytes before the middle, the second starts exactly at the middle.
- The missing 30 bytes are a gap: reassembly returns two chunks. Map 1 is cut (its compressed length points past the chunk end) and is skipped; map 2 starts at the second chunk and is found. Result: `[2]`.

### Lines 100–104 — test_sequence_wraparound

```python
    def test_sequence_wraparound(self):
        stream = new_map(5, XML, 'A', 0)
        start = (1 << 32) - 20
        frames = [ethernet_tcp((start + 50) % (1 << 32), stream[50:]), ethernet_tcp(start, stream[:50])]
        self.assertEqual(sorted(extract_maps.extract(self.capture(pcapng(frames)))), [5])
```

- `start` is 20 below `2**32`, so byte 50 of the stream has sequence number 30 after wrapping.
- The later segment is listed first. `reassemble` sees min and max more than half the sequence space apart and picks the high number as the real start, then uses offsets modulo `2**32`. Map 5 is rebuilt correctly.

### Lines 106–108 — test_pktmon_raw_ip_labelled_as_ethernet

```python
    def test_pktmon_raw_ip_labelled_as_ethernet(self):
        frames = [ethernet_tcp(1, new_map(42, XML, 'A', 0))[14:]]
        self.assertEqual(sorted(extract_maps.extract(self.capture(pcapng(frames)))), [42])
```

- Windows pktmon can write raw IP packets but label the interface as Ethernet. The frame here has its 14-byte Ethernet header removed (`[14:]`) while the pcapng still says link type 1.
- `ip_packet` detects this with `looks_like_ip` (version 4 and the IP length field equals the frame length) and the map is found.

### Lines 110–112 — test_not_a_capture

```python
    def test_not_a_capture(self):
        with self.assertRaises(ValueError):
            extract_maps.extract(self.capture(b'hello world'))
```

- A text file is neither pcap nor pcapng, so `extract` raises `ValueError`.

### Lines 115–116 — run as a script

```python
if __name__ == '__main__':
    unittest.main()
```

- Allows running this file directly.

## How it behaves at runtime

What `extract(path)` does with the `setUp` capture:

1. `pcap_frames` recognises the magic bytes and yields `(link type, frame)` for each record.
2. `ip_packet` strips the Ethernet header; `tcp_segment` returns `(flow, sequence, payload)`, where the flow is
   `(source IP, source port, destination IP, destination port)`.
3. Per flow and sequence number the longest payload is kept (duplicates collapse).
4. `reassemble` sorts by offset, glues touching or overlapping segments, and starts a new chunk at each gap.
5. `find_maps` searches every chunk for the bytes `05 02`, and `new_map_at` tries to parse a map there (positive
   compressed length, fits in the chunk, zlib works, XML starts with `<`). False positives just fail to parse.
6. Maps are returned by code; a later duplicate overwrites an earlier one.

## Gotchas

- The search for `05 02` is a heuristic over raw bytes: it does not decode frames, so it also finds maps in the
  client-to-server direction (the docstring only mentions server-to-client). The test relies on this (map 999).
- Only unencrypted captures work. A TLS-protected connection cannot be read this way.
- Checksums, TCP flags and IP fragmentation are ignored; fragmented IP packets would not be reassembled.
- A gap anywhere inside a map loses that map; the test proves the next map after the gap is still found.
- `save` always overwrites the author with the owner, so captured authors are not kept in the database (they are only
  printed by `main`).
