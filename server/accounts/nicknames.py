"""Name#0000 tags: a random one per account, a fixed one per staff role (wiki: Rules)."""

from __future__ import annotations

import random
import re
from typing import Iterable

from server.accounts.roles import Role

TAG = re.compile(r'#\d{4}$')
STAFF_TAGS = ((Role.ADMIN, 1), (Role.MODERATOR, 10), (Role.ARBITRE, 15), (Role.MAPCREW, 20))
RESERVED_TAGS = {tag for _, tag in STAFF_TAGS} | {0}


def base_name(name: str) -> str:
    return TAG.sub('', name)


def name_key(name: str) -> str:
    return base_name(name).lower()


def random_tag() -> int:
    return random.choice([tag for tag in range(1, 10000) if tag not in RESERVED_TAGS])


def tagged(name: str, roles: Iterable[int], tag: int) -> str:
    role_set = set(roles)
    shown_tag = next((staff_tag for role, staff_tag in STAFF_TAGS if role in role_set), tag)
    return f'{name}#{shown_tag:04d}'
