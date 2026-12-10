# tests/test_progress.py

What this file does: pure unit tests (no server, no database) for the progression rules in `server/progression/rules.py`: the shaman experience curve, how total XP turns into a level, which shaman skills a player may upgrade, which titles a player has unlocked (from cheese, firsts, bootcamp completions and admin role), and which mode-stat badges they earned. The expected numbers come from the Transformice wiki, as the rules module's docstring says.

## Where it fits

| Item | Detail |
|---|---|
| Code under test | `server/progression/rules.py`: `xp_to_next`, `level_progress`, `level_of`, `can_upgrade_skill`, `SKILL_TREES`, `unlocked_titles`, `ADMIN_TITLES`, `CHEESE_TITLES`, `FIRST_TITLES`, `stat_badges` |
| Other imports | `server/accounts/roles.py` (`Role`) |
| Real users of the tested code | `server/progression/rewards.py` (`level_progress`, `unlocked_titles`, `MODE_STATS`), `server/progression/handlers.py` (skill packets), `server/consumables/handlers.py` (`stat_badges`), `server/game/room.py` (`XP_PER_SURVIVAL`), `server/accounts/store.py` (`STAT_COLUMNS`), `server/accounts/login.py` (`STARTING_TITLE`) |
| How it is run | `python3 -m unittest discover -s tests -p test_progress.py` |

```mermaid
flowchart LR
    T[tests/test_progress.py] --> R[server/progression/rules.py]
    T --> RO[server/accounts/roles.py]
    RW[progression/rewards.py] --> R
    PH[progression/handlers.py] --> R
    CH[consumables/handlers.py] --> R
```

## Key ideas

- **Shaman**: each round one or more players are the shaman, who builds objects to help the mice. Shamans earn **experience (XP)** and gain **shaman levels**.
- **XP curve**: `xp_to_next(level)` is how much XP you need to go from `level` to `level + 1`. It uses three formulas: below level 30, 30–59, and 60+.
- **Skill trees**: five trees of 15 skills each (`SKILL_TREES`, a list of lists of `SkillNode(skill_id, points_needed_in_tree, max_level)`). You get `level - 1` skill points. A skill can be raised only if you have a free point, the tree is open (trees 3 and 4 open at level 20), you already spent enough points in that same tree, and the skill is below its max level.
- **Cheese**: the item mice carry back to the hole to win a round; the total cheese count unlocks titles. **Firsts**: number of times a player was first into the hole.
- **Bootcamp**: a map category without a shaman; completions unlock bootcamp titles. Past the needed count a title gains a "star" every 1000 completions, up to 9.
- **Title**: text shown under a player's name. `unlocked_titles` returns a dict `{title_id: stars}`.
- **Mode stat badges**: racing/survivor/defilante counters that award a badge at a goal (`MODE_STATS`).

## Walkthrough

### Lines 1–15 — imports

```python
import unittest

from server.accounts.roles import Role
from server.progression.rules import (
    ADMIN_TITLES,
    CHEESE_TITLES,
    FIRST_TITLES,
    SKILL_TREES,
    can_upgrade_skill,
    level_of,
    level_progress,
    stat_badges,
    unlocked_titles,
    xp_to_next,
)
```

- Line 1: test framework.
- Line 3: `Role` to test admin titles.
- Lines 4–15: the tables and functions under test. Upper-case names are constant tables; lower-case are functions.

### Lines 18–20 — XP curve values

```python
class ExperienceTest(unittest.TestCase):
    def test_curve_matches_the_wiki(self):
        self.assertEqual([xp_to_next(n) for n in (1, 2, 29, 30, 59, 60)], [32, 36, 900, 1200, 14250, 15150])
```

- Line 20: checks both sides of each formula boundary. Worked out from the code: level 1 → `32 + 0` = 32; level 2 → `32 + 1*4` = 36; level 29 → `32 + 28*31` = 900; level 30 → `900 + 5*1*60` = 1200; level 59 → `900 + 5*30*89` = 14250; level 60 → `14250 + 15*1*120//2` = 15150. A typo in any of the three formulas breaks this line.

