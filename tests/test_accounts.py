import sqlite3
import unittest
from contextlib import closing

from server.accounts.store import Accounts, EmailTaken, NameTaken
from server.shop.inventory import STARTING_CHEESE, STARTING_FRAISE

import support


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.accounts = Accounts(support.temp_db_path(self))
        self.accounts.create('Mouse', 'a@b.cd', 'hash')

    def test_names_and_emails_are_unique_case_insensitively(self):
        with self.assertRaises(NameTaken):
            self.accounts.create('MOUSE', '', 'x')
        with self.assertRaises(EmailTaken):
            self.accounts.create('Other', 'A@B.CD', 'x')
        self.accounts.create('Other', '', 'x')
        self.accounts.create('Third', '', 'x')

    def test_authenticate_by_name_or_email(self):
        self.assertEqual(self.accounts.authenticate('mouse', 'hash'), 'Mouse')
        self.assertEqual(self.accounts.authenticate('a@b.cd', 'hash'), 'Mouse')
        self.assertIsNone(self.accounts.authenticate('Mouse', 'wrong'))
        self.assertIsNone(self.accounts.authenticate('nobody', 'hash'))

    def test_password_is_not_stored_as_sent(self):
        with closing(sqlite3.connect(self.accounts.path)) as conn:
            stored = conn.execute('SELECT password FROM accounts').fetchone()[0]
        self.assertNotIn(b'hash', stored)
        self.assertEqual(len(stored), 32)

    def test_new_account_defaults(self):
        account = self.accounts.get('mouse')
        self.assertEqual(account.name, 'Mouse')
        self.assertEqual((account.cheese, account.firsts, account.xp, account.title), (0, 0, 0, 0))
        self.assertEqual((account.shop_cheese, account.shop_fraise), (STARTING_CHEESE, STARTING_FRAISE))
        self.assertEqual((account.items, account.skills, account.gender), ({}, {}, 0))
        self.assertGreater(account.created, 1_700_000_000)
        self.assertIsNone(self.accounts.get('nobody'))

    def test_stats_add_up(self):
        self.assertEqual(self.accounts.add_stats('Mouse', 3, 1, 40), (3, 1, 40))
        self.assertEqual(self.accounts.add_stats('mouse', 1, 0, 20), (4, 1, 60))

    def test_saved_progress(self):
        self.accounts.save_inventory('mouse', 12, 3, {'fur': 7})
        self.accounts.save_skills('Mouse', {3: 2})
        self.accounts.set_title('Mouse', 5)
        self.accounts.set_gender('mouse', 1)
        account = self.accounts.get('Mouse')
        self.assertEqual((account.shop_cheese, account.shop_fraise, account.items), (12, 3, {'fur': 7}))
        self.assertEqual((account.skills, account.title, account.gender), ({3: 2}, 5, 1))

    def test_roles_and_playtime(self):
        self.assertTrue(self.accounts.set_roles('mouse', [11, 5, 11]))
        self.assertFalse(self.accounts.set_roles('nobody', [5]))
        self.accounts.add_playtime('Mouse', 30)
        self.accounts.add_playtime('Mouse', 12)
        account = self.accounts.get('Mouse')
        self.assertEqual((account.roles, account.playtime), ([5, 11], 42))

    def test_marriage(self):
        self.accounts.create('Other', '', 'x')
        self.accounts.create('Third', '', 'x')
        self.assertIsNone(self.accounts.soulmate('Mouse'))
        self.assertFalse(self.accounts.marry('Mouse', 'mouse'))
        self.assertFalse(self.accounts.marry('Mouse', 'Nobody'))
        self.assertTrue(self.accounts.marry('mouse', 'other#1234'))
        self.assertEqual(self.accounts.soulmate('Mouse').split('#')[0], 'Other')
        self.assertEqual(self.accounts.soulmate('Other').split('#')[0], 'Mouse')
        self.assertFalse(self.accounts.marry('Third', 'Other'))
        self.assertEqual(self.accounts.divorce('Other').split('#')[0], 'Mouse')
        self.assertIsNone(self.accounts.soulmate('Mouse'))
        self.assertIsNone(self.accounts.divorce('Mouse'))


class MigrationTest(unittest.TestCase):
    def test_first_schema_gets_upgraded(self):
        path = support.temp_db_path(self)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute(
                'CREATE TABLE accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
                ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB)'
            )
            conn.execute("INSERT INTO accounts VALUES ('Old', NULL, x'00', x'00')")
        account = Accounts(path).get('Old')
        self.assertGreater(account.created, 1_700_000_000)
        self.assertEqual((account.shop_cheese, account.items, account.skills), (STARTING_CHEESE, {}, {}))
        self.assertEqual(account.gender, 0)
        self.assertEqual(account.full_name, 'Old#1234')
        self.assertEqual((account.consumables, account.quickbar), ({0: 10}, []))


if __name__ == '__main__':
    unittest.main()
