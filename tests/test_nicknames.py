import unittest

from server.accounts.nicknames import RESERVED_TAGS, base_name, name_key, random_tag, tagged
from server.accounts.roles import Role


class NicknameTest(unittest.TestCase):
    def test_staff_tags(self):
        self.assertEqual(tagged('Mouse', [], 42), 'Mouse#0042')
        self.assertEqual(tagged('Mouse', [Role.ADMIN, Role.MODERATOR], 42), 'Mouse#0001')
        self.assertEqual(tagged('Mouse', [Role.MODERATOR], 42), 'Mouse#0010')
        self.assertEqual(tagged('Mouse', [Role.ARBITRE], 42), 'Mouse#0015')
        self.assertEqual(tagged('Mouse', [Role.MAPCREW, Role.FUNCORP], 42), 'Mouse#0020')
        self.assertEqual(tagged('Mouse', [Role.FUNCORP], 42), 'Mouse#0042')

    def test_tags_are_ignored_when_looking_names_up(self):
        self.assertEqual(base_name('Mouse#0001'), 'Mouse')
        self.assertEqual(base_name('*Souris'), '*Souris')
        self.assertEqual(name_key('mOUSE#1234'), name_key('Mouse'))

    def test_random_tags_avoid_staff_tags(self):
        self.assertTrue(all(0 < tag < 10000 and tag not in RESERVED_TAGS for tag in (random_tag() for _ in range(500))))


if __name__ == '__main__':
    unittest.main()
