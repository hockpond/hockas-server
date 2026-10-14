"""The game's own texts, from the language files in tfm-assets (the client's $Key translations)."""
import functools
import os
import re
import zlib
from typing import Dict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LANGUAGES = os.path.join(os.environ.get('TFM_ASSETS', os.path.join(ROOT, '..', 'tfm-assets', 'assets')),
                         'www.transformice.com', 'langues')
DEFAULT_LANGUAGE = 'en'
GENDER_VARIANT = re.compile(r'\(([^()|]*)\|([^()|]*)\)')


@functools.lru_cache(maxsize=None)
def table(language: str) -> Dict[str, str]:
    path = os.path.join(LANGUAGES, f'tfm-{language}.gz')
    if not os.path.isfile(path):
        return {}
    with open(path, 'rb') as f:
        entries = zlib.decompress(f.read()).decode('utf-8', errors='replace').split('\n-\n')
    return dict(entry.partition('=')[::2] for entry in entries if '=' in entry)


def translate(language: str, key: str, *args: object, female: bool = False) -> str:
    text = table(language.lower()).get(key) or table(DEFAULT_LANGUAGE).get(key) or key
    text = GENDER_VARIANT.sub(r'\2' if female else r'\1', text)
    for number, arg in enumerate(args, 1):
        text = text.replace(f'%{number}', str(arg))
    return text
