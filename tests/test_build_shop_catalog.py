import unittest

import support  # noqa: F401
import build_shop_catalog as builder
import fetch_shop_prices


class SwfParsingTest(unittest.TestCase):
    def test_bit_reader(self):
        bits = builder.Bits(bytes([0b10110000]), 0)
        self.assertEqual(bits.ub(1), 1)
        self.assertEqual(bits.sb(3), 3)

    def test_color_slots_follow_slot_children(self):
        sprites = {1: [(None, 'Couleur0_FF'), (2, 'slot_x')], 2: [(None, 'Couleur2_00')]}
        self.assertEqual(builder.color_slots(sprites, 1), 3)


class PricesTest(unittest.TestCase):
    def test_official_price_not_sold_and_unknown_items(self):
        prices = builder.Prices({(0, 1): [500, 50], (0, 2): [200, 40], (0, 3): [200, 40], (0, 4): None,
                                 (22, 2): [6000, 300]})
        rows = builder.priced([[0, 1, 5], [0, 4, 0], [0, 99, 1], [9, 1, 0]], prices)
        self.assertEqual(rows, [[0, 1, 5, 500, 50],    # official
                                [0, 4, 0, 200, 40],    # not sold officially: still in the shop, usual price
                                [0, 99, 1, 200, 40],   # unknown: usual price of category 0
                                [9, 1, 0, 200, 40]])   # unknown category: usual price overall
        self.assertEqual(prices.guessed, [(0, 4), (0, 99), (9, 1)])


class WikiParsingTest(unittest.TestCase):
    PAGE = """
{{SR|he|1|Propeller hat
|500
|50
|19 Jun 2010
|{{Version|0.26}}
|y
}}
{{SR|he|3|Helmet<ref group="note">Free customization.</ref>
|20
|-
|19 Jun 2010
|{{Version|0.26}}
|y
}}
{{SR|he|40|Party hat
|t=c
|1,500
|150
|1 Jan 2012
|{{Version|1.0}}
}}
{{SR|f|1|Default
|t=-
|1 May 2010
|{{Version|0}}|-}}
{{SR|sb|1|Heart
|1500
|50
|26 Jun 2014
|{{Version|1.173}}
}}
"""

    def test_rows(self):
        clothing, shaman = fetch_shop_prices.collect([self.PAGE])
        self.assertEqual(clothing, {'0_1': [500, 50], '0_3': [20, 0], '0_40': [1500, 150], '22_1': None})
        self.assertEqual(shaman, {'101': [1500, 50]})


if __name__ == '__main__':
    unittest.main()
