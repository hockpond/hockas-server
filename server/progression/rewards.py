"""Stat-driven rewards: level bar, titles (with stars), mode stats and their badges."""
from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Iterable

from server.net.opcodes import Outgoing
from server.net.protocol import Packet, legacy_packet
from server.progression.rules import MODE_STATS, level_progress, unlocked_titles

if TYPE_CHECKING:
    from server.accounts.store import Account
    from server.game.player import Player


def send_level(player: Player, gained: int = 0) -> None:
    """The client counts levels from 0 (LevelUpPopup shows level + 1) and animates `gained` onto the bar."""
    level, xp, needed = level_progress(player.xp)
    player.send(Packet(Outgoing.LEVEL).short(level - 1).int(max(0, xp - gained)).int(needed))
    if gained:
        player.send(Packet(Outgoing.XP_GAIN).int(gained))


def announce_titles(player: Player, before: Dict[int, int], after: Dict[int, int]) -> None:
    for title, stars in after.items():
        if before.get(title) != stars:
            packet = legacy_packet(Outgoing.LEGACY_TITLE_UNLOCKED, player.id, title, stars, player.gender)
            player.room.broadcast(packet) if player.room else player.send(packet)


def announce_badge(player: Player, badge: int) -> None:
    packet = Packet(Outgoing.BADGE_UNLOCKED).int(player.id).short(badge)
    player.room.broadcast(packet) if player.room else player.send(packet)


def gain_xp(player: Player, xp: int) -> None:
    if not player.is_guest:
        player.xp = player.world.accounts.add_stats(player.name, 0, 0, xp)[2]
        send_level(player, xp)


def record_stats(player: Player, **deltas: int) -> None:
    deltas = {column: amount for column, amount in deltas.items() if amount}
    if player.is_guest or not deltas:
        return
    after = player.world.accounts.add_mode_stats(player.name, deltas)
    before = {column: value - deltas.get(column, 0) for column, value in after.items()}
    for stat in MODE_STATS:
        if before[stat.column] < stat.goal <= after[stat.column]:
            announce_badge(player, stat.badge)
    if 'bootcamp' in deltas:
        announce_titles(player, unlocked_titles(0, 0, bootcamp=before['bootcamp']),
                        unlocked_titles(0, 0, bootcamp=after['bootcamp']))


def account_titles(account: Account, roles: Iterable[int]) -> Dict[int, int]:
    titles = unlocked_titles(account.cheese, account.firsts, roles, account.stats.get('bootcamp', 0))
    return {**{title: 1 for title in account.rewards.get('titles', [])}, **titles}


def add_first(player: Player) -> None:
    if not player.is_guest:
        cheese, firsts, player.xp = player.world.accounts.add_stats(player.name, 0, 1, 0)
        announce_titles(player, unlocked_titles(cheese, firsts - 1), unlocked_titles(cheese, firsts))
