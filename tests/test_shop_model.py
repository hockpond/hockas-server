import json
import unittest

from server.shop.catalog import (
    FUR_CATEGORY,
    LAST_BUILT_IN_FUR,
    Catalog,
    CatalogItem,
    clothing_id,
    shaman_item_id,
    split_clothing_id,
)
from server.shop.inventory import DEFAULT_FUR, STARTING_CHEESE, STARTING_FRAISE, Inventory

SHAMAN = {
    143: CatalogItem(1, 43, 7, 300, 30),
    144: CatalogItem(1, 44, 7, 300, 30),
    201: CatalogItem(2, 1, 0, 300, 30),
}


class ItemIdTest(unittest.TestCase):
    def test_clothing_ids_round_trip(self):
        for category, index in ((0, 5), (3, 99), (3, 150), (22, 400)):
            with self.subTest(category=category, index=index):
                self.assertEqual(split_clothing_id(clothing_id(category, index)), (category, index))

    def test_known_ids(self):
        self.assertEqual(clothing_id(22, 27), 2227)
        self.assertEqual(shaman_item_id(1, 43), 143)
        self.assertEqual(shaman_item_id(1, 0), 1)
        self.assertEqual(shaman_item_id(1, 150), 20150)


class CatalogTest(unittest.TestCase):
    catalog = Catalog.load()

    def test_shipped_catalog_loads(self):
        self.assertTrue(self.catalog.clothing and self.catalog.shaman and self.catalog.banners)
        self.assertEqual(self.catalog.clothing[1], CatalogItem(0, 1, 5, 500, 50))
        self.assertEqual(self.catalog.clothing[clothing_id(0, 3)].fraise_price, 0)

    def test_fur_badges(self):
        self.assertEqual(self.catalog.fur_badge(CatalogItem(FUR_CATEGORY, 27, 0, 500, 50)), 2)
        self.assertIsNone(self.catalog.fur_badge(CatalogItem(0, 27, 0, 200, 20)))

    def test_downloadable_furs(self):
        furs = self.catalog.downloadable_furs()
        self.assertTrue(furs)
        self.assertTrue(all(fur > LAST_BUILT_IN_FUR for fur in furs))


class InventoryTest(unittest.TestCase):
    def test_starts_with_default_outfit_and_money(self):
        inventory = Inventory()
        self.assertEqual((inventory.cheese, inventory.strawberries), (STARTING_CHEESE, STARTING_FRAISE))
        self.assertEqual(inventory.look_string(), '1;0,0,0,0,0,0,0,0,0,0,0,0')

    def test_look_string_with_colours(self):
        inventory = Inventory(fur=7, clothing={clothing_id(0, 5): [0xFF0000, 0x00FF00]})
        inventory.worn[0] = 5
        self.assertEqual(inventory.look_string(), '7;5_ff0000+ff00,0,0,0,0,0,0,0,0,0,0,0')

    def test_pay(self):
        inventory = Inventory(cheese=100, strawberries=10)
        self.assertTrue(inventory.pay(False, 100, 50))
        self.assertFalse(inventory.pay(False, 1, 0))
        self.assertFalse(inventory.pay(True, 0, 11))
        self.assertTrue(inventory.pay(True, 999, 10))
        self.assertEqual((inventory.cheese, inventory.strawberries), (0, 0))

    def test_zero_price_means_not_sold_for_that_currency(self):
        inventory = Inventory(cheese=100, strawberries=10)
        self.assertFalse(inventory.pay(True, 20, 0))
        self.assertFalse(inventory.pay(False, 0, 5))
        self.assertEqual((inventory.cheese, inventory.strawberries), (100, 10))

    def test_toggle_clothing_and_fur(self):
        inventory = Inventory()
        inventory.toggle_clothing(clothing_id(3, 150))
        self.assertEqual(inventory.worn[3], 150)
        inventory.toggle_clothing(clothing_id(3, 150))
        self.assertEqual(inventory.worn[3], 0)
        inventory.toggle_clothing(clothing_id(FUR_CATEGORY, 40))
        self.assertEqual(inventory.fur, 40)
        inventory.toggle_clothing(clothing_id(FUR_CATEGORY, 40))
        self.assertEqual(inventory.fur, DEFAULT_FUR)

    def test_one_skin_per_shaman_object(self):
        inventory = Inventory()
        inventory.toggle_shaman_item(143, SHAMAN)
        inventory.toggle_shaman_item(201, SHAMAN)
        inventory.toggle_shaman_item(144, SHAMAN)
        self.assertEqual(inventory.equipped_shaman_items, {144, 201})
        inventory.toggle_shaman_item(144, SHAMAN)
        self.assertEqual(inventory.equipped_shaman_items, {201})

    def test_banner_toggle(self):
        inventory = Inventory(banners=[3])
        inventory.toggle_banner(3)
        self.assertEqual(inventory.banner, 3)
        inventory.toggle_banner(3)
        self.assertEqual(inventory.banner, 0)

    def test_badges_come_from_owned_furs(self):
        inventory = Inventory(clothing={clothing_id(FUR_CATEGORY, 27): None, clothing_id(0, 27): None})
        self.assertEqual(inventory.badges({27: 2}), [2])

    def test_saved_form_round_trips_through_json(self):
        inventory = Inventory(
            cheese=12,
            strawberries=3,
            fur=40,
            clothing={clothing_id(0, 5): [1, 2], 101: None},
            shaman_items={143: [5]},
            equipped_shaman_items={143},
            banners=[1, 2],
            banner=2,
        )
        inventory.worn[0] = 5
        saved = json.loads(json.dumps(inventory.to_dict({})))
        self.assertEqual(Inventory.from_saved(12, 3, saved), inventory)
        self.assertEqual(saved['look'], inventory.look_string())

    def test_empty_saved_form_is_a_fresh_inventory(self):
        self.assertEqual(Inventory.from_saved(STARTING_CHEESE, STARTING_FRAISE, {}), Inventory())


if __name__ == '__main__':
    unittest.main()
