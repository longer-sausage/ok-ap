import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.data.lang import get_lang_accessor
from src.tasks.home_orders.interface import OrderInterface, OrderReadError, QueueSlot
from src.tasks.home_orders.queue_reader import read_queue


class QueueReaderTests(unittest.TestCase):
    def setUp(self):
        self.task = Mock()
        self.task.lang = get_lang_accessor("zh_CN")
        self.task._matches.side_effect = lambda key, t: key == "queue_idle" and t == "空闲中"
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.legacy = self.enterContext(patch.object(OrderInterface, "_queue", side_effect=OrderReadError))
        self.idle = [["空闲中"]] * 2
        self.merged = [["313", "制作完成！"]] * 2

    def read(self, reads):
        def box(text):
            result = Mock()
            result.name = text
            return result

        self.task.ocr.side_effect = [[box(t) for t in words] for words in reads]
        return read_queue(self.task, self.frame)

    def test_original_success_skips_fallback(self):
        self.legacy.side_effect = None
        self.legacy.return_value = [QueueSlot(0.54, 1, 3)]
        self.assertEqual(self.read([]), self.legacy.return_value)
        self.task.ocr.assert_not_called()

    def test_original_313_requires_two_matching_fractions(self):
        rows = self.read(self.merged + [["3/3"], ["3/3"]] + self.idle * 3)
        self.assertEqual(rows, [QueueSlot(583 / 1080, 3, 3)])

    def test_all_slots_including_active_and_last(self):
        rows = self.read([["1/10", "01分余20秒"]] * 2 + self.idle * 2 + [["5/5", "制作完成!"]] * 2)
        self.assertEqual(rows, [QueueSlot(583 / 1080, 1, 10), QueueSlot(880 / 1080, 5, 5)])

    def test_other_slot_cannot_be_ignored(self):
        with self.assertRaises(OrderReadError):
            self.read(self.merged + [["3/3"], ["3/3"]] + self.idle * 2 + [[], []])

    def test_reject_merged_missing_or_ambiguous(self):
        for reads in [[[], []], [["313"], ["313"]], [["3/3"], []], [["3/3"], ["2/3"]], [["1/1"], ["1/1"]]]:
            with self.subTest(reads=reads), self.assertRaises(OrderReadError):
                self.read(self.merged + reads + self.idle * 3)

    def test_reject_bad_status_or_count(self):
        for pair in [
            [["1/1", "制作完成!"], ["空闲中"]],
            [["1/1", "制作完成!"], ["3/3", "制作完成!"]],
            [["1/1", "空闲中"]] * 2,
            [["3/3"]] * 2,
            [["1/3", "制作完成!"]] * 2,
            [["1/3", "?"]] * 2,
            [["1/3", "1/4"]] * 2,
            [["3/3", "10秒"]] * 2,
            [["2/1", "制作完成!"]] * 2,
        ]:
            with self.subTest(pair=pair), self.assertRaises(OrderReadError):
                self.read(pair + self.idle * 3)

    def test_occupied_color_overrides_false_idle(self):
        self.frame[580:591, 302:355, :] = (30, 185, 248)
        with self.assertRaises(OrderReadError):
            self.read(self.idle * 4)

    def test_no_resize_on_unverified_resolution(self):
        with self.assertRaises(OrderReadError):
            read_queue(self.task, self.frame[:720, :1280])
        self.task.ocr.assert_not_called()
