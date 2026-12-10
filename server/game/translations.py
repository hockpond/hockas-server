"""The game's own texts, from the language files in tfm-assets (the client's $Key translations)."""

from __future__ import annotations

import functools
import os
import re
import zlib
from typing import Dict

from server import PACKAGE_DIR

ASSETS_DIR = os.environ.get('TFM_ASSETS', os.path.join(PACKAGE_DIR, '..', '..', 'tfm-assets', 'assets'))
LANGUAGES_DIR = os.path.join(ASSETS_DIR, 'www.transformice.com', 'langues')
DEFAULT_LANGUAGE = 'en'
GENDER_VARIANT = re.compile(r'\(([^()|]*)\|([^()|]*)\)')


@functools.lru_cache(maxsize=None)
def table(language: str) -> Dict[str, str]:
    path = os.path.join(LANGUAGES_DIR, f'tfm-{language}.gz')
    if not os.path.isfile(path):
        return {}
    with open(path, 'rb') as language_file:
        entries = zlib.decompress(language_file.read()).decode('utf-8', errors='replace').split('\n-\n')
    return dict(entry.split('=', 1) for entry in entries if '=' in entry)


def translate(language: str, key: str, *args: object, female: bool = False) -> str:
    text = table(language.lower()).get(key) or table(DEFAULT_LANGUAGE).get(key) or key
    text = GENDER_VARIANT.sub(r'\2' if female else r'\1', text)
    for number, arg in enumerate(args, 1):
        text = text.replace(f'%{number}', str(arg))
    return text
