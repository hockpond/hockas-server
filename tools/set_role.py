#!/usr/bin/env python3
"""Give or remove staff roles: python3 tools/set_role.py <account> [role ...]  (no roles = remove all).

Roles: arbitre, moderator, admin, mapcrew, luateam, funcorp, fashion_squad. The player must log in again.
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.accounts.roles import Role, parse_role  # noqa: E402
from server.accounts.store import DEFAULT_PATH, Accounts  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description='Give or remove staff roles.')
    parser.add_argument('account')
    parser.add_argument('roles', nargs='*', help=', '.join(role.name.lower() for role in Role))
    parser.add_argument('--db', default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    try:
        roles = [parse_role(name) for name in args.roles]
    except KeyError as error:
        parser.error(f'unknown role {error}')
    accounts = Accounts(args.db)
    if not accounts.set_roles(args.account, [int(role) for role in roles]):
        parser.error(f'no account {args.account}')
    print(f'{args.account}: {", ".join(role.name.lower() for role in roles) or "no roles"}')


if __name__ == '__main__':
    main()