### Lines 22–27 — total XP to level

```python
    def test_level_progress(self):
        self.assertEqual(level_progress(0), (1, 0, 32))
        self.assertEqual(level_progress(31), (1, 31, 32))
        self.assertEqual(level_progress(32), (2, 0, 36))
        self.assertEqual(level_progress(32 + 36 + 5), (3, 5, 42))
        self.assertEqual(level_of(32 + 36 + 5), 3)
```

- `level_progress` returns `(level, xp inside that level, xp needed for the next level)`.
- Line 23: new players start at level 1 with 0 XP and need 32.
- Line 24: 31 XP is one short of levelling.
- Line 25: exactly 32 XP is level 2 with 0 left over (the loop uses `>=`).
- Line 26: two full levels (32 + 36) plus 5 gives level 3, 5 XP in, 42 needed (`32 + 2*5`).
- Line 27: `level_of` is just the first item of `level_progress`.

### Lines 30–34 — a skill needs a free point

```python
class SkillTest(unittest.TestCase):
    def test_needs_a_free_point(self):
        self.assertFalse(can_upgrade_skill({}, 0, level=1))
        self.assertTrue(can_upgrade_skill({}, 0, level=2))
        self.assertFalse(can_upgrade_skill({0: 1}, 1, level=2))
```

- The first argument is the player's skills as `{skill_id: points_in_it}`.
- Line 32: level 1 gives `1 - 1 = 0` points, so nothing can be bought.
- Line 33: level 2 gives 1 point; skill 0 is a tier-0 skill (needs 0 points in its tree), so it is allowed.
- Line 34: the only point is already spent on skill 0, so skill 1 is refused.

### Lines 36–39 — tiers need points in the same tree

```python
    def test_tiers_need_points_in_the_same_tree(self):
        self.assertFalse(can_upgrade_skill({}, 2, level=10))
        self.assertFalse(can_upgrade_skill({20: 5}, 2, level=10))
        self.assertTrue(can_upgrade_skill({0: 5}, 2, level=10))
```

- Skill 2 sits in the third tree (ids 0–14) and needs 5 points already spent in that tree.
- Line 37: plenty of free points (9) but 0 spent in the tree → refused.
- Line 38: 5 points spent in a different tree (skill 20 is in the first tree) do not count → refused.
- Line 39: 5 points in skill 0 (same tree) → allowed.

### Lines 41–44 — the last two trees open at level 20

```python
    def test_last_two_trees_open_at_level_20(self):
        self.assertFalse(can_upgrade_skill({}, 86, level=19))
        self.assertTrue(can_upgrade_skill({}, 86, level=20))
        self.assertTrue(can_upgrade_skill({}, 61, level=20))
```

- Skill 86 is the first skill of tree index 3, skill 61 the first of tree index 4. `FIRST_LATE_TREE = 3`, `LATE_TREES_LEVEL = 20`.
- Line 42: level 19 → tree locked.
- Lines 43–44: level 20 opens both late trees.

### Lines 46–49 — max level and unknown skill

```python
    def test_max_level_and_unknown_skill(self):
        self.assertFalse(can_upgrade_skill({0: 5}, 0, level=30))
        self.assertFalse(can_upgrade_skill({0: 5, 4: 1}, 4, level=30))
        self.assertFalse(can_upgrade_skill({}, 99, level=30))
```

- Line 47: skill 0 has `max_level` 5 and already has 5.
- Line 48: skill 4 is a one-point skill (`max_level` 1) and is already bought.
- Line 49: 99 is not in any tree, so the loop finds nothing and returns `False`.

### Lines 51–53 — skill ids are unique

```python
    def test_every_skill_id_is_unique(self):
        ids = [node.skill_id for tree in SKILL_TREES for node in tree]
        self.assertEqual(len(ids), len(set(ids)))
```

