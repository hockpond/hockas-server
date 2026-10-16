# server/progression/rules.py

**What this file does.** This is the pure "rule book" for player progression. It holds no state and talks to no
network or database: it only defines numbers and small functions. It says how much experience (XP) a cheese or a
survival is worth, how XP turns into a level, which titles a player has unlocked from their cheese / first-place /
bootcamp totals, which badges the mini-game stats unlock, and which shaman skills a player is allowed to buy. Other
modules (`rewards.py`, `handlers.py`, the account store, the round loop) call these rules and then do the actual
saving and packet sending.

## Where it fits

| Who | Uses |
|---|---|
| `server/accounts/store.py` | `STAT_COLUMNS` (one SQLite column per mode stat) |
| `server/accounts/login.py` | `STARTING_TITLE` (fallback when a saved title is no longer unlocked) |
| `server/progression/rewards.py` | `MODE_STATS`, `level_progress`, `unlocked_titles` |
| `server/progression/handlers.py` | `MODE_STATS`, `STARTING_TITLE`, `XP_PER_CHEESE`, `can_upgrade_skill`, `level_of`, `stat_badges`, `unlocked_titles` |
| `server/game/room.py` | `XP_PER_SURVIVAL` |
| `server/consumables/handlers.py` | `stat_badges` |
| `tests/test_progress.py`, `tests/test_server.py` | unit tests for the curve, skills, titles and badges |

It depends only on `server/accounts/roles.py` (the `Role` enum, to give admins the admin titles).

```mermaid
flowchart LR
    roles[accounts/roles.py] --> rules[progression/rules.py]
    rules --> store[accounts/store.py]
    rules --> rewards[progression/rewards.py]
    rules --> handlers[progression/handlers.py]
    rules --> login[accounts/login.py]
    rules --> room[game/room.py]
    rules --> cons[consumables/handlers.py]
```

## Key ideas

| Term | Meaning |
|---|---|
| **Cheese** | The goal object of a Transformice round. A mouse grabs the cheese and brings it to the hole. Each cheese brought home counts in the player's lifetime "cheese" total. |
| **First** | Arriving at the hole first in a round. Counted separately ("firsts"). |
| **Shaman** | One player per round who builds objects to help the others. Shaman experience gives levels; levels give **skill points** to spend in **skill trees**. |
| **Bootcamp** | A room type with hard parkour maps and no shaman; each finished map counts +1 bootcamp. |
| **Racing / Survivor / Défilante** | Mini-game room types; each has its own counters ("mode stats") shown on the profile. |
| **Title** | A text shown under a player's name (e.g. "Little Mouse"). The client knows titles by number; the server only sends the number. Some titles have **stars** (1–9) shown next to them. |
| **Badge** | A small icon on the profile, also known by number. |
| **XP / level** | Experience points. The level is not stored; it is recomputed from the lifetime XP total with a curve. |
| **`NamedTuple`** | A tuple whose positions have names (`stat.goal` instead of `stat[2]`). Immutable and cheap. |
| **Threshold list** | A list of `(needed, title_id)` pairs: you own `title_id` once your total is `>= needed`. |

## Walkthrough

### Lines 1–5 — module docstring

```python
"""Experience, shaman level, skill tree rules and stat titles.

XP curve and title thresholds come from the Transformice wiki (Experience, Title/Cheese, Title/First,
Title/Bootcamp); mode stat goals and badges from the wiki's Badge page; skill trees from the client's ShamanSkillTree.
"""
```

- Says what the module covers and where the numbers come from: the Transformice community wiki pages for the XP curve and title thresholds, the wiki "Badge" page for mode-stat goals, and the game client class `ShamanSkillTree` for the skill trees. When a number looks odd, those are the sources to check.

### Lines 7–11 — imports

```python
from __future__ import annotations

from typing import Dict, Iterable, List, NamedTuple, Tuple

from server.accounts.roles import Role
```

