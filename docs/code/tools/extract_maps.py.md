# tools/extract_maps.py

What this file does: reads a network capture file (`.pcap` or `.pcapng`) of your own connection to the official Transformice server, rebuilds the TCP byte streams from the captured packets, searches them for "new map" game packets `(5, 2)`, decompresses the map XML inside, and saves every map found into the `maps` table of the server's SQLite database. It is pure stdlib: no Wireshark, scapy or pcap library needed. `tools/capture_maps.ps1` runs it automatically after a Windows capture.

## Where it fits

| Direction | File | Why |
|---|---|---|
| Called by | `tools/capture_maps.ps1` | runs `python extract_maps.py <pcap>` after pktmon stops |
| Called by | a human | `python tools/extract_maps.py capture.pcapng [--db ...] [--owner ...]` |
| Tested by | `tests/test_extract_maps.py` | builds fake pcap/pcapng files in memory and checks extraction and saving |
| Depends on | `server/accounts/store.py` | `DEFAULT_PATH` (`server/accounts.db`) |
| Depends on | `server/game/maps.py` | `CustomMap` dataclass and `save_maps()` (upsert into `maps`) |
| Mirror of | `server/game/room.py` `new_map_packet()` | the private server builds the same `(5, 2)` layout this tool parses |

```mermaid
flowchart TD
    file[capture.pcapng] --> pf[pcap_frames: link type + frame]
    pf --> ip[ip_packet: strip link header]
    ip --> tcp[tcp_segment: flow, seq, payload]
    tcp --> ts[tcp_streams: group by flow]
    ts --> re[reassemble: order by seq, split on gaps]
    re --> fm[find_maps: scan for 05 02]
    fm --> nm[new_map_at: parse + zlib]
    nm --> sv[save -> save_maps]
    sv --> db[(accounts.db maps)]
```

## Key ideas

- **Capture file**: a file with every network frame seen by a network card. Two formats exist:
  - **pcap (classic)**: a 24-byte global header, then for each packet a 16-byte record header + the frame bytes.
  - **pcapng**: a list of "blocks". Each block = type (4 bytes), total length (4), body, total length again (4). Important blocks: Section Header (type `0x0A0D0D0A`, starts a section and says the byte order), Interface Description (type 1, says the link type of an interface), Enhanced Packet (type 6, a packet + which interface it came from), Simple Packet (type 3, a packet from interface 0).
- **Link type**: what kind of header wraps each frame (Ethernet, Linux "cooked" header, loopback, raw IP). Numbers come from the official LINKTYPE list.
- **Endianness**: byte order of numbers. `<` = little-endian (least significant byte first), `>` = big-endian ("network order"). `struct.unpack('>H', b)` reads a 2-byte unsigned big-endian number.
- **Layers**: Ethernet frame -> IP packet (IPv4 or IPv6) -> TCP segment -> payload (game bytes).
- **TCP sequence number**: a 32-bit counter of the byte position in the stream. Packets can arrive out of order or be resent (retransmissions); sorting by sequence number and removing overlaps rebuilds the original stream. It wraps around from `2^32 - 1` to `0`.
- **Flow**: one direction of one TCP connection, identified by `(source IP, source port, destination IP, destination port)`.
- **Transformice packet** (server -> client): a varint length (a variable-size integer where each byte carries 7 bits and the top bit means "more bytes follow", also called LEB128), then category byte, code byte, then the body. This tool does **not** parse the framing; it searches for the bytes `05 02` and validates what follows.
- **New-map packet `(5, 2)` body** (as built by `server/game/room.py`):

  | Bytes | Type | Meaning |
  |---|---|---|
  | 4 | int32 | map code |
  | 2 | short | number of players in the room |
  | 1 | byte | round code |
  | 4 | int32 | length of compressed XML (0 for vanilla maps) |
  | n | bytes | zlib-compressed map XML |
  | 2 + m | utf | author name (2-byte length + UTF-8) |
  | 1 | byte | category (P0, P1, P17 ...) |
  | 1 | bool | mirrored map |
  | ... | | more flags (ignored) |

