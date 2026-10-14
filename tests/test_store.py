import sqlite3
import unittest

import support
from inventory import STARTING_CHEESE, STARTING_FRAISE
from store import AccountStore, EmailTaken, NameTaken


class AccountStoreTest(unittest.TestCase):
    def setUp(self):
        self.store = AccountStore(support.temp_db_path(self))
        self.store.create('Mouse', 'a@b.cd', 'hash')

    def test_names_and_emails_are_unique_case_insensitively(self):
        with self.assertRaises(NameTaken):
            self.store.create('MOUSE', '', 'x')
        with self.assertRaises(EmailTaken):
            self.store.create('Other', 'A@B.CD', 'x')
        self.store.create('Other', '', 'x')
        self.store.create('Third', '', 'x')

    def test_authenticate_by_name_or_email(self):
        self.assertEqual(self.store.authenticate('mouse', 'hash'), 'Mouse')
        self.assertEqual(self.store.authenticate('a@b.cd', 'hash'), 'Mouse')
        self.assertIsNone(self.store.authenticate('Mouse', 'wrong'))
        self.assertIsNone(self.store.authenticate('nobody', 'hash'))

    def test_password_is_not_stored_as_sent(self):
        with sqlite3.connect(self.store.path) as conn:
            stored = conn.execute('SELECT password FROM accounts').fetchone()[0]
        self.assertNotIn(b'hash', stored)
        self.assertEqual(len(stored), 32)

    def test_new_account_defaults(self):
        account = self.store.get('mouse')
        self.assertEqual(account.name, 'Mouse')
        self.assertEqual((account.cheese, account.firsts, account.xp, account.title), (0, 0, 0, 0))
        self.assertEqual((account.shop_cheese, account.shop_fraise), (STARTING_CHEESE, STARTING_FRAISE))
        self.assertEqual((account.items, account.skills, account.gender), ({}, {}, 0))
        self.assertGreater(account.created, 1_700_000_000)
        self.assertIsNone(self.store.get('nobody'))

    def test_stats_add_up(self):
        self.assertEqual(self.store.add_stats('Mouse', 3, 1, 40), (3, 1, 40))
        self.assertEqual(self.store.add_stats('mouse', 1, 0, 20), (4, 1, 60))

    def test_saved_progress(self):
        self.store.save_inventory('mouse', 12, 3, {'fur': 7})
        self.store.save_skills('Mouse', {3: 2})
        self.store.set_title('Mouse', 5)
        self.store.set_gender('mouse', 1)
        account = self.store.get('Mouse')
        self.assertEqual((account.shop_cheese, account.shop_fraise, account.items), (12, 3, {'fur': 7}))
        self.assertEqual((account.skills, account.title, account.gender), ({3: 2}, 5, 1))


class MigrationTest(unittest.TestCase):
    def test_first_schema_gets_upgraded(self):
        path = support.temp_db_path(self)
        with sqlite3.connect(path) as conn:
            conn.execute('CREATE TABLE accounts (name TEXT PRIMARY KEY COLLATE NOCASE,'
                         ' email TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB)')
            conn.execute("INSERT INTO accounts VALUES ('Old', NULL, x'00', x'00')")
        account = AccountStore(path).get('Old')
        self.assertGreater(account.created, 1_700_000_000)
        self.assertEqual((account.shop_cheese, account.items, account.skills), (STARTING_CHEESE, {}, {}))
        self.assertEqual(account.gender, 0)


if __name__ == '__main__':
    unittest.main()
