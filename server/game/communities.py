"""Languages offered on the login screen flag and the community (logical server) each one puts the player in."""

from __future__ import annotations

import re
from typing import Dict, NamedTuple, Optional, Tuple


class Language(NamedTuple):
    code: str
    community: str
    label: str
    flag: str
    right_to_left: bool = False


LANGUAGES = (
    Language('en', 'en', 'English', 'GB'),
    Language('fr', 'fr', 'Français', 'FR'),
    Language('br', 'br', 'Português (Brasil)', 'BR'),
    Language('pt', 'pt', 'Português', 'PT'),
    Language('es', 'es', 'Español', 'ES'),
    Language('de', 'de', 'Deutsch', 'DE'),
    Language('it', 'it', 'Italiano', 'IT'),
    Language('nl', 'nl', 'Nederlands', 'NL'),
    Language('pl', 'pl', 'Polski', 'PL'),
    Language('ru', 'ru', 'Русский', 'RU'),
    Language('tr', 'tr', 'Türkçe', 'TR'),
    Language('hu', 'hu', 'Magyar', 'HU'),
    Language('ro', 'ro', 'Română', 'RO'),
    Language('id', 'id', 'Bahasa Indonesia', 'ID'),
    Language('tl', 'ph', 'Filipino', 'PH'),
    Language('lt', 'lt', 'Lietuvių', 'LT'),
    Language('lv', 'lv', 'Latviešu', 'LV'),
    Language('et', 'ee', 'Eesti', 'EE'),
    Language('fi', 'fi', 'Suomi', 'FI'),
    Language('no', 'vk', 'Norsk', 'NO'),
    Language('cs', 'sk', 'Čeština', 'CZ'),
    Language('sk', 'sk', 'Slovenčina', 'SK'),
    Language('hr', 'hr', 'Hrvatski', 'HR'),
    Language('bg', 'bg', 'Български', 'BG'),
    Language('ar', 'ar', 'العربية', 'SA', right_to_left=True),
    Language('he', 'he', 'עברית', 'IL', right_to_left=True),
    Language('ja', 'jp', '日本語', 'JP'),
    Language('cn', 'cn', '中文', 'CN'),
)
DEFAULT = LANGUAGES[0]
BY_CODE: Dict[str, Language] = {language.code: language for language in LANGUAGES}
BY_COMMUNITY: Dict[str, Language] = {language.community: language for language in reversed(LANGUAGES)}
ALIASES = {
    'pt-br': 'br',
    'zh-cn': 'cn',
    'zh': 'cn',
    'jp': 'ja',
    'ph': 'tl',
    'ee': 'et',
    'nb': 'no',
    'nn': 'no',
    'vk': 'no',
}
COMMUNITY_ROOM = re.compile(r'([a-z]{2})-(.+)', re.I)


def find(code: str) -> Optional[Language]:
    code = code.strip().lower()
    return BY_CODE.get(ALIASES.get(code, code)) or BY_CODE.get(code.split('-')[0])


def flag(community: str) -> str:
    return BY_COMMUNITY.get(community, DEFAULT).flag


# rooms are per community (`br-1`); `*` rooms are shared by all, and a typed `xx-` prefix picks another one
def room_key(name: str, community: str) -> str:
    if name.startswith('*'):
        return name
    typed_community, short_name = split_room(name)
    return f'{typed_community or community}-{short_name}'


def split_room(key: str) -> Tuple[Optional[str], str]:
    if key.startswith('*'):
        return None, key
    match = COMMUNITY_ROOM.fullmatch(key)
    if not match or match[1].lower() not in BY_COMMUNITY:
        return None, key
    return match[1].lower(), match[2]
