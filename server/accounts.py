"""Registered accounts in SQLite: credentials, stats, progression and the saved inventory."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple

from inventory import STARTING_CHEESE, STARTING_FRAISE

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'accounts.db')
PBKDF2_ROUNDS = 200_000
LISTS = ('friends', 'ignores')
ADDED_COLUMNS = {'cheese': 0, 'firsts': 0, 'shop_cheese': STARTING_CHEESE, 'shop_fraise': STARTING_FRAISE,
                 'shop_items': "'{}'", 'xp': 0, 'title': 0, 'skills': "'{}'", 'gender': 0,
                 'roles': "'[]'", 'playtime': 0, 'last_seen': 0}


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


@dataclass
class ContactInfo:
    id: int
    name: str
    gender: int
    last_seen: int


def stretch(client_hash: str, salt: bytes) -> bytes:
    """The client sends a salted SHA-256 (PasswordHasher), which is password-equivalent: never store it as is."""
    return hashlib.pbkdf2_hmac('sha256', client_hash.encode(), salt, PBKDF2_ROUNDS)


class Accounts:
    def __init__(self, path: str = DEFAULT_PATH):
        self.path = path
        with self._connect() as conn:
            self._migrate(conn)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        conn.execute('CREATE TABLE IF NOT EXISTS accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
                     ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB, created INTEGER)')
        columns = {row[1] for row in conn.execute('PRAGMA table_info(accounts)')}
        if 'created' not in columns:
            conn.execute('ALTER TABLE accounts ADD COLUMN created INTEGER')
            conn.execute("UPDATE accounts SET created = strftime('%s', 'now')")
        for column in ADDED_COLUMNS.keys() - columns:
            conn.execute(f'ALTER TABLE accounts ADD COLUMN {column} NOT NULL DEFAULT {ADDED_COLUMNS[column]}')
        conn.execute('CREATE TABLE IF NOT EXISTS sanctions (id INTEGER PRIMARY KEY, name TEXT COLLATE NOCASE,'
                     ' kind TEXT, until INTEGER, reason TEXT, author TEXT, created INTEGER, revoked INTEGER DEFAULT 0)')
        sanction_columns = {row[1] for row in conn.execute('PRAGMA table_info(sanctions)')}
        for column, kind in (('revoked_by', "TEXT NOT NULL DEFAULT ''"), ('revoked_at', 'INTEGER'),
                             ('offline', 'INTEGER NOT NULL DEFAULT 0')):
            if column not in sanction_columns:
                conn.execute(f'ALTER TABLE sanctions ADD COLUMN {column} {kind}')
        for table in LISTS:
            conn.execute(f'CREATE TABLE IF NOT EXISTS {table} (owner TEXT COLLATE NOCASE, name TEXT COLLATE NOCASE,'
                         ' PRIMARY KEY (owner, name))')

    def create(self, name: str, email: str, client_hash: str) -> None:
        salt = os.urandom(16)
        with self._connect() as conn:
            if conn.execute('SELECT 1 FROM accounts WHERE name = ?', (name,)).fetchone():
                raise NameTaken(name)
            if email and conn.execute('SELECT 1 FROM accounts WHERE email = ?', (email,)).fetchone():
                raise EmailTaken(email)
            # explicit: older databases keep the previous starting balances as column defaults
            conn.execute('INSERT INTO accounts (name, email, salt, password, created, shop_cheese, shop_fraise)'
                         ' VALUES (?, ?, ?, ?, ?, ?, ?)', (name, email or None, salt, stretch(client_hash, salt),
                                                          int(time.time()), STARTING_CHEESE, STARTING_FRAISE))

    def authenticate(self, login: str, client_hash: str) -> Optional[str]:
        """Account name when `login` (name or email) and the password match."""
        with self._connect() as conn:
            row = conn.execute('SELECT name, salt, password FROM accounts WHERE name = ? OR email = ?',
                               (login, login)).fetchone()
        if row and hmac.compare_digest(stretch(client_hash, row[1]), row[2]):
            return row[0]
        return None

    def get(self, name: str) -> Optional[Account]:
        with self._connect() as conn:
            row = conn.execute('SELECT name, created, cheese, firsts, xp, title, shop_cheese, shop_fraise, shop_items,'
                               ' skills, gender, roles, playtime FROM accounts WHERE name = ?', (name,)).fetchone()
        if not row:
            return None
        skills = {int(skill): level for skill, level in json.loads(row[9]).items()}
        return Account(*row[:8], items=json.loads(row[8]), skills=skills, gender=row[10], roles=json.loads(row[11]),
                       playtime=row[12])

    def add_stats(self, name: str, cheese: int, firsts: int, xp: int) -> Tuple[int, int, int]:
        """Adds to the totals and returns the new (cheese, firsts, xp)."""
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET cheese = cheese + ?, firsts = firsts + ?, xp = xp + ? WHERE name = ?',
                         (cheese, firsts, xp, name))
            return conn.execute('SELECT cheese, firsts, xp FROM accounts WHERE name = ?', (name,)).fetchone()

    def save_inventory(self, name: str, cheese: int, strawberries: int, items: dict) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET shop_cheese = ?, shop_fraise = ?, shop_items = ? WHERE name = ?',
                         (cheese, strawberries, json.dumps(items), name))

    def add_shop_currency(self, name: str, cheese: bool, amount: int) -> int:
        column = 'shop_cheese' if cheese else 'shop_fraise'
        with self._connect() as conn:
            conn.execute(f'UPDATE accounts SET {column} = MAX(0, {column} + ?) WHERE name = ?', (amount, name))
            return conn.execute(f'SELECT {column} FROM accounts WHERE name = ?', (name,)).fetchone()[0]

    def save_skills(self, name: str, skills: Dict[int, int]) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET skills = ? WHERE name = ?', (json.dumps(skills), name))

    def set_title(self, name: str, title: int) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET title = ? WHERE name = ?', (title, name))

    def set_gender(self, name: str, gender: int) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET gender = ? WHERE name = ?', (gender, name))

    def set_roles(self, name: str, roles: List[int]) -> bool:
        with self._connect() as conn:
            return conn.execute('UPDATE accounts SET roles = ? WHERE name = ?',
                                (json.dumps(sorted(set(roles))), name)).rowcount == 1

    def add_sanction(self, name: str, kind: str, hours: Optional[int], reason: str, author: str,
                     offline: bool = False) -> None:
        now = int(time.time())
        with self._connect() as conn:
            self._revoke(conn, name, kind, author, now)
            conn.execute('INSERT INTO sanctions (name, kind, until, reason, author, created, offline)'
                         ' VALUES (?, ?, ?, ?, ?, ?, ?)',
                         (name, kind, None if hours is None else now + hours * 3600, reason, author, now, offline))

    @staticmethod
    def _revoke(conn: sqlite3.Connection, name: str, kind: str, author: str, now: int) -> bool:
        return conn.execute('UPDATE sanctions SET revoked = 1, revoked_by = ?, revoked_at = ? WHERE name = ?'
                            ' AND kind = ? AND revoked = 0 AND (until IS NULL OR until > ?)',
                            (author, now, name, kind, now)).rowcount > 0

    def active_sanction(self, name: str, kind: str) -> Optional[Sanction]:
        with self._connect() as conn:
            row = conn.execute('SELECT kind, until, reason, author, created, revoked, revoked_by, revoked_at, offline FROM sanctions WHERE name = ?'
                               ' AND kind = ? AND revoked = 0 AND (until IS NULL OR until > ?) ORDER BY id DESC',
                               (name, kind, int(time.time()))).fetchone()
        return Sanction(*row) if row else None

    def revoke_sanction(self, name: str, kind: str, author: str = '') -> bool:
        with self._connect() as conn:
            return self._revoke(conn, name, kind, author, int(time.time()))

    def sanctions(self, name: str) -> List[Sanction]:
        with self._connect() as conn:
            rows = conn.execute('SELECT kind, until, reason, author, created, revoked, revoked_by, revoked_at, offline FROM sanctions WHERE name = ?'
                                ' ORDER BY id DESC', (name,)).fetchall()
        return [Sanction(*row) for row in rows]

    def contacts(self, table: str, owner: str) -> List[str]:
        with self._connect() as conn:
            return [row[0] for row in conn.execute(f'SELECT accounts.name FROM {table} JOIN accounts'
                                                   f' ON accounts.name = {table}.name WHERE owner = ?'
                                                   f' ORDER BY accounts.name', (owner,))]

    def has_contact(self, table: str, owner: str, name: str) -> bool:
        with self._connect() as conn:
            return conn.execute(f'SELECT 1 FROM {table} WHERE owner = ? AND name = ?', (owner, name)).fetchone() is not None

    def add_contact(self, table: str, owner: str, name: str) -> None:
        with self._connect() as conn:
            conn.execute(f'INSERT OR IGNORE INTO {table} (owner, name) VALUES (?, ?)', (owner, name))

    def remove_contact(self, table: str, owner: str, name: str) -> bool:
        with self._connect() as conn:
            return conn.execute(f'DELETE FROM {table} WHERE owner = ? AND name = ?', (owner, name)).rowcount > 0

    def followers(self, name: str) -> List[str]:
        with self._connect() as conn:
            return [row[0] for row in conn.execute('SELECT owner FROM friends WHERE name = ?', (name,))]

    def contact_info(self, name: str) -> Optional[ContactInfo]:
        with self._connect() as conn:
            row = conn.execute('SELECT rowid, name, gender, last_seen FROM accounts WHERE name = ?', (name,)).fetchone()
        return ContactInfo(*row) if row else None

    def set_last_seen(self, name: str, timestamp: int) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET last_seen = ? WHERE name = ?', (timestamp, name))

    def add_playtime(self, name: str, seconds: int) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE accounts SET playtime = playtime + ? WHERE name = ?', (seconds, name))