- `from __future__ import annotations` makes all type hints lazy strings, so hints never cost anything at import time (used in every module of this repo).
- `Dict, Iterable, List, NamedTuple, Tuple` are only used for hints and for the two `NamedTuple` classes.
- `Role` is an `IntEnum` (an enum whose members are also plain ints, so `10 == Role.ADMIN`). Needed only to detect admins in `unlocked_titles`.

### Lines 13–16 — basic constants

```python
XP_PER_CHEESE = 20
XP_PER_SURVIVAL = 20
STARTING_TITLE = 0
ADMIN_TITLES = [440, 442, 444, 445, 446, 447, 448, 449, 450, 451, 452, 453, 454, 534]
```

- `XP_PER_CHEESE = 20`: XP added each time a registered player brings a cheese to the hole (used by `handlers.reward_cheese`).
- `XP_PER_SURVIVAL = 20`: XP for surviving a survivor round, also given to the shaman (used in `game/room.py`).
- `STARTING_TITLE = 0`: title id 0 is the default title every account owns.
- `ADMIN_TITLES`: 14 staff-only title ids granted to anyone with the `ADMIN` role. They are not earned by stats.

### Lines 19–23 — `ModeStat` record

```python
class ModeStat(NamedTuple):
    stat_id: int
    column: str
    goal: int
    badge: int
```

- A `NamedTuple` describing one mini-game counter.
- `stat_id`: number the client uses to label the counter in the profile window.
- `column`: name of the SQLite column in `accounts` that stores the counter (see `store.py`).
- `goal`: value at which the badge is earned.
- `badge`: badge id unlocked when `goal` is reached.

### Lines 26–38 — `MODE_STATS` table

```python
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
```

- The 11 mini-game counters, in the order the profile packet sends them.

| stat_id | column | goal | badge |
|---|---|---|---|
| 30 | racing_rounds | 1 500 | 124 |
| 31 | racing_finished | 10 000 | 125 |
| 32 | racing_firsts | 10 000 | 126 |
| 33 | racing_podiums | 10 000 | 127 |
| 26 | survivor_rounds | 1 000 | 120 |
| 27 | survivor_shaman | 800 | 121 |
| 28 | survivor_kills | 20 000 | 122 |
| 29 | survivor_survived | 10 000 | 123 |
| 42 | defilante_rounds | 1 500 | 288 |
| 43 | defilante_finished | 10 000 | 287 |
| 44 | defilante_points | 100 000 | 286 |

- Note the défilante badges count down (288, 287, 286) while the stat ids count up; this mirrors the wiki and is not a typo to "fix".

### Line 39 — `STAT_COLUMNS`

```python
STAT_COLUMNS = ('bootcamp',) + tuple(stat.column for stat in MODE_STATS)
```

- A tuple of every stat column name: `bootcamp` first, then the 11 mode columns. `store.py` uses it to add these columns to the `accounts` table, to read them back in `Accounts.get`, and to validate `add_mode_stats`.
- `bootcamp` is a stat column but not a `ModeStat`: it has no badge, it feeds the bootcamp *titles* instead.

### Lines 42–45 — `SkillNode` record

```python
class SkillNode(NamedTuple):
    skill_id: int
    points_needed_in_tree: int
    max_level: int
```

- One shaman skill inside a tree.
- `skill_id`: the id the client sends when the player clicks the skill.
- `points_needed_in_tree`: how many points the player must already have spent *in this same tree* before this skill can be bought (tiers 0, 5, 10, 15, 20, 25).
- `max_level`: how many points this skill can take (5, or 1 for single-point skills).

### Lines 48–96 — `CHEESE_TITLES`

```python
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
```

- Threshold list for the lifetime cheese total: `(cheese needed, title id)`. 47 entries, increasing, from 5 cheese (title 5) to 80 000 cheese (title 93).
- Title ids are not in numeric order (5, 6, 7, 8, 35, 36, ... 72 ...) because the game added titles over time; the order of the list is what matters, and `tests/test_progress.py` checks that thresholds only increase.
- `9001` (title 81) is a deliberate "over 9000" joke from the official game.

### Lines 97–143 — `FIRST_TITLES`

```python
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
```

- Same shape for the lifetime "firsts" total: 45 entries, from 1 first (title 9) to 40 000 firsts (title 71).

