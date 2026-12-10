"""Tribes in the accounts database: ranks with their rights, members and the history log."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import List, NamedTuple, Optional, Tuple

from server.accounts.nicknames import base_name, tagged
from server.db import transaction


class Right(IntEnum):
    """Bit index of each rank right; the chief right implies every other one."""

    CHIEF = 1
    GREETING = 2
    EDIT_RANKS = 3
    ASSIGN_RANKS = 4
    INVITE = 5
    KICK = 6
    MUSIC = 7
    HOUSE_MAP = 8
    LOAD_MAP = 9
    FORUM = 10


class History(IntEnum):
    """Kinds of tribe history entries (client: the history window)."""

    CREATED = 1
    JOINED = 2
    KICKED = 3
    LEFT = 4
    RANK_CHANGED = 5
    GREETING_CHANGED = 6
    DISSOLVED = 7
    HOUSE_CHANGED = 8


def rights_mask(*granted: Right) -> int:
    return sum(1 << right for right in set(granted))


ALL_RIGHTS = rights_mask(*Right)
# a new tribe's ranks, lowest first (client language keys), with the rights the long-running open servers give
# them (paranormalactivity22/TFM-Source); New member (1.110) has none and can't get any
DEFAULT_RANKS = (
    ('${trad#tribu.nouv}', 0),
    ('${trad#TG_0}', 0),  # Stooge
    ('${trad#TG_1}', 0),  # Cooker
    ('${trad#TG_2}', 0),  # Soldier
    ('${trad#TG_3}', 0),  # Treasurer
    ('${trad#TG_4}', rights_mask(Right.INVITE)),  # Recruiter
    ('${trad#TG_5}', rights_mask(Right.INVITE, Right.MUSIC)),  # Hunteress
    ('${trad#TG_6}', rights_mask(Right.INVITE, Right.MUSIC, Right.HOUSE_MAP)),  # Initiated
    (
        '${trad#TG_7}',  # Shaman Apprentice
        rights_mask(Right.GREETING, Right.INVITE, Right.MUSIC, Right.HOUSE_MAP, Right.LOAD_MAP),
    ),
    ('${trad#TG_8}', ALL_RIGHTS & ~rights_mask(Right.CHIEF)),  # Tribe's Shaman
    ('${trad#TG_9}', ALL_RIGHTS),  # Spiritual Chief
)


class TribeNameTaken(Exception):
    pass


@dataclass(frozen=True)
class Rank:
    id: int
    position: int
    name: str
    rights: int

    def has(self, right: int) -> bool:
        return bool(self.rights & rights_mask(Right.CHIEF, right))

    @property
    def is_chief(self) -> bool:
        return self.has(Right.CHIEF)


@dataclass(frozen=True)
class Tribe:
    id: int
    name: str
    greeting: str
    house_map: int
    ranks: Tuple[Rank, ...]

    def rank(self, rank_id: int) -> Rank:
        return next(rank for rank in self.ranks if rank.id == rank_id)

    @property
    def top(self) -> int:
        return len(self.ranks) - 1


class Membership(NamedTuple):
    tribe: Tribe
    rank: Rank


@dataclass(frozen=True)
class Member:
    account_id: int
    name: str
    gender: int
    last_seen: int
    rank_id: int


@dataclass(frozen=True)
class HistoryEntry:
    time: int
    kind: int
    payload: str


class Tribes:
    def __init__(self, path: str):
        self.path = path
        with transaction(self.path) as conn:
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribes (id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE,'
                " greeting TEXT NOT NULL DEFAULT '', house_map INTEGER NOT NULL DEFAULT 0, created INTEGER)"
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribe_ranks (id INTEGER PRIMARY KEY, tribe INTEGER,'
                ' position INTEGER, name TEXT, rights INTEGER NOT NULL DEFAULT 0)'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribe_members (name TEXT PRIMARY KEY COLLATE NOCASE,'
                ' tribe INTEGER, rank INTEGER, joined INTEGER)'
            )
            conn.execute(
                'CREATE TABLE IF NOT EXISTS tribe_history (id INTEGER PRIMARY KEY, tribe INTEGER,'
                ' time INTEGER, kind INTEGER, payload TEXT)'
            )

    @staticmethod
    def _load(conn: sqlite3.Connection, tribe_id: int) -> Optional[Tribe]:
        row = conn.execute('SELECT id, name, greeting, house_map FROM tribes WHERE id = ?', (tribe_id,)).fetchone()
        if not row:
            return None
        ranks = conn.execute(
            'SELECT id, position, name, rights FROM tribe_ranks WHERE tribe = ? ORDER BY position', (tribe_id,)
        ).fetchall()
        return Tribe(*row, ranks=tuple(Rank(*rank) for rank in ranks))

    def get(self, tribe_id: int) -> Optional[Tribe]:
        with transaction(self.path) as conn:
            return self._load(conn, tribe_id)

    def find(self, name: str) -> Optional[Tribe]:
        with transaction(self.path) as conn:
            row = conn.execute('SELECT id FROM tribes WHERE name = ?', (name,)).fetchone()
            return self._load(conn, row[0]) if row else None

    def membership(self, name: str) -> Optional[Membership]:
        with transaction(self.path) as conn:
            row = conn.execute('SELECT tribe, rank FROM tribe_members WHERE name = ?', (base_name(name),)).fetchone()
            tribe = self._load(conn, row[0]) if row else None
        return Membership(tribe, tribe.rank(row[1])) if tribe else None

    def members(self, tribe_id: int) -> List[Member]:
        with transaction(self.path) as conn:
            rows = conn.execute(
                'SELECT accounts.rowid, accounts.name, roles, tag, gender, last_seen, rank'
                ' FROM tribe_members JOIN accounts ON accounts.name = tribe_members.name'
                ' WHERE tribe = ? ORDER BY accounts.name',
                (tribe_id,),
            ).fetchall()
        return [Member(row[0], tagged(row[1], json.loads(row[2]), row[3]), row[4], row[5], row[6]) for row in rows]

    def member_count(self, tribe_id: int) -> int:
        with transaction(self.path) as conn:
            return conn.execute('SELECT COUNT(*) FROM tribe_members WHERE tribe = ?', (tribe_id,)).fetchone()[0]

    def create(self, name: str, chief: str) -> Tribe:
        now = int(time.time())
        with transaction(self.path) as conn:
            try:
                tribe_id = conn.execute('INSERT INTO tribes (name, created) VALUES (?, ?)', (name, now)).lastrowid
            except sqlite3.IntegrityError:
                raise TribeNameTaken(name) from None
            conn.executemany(
                'INSERT INTO tribe_ranks (tribe, position, name, rights) VALUES (?, ?, ?, ?)',
                [(tribe_id, position, rank, rights) for position, (rank, rights) in enumerate(DEFAULT_RANKS)],
            )
            top = len(DEFAULT_RANKS) - 1
            conn.execute(
                'INSERT INTO tribe_members (name, tribe, rank, joined) SELECT ?, ?, id, ? FROM tribe_ranks'
                ' WHERE tribe = ? AND position = ?',
                (base_name(chief), tribe_id, now, tribe_id, top),
            )
            tribe = self._load(conn, tribe_id)
        assert tribe
        return tribe

    def add_member(self, tribe: Tribe, name: str) -> None:
        with transaction(self.path) as conn:
            conn.execute(
                'INSERT INTO tribe_members (name, tribe, rank, joined) VALUES (?, ?, ?, ?)',
                (base_name(name), tribe.id, tribe.ranks[0].id, int(time.time())),
            )

    def remove_member(self, name: str) -> None:
        with transaction(self.path) as conn:
            conn.execute('DELETE FROM tribe_members WHERE name = ?', (base_name(name),))

    def set_rank(self, name: str, rank: Rank) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_members SET rank = ? WHERE name = ?', (rank.id, base_name(name)))

    def set_greeting(self, tribe: Tribe, greeting: str) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribes SET greeting = ? WHERE id = ?', (greeting, tribe.id))

    def set_house_map(self, tribe: Tribe, code: int) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribes SET house_map = ? WHERE id = ?', (code, tribe.id))

    def add_rank(self, tribe: Tribe, name: str) -> None:
        """New ranks go right above the new members."""
        with transaction(self.path) as conn:
            conn.execute(
                'UPDATE tribe_ranks SET position = position + 1 WHERE tribe = ? AND position >= 1', (tribe.id,)
            )
            conn.execute('INSERT INTO tribe_ranks (tribe, position, name) VALUES (?, 1, ?)', (tribe.id, name))

    def delete_rank(self, tribe: Tribe, rank: Rank) -> List[str]:
        """Members of the deleted rank go down to the rank below; returns their names."""
        below = tribe.ranks[rank.position - 1]
        with transaction(self.path) as conn:
            demoted = [row[0] for row in conn.execute('SELECT name FROM tribe_members WHERE rank = ?', (rank.id,))]
            conn.execute('UPDATE tribe_members SET rank = ? WHERE rank = ?', (below.id, rank.id))
            conn.execute('DELETE FROM tribe_ranks WHERE id = ?', (rank.id,))
            conn.execute(
                'UPDATE tribe_ranks SET position = position - 1 WHERE tribe = ? AND position > ?',
                (tribe.id, rank.position),
            )
        return demoted

    def rename_rank(self, rank: Rank, name: str) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_ranks SET name = ? WHERE id = ?', (name, rank.id))

    def set_rights(self, rank: Rank, rights: int) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_ranks SET rights = ? WHERE id = ?', (rights, rank.id))

    def swap_ranks(self, first: Rank, second: Rank) -> None:
        with transaction(self.path) as conn:
            conn.execute('UPDATE tribe_ranks SET position = ? WHERE id = ?', (second.position, first.id))
            conn.execute('UPDATE tribe_ranks SET position = ? WHERE id = ?', (first.position, second.id))

    def dissolve(self, tribe: Tribe) -> None:
        with transaction(self.path) as conn:
            for table in ('tribe_members', 'tribe_ranks', 'tribe_history'):
                conn.execute(f'DELETE FROM {table} WHERE tribe = ?', (tribe.id,))
            conn.execute('DELETE FROM tribes WHERE id = ?', (tribe.id,))

    def log(self, tribe: Tribe, kind: int, **payload: object) -> None:
        text = json.dumps(
            {key: str(value) for key, value in payload.items()}, separators=(',', ':'), ensure_ascii=False
        )
        with transaction(self.path) as conn:
            conn.execute(
                'INSERT INTO tribe_history (tribe, time, kind, payload) VALUES (?, ?, ?, ?)',
                (tribe.id, int(time.time()), kind, text),
            )

    def history(self, tribe: Tribe, start: int, count: int) -> Tuple[List[HistoryEntry], int]:
        """Newest first."""
        with transaction(self.path) as conn:
            total = conn.execute('SELECT COUNT(*) FROM tribe_history WHERE tribe = ?', (tribe.id,)).fetchone()[0]
            rows = conn.execute(
                'SELECT time, kind, payload FROM tribe_history WHERE tribe = ? ORDER BY id DESC LIMIT ? OFFSET ?',
                (tribe.id, max(0, count), max(0, start)),
            ).fetchall()
        return [HistoryEntry(*row) for row in rows], total
