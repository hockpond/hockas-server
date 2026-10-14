import unittest

import support  # noqa: F401
import progress
from roles import Role


class ExperienceTest(unittest.TestCase):
    def test_curve_matches_the_wiki(self):
        self.assertEqual([progress.xp_to_next(n) for n in (1, 2, 29, 30, 59, 60)], [32, 36, 900, 1200, 14250, 15150])

    def test_level_progress(self):
        self.assertEqual(progress.level_progress(0), (1, 0, 32))
        self.assertEqual(progress.level_progress(31), (1, 31, 32))
        self.assertEqual(progress.level_progress(32), (2, 0, 36))
        self.assertEqual(progress.level_progress(32 + 36 + 5), (3, 5, 42))
        self.assertEqual(progress.level_of(32 + 36 + 5), 3)


class SkillTest(unittest.TestCase):
    def test_needs_a_free_point(self):
        self.assertFalse(progress.can_upgrade_skill({}, 0, level=1))
        self.assertTrue(progress.can_upgrade_skill({}, 0, level=2))
        self.assertFalse(progress.can_upgrade_skill({0: 1}, 1, level=2))

    def test_tiers_need_points_in_the_same_tree(self):
        self.assertFalse(progress.can_upgrade_skill({}, 2, level=10))
        self.assertFalse(progress.can_upgrade_skill({20: 5}, 2, level=10))
        self.assertTrue(progress.can_upgrade_skill({0: 5}, 2, level=10))

    def test_last_two_trees_open_at_level_20(self):
        self.assertFalse(progress.can_upgrade_skill({}, 86, level=19))
        self.assertTrue(progress.can_upgrade_skill({}, 86, level=20))
        self.assertTrue(progress.can_upgrade_skill({}, 61, level=20))

    def test_max_level_and_unknown_skill(self):
        self.assertFalse(progress.can_upgrade_skill({0: 5}, 0, level=30))
        self.assertFalse(progress.can_upgrade_skill({0: 5, 4: 1}, 4, level=30))
        self.assertFalse(progress.can_upgrade_skill({}, 99, level=30))

    def test_every_skill_id_is_unique(self):
        ids = [node.skill_id for tree in progress.SKILL_TREES for node in tree]
        self.assertEqual(len(ids), len(set(ids)))


class TitleTest(unittest.TestCase):
    def test_unlocks(self):
        self.assertEqual(list(progress.unlocked_titles(0, 0)), [0])
        self.assertEqual(list(progress.unlocked_titles(4, 0)), [0])
        self.assertEqual(list(progress.unlocked_titles(5, 0)), [0, 5])
        self.assertEqual(list(progress.unlocked_titles(20, 1)), [0, 5, 6, 9])

    def test_admins_get_the_admin_titles(self):
        self.assertEqual(list(progress.unlocked_titles(0, 0, [Role.ADMIN])), [0] + progress.ADMIN_TITLES)
        self.assertEqual(list(progress.unlocked_titles(0, 0, [Role.MODERATOR])), [0])

    def test_bootcamp_titles_gain_stars_every_1000(self):
        self.assertEqual(progress.unlocked_titles(0, 0, bootcamp=3), {0: 1, 256: 1, 257: 1})
        self.assertEqual(progress.unlocked_titles(0, 0, bootcamp=1001)[256], 2)
        self.assertEqual(progress.unlocked_titles(0, 0, bootcamp=1001)[286], 1)
        titles = progress.unlocked_titles(0, 0, bootcamp=50000)
        self.assertEqual((titles[256], titles[286]), (9, 9))

    def test_stat_badges(self):
        self.assertEqual(progress.stat_badges({'racing_rounds': 1500, 'survivor_kills': 19999}), [124])

    def test_thresholds_are_increasing(self):
        for table in (progress.CHEESE_TITLES, progress.FIRST_TITLES):
            thresholds = [needed for needed, _ in table]
            self.assertEqual(thresholds, sorted(set(thresholds)))


if __name__ == '__main__':
    unittest.main()