- **zlib**: a compression format; `zlib.decompress` raises `zlib.error` on bytes that are not valid zlib data, which makes it a good filter for false matches.
- **Generator / Iterator**: a function using `yield` produces values one by one instead of building a list.
- **dataclass**: `@dataclass` generates `__init__`, `__repr__` and `__eq__` from the typed fields.

## Walkthrough

### Lines 1–8 — docstring

```python
"""Extract maps from a network capture of the official game.

Capture your own connection while you load maps (see README, "Extracting maps"), then:
    python tools/extract_maps.py capture.pcapng [--db server/accounts.db]

Every new-map packet (5,2) found in the server -> client traffic is saved in the database's maps table (XML,
category), owned by Hockpond#0001 (--owner). Works with pcap and pcapng files (Ethernet, Linux cooked or raw IP).
"""
```

- Usage and summary. The first line is reused as the `--help` description (line 242). Note: the code actually scans **both** directions; client-to-server traffic simply never contains a valid map (see Gotchas).

### Lines 10–19 — stdlib imports

```python
from __future__ import annotations

import argparse
import os
import struct
import sys
import zlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple
```

- `struct` decodes binary numbers, `zlib` decompresses XML, `defaultdict` makes per-flow dicts on demand, `dataclass` for `Map`, typing names for hints. `from __future__ import annotations` keeps hints as lazy strings.

### Lines 21–23 — project imports

```python
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server.accounts.store import DEFAULT_PATH  # noqa: E402
from server.game.maps import CustomMap, save_maps  # noqa: E402
```

- Line 21: put the repo root (parent of `tools/`) on `sys.path` so `server` is importable from any working directory.
- Line 22: default database path.
- Line 23: `CustomMap(code, xml, author, category)` and `save_maps(db_path, maps, keep_author)`, which upserts and returns the codes that were new.

### Lines 25–27 — game constants

```python
NEW_MAP = b'\x05\x02'
OWNER = 'Hockpond#0001'
MAX_XML = 1 << 22
```

- `NEW_MAP`: the category/code bytes of the new-map packet, searched for in the stream.
- `OWNER`: the author name stored for every extracted map (the original author is only printed). Override with `--owner`.
- `MAX_XML`: `2^22` = 4 MiB, the largest **compressed** length accepted. A random 4-byte number after a false `05 02` is usually huge or negative, so this rejects most false matches quickly.

### Lines 29–37 — capture-format constants

```python
PCAP_MAGICS = (b'\xd4\xc3\xb2\xa1', b'\x4d\x3c\xb2\xa1', b'\xa1\xb2\xc3\xd4', b'\xa1\xb2\x3c\x4d')
PCAP_HEADER_SIZE = 24
PCAP_RECORD_HEADER_SIZE = 16
PCAPNG_SECTION_HEADER = b'\x0a\x0d\x0d\x0a'
PCAPNG_LITTLE_ENDIAN = b'\x4d\x3c\x2b\x1a'
PCAPNG_MIN_BLOCK_SIZE = 12
BLOCK_INTERFACE = 1
BLOCK_SIMPLE_PACKET = 3
BLOCK_ENHANCED_PACKET = 6
```

| Constant | Meaning |
|---|---|
| `PCAP_MAGICS` | first 4 bytes of a classic pcap: little-endian microsecond, little-endian nanosecond, big-endian microsecond, big-endian nanosecond |
| `PCAP_HEADER_SIZE` | global header size (magic, version, timezone, accuracy, snap length, link type) |
| `PCAP_RECORD_HEADER_SIZE` | per-packet header: seconds, sub-seconds, captured length, original length |
| `PCAPNG_SECTION_HEADER` | block type of a pcapng Section Header Block; the same bytes read either way, so it works before the byte order is known |
| `PCAPNG_LITTLE_ENDIAN` | how the byte-order magic `0x1A2B3C4D` looks when written little-endian |
| `PCAPNG_MIN_BLOCK_SIZE` | smallest legal block: type + length + trailing length |
| `BLOCK_*` | pcapng block types handled |

