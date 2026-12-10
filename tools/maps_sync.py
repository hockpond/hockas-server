"""Copy maps between server databases without touching accounts.

    python tools/maps_sync.py export maps.json.gz [--db server/accounts.db]
    python tools/maps_sync.py import maps.json.gz [--db server/accounts.db]

Import only adds and updates maps (XML, author, category): maps missing from the file stay. The server loads maps at
start, so restart it after an import.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
from contextlib import closing
from typing import List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server.accounts.store import DEFAULT_PATH  # noqa: E402
from server.game.maps import CustomMap, connect, save_maps  # noqa: E402

FORMAT = 1
ENTRY_PREVIEW_CHARS = 80


def export_maps(db_path: str, out_path: str) -> int:
    with closing(connect(db_path)) as conn:
        rows = conn.execute('SELECT code, xml, author, category FROM maps ORDER BY code').fetchall()
    maps = [{'code': code, 'xml': xml, 'author': author, 'category': category} for code, xml, author, category in rows]
    with gzip.open(out_path, 'wt', encoding='utf-8', compresslevel=9) as file:
        json.dump({'format': FORMAT, 'maps': maps}, file, separators=(',', ':'))
    return len(maps)


def is_valid_entry(entry) -> bool:
    return (
        isinstance(entry, dict)
        and type(entry.get('code')) is int
        and type(entry.get('category')) is int
        and isinstance(entry.get('xml'), str)
        and bool(entry['xml'])
        and isinstance(entry.get('author'), str)
    )


def read_maps(path: str) -> List[CustomMap]:
    with gzip.open(path, 'rt', encoding='utf-8') as file:
        data = json.load(file)
    if not isinstance(data, dict) or data.get('format') != FORMAT or not isinstance(data.get('maps'), list):
        raise ValueError(f'{path} is not a maps_sync export (format {FORMAT})')
    maps = []
    for entry in data['maps']:
        if not is_valid_entry(entry):
            raise ValueError(f'bad map entry in {path}: {str(entry)[:ENTRY_PREVIEW_CHARS]}')
        maps.append(CustomMap(entry['code'], entry['xml'], entry['author'], entry['category']))
    return maps


def import_maps(db_path: str, in_path: str) -> dict:
    maps = read_maps(in_path)
    with closing(connect(db_path)) as conn:
        existing = {
            code: (xml, author, category)
            for code, xml, author, category in conn.execute('SELECT code, xml, author, category FROM maps')
        }
    updated = sum(
        1
        for custom_map in maps
        if custom_map.code in existing
        and existing[custom_map.code] != (custom_map.xml, custom_map.author, custom_map.category)
    )
    new_codes = save_maps(db_path, maps, keep_author=False)
    return {'in_file': len(maps), 'new': len(new_codes), 'updated': updated, 'total': len(existing) + len(new_codes)}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('action', choices=('export', 'import'))
    parser.add_argument('file', help='.json.gz export')
    parser.add_argument('--db', default=DEFAULT_PATH, help="server database (default: the server's accounts.db)")
    args = parser.parse_args(argv)
    if args.action == 'export':
        print(f'exported {export_maps(args.db, args.file)} maps to {args.file}')
    else:
        result = import_maps(args.db, args.file)
        print(
            f'imported {result["in_file"]} maps: {result["new"]} new, {result["updated"]} updated, '
            f'{result["total"]} in the database'
        )


if __name__ == '__main__':
    main()
