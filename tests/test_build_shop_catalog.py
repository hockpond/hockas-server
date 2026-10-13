import unittest

import support  # noqa: F401
import build_shop_catalog as builder


class SwfParsingTest(unittest.TestCase):
    def test_bit_reader(self):
        bits = builder.Bits(bytes([0b10110000]), 0)
        self.assertEqual(bits.ub(1), 1)
        self.assertEqual(bits.sb(3), 3)

    def test_color_slots_follow_slot_children(self):
        sprites = {1: [(None, 'Couleur0_FF'), (2, 'slot_x')], 2: [(None, 'Couleur2_00')]}
        self.assertEqual(builder.color_slots(sprites, 1), 3)


if __name__ == '__main__':
    unittest.main()