### Lines 39–51 — network constants

```python
LINK_ETHERNET = 1
LINK_LINUX_SLL = 113
LINK_LINUX_SLL2 = 276
LINK_LOOPBACK = (0, 108)
LINK_RAW_IP = (12, 101, 228, 229)
ETHERTYPE_VLAN = (0x8100, 0x88A8)
ETHERTYPE_IP = (0x0800, 0x86DD)
ETHERNET_HEADER_SIZE = 14
PROTOCOL_TCP = 6
IPV6_HEADER_SIZE = 40
TCP_MIN_HEADER_SIZE = 20
SEQUENCE_SPACE = 1 << 32
HALF_SEQUENCE_SPACE = 1 << 31
```

| Constant | Meaning |
|---|---|
| `LINK_ETHERNET` 1 | normal Ethernet frames |
| `LINK_LINUX_SLL` 113 / `SLL2` 276 | Linux "cooked" capture header (16 / 20 bytes), used by `tcpdump -i any` |
| `LINK_LOOPBACK` 0, 108 | BSD/macOS loopback: a 4-byte address-family header |
| `LINK_RAW_IP` 12, 101, 228, 229 | no link header, frame starts with IP (228 = IPv4 only, 229 = IPv6 only) |
| `ETHERTYPE_VLAN` | 802.1Q VLAN tag and 802.1ad double tag; each adds 4 bytes before the real EtherType |
| `ETHERTYPE_IP` | IPv4 (`0x0800`) and IPv6 (`0x86DD`) |
| `ETHERNET_HEADER_SIZE` 14 | destination MAC (6) + source MAC (6) + EtherType (2) |
| `PROTOCOL_TCP` 6 | IP protocol number for TCP |
| `IPV6_HEADER_SIZE` 40 | fixed IPv6 header |
| `TCP_MIN_HEADER_SIZE` 20 | TCP header without options |
| `SEQUENCE_SPACE` | `2^32`, TCP sequence numbers wrap at this |
| `HALF_SEQUENCE_SPACE` | `2^31`, used to detect wraparound |

### Line 53 — `Flow` type alias

```python
Flow = Tuple[bytes, int, bytes, int]
```

- A readable name for `(source IP bytes, source port, destination IP bytes, destination port)`.

### Lines 56–62 — `Map` dataclass

```python
@dataclass
class Map:
    code: int
    xml: str
    author: str
    category: int
    mirrored: bool
```

- What the parser extracts from one `(5, 2)` packet. `author` is the original author from the official game; `mirrored` is read but not saved.

### Lines 65–73 — `pcap_classic_frames`

```python
def pcap_classic_frames(data: bytes) -> Iterator[Tuple[int, bytes]]:
    endian = '<' if data[0] in (0xD4, 0x4D) else '>'
    link_type = struct.unpack(endian + 'I', data[20:24])[0] & 0x0FFFFFFF
    offset = PCAP_HEADER_SIZE
    while offset + PCAP_RECORD_HEADER_SIZE <= len(data):
        captured = struct.unpack(endian + 'I', data[offset + 8 : offset + 12])[0]
        frame_start = offset + PCAP_RECORD_HEADER_SIZE
        yield link_type, data[frame_start : frame_start + captured]
        offset = frame_start + captured
```

