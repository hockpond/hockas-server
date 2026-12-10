"""Registered accounts in SQLite: credentials, stats, progression and the saved inventory."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from server import PACKAGE_DIR
from server.accounts.nicknames import base_name, random_tag, tagged
from server.db import transaction
from server.progression.rules import STAT_COLUMNS
from server.shop.inventory import STARTING_CHEESE, STARTING_CONSUMABLES, STARTING_FRAISE

DEFAULT_PATH = os.path.join(PACKAGE_DIR, 'accounts.db')
# OWASP 2023 for PBKDF2-HMAC-SHA256; older hashes are upgraded at their next login
PBKDF2_ROUNDS = 600_000
LEGACY_PBKDF2_ROUNDS = 200_000
LISTS = ('friends', 'ignores')
ADDED_COLUMNS = {
    'cheese': 0,
    'firsts': 0,
    'shop_cheese': STARTING_CHEESE,
    'shop_fraise': STARTING_FRAISE,
    'shop_items': "'{}'",
    'xp': 0,
    'title': 0,
    'skills': "'{}'",
    'gender': 0,
    'roles': "'[]'",
    'playtime': 0,
    'last_seen': 0,
    'tag': 0,
    'pbkdf2_rounds': LEGACY_PBKDF2_ROUNDS,
    'soulmate': "''",
    'consumables': '\'{"0": 10}\'',
    'quickbar': "'[]'",
    'timed': "'{}'",
    'rewards': "'{}'",
    **{column: 0 for column in STAT_COLUMNS},
}
SANCTION_COLUMNS = 'kind, until, reason, author, created, revoked, revoked_by, revoked_at, offline'
SECONDS_PER_HOUR = 3600


class NameTaken(Exception):
    pass


class EmailTaken(Exception):
    pass


@dataclass(frozen=True)
class Sanction:
    kind: str
    until: Optional[int]
    reason: str
    author: str
    created: int
    revoked: bool
    revoked_by: str = ''
    revoked_at: Optional[int] = None
    offline: bool = False

    def seconds_left(self) -> Optional[int]:
        return None if self.until is None else max(0, self.until - int(time.time()))


@dataclass(frozen=True)
class Account:
    name: str
    created: int
    cheese: int
    firsts: int
    xp: int
    title: int
    shop_cheese: int
    shop_fraise: int
    items: dict
    skills: Dict[int, int]
    gender: int
    roles: List[int]
    playtime: int
    tag: int = 0
    stats: Dict[str, int] = field(default_factory=dict)
    consumables: Dict[int, int] = field(default_factory=dict)
    quickbar: List[int] = field(default_factory=list)
    timed: dict = field(default_factory=dict)
    rewards: dict = field(default_factory=dict)

    @property
    def full_name(self) -> str:
        return tagged(self.name, self.roles, self.tag)


@dataclass
class ContactInfo:
    id: int
    name: str
    gender: int
    last_seen: int


def stretch(client_hash: str, salt: bytes, rounds: Optional[int] = None) -> bytes:
    """The client sends a salted SHA-256 (PasswordHasher), which is password-equivalent: never store it as is."""
    return hashlib.pbkdf2_hmac('sha256', client_hash.encode(), salt, rounds or PBKDF2_ROUNDS)


class Accounts:
    def __init__(self, path: str = DEFAULT_PATH):
        self.path = path
        with transaction(self.path) as conn:
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        conn.execute(
            'CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
            ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB, created INTEGER)'
        )
        columns = {row[1] for row in conn.execute('PRAGMA table_info(accounts)')}
        if 'created' not in columns:
            conn.execute('ALTER TABLE accounts ADD COLUMN created INTEGER')
            conn.execute("UPDATE accounts SET created = strftime('%s', 'now')")
        for column in ADDED_COLUMNS.keys() - columns:
            conn.execute(f'ALTER TABLE accounts ADD COLUMN {column} NOT NULL DEFAULT {ADDED_COLUMNS[column]}')
        conn.execute(
            'CREATE TABLE IF NOT EXISTS sanctions (id INTEGER PRIMARY KEY, name TEXT COLLATE NOCASE,'
            ' kind TEXT, until INTEGER, reason TEXT, author TEXT, created INTEGER, revoked INTEGER DEFAULT 0)'
        )
        sanction_columns = {row[1] for row in conn.execute('PRAGMA table_info(sanctions)')}
        for column, definition in (
            ('revoked_by', "TEXT NOT NULL DEFAULT ''"),
            ('revoked_at', 'INTEGER'),
            ('offline', 'INTEGER NOT NULL DEFAULT 0'),
        ):
            if column not in sanction_columns:
                conn.execute(f'ALTER TABLE sanctions ADD COLUMN {column} {definition}')
        for (name,) in conn.execute('SELECT name FROM accounts WHERE tag = 0').fetchall():
            conn.execute('UPDATE accounts SET tag = ? WHERE name = ?', (random_tag(), name))
        for table in LISTS:
            conn.execute(
                f'CREATE TABLE IF NOT EXISTS {table} (owner TEXT COLLATE NOCASE, name TEXT COLLATE NOCASE,'
                ' PRIMARY KEY (owner, name))'
            )

    def create(self, name: str, email: str, client_hash: str) -> None:
        name = base_name(name)
        salt = os.urandom(16)
        with transaction(self.path) as conn:
            if conn.execute('SELECT 1 FROM accounts WHERE name = ?', (name,)).fetchone():
                raise NameTaken(name)
            if email and conn.execute('SELECT 1 FROM accounts WHERE email = ?', (email,)).fetchone():
                raise EmailTaken(email)
            # explicit: older databases keep the previous starting balances as column defaults
            conn.execute(
                'INSERT INTO accounts (name, email, salt, password, created, shop_cheese, shop_fraise, tag,'
                ' pbkdf2_rounds, consumables) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (
                    name,
                    email or None,
                    salt,
                    stretch(client_hash, salt),
                    int(time.time()),
                    STARTING_CHEESE,
                    STARTING_FRAISE,
                    random_tag(),
                    PBKDF2_ROUNDS,
                    json.dumps(STARTING_CONSUMABLES),
                ),
            )

    def authenticate(self, login: str, client_hash: str) -> Optional[str]:
        """Account name when `login` (name or email) and the password match."""
        login = base_name(login)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT name, salt, password, pbkdf2_rounds FROM accounts WHERE name = ? OR email = ?', (login, login)
            ).fetchone()
        if not row:
            stretch(client_hash, b'\0' * 16)  # same cost as a real check, so timing doesn't reveal unknown names
            return None
        name, salt, stored, rounds = row
        if not hmac.compare_digest(stretch(client_hash, salt, rounds), stored):
            return None
        if rounds < PBKDF2_ROUNDS:
            with transaction(self.path) as conn:
                conn.execute(
                    'UPDATE accounts SET password = ?, pbkdf2_rounds = ? WHERE name = ?',
                    (stretch(client_hash, salt), PBKDF2_ROUNDS, name),
                )
        return name

    def get(self, name: str) -> Optional[Account]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT name, created, cheese, firsts, xp, title, shop_cheese, shop_fraise, shop_items,'
                ' skills, gender, roles, playtime, tag, consumables, quickbar, timed, rewards, '
                + ', '.join(STAT_COLUMNS)
                + ' FROM accounts WHERE name = ?',
                (name,),
            ).fetchone()
        if not row:
            return None
        (
            name,
            created,
            cheese,
            firsts,
            xp,
            title,
            shop_cheese,
            shop_fraise,
            items,
            skills,
            gender,
            roles,
            playtime,
            tag,
            consumables,
            quickbar,
            timed,
            rewards,
            *stats,
        ) = row
        return Account(
            name,
            created,
            cheese,
            firsts,
            xp,
            title,
            shop_cheese,
            shop_fraise,
            items=json.loads(items),
            skills={int(skill_id): level for skill_id, level in json.loads(skills).items()},
            gender=gender,
            roles=json.loads(roles),
            playtime=playtime,
            tag=tag,
            consumables={int(item_id): count for item_id, count in json.loads(consumables).items()},
            quickbar=json.loads(quickbar),
            timed=json.loads(timed),
            rewards=json.loads(rewards),
            stats=dict(zip(STAT_COLUMNS, stats)),
        )

    def add_stats(self, name: str, cheese: int, firsts: int, xp: int) -> Tuple[int, int, int]:
        """Adds to the totals and returns the new (cheese, firsts, xp)."""
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE accounts SET cheese = cheese + ?, firsts = firsts + ?, xp = xp + ? WHERE name = ?',
                (cheese, firsts, xp, name),
            )
            return conn.execute('SELECT cheese, firsts, xp FROM accounts WHERE name = ?', (name,)).fetchone()

    def add_mode_stats(self, name: str, deltas: Dict[str, int]) -> Dict[str, int]:
        name = base_name(name)
        unknown = deltas.keys() - set(STAT_COLUMNS)
        if unknown:
            raise ValueError(f'unknown stats {sorted(unknown)}')
        with transaction(self.path) as conn:
            if deltas:
                conn.execute(
                    'UPDATE accounts SET '
                    + ', '.join(f'{column} = {column} + ?' for column in deltas)
                    + ' WHERE name = ?',
                    (*deltas.values(), name),
                )
            row = conn.execute(
                'SELECT ' + ', '.join(STAT_COLUMNS) + ' FROM accounts WHERE name = ?', (name,)
            ).fetchone()
        return dict(zip(STAT_COLUMNS, row)) if row else {}

    def save_inventory(self, name: str, cheese: int, strawberries: int, items: dict) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE accounts SET shop_cheese = ?, shop_fraise = ?, shop_items = ? WHERE name = ?',
                (cheese, strawberries, json.dumps(items), name),
            )

    def add_shop_currency(self, name: str, cheese: bool, amount: int) -> int:
        name = base_name(name)
        column = 'shop_cheese' if cheese else 'shop_fraise'
        with transaction(self.path) as conn:
            conn.execute(f'UPDATE accounts SET {column} = MAX(0, {column} + ?) WHERE name = ?', (amount, name))
            return conn.execute(f'SELECT {column} FROM accounts WHERE name = ?', (name,)).fetchone()[0]

    def save_skills(self, name: str, skills: Dict[int, int]) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET skills = ? WHERE name = ?', (json.dumps(skills), name))

    def save_consumables(self, name: str, consumables: Dict[int, int], quickbar: List[int]) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE accounts SET consumables = ?, quickbar = ? WHERE name = ?',
                (
                    json.dumps({str(item_id): count for item_id, count in sorted(consumables.items())}),
                    json.dumps(quickbar),
                    name,
                ),
            )

    def save_timed(self, name: str, timed: dict) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET timed = ? WHERE name = ?', (json.dumps(timed), name))

    def add_reward(self, name: str, kind: str, value: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute('SELECT rewards FROM accounts WHERE name = ?', (name,)).fetchone()
            if row:
                rewards = json.loads(row[0])
                rewards[kind] = sorted(set(rewards.get(kind, [])) | {value})
                conn.execute('UPDATE accounts SET rewards = ? WHERE name = ?', (json.dumps(rewards), name))

    def set_title(self, name: str, title: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET title = ? WHERE name = ?', (title, name))

    def set_gender(self, name: str, gender: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET gender = ? WHERE name = ?', (gender, name))

    def set_roles(self, name: str, roles: List[int]) -> bool:
        name = base_name(name)
        with transaction(self.path) as conn:
            return (
                conn.execute(
                    'UPDATE accounts SET roles = ? WHERE name = ?', (json.dumps(sorted(set(roles))), name)
                ).rowcount
                == 1
            )

    def add_sanction(
        self, name: str, kind: str, hours: Optional[int], reason: str, author: str, offline: bool = False
    ) -> None:
        name = base_name(name)
        now = int(time.time())
        with transaction(self.path) as conn:
            self._revoke(conn, name, kind, author, now)
            conn.execute(
                'INSERT INTO sanctions (name, kind, until, reason, author, created, offline)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                (name, kind, None if hours is None else now + hours * SECONDS_PER_HOUR, reason, author, now, offline),
            )

    @staticmethod
    def _revoke(conn: sqlite3.Connection, name: str, kind: str, author: str, now: int) -> bool:
        return (
            conn.execute(
                'UPDATE sanctions SET revoked = 1, revoked_by = ?, revoked_at = ? WHERE name = ?'
                ' AND kind = ? AND revoked = 0 AND (until IS NULL OR until > ?)',
                (author, now, name, kind, now),
            ).rowcount
            > 0
        )

    def active_sanction(self, name: str, kind: str) -> Optional[Sanction]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                f'SELECT {SANCTION_COLUMNS} FROM sanctions WHERE name = ?'
                ' AND kind = ? AND revoked = 0 AND (until IS NULL OR until > ?) ORDER BY id DESC',
                (name, kind, int(time.time())),
            ).fetchone()
        return Sanction(*row) if row else None

    def revoke_sanction(self, name: str, kind: str, author: str = '') -> bool:
        name = base_name(name)
        with transaction(self.path) as conn:
            return self._revoke(conn, name, kind, author, int(time.time()))

    def sanctions(self, name: str) -> List[Sanction]:
        name = base_name(name)
        with transaction(self.path) as conn:
            rows = conn.execute(
                f'SELECT {SANCTION_COLUMNS} FROM sanctions WHERE name = ? ORDER BY id DESC', (name,)
            ).fetchall()
        return [Sanction(*row) for row in rows]

    def contacts(self, table: str, owner: str) -> List[str]:
        owner = base_name(owner)
        with transaction(self.path) as conn:
            return [
                tagged(name, json.loads(roles), tag)
                for name, roles, tag in conn.execute(
                    f'SELECT accounts.name, roles, tag FROM {table} JOIN accounts'
                    f' ON accounts.name = {table}.name WHERE owner = ? ORDER BY accounts.name',
                    (owner,),
                )
            ]

    def has_contact(self, table: str, owner: str, name: str) -> bool:
        owner = base_name(owner)
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(f'SELECT 1 FROM {table} WHERE owner = ? AND name = ?', (owner, name)).fetchone()
        return row is not None

    def add_contact(self, table: str, owner: str, name: str) -> None:
        owner = base_name(owner)
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute(f'INSERT OR IGNORE INTO {table} (owner, name) VALUES (?, ?)', (owner, name))

    def remove_contact(self, table: str, owner: str, name: str) -> bool:
        owner = base_name(owner)
        name = base_name(name)
        with transaction(self.path) as conn:
            return conn.execute(f'DELETE FROM {table} WHERE owner = ? AND name = ?', (owner, name)).rowcount > 0

    def followers(self, name: str) -> List[str]:
        name = base_name(name)
        with transaction(self.path) as conn:
            return [row[0] for row in conn.execute('SELECT owner FROM friends WHERE name = ?', (name,))]

    def contact_info(self, name: str) -> Optional[ContactInfo]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT rowid, name, gender, last_seen, roles, tag FROM accounts WHERE name = ?', (name,)
            ).fetchone()
        if not row:
            return None
        account_id, account_name, gender, last_seen, roles, tag = row
        return ContactInfo(account_id, tagged(account_name, json.loads(roles), tag), gender, last_seen)

    def soulmate(self, name: str) -> Optional[str]:
        name = base_name(name)
        with transaction(self.path) as conn:
            row = conn.execute(
                'SELECT partner.name, partner.roles, partner.tag FROM accounts JOIN accounts AS partner'
                ' ON partner.name = accounts.soulmate WHERE accounts.name = ?',
                (name,),
            ).fetchone()
        if not row:
            return None
        partner_name, partner_roles, partner_tag = row
        return tagged(partner_name, json.loads(partner_roles), partner_tag)

    def marry(self, name: str, partner: str) -> bool:
        name, partner = base_name(name), base_name(partner)
        if name.lower() == partner.lower():
            return False
        with transaction(self.path) as conn:
            rows = conn.execute(
                "SELECT name FROM accounts WHERE name IN (?, ?) AND soulmate = ''", (name, partner)
            ).fetchall()
            if len(rows) != 2:
                return False
            stored_names = {stored.lower(): stored for (stored,) in rows}
            conn.execute('UPDATE accounts SET soulmate = ? WHERE name = ?', (stored_names[partner.lower()], name))
            conn.execute('UPDATE accounts SET soulmate = ? WHERE name = ?', (stored_names[name.lower()], partner))
        return True

    def divorce(self, name: str) -> Optional[str]:
        partner = self.soulmate(name)
        with transaction(self.path) as conn:
            conn.execute(
                "UPDATE accounts SET soulmate = '' WHERE name IN (?, ?)", (base_name(name), base_name(partner or name))
            )
        return partner

    def set_last_seen(self, name: str, timestamp: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET last_seen = ? WHERE name = ?', (timestamp, name))

    def add_playtime(self, name: str, seconds: int) -> None:
        name = base_name(name)
        with transaction(self.path) as conn:
            conn.execute('UPDATE accounts SET playtime = playtime + ? WHERE name = ?', (seconds, name))
