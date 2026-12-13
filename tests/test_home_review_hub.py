import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.tasks.home_orders.interface import OrderReadError, QueueSlot
from src.tasks.onetime.home_hub_task import HomeHubTask, _Shortage


class HomeReviewHubTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    def test_alt_queue_check_does_not_count_twice(self):
        items = [{"name": "工作台", "number": 1}, {"name": "工作室", "number": 2}]
        for occupied in (True, False):
            task = Mock(tr=str)
            task._product.return_value = ("工作台", "软木板")
            task.next_frame.return_value = self.frame
            task._queue.side_effect = [[], [], [QueueSlot(0.54, 5, 5)] if occupied else [], []]
            task._free.return_value = set(range(4))
            task._exact_stock.return_value = 0
            if occupied:
                with self.assertRaises(OrderReadError):
                    HomeHubTask._read_stocks(task, items, ["board"])
            else:
                self.assertEqual(HomeHubTask._read_stocks(task, items, ["board"]), {"board": 0})
            task._pick.assert_called_once_with("board")
            self.assertEqual(task._exact_stock.call_count, 2)
            task._verify_facility.assert_called_with(self.frame, "工作室")

    def test_frame_timeout(self):
        task = HomeHubTask(Mock(), Mock())
        with self.assertRaises(OrderReadError):
            task._verified(None, "wood")

    def test_missing_idle_requires_two_unambiguous_crops(self):
        task = Mock()
        task._words.return_value = []
        task._matches.side_effect = lambda _, text: text == "空闲中"
        with patch(
            "src.tasks.home_orders.queue_reader._read",
            side_effect=[["空闲中"], ["空闲中"], [], ["空闲中"], [], [], [], []],
        ):
            self.assertEqual(HomeHubTask._free(task, self.frame), {0})
        self.frame[569:597, 300:378] = (0, 180, 255)
        with patch("src.tasks.home_orders.queue_reader._read", return_value=["空闲中"]):
            self.assertEqual(HomeHubTask._free(task, self.frame), {1, 2, 3})

    def test_shortage_cannot_mask_invalid_dynamic_cost(self):
        task = Mock(tr=str)

        def ingredient(cost):
            return SimpleNamespace(merged=None, displayed_stock="9", cost=cost)

        for costs in ([17], [12, 17]):
            task._ingredients.return_value = [ingredient(n) for n in costs]
            with self.assertRaises(OrderReadError) as caught:
                HomeHubTask._dynamic_materials(task, self.frame, 4)
            self.assertNotIsInstance(caught.exception, _Shortage)
        task._ingredients.return_value = [ingredient(12)]
        with self.assertRaises(_Shortage):
            HomeHubTask._dynamic_materials(task, self.frame, 4)

    def test_shortage_requires_exact_builtin_cost(self):
        task = Mock(tr=str)
        task._free.return_value = {1}
        task._quantity.return_value = 4
        task._queue.return_value = []
        task._material_ratio.return_value = ("9", 12)
        with self.assertRaises(OrderReadError) as caught:
            HomeHubTask._ready(task, "wood", self.frame, 4, {1})
        self.assertNotIsInstance(caught.exception, _Shortage)
        task._material_ratio.return_value = ("9", 20)
        with self.assertRaises(_Shortage):
            HomeHubTask._ready(task, "wood", self.frame, 4, {1})