- Line 66: the magic's first byte tells the byte order (`D4`/`4D` = little-endian).
- Line 67: the link type is the last 4 bytes of the global header. The `& 0x0FFFFFFF` mask (a bit mask keeps only some bits) drops the top 4 bits, which newer pcap versions use for extra flags (FCS info).
- Line 68: packets start after the 24-byte header.
- Line 69: loop while a full record header fits.
- Line 70: bytes 8–11 of the record header = captured length (how many bytes of the frame are stored).
- Lines 71–73: yield `(link type, frame)` and jump to the next record. A truncated last frame is yielded short (slicing never fails), so the file can end mid-packet.

### Lines 76–94 — `pcapng_frames`

```python
def pcapng_frames(data: bytes) -> Iterator[Tuple[int, bytes]]:
    endian, link_types, offset = '<', [], 0
    while offset + PCAPNG_MIN_BLOCK_SIZE <= len(data):
        if data[offset : offset + 4] == PCAPNG_SECTION_HEADER:
            endian = '<' if data[offset + 8 : offset + 12] == PCAPNG_LITTLE_ENDIAN else '>'
            link_types = []
        block_type, length = struct.unpack(endian + 'II', data[offset : offset + 8])
        if length < PCAPNG_MIN_BLOCK_SIZE:
            break
        body = data[offset + 8 : offset + length - 4]
        if block_type == BLOCK_INTERFACE:
            link_types.append(struct.unpack(endian + 'H', body[:2])[0])
        elif block_type == BLOCK_ENHANCED_PACKET:
            interface, _, _, captured = struct.unpack(endian + 'IIII', body[:16])
            if interface < len(link_types):
                yield link_types[interface], body[20 : 20 + captured]
        elif block_type == BLOCK_SIMPLE_PACKET and link_types:
            yield link_types[0], body[4:]
        offset += length
```

- Line 77: start assuming little-endian, no interfaces, at offset 0.
- Line 78: loop while a minimal block fits.
- Lines 79–81: a Section Header Block starts a new section. Its byte-order magic (bytes 8–11) sets the endianness; interface numbering restarts per section, so the list is cleared.
- Line 82: read block type and total length.
- Lines 83–84: a length under 12 means a corrupt file; stop instead of looping forever.
- Line 85: the body is between the 8-byte start and the 4-byte trailing length.
- Lines 86–87: Interface Description Block: its first 2 bytes are the link type. Interfaces are numbered by the order they appear.
- Lines 88–91: Enhanced Packet Block body: interface id, timestamp high, timestamp low, captured length, original length (20 bytes), then packet data (padded to 4 bytes, so we slice exactly `captured` bytes). Packets referring to an unknown interface are skipped.
- Lines 92–93: Simple Packet Block: original length (4 bytes) then data, always interface 0. The padding bytes stay at the end; harmless because IP parsing later cuts to the IP length.
- Line 94: next block. Other block types (statistics, name resolution, ...) are skipped.

### Lines 97–104 — `pcap_frames`

```python
def pcap_frames(data: bytes) -> Iterator[Tuple[int, bytes]]:
    """(link type, frame) for every packet of a pcap or pcapng file."""
    magic = data[:4]
    if magic in PCAP_MAGICS:
        return pcap_classic_frames(data)
    if magic == PCAPNG_SECTION_HEADER:
        return pcapng_frames(data)
    raise ValueError('not a pcap or pcapng file')
```

- Chooses the reader from the first 4 bytes. Anything else raises `ValueError` (proved by `test_not_a_capture`). Note it `return`s a generator, so this function itself is not a generator and the error is raised immediately.

### Lines 107–114 — `looks_like_ip`

```python
def looks_like_ip(frame: bytes) -> bool:
    if len(frame) >= 20 and frame[0] >> 4 == 4:
        return struct.unpack('>H', frame[2:4])[0] == len(frame)
    return (
        len(frame) >= IPV6_HEADER_SIZE
        and frame[0] >> 4 == 6
        and struct.unpack('>H', frame[4:6])[0] + IPV6_HEADER_SIZE == len(frame)
    )
```

