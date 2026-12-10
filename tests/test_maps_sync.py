import gzip
import json
import os
import tempfile
import unittest

from server.game.maps import CustomMap, Maps, save_maps
from tools import maps_sync

XML = '<C><P /><Z><S /></Z></C>'


class MapsSyncTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.local = os.path.join(self.dir.name, 'local.db')
        self.cloud = os.path.join(self.dir.name, 'cloud.db')
        self.file = os.path.join(self.dir.name, 'maps.json.gz')

    def test_import_adds_and_updates_without_removing(self):
        save_maps(self.cloud, [CustomMap(1001, XML, 'Cloud', 1), CustomMap(1002, XML, 'Kept', 1)])
        save_maps(self.local, [CustomMap(1001, XML + '<!-- v2 -->', 'Local', 1), CustomMap(1003, XML, 'New', 17)])
        self.assertEqual(maps_sync.export_maps(self.local, self.file), 2)

        result = maps_sync.import_maps(self.cloud, self.file)

        self.assertEqual(result, {'in_file': 2, 'new': 1, 'updated': 1, 'total': 3})
        maps = Maps.load(self.cloud).by_code
        self.assertEqual(sorted(maps), [1001, 1002, 1003])
        self.assertEqual((maps[1001].xml, maps[1001].author), (XML + '<!-- v2 -->', 'Local'))
        self.assertEqual(maps[1002].author, 'Kept')
        self.assertEqual((maps[1003].author, maps[1003].category), ('New', 17))

    def test_importing_the_same_file_twice_changes_nothing(self):
        save_maps(self.local, [CustomMap(1001, XML, 'A', 1)])
        maps_sync.export_maps(self.local, self.file)
        maps_sync.import_maps(self.cloud, self.file)
        self.assertEqual(
            maps_sync.import_maps(self.cloud, self.file), {'in_file': 1, 'new': 0, 'updated': 0, 'total': 1}
        )

    def test_bad_files_are_refused_before_writing(self):
        for data in (
            {'maps': []},
            {'format': 1, 'maps': [{'code': '1', 'xml': XML, 'author': '', 'category': 0}]},
            {'format': 1, 'maps': [{'code': 1, 'xml': '', 'author': '', 'category': 0}]},
        ):
            with gzip.open(self.file, 'wt') as f:
                json.dump(data, f)
            with self.assertRaises(ValueError):
                maps_sync.import_maps(self.cloud, self.file)
        self.assertEqual(Maps.load(self.cloud).by_code, {})


if __name__ == '__main__':
    unittest.main()
