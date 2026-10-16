"""Extract maps from a network capture of the official game.

Capture your own connection while you load maps (see README, "Extracting maps"), then:
    python tools/extract_maps.py capture.pcapng [--db server/accounts.db]

Every new-map packet (5,2) found in the server -> client traffic is saved in the database's maps table (XML,
category), owned by Hockpond#0001 (--owner). Works with pcap and pcapng files (Ethernet, Linux cooked or raw IP).
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
import zlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server.accounts.store import DEFAULT_PATH  # noqa: E402
from server.game.maps import CustomMap, save_maps  # noqa: E402

NEW_MAP = b'\x05\x02'
OWNER = 'Hockpond#0001'
MAX_XML = 1 << 22

PCAP_MAGICS = (b'\xd4\xc3\xb2\xa1', b'\x4d\x3c\xb2\xa1', b'\xa1\xb2\xc3\xd4', b'\xa1\xb2\x3c\x4d')
PCAP_HEADER_SIZE = 24
PCAP_RECORD_HEADER_SIZE = 16
PCAPNG_SECTION_HEADER = b'\x0a\x0d\x0d\x0a'
PCAPNG_LITTLE_ENDIAN = b'\x4d\x3c\x2b\x1a'
PCAPNG_MIN_BLOCK_SIZE = 12
BLOCK_INTERFACE = 1
BLOCK_SIMPLE_PACKET = 3
BLOCK_ENHANCED_PACKET = 6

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

Flow = Tuple[bytes, int, bytes, int]


@dataclass
class Map:
    code: int
    xml: str
    author: str
    category: int
    mirrored: bool


def pcap_classic_frames(data: bytes) -> Iterator[Tuple[int, bytes]]:
    endian = '<' if data[0] in (0xD4, 0x4D) else '>'
    link_type = struct.unpack(endian + 'I', data[20:24])[0] & 0x0FFFFFFF
    offset = PCAP_HEADER_SIZE
    while offset + PCAP_RECORD_HEADER_SIZE <= len(data):
        captured = struct.unpack(endian + 'I', data[offset + 8 : offset + 12])[0]
        frame_start = offset + PCAP_RECORD_HEADER_SIZE
        yield link_type, data[frame_start : frame_start + captured]
        offset = frame_start + captured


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


def pcap_frames(data: bytes) -> Iterator[Tuple[int, bytes]]:
    """(link type, frame) for every packet of a pcap or pcapng file."""
    magic = data[:4]
    if magic in PCAP_MAGICS:
        return pcap_classic_frames(data)
    if magic == PCAPNG_SECTION_HEADER:
        return pcapng_frames(data)
    raise ValueError('not a pcap or pcapng file')


def looks_like_ip(frame: bytes) -> bool:
    if len(frame) >= 20 and frame[0] >> 4 == 4:
        return struct.unpack('>H', frame[2:4])[0] == len(frame)
    return (
        len(frame) >= IPV6_HEADER_SIZE
        and frame[0] >> 4 == 6
        and struct.unpack('>H', frame[4:6])[0] + IPV6_HEADER_SIZE == len(frame)
    )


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


def read_utf(data: bytes, offset: int) -> Tuple[str, int]:
    length = struct.unpack('>H', data[offset : offset + 2])[0]
    return data[offset + 2 : offset + 2 + length].decode('utf-8', errors='replace'), offset + 2 + length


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


def find_maps(chunk: bytes) -> Iterator[Map]:
    position = chunk.find(NEW_MAP)
    while position != -1:
        found = new_map_at(chunk, position + 2)
        if found:
            yield found
        position = chunk.find(NEW_MAP, position + 1)


def extract(path: str) -> Dict[int, Map]:
    maps: Dict[int, Map] = {}
    for chunks in tcp_streams(path).values():
        for chunk in chunks:
            for found in find_maps(chunk):
                maps[found.code] = found
    return maps


def save(maps: Dict[int, Map], db_path: str, owner: str = OWNER) -> List[int]:
    return save_maps(
        db_path, (CustomMap(found.code, found.xml, owner, found.category) for found in maps.values()), keep_author=False
    )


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


if __name__ == '__main__':
    main()