- Guesses whether a frame labelled "Ethernet" is actually a bare IP packet.
- Lines 108–109: IPv4: the top 4 bits of byte 0 are the version (4), and bytes 2–3 (total length) must equal the frame length exactly.
- Lines 110–114: IPv6: version 6, and payload length (bytes 4–5) + 40 must equal the frame length.
- A real Ethernet frame almost never passes this: its first bytes are a MAC address.

### Lines 117–133 — `ip_packet`

```python
def ip_packet(link_type: int, frame: bytes) -> bytes:
    if link_type == LINK_ETHERNET and looks_like_ip(frame):
        return frame  # pktmon labels raw IP packets as Ethernet
    if link_type == LINK_ETHERNET:
        ether_type, offset = struct.unpack('>H', frame[12:14])[0], ETHERNET_HEADER_SIZE
        while ether_type in ETHERTYPE_VLAN:
            ether_type, offset = struct.unpack('>H', frame[offset + 2 : offset + 4])[0], offset + 4
        return frame[offset:] if ether_type in ETHERTYPE_IP else b''
    if link_type == LINK_LINUX_SLL:
        return frame[16:]
    if link_type == LINK_LINUX_SLL2:
        return frame[20:]
    if link_type in LINK_LOOPBACK:
        return frame[4:]
    if link_type in LINK_RAW_IP:
        return frame
    return b''
```

- Strips the link-layer header and returns the IP packet, or `b''` if it is not IP.
- Lines 118–119: Windows pktmon quirk: it writes raw IP but says "Ethernet" (`test_pktmon_raw_ip_labelled_as_ethernet`).
- Lines 120–124: normal Ethernet: EtherType at bytes 12–13. While it is a VLAN tag, skip 4 bytes and read the next EtherType (the tag is 2 bytes of tag info + 2 bytes of inner EtherType). Return the rest only for IPv4/IPv6 (ARP etc. give `b''`).
- Lines 125–132: fixed-size headers for the other link types, or none for raw IP.
- Line 133: unknown link type: ignored.
- A frame shorter than 14 bytes with Ethernet type would make `struct.unpack` raise `struct.error`; not caught here (see Gotchas).

### Lines 136–154 — `tcp_segment`

```python
def tcp_segment(packet: bytes) -> Optional[Tuple[Flow, int, bytes]]:
    """(flow, sequence number, payload) of a TCP packet, or None."""
    if not packet:
        return None
    version = packet[0] >> 4
    if version == 4:
        header, protocol = (packet[0] & 0x0F) * 4, packet[9]
        total = struct.unpack('>H', packet[2:4])[0] or len(packet)
        source, destination, packet = packet[12:16], packet[16:20], packet[header:total]
    elif version == 6:
        protocol, source, destination = packet[6], packet[8:24], packet[24:40]
        packet = packet[IPV6_HEADER_SIZE : IPV6_HEADER_SIZE + struct.unpack('>H', packet[4:6])[0]]
    else:
        return None
    if protocol != PROTOCOL_TCP or len(packet) < TCP_MIN_HEADER_SIZE:
        return None
    source_port, destination_port, sequence = struct.unpack('>HHI', packet[:8])
    payload = packet[(packet[12] >> 4) * 4 :]
    return (source, source_port, destination, destination_port), sequence, payload
```

- Lines 138–139: empty input (non-IP frame) -> `None`.
- Line 140: IP version from the top 4 bits.
- Line 142: IPv4 header length = low 4 bits ("IHL") x 4 bytes (20 without options); byte 9 = protocol.
- Line 143: total length; if it is 0 (happens when the network card does segmentation offload, "TSO"), use the real frame length.
- Line 144: source/destination addresses, then keep only the TCP part, cutting off Ethernet padding after `total`.
- Lines 145–147: IPv6: byte 6 = next header (protocol), addresses at 8–23 and 24–39, payload length in bytes 4–5. IPv6 extension headers are not handled (the next header would not be 6, so the packet is skipped).
- Lines 148–149: other versions -> `None`.
- Lines 150–151: not TCP, or too short for a TCP header -> `None`.
- Line 152: TCP header starts with source port, destination port (2 bytes each), sequence number (4 bytes).
- Line 153: TCP header length = top 4 bits of byte 12 ("data offset") x 4; everything after is the payload.
- Line 154: return flow, sequence and payload (payload may be empty, e.g. pure ACKs).

