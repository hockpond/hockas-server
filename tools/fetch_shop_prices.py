#!/usr/bin/env python3
"""Download the official shop prices from https://transformice.fandom.com/wiki/Shop into server/data/shop_prices.json.

Wiki rows: {{SR|<code>|<id>|<name>|<cheese>|<fraises>|...}}; "-" = not sold for that currency; t=c = collector
(sold); any other t=... = not sold.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'server', 'data', 'shop_prices.json')
API = 'https://transformice.fandom.com/api.php'
PAGES = [
    'Shop/Fur',
    'Shop/Head',
    'Shop/Ears',
    'Shop/Eyes',
    'Shop/Mouth',
    'Shop/Neck',
    'Shop/Tail',
    'Shop/Hair style',
    'Shop/Contact lenses',
    'Shop/Tattoo',
    'Shop/Hands',
    'Shop/Shaman',
]
CLOTHING_CODES = {'he': 0, 'ey': 1, 'ea': 2, 'm': 3, 'n': 4, 'hs': 5, 'ta': 6, 'co': 7, 'ha': 8, 'tt': 11, 'f': 22}
MIN_SOLD_ARGS = 5
SHAMAN_CODES = {'sb': 1, 'lb': 2, 'sp': 3, 'lp': 4, 'bl': 6, 'tr': 7, 'a': 10, 'ca': 17, 'bn': 28}


def wikitext(page: str) -> str:
    query = urllib.parse.urlencode(
        {'action': 'parse', 'page': page, 'prop': 'wikitext', 'format': 'json', 'formatversion': 2, 'redirects': 1}
    )
    request = urllib.request.Request(f'{API}?{query}', headers={'User-Agent': 'tfm-server/fetch_shop_prices'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['parse']['wikitext']


ROW_TEMPLATE = '{{SR|'


def template_end(text: str, start: int) -> int:
    depth, end = 0, start
    while end < len(text):
        if text.startswith('{{', end):
            depth, end = depth + 1, end + 2
        elif text.startswith('}}', end):
            depth, end = depth - 1, end + 2
            if depth == 0:
                break
        else:
            end += 1
    return end


def row_templates(text: str):
    start = text.find(ROW_TEMPLATE)
    while start >= 0:
        end = template_end(text, start)
        yield text[start + len(ROW_TEMPLATE) : end - 2]
        start = text.find(ROW_TEMPLATE, end)


def split_top_level(body: str) -> list:
    args, current, depth = [], '', 0
    i = 0
    while i < len(body):
        pair = body[i : i + 2]
        if pair in ('{{', '[['):
            depth, current, i = depth + 1, current + pair, i + 2
        elif pair in ('}}', ']]'):
            depth, current, i = depth - 1, current + pair, i + 2
        elif body[i] == '|' and depth == 0:
            args.append(current)
            current, i = '', i + 1
        else:
            current, i = current + body[i], i + 1
    args.append(current)
    return args


def split_args(body: str):
    positional, named = [], {}
    for arg in split_top_level(body):
        arg = re.sub(r'<ref[^>]*/>|<ref[^>]*>.*?</ref>|<!--.*?-->', '', arg, flags=re.S).strip()
        match = re.fullmatch(r'([a-z]+)=(.*)', arg, flags=re.S)
        if match:
            named[match[1]] = match[2].strip()
        else:
            positional.append(arg)
    return positional, named


def price(value: str) -> int:
    value = value.replace(',', '').strip()
    return int(value) if value.isdigit() else 0


def parse_row(body: str):
    positional, named = split_args(body)
    if len(positional) < 2 or not positional[1].isdigit():
        return None
    code, item = positional[0], int(positional[1])
    sold = 'a' not in named and named.get('t', '') in ('', 'c') and len(positional) >= MIN_SOLD_ARGS
    prices = [price(positional[3]), price(positional[4])] if sold else None
    if prices == [0, 0]:
        prices = None
    return code, item, prices


def shaman_item_id(base: int, skin: int) -> int:
    return base * 10000 + skin + 10000 if skin > 99 else base * 100 + skin


def collect(texts):
    clothing, shaman = {}, {}
    for text in texts:
        for body in row_templates(text):
            row = parse_row(body)
            if row is None:
                continue
            code, item, prices = row
            if code in CLOTHING_CODES:
                clothing[f'{CLOTHING_CODES[code]}_{item}'] = prices
            elif code in SHAMAN_CODES:
                shaman[str(shaman_item_id(SHAMAN_CODES[code], item))] = prices
    return clothing, shaman


def main():
    clothing, shaman = collect(wikitext(page) for page in PAGES)
    data = {
        'source': 'https://transformice.fandom.com/wiki/Shop',
        'fetched': datetime.date.today().isoformat(),
        'note': '[cheese, fraises]; 0 = not sold for that currency; null = not sold in the shop',
        'clothing': clothing,
        'shaman': shaman,
    }
    with open(OUT, 'w') as file:
        json.dump(data, file, indent=0, sort_keys=True)
    sold_clothing = sum(prices is not None for prices in clothing.values())
    sold_shaman = sum(prices is not None for prices in shaman.values())
    print(
        f'{len(clothing)} clothing/fur items ({sold_clothing} sold), {len(shaman)} shaman skins ({sold_shaman} sold)'
        f' -> {OUT}'
    )


if __name__ == '__main__':
    main()
