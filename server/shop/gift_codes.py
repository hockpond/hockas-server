"""Single-use gift codes typed in /code, each worth one reward pack (catalog.CODE_REWARDS)."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import List, Optional

from server.db import transaction
from server.shop.catalog import CODE_REWARDS

ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
GROUPS, GROUP_LENGTH = 3, 4
MAX_PER_BATCH = 100
SELECT_CODES = 'SELECT code, reward, created, author, redeemed_by, redeemed_at FROM gift_codes'


def normalize(text: str) -> str:
    return ''.join(char for char in text.upper() if char.isalnum())


def show(code: str) -> str:
    return '-'.join(code[start : start + GROUP_LENGTH] for start in range(0, len(code), GROUP_LENGTH))


def new_code() -> str:
    return ''.join(secrets.choice(ALPHABET) for _ in range(GROUPS * GROUP_LENGTH))


@dataclass(frozen=True)
class GiftCode:
    code: str
    reward: str
    created: int
    author: str
    redeemed_by: Optional[str]
    redeemed_at: Optional[int]


class GiftCodes:
    def __init__(self, path: str):
        self.path = path
        with transaction(self.path) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS gift_codes (code TEXT PRIMARY KEY, reward TEXT, created INTEGER,'
                ' author TEXT, redeemed_by TEXT, redeemed_at INTEGER)'
            )

    def generate(self, reward: str, count: int, author: str) -> List[str]:
        if reward not in CODE_REWARDS:
            raise ValueError(f'unknown reward {reward}')
        if not 0 < count <= MAX_PER_BATCH:
            raise ValueError(f'count must be 1 to {MAX_PER_BATCH}')
        codes = []
        with transaction(self.path) as conn:
            while len(codes) < count:
                code = new_code()
                inserted = conn.execute(
                    'INSERT OR IGNORE INTO gift_codes (code, reward, created, author) VALUES (?, ?, ?, ?)',
                    (code, reward, int(time.time()), author),
                ).rowcount
                if inserted:
                    codes.append(code)
        return codes

    def get(self, code: str) -> Optional[GiftCode]:
        with transaction(self.path) as conn:
            row = conn.execute(SELECT_CODES + ' WHERE code = ?', (normalize(code),)).fetchone()
        return GiftCode(*row) if row else None

    def redeem(self, code: str, name: str) -> bool:
        with transaction(self.path) as conn:
            return (
                conn.execute(
                    'UPDATE gift_codes SET redeemed_by = ?, redeemed_at = ? WHERE code = ? AND redeemed_by IS NULL',
                    (name, int(time.time()), normalize(code)),
                ).rowcount
                == 1
            )

    def unused(self, reward: Optional[str] = None) -> List[GiftCode]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                SELECT_CODES + ' WHERE redeemed_by IS NULL AND (? IS NULL OR reward = ?) ORDER BY created, code',
                (reward, reward),
            ).fetchall()
        return [GiftCode(*row) for row in rows]
