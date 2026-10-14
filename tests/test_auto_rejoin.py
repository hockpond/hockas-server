import unittest
from unittest import mock

import support  # noqa: F401
import auto_rejoin


class AutoRejoinTest(unittest.TestCase):
    def setUp(self):
        self.clock = [0.0]
        patcher = mock.patch.multiple(auto_rejoin.time, monotonic=lambda: self.clock[0], sleep=self.advance)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sent, self.logs = [], []

    def advance(self, seconds):
        self.clock[0] += seconds

    def run_for(self, minutes, is_front=lambda: True, stop=lambda: False):
        return auto_rejoin.run(3.5, minutes, 1, is_front, self.sent.append, stop, self.logs.append)

    def test_sends_enter_up_up_enter_every_few_seconds(self):
        hops = self.run_for(0.25)
        self.assertEqual(hops, 4)
        self.assertEqual(self.sent[:4], [0x0D, 0x26, 0x26, 0x0D])
        self.assertEqual(len(self.sent), 16)

    def test_pauses_when_the_game_is_not_in_front(self):
        self.assertEqual(self.run_for(0.25, is_front=lambda: False), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(sum('paused' in line for line in self.logs), 1)

    def test_esc_stops(self):
        self.assertEqual(self.run_for(10, stop=lambda: self.clock[0] > 5), 2)
        self.assertIn('Esc pressed: stopped', self.logs)


if __name__ == '__main__':
    unittest.main()
