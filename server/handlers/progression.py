"""Experience, level, shaman skills, titles and the profile window."""
from __future__ import annotations

from typing import TYPE_CHECKING

import progress
from dispatch import handles
from opcodes import Incoming, Outgoing
from protocol import Packet, PacketReader, legacy_packet
from roles import profile_role

if TYPE_CHECKING:
    from player import Player

CHEESE_PER_HOLE = 1


def send_level(player: Player, gained: int = 0) -> None:
    """The client counts levels from 0 (LevelUpPopup shows level + 1) and animates `gained` onto the bar."""
    level, xp, needed = progress.level_progress(player.xp)
    player.send(Packet(Outgoing.LEVEL).short(level - 1).int(max(0, xp - gained)).int(needed))
    if gained:
        player.send(Packet(Outgoing.XP_GAIN).int(gained))


def send_skills(player: Player, open_tree: bool) -> None:
    p = Packet(Outgoing.SKILLS).byte(len(player.skills))
    for skill_id, level in player.skills.items():
        p.byte(skill_id).byte(level)
    player.send(p.bool(open_tree))


def reward_cheese(player: Player, first: bool) -> None:
    """Account stats, XP and any title the new totals unlock, for a cheese brought to the hole."""
    cheese, firsts, player.xp = player.world.accounts.add_stats(player.name, CHEESE_PER_HOLE, int(first),
                                                             progress.XP_PER_CHEESE)
    before = progress.unlocked_titles(cheese - CHEESE_PER_HOLE, firsts - int(first))
    assert player.room is not None
    for title in progress.unlocked_titles(cheese, firsts):
        if title not in before:
            player.room.broadcast(legacy_packet(Outgoing.LEGACY_TITLE_UNLOCKED, player.id, title, 1, 0))
    send_level(player, progress.XP_PER_CHEESE)


def choose_title(player: Player, title: int) -> None:
    account = player.world.accounts.get(player.name)
    assert account is not None
    if title in progress.unlocked_titles(account.cheese, account.firsts, player.roles):
        player.title = title
        player.world.accounts.set_title(player.name, title)
        player.send(Packet(Outgoing.TITLE_CHANGED).byte(0).short(title))


def send_profile(player: Player, name: str) -> None:
    """Profile of a registered account, online or not (client: InPlayerProfile)."""
    account = player.world.accounts.get(name)
    if not account:
        return
    online = player.world.find_player(account.name)
    titles = progress.unlocked_titles(account.cheese, account.firsts, online.roles if online else account.roles)
    look = online.inventory.look_string() if online else account.items.get('look', '1;0')
    badges = online.inventory.badges(player.world.catalog.fur_badges) if online else account.items.get('badges', [])
    banner = online.inventory.banner if online else account.items.get('banner', 0)
    gender = online.gender if online else account.gender
    role = profile_role(online.roles if online else account.roles)
    shown_title = account.title if account.title in titles else progress.STARTING_TITLE
    p = Packet(Outgoing.PROFILE).utf(account.full_name).int(0).int(account.created).byte(role).byte(gender).utf('').utf('')
    for stat in (0, 0, account.firsts, account.cheese, 0, 0, 0, 0, 0, 0):  # ProfileWindow.showPlayerProfile order
        p.int(stat)
    p.short(shown_title).short(len(titles))
    for title in titles:
        p.short(title).byte(1)
    p.utf(look).short(progress.level_of(account.xp))
    p.short(len(badges) * 2)
    for badge in badges:
        p.short(badge).short(1)
    p.byte(0).byte(0).byte(0)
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
