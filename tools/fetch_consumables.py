#!/usr/bin/env python3
"""Download the released consumables (wiki pages Inventory and Chest) into server/data/consumables.json.

Usage: python tools/fetch_consumables.py
"""
import json
import os
import re
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'server', 'data', 'consumables.json')
API = 'https://transformice.fandom.com/api.php'
SECTIONS = {'Coins': ('coin', 10), 'Chests': ('chest', 20), 'Throwables': ('throwable', 30),
            'Fireworks': ('firework', 30), 'Wallpapers': ('wallpaper', 40), 'Paintbrushes': ('paintbrush', 40),
            'Tag': ('tag', 40), 'Selfie': ('selfie', 40), 'Letters': ('letter', 40), 'Costumes': ('costume', 50),
            'Pets': ('pet', 50), 'Miscellaneous': ('misc', 100)}
UNTRADABLE_NAME = re.compile(r'untradable', re.I)
SHOP_CATEGORIES = {'head': 0, 'eyes': 1, 'ears': 2, 'mouth': 3, 'neck': 4, 'hair': 5, 'tail': 6, 'contacts': 7,
                   'hands': 8, 'tattoo': 11, 'fur': 22}
EXTRAS = {'costume': ('fur', r'Shop-fur(\d+)', int), 'pet': ('pet', r'Familier (\d+)', int),
          'paintbrush': ('color', r'ColorPalette\|#([0-9A-Fa-f]{6})', lambda v: int(v, 16)),
          'wallpaper': ('wallpaper', r'/wallpaper/(\w+)\.jpg', str)}


def wikitext(page: str) -> str:
    query = urllib.parse.urlencode({'action': 'parse', 'page': page, 'prop': 'wikitext', 'format': 'json',
                                    'formatversion': 2})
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
        cells = [c for c in (line[1:] for line in row.split('\n') if line.startswith('|')) if not c.startswith('}')]
        yield [re.sub(r'^[^|\[]*=[^|\[]*\|', '', c).strip() for c in cells]


def parse(text: str) -> list:
    items, section = [], None
    for chunk in re.split(r'\n(?==+[^=\n]+=+\s*\n)', text):
        heading = re.match(r'=+([^=\n]+)=+', chunk)
        if heading:
            section = heading.group(1).strip()
        if section not in SECTIONS or '{|' not in chunk:
            continue
        kind, category = SECTIONS[section]
        table = chunk[chunk.index('{|'):chunk.index('|}', chunk.index('{|'))]
        headers = [plain(h.split('|')[-1]) for h in re.findall(r'^!(.*)$', table.split('\n|-')[0], re.M)]
        for cells in rows(table):
            if not cells or not cells[0].strip().isdigit():
                continue
            texts = [plain(c) for c in cells if 'File:' not in c]
            name = texts[1] if len(texts) > 1 else ''
            numbers = [t.replace(',', '') for t in texts[2:] if t.replace(',', '').isdigit()]
            tradable = kind not in ('chest',) and not UNTRADABLE_NAME.search(name)
            if 'Tradable' in headers:
                tradable = '{{yes}}' in cells[headers.index('Tradable')].lower()
            item = {'id': int(cells[0]), 'name': name, 'kind': kind, 'category': category,
                    'max': int(numbers[0]) if numbers else 80, 'tradable': tradable, 'data': {}}
            if kind in EXTRAS:
                key, pattern, convert = EXTRAS[kind]
                found = re.search(pattern, ' '.join(cells))
                if found:
                    item['data'][key] = convert(found.group(1))
            items.append(item)
    return sorted({item['id']: item for item in items}.values(), key=lambda item: item['id'])


def chest_rewards(text: str) -> dict:
    rewards = {}
    for row in re.split(r'\n\|-(?= id=)', text)[1:]:
        chest = re.match(r' id="(\d+)"', row)
        if not chest:
            continue
        clothing = [[SHOP_CATEGORIES[c], int(i)] for c, i in re.findall(r'\{\{Shop clickpic\|(\w+)\|(\d+)', row)
                    if c in SHOP_CATEGORIES]
        rewards[int(chest.group(1))] = {'titles': [int(i) for i in re.findall(r'\{\{MouseTitle\|[^|}]*\|(\d+)', row)],
                                        'badges': [int(i) for i in re.findall(r'\{\{Badge clickpic\|(\d+)', row)],
                                        'clothing': clothing}
    return rewards


def main() -> None:
    items = parse(wikitext('Inventory'))
    rewards = chest_rewards(wikitext('Chest'))
    for item in items:
        if item['id'] in rewards:
            item['data']['rewards'] = rewards[item['id']]
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'source': 'https://transformice.fandom.com/wiki/Inventory + /wiki/Chest', 'items': items}, f, indent=1)
        f.write('\n')
    print(f'{len(items)} consumables -> {OUT}')


if __name__ == '__main__':
    main()
