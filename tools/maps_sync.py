"""Copy maps between server databases without touching accounts.

    python tools/maps_sync.py export maps.json.gz [--db server/accounts.db]
    python tools/maps_sync.py import maps.json.gz [--db server/accounts.db]

Import only adds and updates maps (XML, author, category): maps missing from the file stay. The server loads maps at start, so restart it after an import.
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


def export_maps(db_path: str, out_path: str) -> int:
    with closing(connect(db_path)) as conn:
        rows = conn.execute('SELECT code, xml, author, category FROM maps ORDER BY code').fetchall()
    maps = [{'code': code, 'xml': xml, 'author': author, 'category': category} for code, xml, author, category in rows]
    with gzip.open(out_path, 'wt', encoding='utf-8', compresslevel=9) as f:
        json.dump({'format': FORMAT, 'maps': maps}, f, separators=(',', ':'))
    return len(maps)


def read_maps(path: str) -> List[CustomMap]:
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        data = json.load(f)
    if not isinstance(data, dict) or data.get('format') != FORMAT or not isinstance(data.get('maps'), list):
        raise ValueError(f'{path} is not a maps_sync export (format {FORMAT})')
    maps = []
    for m in data['maps']:
        if not (isinstance(m, dict) and type(m.get('code')) is int and type(m.get('category')) is int
                and isinstance(m.get('xml'), str) and m['xml'] and isinstance(m.get('author'), str)):
            raise ValueError(f'bad map entry in {path}: {str(m)[:80]}')
        maps.append(CustomMap(m['code'], m['xml'], m['author'], m['category']))
    return maps


def import_maps(db_path: str, in_path: str) -> dict:
    maps = read_maps(in_path)
    with closing(connect(db_path)) as conn:
        before = {code: (xml, author, category)
                  for code, xml, author, category in conn.execute('SELECT code, xml, author, category FROM maps')}
    updated = sum(1 for m in maps if m.code in before and before[m.code] != (m.xml, m.author, m.category))
    new = save_maps(db_path, maps, keep_author=False)
    return {'in_file': len(maps), 'new': len(new), 'updated': updated, 'total': len(before) + len(new)}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('action', choices=('export', 'import'))
    parser.add_argument('file', help='.json.gz export')
    parser.add_argument('--db', default=DEFAULT_PATH, help='server database (default: the server\'s accounts.db)')
    args = parser.parse_args(argv)
    if args.action == 'export':
        print(f'exported {export_maps(args.db, args.file)} maps to {args.file}')
    else:
        r = import_maps(args.db, args.file)
        print(f"imported {r['in_file']} maps: {r['new']} new, {r['updated']} updated, {r['total']} in the database")


if __name__ == '__main__':
    main()
