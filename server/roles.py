from enum import IntEnum


class Role(IntEnum):
    ARBITRE = 3
    MODERATOR = 5
    ADMIN = 10
    MAPCREW = 11
    LUATEAM = 12
    FUNCORP = 13
    FASHION_SQUAD = 15


def parse_role(name: str) -> Role:
    return Role[name.upper().replace('-', '_')]
