"""Extract maps from a network capture of the official game.

Capture your own connection while you load maps (see README, "Extracting maps"), then:
    python tools/extract_maps.py capture.pcapng [--out maps]

Every new-map packet (5,2) found in the server -> client traffic is saved as maps/@<code>.xml, and its author
and category go to maps/index.json. Works with pcap and pcapng files (Ethernet, Linux cooked or raw IP).
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterator, List, Tuple

NEW_MAP = b'\x05\x02'
MAX_XML = 1 << 22

Flow = Tuple[bytes, int, bytes, int]


@dataclass
class Map:
    code: int
    xml: str
    author: str
    category: int
    mirrored: bool


def pcap_frames(data: bytes) -> Iterator[Tuple[int, bytes]]:
    """(link type, frame) for every packet of a pcap or pcapng file."""
    magic = data[:4]
    if magic in (b'\xd4\xc3\xb2\xa1', b'\x4d\x3c\xb2\xa1', b'\xa1\xb2\xc3\xd4', b'\xa1\xb2\x3c\x4d'):
        endian = '<' if magic[0] in (0xd4, 0x4d) else '>'
        link_type = struct.unpack(endian + 'I', data[20:24])[0] & 0x0FFFFFFF
        offset = 24
        while offset + 16 <= len(data):
            captured = struct.unpack(endian + 'I', data[offset + 8:offset + 12])[0]
            yield link_type, data[offset + 16:offset + 16 + captured]
            offset += 16 + captured
    elif magic == b'\x0a\x0d\x0d\x0a':
        endian, link_types, offset = '<', [], 0
        while offset + 12 <= len(data):
            if data[offset:offset + 4] == b'\x0a\x0d\x0d\x0a':
                endian = '<' if data[offset + 8:offset + 12] == b'\x4d\x3c\x2b\x1a' else '>'
                link_types = []
            block_type, length = struct.unpack(endian + 'II', data[offset:offset + 8])
            if length < 12:
                break
            body = data[offset + 8:offset + length - 4]
            if block_type == 1:
                link_types.append(struct.unpack(endian + 'H', body[:2])[0])
            elif block_type == 6:
                interface, _, _, captured = struct.unpack(endian + 'IIII', body[:16])
                if interface < len(link_types):
                    yield link_types[interface], body[20:20 + captured]
            elif block_type == 3 and link_types:
                yield link_types[0], body[4:]
            offset += length
    else:
        raise ValueError('not a pcap or pcapng file')


def looks_like_ip(frame: bytes) -> bool:
    if len(frame) >= 20 and frame[0] >> 4 == 4:
        return struct.unpack('>H', frame[2:4])[0] == len(frame)
    return len(frame) >= 40 and frame[0] >> 4 == 6 and struct.unpack('>H', frame[4:6])[0] + 40 == len(frame)


def ip_packet(link_type: int, frame: bytes) -> bytes:
    if link_type == 1 and looks_like_ip(frame):
        return frame  # pktmon labels raw IP packets as Ethernet
    if link_type == 1:
        ether_type, offset = struct.unpack('>H', frame[12:14])[0], 14
        while ether_type in (0x8100, 0x88A8):
            ether_type, offset = struct.unpack('>H', frame[offset + 2:offset + 4])[0], offset + 4
        return frame[offset:] if ether_type in (0x0800, 0x86DD) else b''
    if link_type == 113:
        return frame[16:]
    if link_type == 276:
        return frame[20:]
    if link_type in (0, 108):
        return frame[4:]
    if link_type in (12, 101, 228, 229):
        return frame
    return b''


def tcp_segment(packet: bytes):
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
        packet = packet[40:40 + struct.unpack('>H', packet[4:6])[0]]
    else:
        return None
    if protocol != 6 or len(packet) < 20:
        return None
    source_port, destination_port, sequence = struct.unpack('>HHI', packet[:8])
    payload = packet[(packet[12] >> 4) * 4:]
    return (source, source_port, destination, destination_port), sequence, payload


def tcp_streams(path: str) -> Dict[Flow, List[bytes]]:
    """Payload of every TCP direction, put back in order; a gap starts a new chunk."""
    with open(path, 'rb') as capture:
        data = capture.read()
    raw: Dict[Flow, Dict[int, bytes]] = defaultdict(dict)
    for link_type, frame in pcap_frames(data):
        segment = tcp_segment(ip_packet(link_type, frame))
        if segment and segment[2]:
            flow, sequence, payload = segment
            if len(payload) > len(raw[flow].get(sequence, b'')):
                raw[flow][sequence] = payload
    streams: Dict[Flow, List[bytes]] = {}
    for flow, by_sequence in raw.items():
        start = min(by_sequence)
        if max(by_sequence) - start > 1 << 31:
            start = min(sequence for sequence in by_sequence if sequence > 1 << 31)
        by_offset = {(sequence - start) % (1 << 32): payload for sequence, payload in by_sequence.items()}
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
                current += payload[end - offset:]
                end = offset + len(payload)
        chunks.append(bytes(current))
        streams[flow] = chunks
    return streams


def read_utf(data: bytes, offset: int) -> Tuple[str, int]:
    length = struct.unpack('>H', data[offset:offset + 2])[0]
    return data[offset + 2:offset + 2 + length].decode('utf-8', errors='replace'), offset + 2 + length


def new_map_at(data: bytes, offset: int):
    """The map in a new-map packet body starting at `offset` (just after 5,2), or None if it isn't one."""
    try:
        code, = struct.unpack('>i', data[offset:offset + 4])
        compressed_length, = struct.unpack('>i', data[offset + 7:offset + 11])
        if not 0 < compressed_length <= MAX_XML or offset + 11 + compressed_length > len(data):
            return None
        position = offset + 11 + compressed_length
        xml = zlib.decompress(data[offset + 11:position]).decode('utf-8', errors='replace')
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


def save(maps: Dict[int, Map], out: str) -> List[int]:
    os.makedirs(out, exist_ok=True)
    index_path = os.path.join(out, 'index.json')
    index = {}
    if os.path.exists(index_path):
        with open(index_path, encoding='utf-8') as f:
            index = json.load(f)
    new = []
    for code, found in sorted(maps.items()):
        with open(os.path.join(out, f'@{code}.xml'), 'w', encoding='utf-8', newline='') as f:
            f.write(found.xml)
        if str(code) not in index:
            new.append(code)
        index[str(code)] = {'author': found.author, 'category': found.category}
    with open(index_path, 'w', encoding='utf-8') as f:
        json.dump(index, f, indent=1, sort_keys=True, ensure_ascii=False)
    return new


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('captures', nargs='+', help='pcap / pcapng files')
    parser.add_argument('--out', default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                      'maps'))
    args = parser.parse_args(argv)
    maps: Dict[int, Map] = {}
    for path in args.captures:
        maps.update(extract(path))
    if not maps:
        print('no maps found (was the capture running while maps loaded? vanilla maps carry no XML)')
        sys.exit(1)
    new = save(maps, args.out)
    for code, found in sorted(maps.items()):
        print(f'@{code}  P{found.category}  {found.author}{"  (new)" if code in new else ""}')
    print(f'{len(maps)} maps saved to {args.out} ({len(new)} new)')


if __name__ == '__main__':
    main()