### Lines 157–175 — `reassemble`

```python
def reassemble(by_sequence: Dict[int, bytes]) -> List[bytes]:
    start = min(by_sequence)
    if max(by_sequence) - start > HALF_SEQUENCE_SPACE:
        start = min(sequence for sequence in by_sequence if sequence > HALF_SEQUENCE_SPACE)
    by_offset = {(sequence - start) % SEQUENCE_SPACE: payload for sequence, payload in by_sequence.items()}
    chunks, current, end = [], bytearray(), None
    for offset in sorted(by_offset):
        payload = by_offset[offset]
        if end is not None and offset > end:
            chunks.append(bytes(current))
            current, end = bytearray(), None
        if end is None:
            current += payload
            end = offset + len(payload)
        elif offset + len(payload) > end:
            current += payload[end - offset :]
            end = offset + len(payload)
    chunks.append(bytes(current))
    return chunks
```

- Input: `{sequence number: payload}` for one flow. Output: a list of contiguous byte chunks in stream order.
- Line 158: the first byte of the stream is normally the lowest sequence number.
- Lines 159–160: wraparound: if the numbers span more than half of `2^32`, the stream crossed `2^32 -> 0`. The real start is then the smallest number in the upper half (e.g. `4294967276`), and small numbers like `30` come after it (`test_sequence_wraparound`).
- Line 161: convert every sequence number to an offset from the start, modulo `2^32`, so wrapped numbers become large offsets.
- Line 162: `chunks` = finished pieces, `current` = piece being built, `end` = offset just after the last byte in `current` (`None` = empty).
- Line 163: walk segments in stream order.
- Lines 165–167: a gap (next segment starts after `end`): bytes are missing, so close the current chunk and start fresh. Packets must not be glued across a hole or the parser would read garbage (`test_gap_in_capture`: the map cut by the gap is lost, the next one is still found).
- Lines 168–170: first segment of a chunk: take it whole.
- Lines 171–173: overlapping segment (retransmission with extra data): append only the bytes after `end`.
- A segment completely inside what we already have is ignored (no branch matches).
- Lines 174–175: add the final chunk.

### Lines 178–190 — `tcp_streams`

```python
def tcp_streams(path: str) -> Dict[Flow, List[bytes]]:
    """Payload of every TCP direction, put back in order; a gap starts a new chunk."""
    with open(path, 'rb') as capture:
        data = capture.read()
    segments: Dict[Flow, Dict[int, bytes]] = defaultdict(dict)
    for link_type, frame in pcap_frames(data):
        segment = tcp_segment(ip_packet(link_type, frame))
        if segment is None:
            continue
        flow, sequence, payload = segment
        if payload and len(payload) > len(segments[flow].get(sequence, b'')):
            segments[flow][sequence] = payload
    return {flow: reassemble(by_sequence) for flow, by_sequence in segments.items()}
```

- Lines 180–181: read the whole file into memory (a 2 GB capture needs 2 GB of RAM).
- Line 182: `defaultdict(dict)` creates an empty dict the first time a flow is seen.
- Lines 183–186: decode each frame down to a TCP segment; skip non-TCP.
- Lines 187–189: store non-empty payloads by sequence number. If the same sequence is seen twice (retransmission), keep the longer payload.
- Line 190: reassemble every flow. Because of the `and` short-circuit, `segments[flow]` (which creates the entry in the `defaultdict`) is only touched when `payload` is non-empty, and then a payload is always stored. So a flow with only empty payloads (pure ACKs) never gets an entry, and `reassemble` never receives an empty dict (where `min()` would fail).

