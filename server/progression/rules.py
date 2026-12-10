"""Experience, shaman level, skill tree rules and stat titles.

XP curve and title thresholds come from the Transformice wiki (Experience, Title/Cheese, Title/First,
Title/Bootcamp); mode stat goals and badges from the wiki's Badge page; skill trees from the client's ShamanSkillTree.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, NamedTuple, Tuple

from server.accounts.roles import Role

XP_PER_CHEESE = 20
XP_PER_SURVIVAL = 20
STARTING_TITLE = 0
ADMIN_TITLES = [440, 442, 444, 445, 446, 447, 448, 449, 450, 451, 452, 453, 454, 534]


class ModeStat(NamedTuple):
    stat_id: int
    column: str
    goal: int
    badge: int


MODE_STATS = (
    ModeStat(30, 'racing_rounds', 1500, 124),
    ModeStat(31, 'racing_finished', 10000, 125),
    ModeStat(32, 'racing_firsts', 10000, 126),
    ModeStat(33, 'racing_podiums', 10000, 127),
    ModeStat(26, 'survivor_rounds', 1000, 120),
    ModeStat(27, 'survivor_shaman', 800, 121),
    ModeStat(28, 'survivor_kills', 20000, 122),
    ModeStat(29, 'survivor_survived', 10000, 123),
    ModeStat(42, 'defilante_rounds', 1500, 288),
    ModeStat(43, 'defilante_finished', 10000, 287),
    ModeStat(44, 'defilante_points', 100000, 286),
)
STAT_COLUMNS = ('bootcamp',) + tuple(stat.column for stat in MODE_STATS)


class SkillNode(NamedTuple):
    skill_id: int
    points_needed_in_tree: int
    max_level: int


CHEESE_TITLES = [
    (5, 5),
    (20, 6),
    (100, 7),
    (200, 8),
    (300, 35),
    (400, 36),
    (500, 37),
    (600, 26),
    (700, 27),
    (800, 28),
    (900, 29),
    (1000, 30),
    (1100, 31),
    (1200, 32),
    (1300, 33),
    (1400, 34),
    (1500, 38),
    (1600, 39),
    (1700, 40),
    (1800, 41),
    (2000, 72),
    (2300, 73),
    (2700, 74),
    (3200, 75),
    (3800, 76),
    (4600, 77),
    (6000, 78),
    (7000, 79),
    (8000, 80),
    (9001, 81),
    (10000, 82),
    (14000, 83),
    (18000, 84),
    (22000, 85),
    (26000, 86),
    (30000, 87),
    (34000, 88),
    (38000, 89),
    (42000, 90),
    (46000, 91),
    (50000, 92),
    (55000, 234),
    (60000, 235),
    (65000, 236),
    (70000, 237),
    (75000, 238),
    (80000, 93),
]
FIRST_TITLES = [
    (1, 9),
    (10, 10),
    (100, 11),
    (200, 12),
    (300, 42),
    (400, 43),
    (500, 44),
    (600, 45),
    (700, 46),
    (800, 47),
    (900, 48),
    (1000, 49),
    (1100, 50),
    (1200, 51),
    (1400, 52),
    (1600, 53),
    (1800, 54),
    (2000, 55),
    (2200, 56),
    (2400, 57),
    (2600, 58),
    (2800, 59),
    (3000, 60),
    (3200, 61),
    (3400, 62),
    (3600, 63),
    (3800, 64),
    (4000, 65),
    (4500, 66),
    (5000, 67),
    (5500, 68),
    (6000, 69),
    (7000, 231),
    (8000, 232),
    (9000, 233),
    (10000, 70),
    (12000, 224),
    (14000, 225),
    (16000, 226),
    (18000, 227),
    (20000, 202),
    (25000, 228),
    (30000, 229),
    (35000, 230),
    (40000, 71),
]
BOOTCAMP_TITLES = [
    (1, 256),
    (3, 257),
    (5, 258),
    (7, 259),
    (10, 260),
    (15, 261),
    (20, 262),
    (25, 263),
    (30, 264),
    (40, 265),
    (50, 266),
    (60, 267),
    (70, 268),
    (80, 269),
    (90, 270),
    (100, 271),
    (120, 272),
    (140, 273),
    (160, 274),
    (180, 275),
    (200, 276),
    (250, 277),
    (300, 278),
    (350, 279),
    (400, 280),
    (500, 281),
    (600, 282),
    (700, 283),
    (800, 284),
    (900, 285),
    (1000, 286),
]
# past the last bootcamp title the series restarts with one more star per 1000 completions (level 9 = 8 stars)
BOOTCAMP_STAR_STEP = 1000
MAX_TITLE_STARS = 9

SKILL_TREES = [
    [SkillNode(*node) for node in tree]
    for tree in [
        [
            (20, 0, 5),
            (21, 0, 5),
            (22, 5, 5),
            (23, 5, 5),
            (24, 5, 1),
            (25, 10, 5),
            (26, 10, 5),
            (27, 10, 1),
            (28, 15, 5),
            (29, 15, 5),
            (30, 15, 1),
            (31, 20, 5),
            (32, 20, 5),
            (33, 20, 1),
            (34, 25, 1),
        ],
        [
            (40, 0, 5),
            (41, 0, 5),
            (42, 5, 5),
            (43, 5, 5),
            (44, 5, 1),
            (45, 10, 5),
            (46, 10, 5),
            (47, 10, 1),
            (48, 15, 5),
            (49, 15, 5),
            (50, 15, 1),
            (51, 20, 5),
            (52, 20, 5),
            (53, 20, 1),
            (54, 25, 1),
        ],
        [
            (0, 0, 5),
            (1, 0, 5),
            (2, 5, 5),
            (3, 5, 5),
            (4, 5, 1),
            (5, 10, 5),
            (6, 10, 5),
            (7, 10, 1),
            (8, 15, 5),
            (9, 15, 5),
            (10, 15, 1),
            (11, 20, 5),
            (12, 20, 5),
            (13, 20, 1),
            (14, 25, 1),
        ],
        [
            (86, 0, 5),
            (89, 0, 5),
            (68, 5, 5),
            (88, 5, 5),
            (84, 5, 1),
            (66, 10, 5),
            (71, 10, 5),
            (73, 10, 1),
            (72, 15, 5),
            (81, 15, 5),
            (92, 15, 1),
            (80, 20, 5),
            (93, 20, 5),
            (70, 20, 1),
            (94, 25, 1),
        ],
        [
            (61, 0, 5),
            (62, 0, 5),
            (65, 5, 5),
            (69, 5, 5),
            (67, 5, 1),
            (82, 10, 5),
            (60, 10, 5),
            (64, 10, 1),
            (63, 15, 5),
            (74, 15, 5),
            (87, 15, 1),
            (83, 20, 5),
            (85, 20, 5),
            (90, 20, 1),
            (91, 25, 1),
        ],
    ]
]
FIRST_LATE_TREE = 3
LATE_TREES_LEVEL = 20


def skill_points(level: int) -> int:
    return level - 1


def can_upgrade_skill(skills: Dict[int, int], skill_id: int, level: int) -> bool:
    if sum(skills.values()) >= skill_points(level):
        return False
    for tree_index, tree in enumerate(SKILL_TREES):
        node = next((node for node in tree if node.skill_id == skill_id), None)
        if node is None:
            continue
        tree_unlocked = tree_index < FIRST_LATE_TREE or level >= LATE_TREES_LEVEL
        spent_in_tree = sum(skills.get(tree_node.skill_id, 0) for tree_node in tree)
        return (
            tree_unlocked and spent_in_tree >= node.points_needed_in_tree and skills.get(skill_id, 0) < node.max_level
        )
    return False


def unlocked_titles(cheese: int, firsts: int, roles: Iterable[int] = (), bootcamp: int = 0) -> Dict[int, int]:
    titles = {STARTING_TITLE: 1}
    titles.update((title, 1) for needed, title in CHEESE_TITLES if cheese >= needed)
    titles.update((title, 1) for needed, title in FIRST_TITLES if firsts >= needed)
    titles.update(
        (title, min(1 + (bootcamp - needed) // BOOTCAMP_STAR_STEP, MAX_TITLE_STARS))
        for needed, title in BOOTCAMP_TITLES
        if bootcamp >= needed
    )
    if Role.ADMIN in roles:
        titles.update((title, 1) for title in ADMIN_TITLES)
    return titles


def stat_badges(stats: Dict[str, int]) -> List[int]:
    return [stat.badge for stat in MODE_STATS if stats.get(stat.column, 0) >= stat.goal]


def xp_to_next(level: int) -> int:
    if level < 30:
        return 32 + (level - 1) * (level + 2)
    if level < 60:
        return 900 + 5 * (level - 29) * (level + 30)
    return 14250 + 15 * (level - 59) * (level + 60) // 2


def level_progress(total_xp: int) -> Tuple[int, int, int]:
    """(level starting at 1, xp inside that level, xp needed for the next level)."""
    level, xp_in_level = 1, total_xp
    while xp_in_level >= xp_to_next(level):
        xp_in_level -= xp_to_next(level)
        level += 1
    return level, xp_in_level, xp_to_next(level)


def level_of(total_xp: int) -> int:
    return level_progress(total_xp)[0]
