#!/usr/bin/env python3
"""Generate or list single-use /code gift codes: python3 tools/gen_codes.py [count] [--reward japan_expo] [--list]

Codes go in the server database (--db); they work at once, no restart needed. In game, admins can use /gencode.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.accounts.store import DEFAULT_PATH  # noqa: E402
from server.shop.catalog import CODE_REWARDS  # noqa: E402
from server.shop.gift_codes import MAX_PER_BATCH, GiftCodes, show  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description='Generate or list /code gift codes.')
    parser.add_argument('count', nargs='?', type=int, default=1, help=f'codes to generate (1-{MAX_PER_BATCH})')
    parser.add_argument('--reward', default='japan_expo', choices=sorted(CODE_REWARDS))
    parser.add_argument('--list', action='store_true', help='list unused codes instead of generating')
    parser.add_argument('--db', default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    gift_codes = GiftCodes(args.db)
    if args.list:
        for code in gift_codes.unused(args.reward):
            print(show(code.code))
        return
    if not 0 < args.count <= MAX_PER_BATCH:
        parser.error(f'count must be 1 to {MAX_PER_BATCH}')
    for code in gift_codes.generate(args.reward, args.count, 'tools/gen_codes.py'):
        print(show(code))


if __name__ == '__main__':
    main()