### Lines 193–195 — `read_utf`

```python
def read_utf(data: bytes, offset: int) -> Tuple[str, int]:
    length = struct.unpack('>H', data[offset : offset + 2])[0]
    return data[offset + 2 : offset + 2 + length].decode('utf-8', errors='replace'), offset + 2 + length
```

- Reads the game's string format: 2-byte big-endian length, then UTF-8 bytes. Returns the text and the offset after it. Invalid UTF-8 becomes `?`-like replacement characters instead of failing.

### Lines 198–214 — `new_map_at`

```python
def new_map_at(data: bytes, offset: int) -> Optional[Map]:
    """The map in a new-map packet body starting at `offset` (just after 5,2), or None if it isn't one."""
    try:
        (code,) = struct.unpack('>i', data[offset : offset + 4])
        (compressed_length,) = struct.unpack('>i', data[offset + 7 : offset + 11])
        xml_start = offset + 11
        position = xml_start + compressed_length
        if not 0 < compressed_length <= MAX_XML or position > len(data):
            return None
        xml = zlib.decompress(data[xml_start:position]).decode('utf-8', errors='replace')
        if not xml.lstrip().startswith('<'):
            return None
        author, position = read_utf(data, position)
        category, mirrored = data[position], bool(data[position + 1])
    except (struct.error, zlib.error, IndexError):
        return None
    return Map(code, xml, author, category, mirrored)
```

- Line 201: map code, signed 4-byte int.
- Line 202: skip 3 bytes (player count short + round code byte, see table in Key ideas) and read the compressed XML length.
- Lines 203–206: reject zero length (vanilla map, no XML), negative/huge lengths, and lengths that run past the chunk end.
- Line 207: decompress; garbage raises `zlib.error`.
- Lines 208–209: map XML always starts with `<` (e.g. `<C><P/>...`); anything else is a false match.
- Line 210: author string.
- Line 211: category byte and mirrored flag. A chunk ending right here raises `IndexError`.
- Lines 212–213: any decoding failure means "not a map here".
- Line 214: success.

### Lines 217–223 — `find_maps`

```python
def find_maps(chunk: bytes) -> Iterator[Map]:
    position = chunk.find(NEW_MAP)
    while position != -1:
        found = new_map_at(chunk, position + 2)
        if found:
            yield found
        position = chunk.find(NEW_MAP, position + 1)
```

- Scans the chunk for every `05 02` byte pair, tries to parse a map right after it, yields the valid ones. Advances by one byte, so no possible start is skipped. This ignores the varint length framing on purpose: it is simpler, and still works if the chunk begins in the middle of a packet.

### Lines 226–232 — `extract`

```python
def extract(path: str) -> Dict[int, Map]:
    maps: Dict[int, Map] = {}
    for chunks in tcp_streams(path).values():
        for chunk in chunks:
            for found in find_maps(chunk):
                maps[found.code] = found
    return maps
```

- Collects maps from every chunk of every flow into `{code: Map}`. If the same code appears several times, the last one seen wins.

### Lines 235–238 — `save`

```python
def save(maps: Dict[int, Map], db_path: str, owner: str = OWNER) -> List[int]:
    return save_maps(
        db_path, (CustomMap(found.code, found.xml, owner, found.category) for found in maps.values()), keep_author=False
    )
```

- Converts each `Map` to a `CustomMap` with `owner` as the author (not the original author) and upserts them.
- `keep_author=False`: re-capturing a map resets its author to `owner` even if it was changed in the DB (`test_saves_into_the_database`).
- Returns the sorted codes that were not in the DB before.

### Lines 241–257 — `main`

