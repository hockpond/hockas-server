#!/usr/bin/env python3
"""Download the released consumables (wiki pages Inventory and Chest) into server/data/consumables.json.

Usage: python tools/fetch_consumables.py
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'server', 'data', 'consumables.json')
API = 'https://transformice.fandom.com/api.php'
SECTIONS = {
    'Coins': ('coin', 10),
    'Chests': ('chest', 20),
    'Throwables': ('throwable', 30),
    'Fireworks': ('firework', 30),
    'Wallpapers': ('wallpaper', 40),
    'Paintbrushes': ('paintbrush', 40),
    'Tag': ('tag', 40),
    'Selfie': ('selfie', 40),
    'Letters': ('letter', 40),
    'Costumes': ('costume', 50),
    'Pets': ('pet', 50),
    'Miscellaneous': ('misc', 100),
}
UNTRADABLE_NAME = re.compile(r'untradable', re.I)
SHOP_CATEGORIES = {
    'head': 0,
    'eyes': 1,
    'ears': 2,
    'mouth': 3,
    'neck': 4,
    'hair': 5,
    'tail': 6,
    'contacts': 7,
    'hands': 8,
    'tattoo': 11,
    'fur': 22,
}
EXTRAS = {
    'costume': ('fur', r'Shop-fur(\d+)', int),
    'pet': ('pet', r'Familier (\d+)', int),
    'paintbrush': ('color', r'ColorPalette\|#([0-9A-Fa-f]{6})', lambda v: int(v, 16)),
    'wallpaper': ('wallpaper', r'/wallpaper/(\w+)\.jpg', str),
}
DEFAULT_MAX = 80


def wikitext(page: str) -> str:
    query = urllib.parse.urlencode(
        {'action': 'parse', 'page': page, 'prop': 'wikitext', 'format': 'json', 'formatversion': 2}
    )
    request = urllib.request.Request(f'{API}?{query}', headers={'User-Agent': 'tfm-server/fetch_consumables'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['parse']['wikitext']


def plain(cell: str) -> str:
    cell = re.sub(r'<ref[^>]*>.*?</ref>|<ref[^>]*/>', '', cell)
    cell = re.sub(r'\[\[(?:[^|\]]*\|)?([^\]]*)\]\]', r'\1', cell)
    cell = re.sub(r"'{2,}|\{\{[^}]*\}\}|<[^>]+>", '', cell)
    return cell.strip()


def rows(table: str):
    for row in re.split(r'\n\|-[^\n]*', table)[1:]:
        lines = (line[1:] for line in row.split('\n') if line.startswith('|'))
        cells = [cell for cell in lines if not cell.startswith('}')]
        yield [re.sub(r'^[^|\[]*=[^|\[]*\|', '', cell).strip() for cell in cells]


def table_headers(table: str) -> list:
    header_block = table.split('\n|-')[0]
    return [plain(header.split('|')[-1]) for header in re.findall(r'^!(.*)$', header_block, re.M)]


def parse_item(cells: list, headers: list, kind: str, category: int) -> dict:
    texts = [plain(cell) for cell in cells if 'File:' not in cell]
    name = texts[1] if len(texts) > 1 else ''
    numbers = [text.replace(',', '') for text in texts[2:] if text.replace(',', '').isdigit()]
    if 'Tradable' in headers:
        tradable = '{{yes}}' in cells[headers.index('Tradable')].lower()
    else:
        tradable = kind != 'chest' and not UNTRADABLE_NAME.search(name)
    item = {
        'id': int(cells[0]),
        'name': name,
        'kind': kind,
        'category': category,
        'max': int(numbers[0]) if numbers else DEFAULT_MAX,
        'tradable': tradable,
        'data': {},
    }
    if kind in EXTRAS:
        key, pattern, convert = EXTRAS[kind]
        found = re.search(pattern, ' '.join(cells))
        if found:
            item['data'][key] = convert(found.group(1))
    return item


def parse(text: str) -> list:
    items, section = [], None
    for chunk in re.split(r'\n(?==+[^=\n]+=+\s*\n)', text):
        heading = re.match(r'=+([^=\n]+)=+', chunk)
        if heading:
            section = heading.group(1).strip()
        if section not in SECTIONS or '{|' not in chunk:
            continue
        kind, category = SECTIONS[section]
        table_start = chunk.index('{|')
        table = chunk[table_start : chunk.index('|}', table_start)]
        headers = table_headers(table)
        for cells in rows(table):
            if cells and cells[0].strip().isdigit():
                items.append(parse_item(cells, headers, kind, category))
    return sorted({item['id']: item for item in items}.values(), key=lambda item: item['id'])


def chest_rewards(text: str) -> dict:
    rewards = {}
    for row in re.split(r'\n\|-(?= id=)', text)[1:]:
        chest = re.match(r' id="(\d+)"', row)
        if not chest:
            continue
        clothing = [
            [SHOP_CATEGORIES[category], int(index)]
            for category, index in re.findall(r'\{\{Shop clickpic\|(\w+)\|(\d+)', row)
            if category in SHOP_CATEGORIES
        ]
        titles = [int(title) for title in re.findall(r'\{\{MouseTitle\|[^|}]*\|(\d+)', row)]
        badges = [int(badge) for badge in re.findall(r'\{\{Badge clickpic\|(\d+)', row)]
        rewards[int(chest.group(1))] = {'titles': titles, 'badges': badges, 'clothing': clothing}
    return rewards


def main() -> None:
    items = parse(wikitext('Inventory'))
    rewards = chest_rewards(wikitext('Chest'))
    for item in items:
        if item['id'] in rewards:
            item['data']['rewards'] = rewards[item['id']]
    with open(OUT, 'w', encoding='utf-8', newline='\n') as file:
        json.dump(
            {'source': 'https://transformice.fandom.com/wiki/Inventory + /wiki/Chest', 'items': items}, file, indent=1
        )
        file.write('\n')
    print(f'{len(items)} consumables -> {OUT}')


if __name__ == '__main__':
    main()