### Lines 144–176 — `BOOTCAMP_TITLES`

```python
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
```

- Same shape for completed bootcamp maps: 31 entries, from 1 map (title 256) to 1 000 maps (title 286). Bootcamp title ids happen to be consecutive (256–286).

### Lines 177–179 — bootcamp stars

```python
# past the last bootcamp title the series restarts with one more star per 1000 completions (level 9 = 8 stars)
BOOTCAMP_STAR_STEP = 1000
MAX_TITLE_STARS = 9
```

- `BOOTCAMP_STAR_STEP = 1000`: every extra 1 000 bootcamp maps add one star.
- `MAX_TITLE_STARS = 9`: stars are capped at 9.
- The comment describes the official rule. See *Gotchas*: the code applies the star formula to every bootcamp title, not just the last one.

### Lines 181–270 — `SKILL_TREES`

```python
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
```

- A list of 5 trees, each a list of 15 `SkillNode`s. The outer list comprehension turns each raw `(id, needed, max)` tuple into a `SkillNode`.
- Every tree has the same shape: two 5-level skills at tier 0, then tiers at 5, 10, 15 and 20 points each with two 5-level skills and one 1-level skill, and one final 1-level skill at tier 25.

| Tree index | Skill ids | Unlocked |
|---|---|---|
| 0 | 20–34 | always |
| 1 | 40–54 | always |
| 2 | 0–14 | always |
| 3 | 86, 89, 68, 88, 84, 66, 71, 73, 72, 81, 92, 80, 93, 70, 94 | level 20 |
| 4 | 61, 62, 65, 69, 67, 82, 60, 64, 63, 74, 87, 83, 85, 90, 91 | level 20 |

- The order of trees and nodes comes from the client's `ShamanSkillTree`. Skill ids are unique across all trees (checked by `test_every_skill_id_is_unique`).

### Lines 271–272 — late trees

```python
FIRST_LATE_TREE = 3
LATE_TREES_LEVEL = 20
```

- `FIRST_LATE_TREE = 3`: trees with index 3 and 4 are the "late" trees.
- `LATE_TREES_LEVEL = 20`: they open at shaman level 20.

### Lines 275–276 — `skill_points`

```python
def skill_points(level: int) -> int:
    return level - 1
```

- Total skill points a player owns at a given level: one per level above 1 (level 1 = 0 points, level 20 = 19 points).

### Lines 279–291 — `can_upgrade_skill`

```python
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
```

- `skills` maps skill id -> points already spent; `level` is the player's current level.
- Line 280–281: if all points are already spent (`sum(skills.values())` >= points owned), refuse.
- Line 282: walk the trees with their index.
- Line 283: look for the node with this `skill_id` in the tree (`next(..., None)` returns the first match or `None`).
- Lines 284–285: not in this tree, try the next one.
- Line 286: the tree is open if it is one of the first three, or the player is level 20+.
- Line 287: points already spent in this tree (missing skills count as 0).
- Lines 288–290: allowed only if the tree is open, the tier requirement is met, and the skill is below its max level.
- Line 291: an unknown skill id (in no tree) is refused.
- Example: `can_upgrade_skill({}, 20, 2)` is `True` (1 free point, tier 0); `can_upgrade_skill({}, 22, 10)` is `False` (skill 22 needs 5 points already in tree 0).

### Lines 294–305 — `unlocked_titles`

```python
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
```

- Returns `{title_id: stars}` for every title the totals unlock.
- Line 295: everyone owns the starting title with 1 star.
- Lines 296–297: add every cheese and first title whose threshold is reached, each with 1 star.
- Lines 298–302: add every reached bootcamp title with `1 + (bootcamp - needed) // 1000` stars, capped at 9. `//` is integer division.
- Lines 303–304: admins also get all `ADMIN_TITLES`.
- Example: 25 cheese, 1 first, 2 500 bootcamp gives titles 0, 5, 6 (cheese), 9 (first), 256–281 with 3 stars and 282–286 with 2 stars.

### Lines 308–309 — `stat_badges`

