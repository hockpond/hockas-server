#!/usr/bin/env python3
"""Download the official shop prices from the Transformice wiki into server/shop_prices.json.

The real server sends prices with the shop; no client file has them. The fan wiki
(https://transformice.fandom.com/wiki/Shop) keeps one table per category, one {{SR|...}} row per item
(Template:Shop item row): `{{SR|<code>|<id>|<name>|<cheese>|<fraises>|...}}`, where "-" means "not sold
for that currency", `t=c` marks a collector item (still sold) and any other `t=...` an item that is not sold
(event reward, code, ...). build_shop_catalog.py then applies the result.

  python3 tools/fetch_shop_prices.py      (the only tool here that goes online)
"""
import datetime
import json
import os
import re
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'server', 'shop_prices.json')
API = 'https://transformice.fandom.com/api.php'
PAGES = ['Shop/Fur', 'Shop/Head', 'Shop/Ears', 'Shop/Eyes', 'Shop/Mouth', 'Shop/Neck', 'Shop/Tail', 'Shop/Hair style',
         'Shop/Contact lenses', 'Shop/Tattoo', 'Shop/Hands', 'Shop/Shaman']
CLOTHING_CODES = {'he': 0, 'ey': 1, 'ea': 2, 'm': 3, 'n': 4, 'hs': 5, 'ta': 6, 'co': 7, 'ha': 8, 'tt': 11, 'f': 22}
SHAMAN_CODES = {'sb': 1, 'lb': 2, 'sp': 3, 'lp': 4, 'bl': 6, 'tr': 7, 'a': 10, 'ca': 17, 'bn': 28}


def wikitext(page: str) -> str:
    query = urllib.parse.urlencode({'action': 'parse', 'page': page, 'prop': 'wikitext', 'format': 'json',
                                    'formatversion': 2, 'redirects': 1})
    request = urllib.request.Request(f'{API}?{query}', headers={'User-Agent': 'tfm-server/fetch_shop_prices'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)['parse']['wikitext']


def row_templates(text: str):
    """Body of every top-level {{SR|...}} call, nested templates included."""
    start = 0
    while (start := text.find('{{SR|', start)) >= 0:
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
        yield text[start + len('{{SR|'):end - 2]
        start = end


def split_args(body: str):
    """Positional and named template arguments, splitting on `|` outside nested {{ }} and [[ ]]."""
    args, current, depth = [], '', 0
    i = 0
    while i < len(body):
        pair = body[i:i + 2]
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
    positional, named = [], {}
    for arg in args:
        arg = re.sub(r'<ref[^>]*/>|<ref[^>]*>.*?</ref>|<!--.*?-->', '', arg, flags=re.S).strip()
        match = re.fullmatch(r'([a-z]+)=(.*)', arg, flags=re.S)
        if match:
            named[match[1]] = match[2].strip()
        else:
            positional.append(arg)
    return positional, named


def price(value: str) -> int:
    """'1,500' -> 1500; '-' (not sold for this currency) -> 0, which the client also reads as unavailable."""
    value = value.replace(',', '').strip()
    return int(value) if value.isdigit() else 0


def parse_row(body: str):
    """(code, item id, [cheese, fraises] or None when the item is not sold), or None for a non-item row."""
    positional, named = split_args(body)
    if len(positional) < 2 or not positional[1].isdigit():
        return None
    code, item = positional[0], int(positional[1])
    sold = 'a' not in named and named.get('t', '') in ('', 'c') and len(positional) >= 5
    prices = [price(positional[3]), price(positional[4])] if sold else None
    if prices == [0, 0]:
        prices = None
    return code, item, prices


def shaman_item_id(base: int, skin: int) -> int:
    """Same as catalog.shaman_item_id (client: ShamanObjectSkins.composeObjectCode)."""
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
    data = {'source': 'https://transformice.fandom.com/wiki/Shop', 'fetched': datetime.date.today().isoformat(),
            'note': '[cheese, fraises]; 0 = not sold for that currency; null = not sold in the shop',
            'clothing': clothing, 'shaman': shaman}
    with open(OUT, 'w') as f:
        json.dump(data, f, indent=0, sort_keys=True)
    sold = sum(p is not None for p in clothing.values()), sum(p is not None for p in shaman.values())
    print(f'{len(clothing)} clothing/fur items ({sold[0]} sold), {len(shaman)} shaman skins ({sold[1]} sold) -> {OUT}')


if __name__ == '__main__':
    main()