```python
def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('captures', nargs='+', help='pcap / pcapng files')
    parser.add_argument('--db', default=DEFAULT_PATH, help="server database (default: the server's accounts.db)")
    parser.add_argument('--owner', default=OWNER, help=f'author saved for every map (default: {OWNER})')
    args = parser.parse_args(argv)
    maps: Dict[int, Map] = {}
    for path in args.captures:
        maps.update(extract(path))
    if not maps:
        print('no maps found (was the capture running while maps loaded? vanilla maps carry no XML)')
        sys.exit(1)
    new_codes = save(maps, args.db, args.owner)
    for code, found in sorted(maps.items()):
        new_mark = '  (new)' if code in new_codes else ''
        print(f'@{code}  P{found.category}  {args.owner} (by {found.author}){new_mark}')
    print(f'{len(maps)} maps saved to {args.db} ({len(new_codes)} new)')
```

- Line 243: one or more capture files.
- Lines 244–245: target DB and owner name.
- Lines 247–249: merge maps from all files (later files win for the same code).
- Lines 250–252: nothing found: explain the two usual reasons and exit with code 1.
- Line 253: save everything.
- Lines 254–256: one line per map, sorted by code, e.g. `@7654321  P17  Hockpond#0001 (by Tig)  (new)`.
- Line 257: summary.

### Lines 260–261 — entry point

```python
if __name__ == '__main__':
    main()
```

## How it behaves at runtime

You loaded `@7654321` in the official game while capturing:

1. The official server sent `[varint len][05 02][int 7654321][short players][byte round][int n][n zlib bytes][utf author][byte 17][bools...]`, split across a few TCP segments, maybe out of order or resent.
2. `pcap_frames` yields every frame; `ip_packet` + `tcp_segment` turn each into `(flow, seq, payload)`.
3. `tcp_streams` groups by flow; `reassemble` sorts by sequence, removes overlaps, and gives one continuous chunk.
4. `find_maps` finds `05 02`, `new_map_at` validates length, decompresses, checks `<`, reads author and category.
5. `save` upserts `(7654321, xml, 'Hockpond#0001', 17)`.
6. Output: `@7654321  P17  Hockpond#0001 (by Tig)  (new)` and `1 maps saved to .../accounts.db (1 new)`.
7. Restart the private server; it loads the map and can play it (`/np @7654321`, or in its rotation by category).

What `tests/test_extract_maps.py` proves:

| Test | Proves |
|---|---|
| `test_reads_maps_from_pcap_and_pcapng` | both formats work; segments sent in reverse order plus duplicates are reassembled; a vanilla map (length 0) and an unrelated packet are ignored; a map in the client->server direction is also found |
| `test_saves_into_the_database` | new codes are returned; author becomes the owner; re-saving resets a changed author; `owner` argument works |
| `test_gap_in_capture` | missing bytes split the stream; the map after the gap is still found |
| `test_sequence_wraparound` | sequence numbers crossing `2^32` reassemble correctly |
| `test_pktmon_raw_ip_labelled_as_ethernet` | the pktmon quirk is handled |
| `test_not_a_capture` | a non-capture file raises `ValueError` |

## Gotchas

- **Only works on unencrypted traffic.** If the game traffic were TLS-encrypted, no `05 02` + valid zlib would be found.
- **Both directions are scanned**, despite the docstring saying server -> client.
- **The original author is not stored**, only printed; the DB author is always `--owner`.
- **Vanilla maps cannot be extracted** (length 0, no XML).
- **Whole file in memory**: very large captures need as much RAM as their size.
- **Truncated frames** (`snaplen` smaller than the packet, or pktmon's default 128-byte truncation) leave gaps, so most maps are lost. `capture_maps.ps1` uses `--pkt-size 0` to avoid that.
- **`MAX_XML` limits compressed size only**; a decompressed XML can be much larger.
- A malformed Ethernet frame shorter than 14 bytes would raise `struct.error` in `ip_packet` and abort the run (not caught). Real captures do not contain these.
- IPv6 extension headers are not followed; such packets are skipped.
- Restart the server after extracting: maps are loaded only at startup.