- `can_upgrade_skill` stops at the first tree containing the id, so a duplicate id would silently attach to the wrong tree. This guards the hand-typed table.

### Lines 56–61 — title unlocks from cheese and firsts

```python
class TitleTest(unittest.TestCase):
    def test_unlocks(self):
        self.assertEqual(list(unlocked_titles(0, 0)), [0])
        self.assertEqual(list(unlocked_titles(4, 0)), [0])
        self.assertEqual(list(unlocked_titles(5, 0)), [0, 5])
        self.assertEqual(list(unlocked_titles(20, 1)), [0, 5, 6, 9])
```

- `list(dict)` gives the keys (title ids) in insertion order.
- Line 58: everyone has the starting title 0.
- Line 59: 4 cheese is below the first threshold (5).
- Line 60: 5 cheese unlocks title 5.
- Line 61: 20 cheese unlocks 5 and 6; 1 first unlocks title 9. Order is start, cheese titles, first titles.

### Lines 63–65 — admin titles

```python
    def test_admins_get_the_admin_titles(self):
        self.assertEqual(list(unlocked_titles(0, 0, [Role.ADMIN])), [0] + ADMIN_TITLES)
        self.assertEqual(list(unlocked_titles(0, 0, [Role.MODERATOR])), [0])
```

- Line 64: admins get every id in `ADMIN_TITLES`.
- Line 65: other staff roles do not.

### Lines 67–72 — bootcamp titles gain stars

```python
    def test_bootcamp_titles_gain_stars_every_1000(self):
        self.assertEqual(unlocked_titles(0, 0, bootcamp=3), {0: 1, 256: 1, 257: 1})
        self.assertEqual(unlocked_titles(0, 0, bootcamp=1001)[256], 2)
        self.assertEqual(unlocked_titles(0, 0, bootcamp=1001)[286], 1)
        titles = unlocked_titles(0, 0, bootcamp=50000)
        self.assertEqual((titles[256], titles[286]), (9, 9))
```

- Stars = `min(1 + (bootcamp - needed) // 1000, 9)`.
- Line 68: 3 completions unlock titles 256 (needs 1) and 257 (needs 3), one star each.
- Line 69: title 256 with 1001 completions: `1 + 1000 // 1000 = 2` stars.
- Line 70: title 286 needs 1000, so at 1001 it has just 1 star.
- Lines 71–72: very large counts are capped at 9 stars.

### Lines 74–75 — stat badges

```python
    def test_stat_badges(self):
        self.assertEqual(stat_badges({'racing_rounds': 1500, 'survivor_kills': 19999}), [124])
```

- `racing_rounds` reaches its goal of 1500 → badge 124. `survivor_kills` is 1 short of 20000 → no badge 122. Missing columns count as 0.

### Lines 77–80 — threshold tables are strictly increasing

```python
    def test_thresholds_are_increasing(self):
        for table in (CHEESE_TITLES, FIRST_TITLES):
            thresholds = [needed for needed, _ in table]
            self.assertEqual(thresholds, sorted(set(thresholds)))
```

- `sorted(set(...))` removes duplicates and sorts; equality means the hand-written list is already sorted with no repeats. Protects against typos when editing the tables.

### Lines 83–84 — run directly

```python
if __name__ == '__main__':
    unittest.main()
```

## How it behaves at runtime

Example of the real flow these rules feed: a shaman finishes a round, `server/game/room.py` adds `XP_PER_SURVIVAL` XP, `server/progression/rewards.py` calls `level_progress(total_xp)` to send the new level bar, and when the player opens the skill tree and clicks a skill, `server/progression/handlers.py` asks `can_upgrade_skill(skills, skill_id, level)` before saving it. This test calls those same rule functions directly with literal numbers.

## Gotchas

- Bootcamp titles return a star count; cheese/first/admin titles always have 1 star.
- `can_upgrade_skill` counts free points across all trees, but tier requirements only within one tree.
- `BOOTCAMP_TITLES` is not checked by `test_thresholds_are_increasing`; only cheese and first tables are.