```python
def stat_badges(stats: Dict[str, int]) -> List[int]:
    return [stat.badge for stat in MODE_STATS if stats.get(stat.column, 0) >= stat.goal]
```

- Returns the badge of every mode stat whose counter reached its goal. Missing columns count as 0.

### Lines 312–317 — `xp_to_next` (the XP curve)

```python
def xp_to_next(level: int) -> int:
    if level < 30:
        return 32 + (level - 1) * (level + 2)
    if level < 60:
        return 900 + 5 * (level - 29) * (level + 30)
    return 14250 + 15 * (level - 59) * (level + 60) // 2
```

- XP needed to go from `level` to `level + 1`. Three quadratic pieces, from the wiki:

| Level range | Formula | Examples |
|---|---|---|
| 1–29 | `32 + (level-1)(level+2)` | level 1: 32, level 2: 36, level 29: 900 |
| 30–59 | `900 + 5(level-29)(level+30)` | level 30: 1 200, level 59: 14 250 |
| 60+ | `14250 + 15(level-59)(level+60) // 2` | level 60: 15 150, level 61: 16 065 |

- There is no maximum level; the curve keeps growing.

### Lines 320–326 — `level_progress`

```python
def level_progress(total_xp: int) -> Tuple[int, int, int]:
    """(level starting at 1, xp inside that level, xp needed for the next level)."""
    level, xp_in_level = 1, total_xp
    while xp_in_level >= xp_to_next(level):
        xp_in_level -= xp_to_next(level)
        level += 1
    return level, xp_in_level, xp_to_next(level)
```

- Converts a lifetime XP total into `(level, xp inside that level, xp needed for the next level)`.
- Starts at level 1 and keeps subtracting the cost of the current level while the remaining XP can pay it.
- Examples: 0 XP -> `(1, 0, 32)`; 32 XP -> `(2, 0, 36)`; 100 XP -> `(3, 32, 42)`; 1 000 XP -> `(12, 98, 186)`.
- It is a loop, so the cost grows with the level (a few hundred iterations at most for realistic XP). Cheap enough to run on every XP gain.

### Lines 329–330 — `level_of`

```python
def level_of(total_xp: int) -> int:
    return level_progress(total_xp)[0]
```

- Shortcut returning only the level part of `level_progress`.

## How it behaves at runtime

A registered player brings a cheese to the hole first:

1. `game/gameplay.py` calls `progression/handlers.reward_cheese(player, first=True)`.
2. That adds 1 cheese, 1 first and `XP_PER_CHEESE` (20) XP in the database and gets the new totals back.
3. It calls `unlocked_titles(old_cheese, old_firsts)` and `unlocked_titles(new_cheese, new_firsts)`; any title present in the second dict but not the first (e.g. title 9 after the very first first) is announced to the room.
4. `send_level` uses `level_progress(player.xp)` to send the new bar. At 32 total XP the player becomes level 2 and gains a skill point (`skill_points(2) == 1`).
5. Later the player clicks a skill; `handlers.on_upgrade_skill` asks `can_upgrade_skill(skills, id, level_of(xp))` before saving it.

## Gotchas

- **Nothing here is stored.** Level, owned titles and badges are always recomputed from the raw totals (`xp`, `cheese`, `firsts`, stat columns). Changing a threshold here changes every player's titles on their next login; nothing in the database must be migrated.
- **Adding a mode stat** means adding a `ModeStat` here; `store.py` then auto-adds the SQLite column at startup (via `STAT_COLUMNS`). The `stat_id` order is also the profile wire order.
- **Bootcamp stars apply to every bootcamp title**, not only to the last one: with 2 500 completions title 256 shows 3 stars. The comment on line 177 describes the official behaviour more narrowly; unclear whether the difference is intended.
- **Badge id 286** is both the last bootcamp *title* and the défilante-points *badge*. Titles and badges are separate id spaces, so this is fine.
- `can_upgrade_skill` returns at the first tree containing the skill; skill ids must stay unique across trees.
- `xp_to_next` uses `//` only in the last branch; the first two are exact integers already.
