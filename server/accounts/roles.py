from __future__ import annotations

from enum import IntEnum
from typing import Collection


class Role(IntEnum):
    ARBITRE = 3
    MODERATOR = 5
    ADMIN = 10
    MAPCREW = 11
    LUATEAM = 12
    FUNCORP = 13
    FASHION_SQUAD = 15


PROFILE_COLOR_ORDER = (Role.ADMIN, Role.MODERATOR, Role.MAPCREW, Role.FUNCORP)


def profile_role(roles: Collection[int]) -> int:
    return next((role for role in PROFILE_COLOR_ORDER if role in roles), 0)


def parse_role(name: str) -> Role:
    return Role[name.upper().replace('-', '_')]
