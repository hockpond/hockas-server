import unittest

import server.app  # noqa: F401  (registers the packet handlers)
from server.accounts import captcha
from server.accounts.login import guest_name, normalize_name, valid_name
from server.net.dispatch import ROUTES, handles
from server.net.opcodes import Incoming

import support


class NameRulesTest(unittest.TestCase):
    def test_valid_names(self):
        for name in ('Ab1', 'A_b_c_d', 'Abcdefghijkl'):
            with self.subTest(name=name):
                self.assertTrue(valid_name(name))
        for name in ('Ab', '1ab', 'A__b', 'A_b_c_d_e', 'Abcdefghijklm', 'Ab-c', 'Ab_'):
            with self.subTest(name=name):
                self.assertFalse(valid_name(name))

    def test_normalize_like_the_registration_form(self):
        self.assertEqual(normalize_name('gUSTAVO'), 'Gustavo')
        self.assertEqual(normalize_name(''), '')

    def test_guest_names_always_have_the_prefix(self):
        self.assertEqual(guest_name('', set()), '*Souris')
        self.assertEqual(guest_name('***', set()), '*Souris')
        self.assertEqual(guest_name('Gustavo', set()), '*Gustavo')
        self.assertEqual(guest_name('*Gustavo', set()), '*Gustavo')
        self.assertEqual(guest_name('Gustavo', {'*Gustavo', '*Gustavo_2'}), '*Gustavo_3')


class CaptchaTest(unittest.TestCase):
    def test_text_uses_only_unambiguous_letters(self):
        text = captcha.new_text()
        self.assertEqual(len(text), captcha.LETTERS)
        self.assertTrue(set(text) <= set(captcha.FONT))
        self.assertFalse(set('IOQ') & set(captcha.FONT))

    def test_image_is_readable(self):
        image = captcha.render('ZAPW')
        payload = len(image).to_bytes(4, 'big') + image
        self.assertEqual(support.read_captcha(payload), 'ZAPW')


class DispatchTest(unittest.TestCase):
    def test_every_incoming_code_is_routed(self):
        codes = {value for name, value in vars(Incoming).items() if name.isupper() and isinstance(value, tuple)}
        self.assertEqual(codes - set(ROUTES), set())

    def test_shop_routes_save_the_inventory(self):
        self.assertTrue(ROUTES[Incoming.BUY_CLOTHING].saves_inventory)
        self.assertFalse(ROUTES[Incoming.CHAT].saves_inventory)

    def test_a_code_can_only_be_handled_once(self):
        with self.assertRaises(ValueError):
            handles(Incoming.CHAT)(lambda player, packet: None)


if __name__ == '__main__':
    unittest.main()
