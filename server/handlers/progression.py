"""Experience, level, shaman skills, titles, mode stats and badges, and the profile window."""
from __future__ import annotations

from typing import TYPE_CHECKING, Dict

import progress
from achievements import account_titles, announce_titles, send_level
from dispatch import handles
from opcodes import Incoming, Outgoing
from protocol import Packet, PacketReader, legacy_packet
from roles import profile_role

if TYPE_CHECKING:
    from player import Player

CHEESE_PER_HOLE = 1


def send_skills(player: Player, open_tree: bool) -> None:
    p = Packet(Outgoing.SKILLS).byte(len(player.skills))
    for skill_id, level in player.skills.items():
        p.byte(skill_id).byte(level)
    player.send(p.bool(open_tree))


def reward_cheese(player: Player, first: bool) -> None:
    """Account stats, XP and any title the new totals unlock, for a cheese brought to the hole."""
    cheese, firsts, player.xp = player.world.accounts.add_stats(player.name, CHEESE_PER_HOLE, int(first),
                                                             progress.XP_PER_CHEESE)
    announce_titles(player, progress.unlocked_titles(cheese - CHEESE_PER_HOLE, firsts - int(first)),
                    progress.unlocked_titles(cheese, firsts))
    send_level(player, progress.XP_PER_CHEESE)


def choose_title(player: Player, title: int) -> None:
    account = player.world.accounts.get(player.name)
    assert account is not None
    titles = account_titles(account, player.roles)
    if title in titles:
        player.title, player.title_stars = title, titles[title]
        player.world.accounts.set_title(player.name, title)
        player.send(Packet(Outgoing.TITLE_CHANGED).byte(player.gender).short(title))


def send_profile(player: Player, name: str) -> None:
    """Profile of a registered account, online or not (client: InPlayerProfile)."""
    account = player.world.accounts.get(name)
    if not account:
        return
    online = player.world.find_player(account.name)
    titles = account_titles(account, online.roles if online else account.roles)
    look = online.inventory.look_string() if online else account.items.get('look', '1;0')
    badges = online.inventory.badges(player.world.catalog.fur_badges) if online else account.items.get('badges', [])
    banner = online.inventory.banner if online else account.items.get('banner', 0)
    gender = online.gender if online else account.gender
    role = profile_role(online.roles if online else account.roles)
    shown_title = account.title if account.title in titles else progress.STARTING_TITLE
    soulmate = online.soulmate if online else player.world.accounts.soulmate(account.name) or ''
    found = player.world.tribes.membership(account.name)
    p = Packet(Outgoing.PROFILE).utf(account.full_name).int(0).int(account.created).byte(role).byte(gender)
    p.utf(found[0].name if found else '')
    p.utf(soulmate)
    bootcamp = account.stats.get('bootcamp', 0)
    for stat in (0, 0, account.firsts, account.cheese, 0, bootcamp, 0, 0, 0, 0):  # ProfileWindow.showPlayerProfile order
        p.int(stat)
    p.short(shown_title).short(len(titles))
    for title, stars in titles.items():
        p.short(title).byte(stars)
    p.utf(look).short(progress.level_of(account.xp))
    badges = sorted(set(badges) | set(progress.stat_badges(account.stats)) | set(account.rewards.get('badges', [])))
    p.short(len(badges) * 2)
    for badge in badges:
        p.short(badge).short(1)
    p.byte(len(progress.MODE_STATS))
    for stat in progress.MODE_STATS:
        p.byte(stat.stat_id).int(account.stats.get(stat.column, 0)).int(stat.goal).short(stat.badge)
    p.byte(0).byte(0)
    player.send(p.bool(banner != 0).int(0).short(banner))


@handles(Incoming.UPGRADE_SKILL)
def on_upgrade_skill(player: Player, packet: PacketReader) -> None:
    skill_id = packet.byte()
    if not player.is_guest and progress.can_upgrade_skill(player.skills, skill_id, progress.level_of(player.xp)):
        player.skills[skill_id] = player.skills.get(skill_id, 0) + 1
        player.world.accounts.save_skills(player.name, player.skills)
    send_skills(player, True)


@handles(Incoming.RESET_SKILLS)
def on_reset_skills(player: Player, packet: PacketReader) -> None:
    if not player.is_guest:
        player.skills = {}
        player.world.accounts.save_skills(player.name, player.skills)
    send_skills(player, True)
