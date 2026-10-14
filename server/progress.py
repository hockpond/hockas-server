"""Experience, shaman level, skill tree rules and stat titles.

XP curve and title thresholds come from the Transformice wiki (Experience, Title/Cheese, Title/First);
skill trees from the client's ShamanSkillTree.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, NamedTuple, Tuple

from roles import Role

XP_PER_CHEESE = 20
STARTING_TITLE = 0
ADMIN_TITLES = [440, 442, 444, 445, 446, 447, 448, 449, 450, 451, 452, 453, 454, 534]


class SkillNode(NamedTuple):
    skill_id: int
    points_needed_in_tree: int
    max_level: int


CHEESE_TITLES = [(5, 5), (20, 6), (100, 7), (200, 8), (300, 35), (400, 36), (500, 37), (600, 26), (700, 27), (800, 28),
                 (900, 29), (1000, 30), (1100, 31), (1200, 32), (1300, 33), (1400, 34), (1500, 38), (1600, 39),
                 (1700, 40), (1800, 41), (2000, 72), (2300, 73), (2700, 74), (3200, 75), (3800, 76), (4600, 77),
                 (6000, 78), (7000, 79), (8000, 80), (9001, 81), (10000, 82), (14000, 83), (18000, 84), (22000, 85),
                 (26000, 86), (30000, 87), (34000, 88), (38000, 89), (42000, 90), (46000, 91), (50000, 92),
                 (55000, 234), (60000, 235), (65000, 236), (70000, 237), (75000, 238), (80000, 93)]
FIRST_TITLES = [(1, 9), (10, 10), (100, 11), (200, 12), (300, 42), (400, 43), (500, 44), (600, 45), (700, 46), (800, 47),
                (900, 48), (1000, 49), (1100, 50), (1200, 51), (1400, 52), (1600, 53), (1800, 54), (2000, 55),
                (2200, 56), (2400, 57), (2600, 58), (2800, 59), (3000, 60), (3200, 61), (3400, 62), (3600, 63),
                (3800, 64), (4000, 65), (4500, 66), (5000, 67), (5500, 68), (6000, 69), (7000, 231), (8000, 232),
                (9000, 233), (10000, 70), (12000, 224), (14000, 225), (16000, 226), (18000, 227), (20000, 202),
                (25000, 228), (30000, 229), (35000, 230), (40000, 71)]

SKILL_TREES = [[SkillNode(*node) for node in tree] for tree in [
    [(20, 0, 5), (21, 0, 5), (22, 5, 5), (23, 5, 5), (24, 5, 1), (25, 10, 5), (26, 10, 5), (27, 10, 1), (28, 15, 5),
     (29, 15, 5), (30, 15, 1), (31, 20, 5), (32, 20, 5), (33, 20, 1), (34, 25, 1)],
    [(40, 0, 5), (41, 0, 5), (42, 5, 5), (43, 5, 5), (44, 5, 1), (45, 10, 5), (46, 10, 5), (47, 10, 1), (48, 15, 5),
     (49, 15, 5), (50, 15, 1), (51, 20, 5), (52, 20, 5), (53, 20, 1), (54, 25, 1)],
    [(0, 0, 5), (1, 0, 5), (2, 5, 5), (3, 5, 5), (4, 5, 1), (5, 10, 5), (6, 10, 5), (7, 10, 1), (8, 15, 5), (9, 15, 5),
     (10, 15, 1), (11, 20, 5), (12, 20, 5), (13, 20, 1), (14, 25, 1)],
    [(86, 0, 5), (89, 0, 5), (68, 5, 5), (88, 5, 5), (84, 5, 1), (66, 10, 5), (71, 10, 5), (73, 10, 1), (72, 15, 5),
     (81, 15, 5), (92, 15, 1), (80, 20, 5), (93, 20, 5), (70, 20, 1), (94, 25, 1)],
    [(61, 0, 5), (62, 0, 5), (65, 5, 5), (69, 5, 5), (67, 5, 1), (82, 10, 5), (60, 10, 5), (64, 10, 1), (63, 15, 5),
     (74, 15, 5), (87, 15, 1), (83, 20, 5), (85, 20, 5), (90, 20, 1), (91, 25, 1)],
]]
FIRST_LATE_TREE = 3
LATE_TREES_LEVEL = 20


def skill_points(level: int) -> int:
    return level - 1


def can_upgrade_skill(skills: Dict[int, int], skill_id: int, level: int) -> bool:
    if sum(skills.values()) >= skill_points(level):
        return False
    for tree_index, tree in enumerate(SKILL_TREES):
        for node in tree:
            if node.skill_id == skill_id:
                spent_in_tree = sum(skills.get(n.skill_id, 0) for n in tree)
                return ((tree_index < FIRST_LATE_TREE or level >= LATE_TREES_LEVEL)
                        and spent_in_tree >= node.points_needed_in_tree
                        and skills.get(skill_id, 0) < node.max_level)
    return False


def unlocked_titles(cheese: int, firsts: int, roles: Iterable[int] = ()) -> List[int]:
    return ([STARTING_TITLE] + [title for needed, title in CHEESE_TITLES if cheese >= needed]
            + [title for needed, title in FIRST_TITLES if firsts >= needed]
            + (ADMIN_TITLES if Role.ADMIN in roles else []))


def xp_to_next(level: int) -> int:
    if level < 30:
        return 32 + (level - 1) * (level + 2)
    if level < 60:
        return 900 + 5 * (level - 29) * (level + 30)
    return 14250 + 15 * (level - 59) * (level + 60) // 2


def level_progress(total_xp: int) -> Tuple[int, int, int]:
    """(level starting at 1, xp inside that level, xp needed for the next level)."""
    level = 1
    while total_xp >= xp_to_next(level):
        total_xp -= xp_to_next(level)
        level += 1
    return level, total_xp, xp_to_next(level)


def level_of(total_xp: int) -> int:
    return level_progress(total_xp)[0]
