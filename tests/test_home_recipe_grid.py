import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok import TaskDisabledException

from src.tasks.home_orders import recipe_grid as grid
from src.tasks.home_orders.interface import Ingredient, OrderReadError
from src.tasks.onetime.home_hub_task import HomeHubTask
from src.tasks.onetime.home_recipe_task import HomeRecipeTask
from src.tasks.onetime.home_scan_task import HomeScanTask


class RecipeGridTests(unittest.TestCase):
    def test_separate_columns_and_merge_wrapped_name(self):
        words = [("红萝排骨汤", 308), ("璐璐卡爱心药", 464), ("膳(改)", 486), ("飞燕舒芙蕾", 619)]
        self.assertEqual(grid.read_column(words, 592), [("璐璐卡爱心药膳(改)", 592, 399), ("飞燕舒芙蕾", 592, 554)])

    def test_single_card_without_tab(self):
        task = Mock()
        box = Mock()
        box.name = "月麻布"
        box.center.return_value = (563, 254)
        task.ocr.return_value = [box]
        self.assertEqual(grid.cards(task, None, "default"), [("月麻布", 563, 254)])

    def test_stale_coordinate_never_clicks(self):
        task = Mock()
        entry = {"name": "玉米煎饼", "facility": "料理铺", "tab": "all", "page": 2, "x": 592, "y": 320}
        with (
            patch.object(grid, "first_page"),
            patch.object(grid, "fingerprint", side_effect=[0, 255, 255, 0]),
            patch.object(grid, "scroll") as scroll,
            patch.object(grid, "cards", return_value=[("玉米煎饼", 719, 320)]),
        ):
            with self.assertRaises(OrderReadError):
                grid.select(task, entry)
            self.assertEqual(scroll.call_count, 2)
            task.click.assert_not_called()

    def test_stalled_scroll_aborts_before_card_click(self):
        task = Mock(tr=str)
        entry = {"name": "玉米煎饼", "facility": "料理铺", "tab": "all", "page": 1, "x": 592, "y": 320}
        with (
            patch.object(grid, "first_page"),
            patch.object(grid, "fingerprint", return_value=0),
            patch.object(grid, "scroll") as move,
        ):
            with self.assertRaises(OrderReadError):
                grid.select(task, entry)
            self.assertEqual(move.call_count, 2)
        task.click.assert_not_called()

    def test_selected_tab_is_confirmed_and_not_clicked_twice(self):
        task = Mock()
        box = Mock()
        box.center.return_value = (915, 215)
        task.ocr.return_value = [box]
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with patch.object(grid, "check", return_value=frame), patch.object(grid, "scroll", return_value=frame) as move:
            with self.assertRaises(OrderReadError):
                grid.first_page(task, "工作室", "goods")
            task.click.assert_called_once()
            move.assert_not_called()
            frame[180:190, 900:910] = (45, 100, 211)
            grid.first_page(task, "工作室", "goods")
            task.click.assert_called_once()
            move.assert_called_once()

    def test_multiple_materials_scale_and_fail_closed(self):
        task = Mock()
        task._ingredients.return_value = [Ingredient(0.67, 0.33, 12, "245"), Ingredient(0.7, 0.43, 12, "1486")]
        self.assertEqual(HomeHubTask._dynamic_materials(task, None, 2), ((245, 6), (1486, 6)))
        for part in (
            Ingredient(0.67, 0.33, None, "245"),
            Ingredient(0.67, 0.33, 11, "245"),
            Ingredient(0.67, 0.33, 12, "1万"),
            Ingredient(0.67, 0.33, 12, "11"),
        ):
            task._ingredients.return_value = [part]
            with self.assertRaises(OrderReadError):
                HomeHubTask._dynamic_materials(task, None, 2)

    def test_no_automatic_return_to_main(self):
        for cls in (HomeHubTask, HomeScanTask, HomeRecipeTask):
            self.assertFalse(cls(Mock(), Mock()).should_ensure_main_on_start())

    def test_compact_and_merged_socket_requires_independent_reread(self):
        task = Mock(tr=str)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task._ingredients.return_value = [
            Ingredient(0.676, 0.334, None, merged="78915"),
            Ingredient(0.703, 0.43, 1, "3.3万"),
        ]
        with patch("src.tasks.onetime.home_hub_task._read_fraction", side_effect=[("789", 5), ("3.3万", 1)]):
            self.assertEqual(HomeHubTask._dynamic_materials(task, frame, 1), ((789, 5), (500, 1)))
        with (
            patch("src.tasks.onetime.home_hub_task._read_fraction", return_value=("789", 6)),
            self.assertRaises(OrderReadError),
        ):
            HomeHubTask._dynamic_materials(task, frame, 1)

    def test_skip_shortage_and_reuse_station(self):
        task = HomeHubTask(Mock(), Mock())
        task._station = None
        task.preview_status = ""
        task._enter_cached = Mock()
        task._leave_cached = Mock()
        task.next_frame = Mock()
        task._verified = Mock()
        task._queue = Mock(return_value=[])
        task._free = Mock(return_value={1})
        task._pick = Mock()
        task._quantity = Mock(return_value=1)
        task._ready = Mock(side_effect=[OrderReadError("缺料"), ((99, 3),)])
        task._send = Mock()
        item = {"name": "磨坊", "number": 2}
        task._produce(item, "flour", 5, Mock(), Mock())
        task._send.assert_not_called()
        task._produce(item, "salt", 1, Mock(), Mock())
        task._finish_station()
        task._enter_cached.assert_called_once()
        task._leave_cached.assert_called_once()
        task._send.assert_called_once()
        self.assertIn("缺料", task.preview_status)

    def test_stop_prevents_production_input(self):
        task = HomeHubTask(Mock(), Mock())
        with self.assertRaises(TaskDisabledException):
            task.click(0.82, 0.839)
        task.executor.interaction.click.assert_not_called()

    def test_preview_cannot_submit(self):
        task = Mock()
        task._product.return_value = ("料理铺", "玉米煎饼")
        task.tr = str
        task._free.return_value = {1, 2, 3}
        HomeHubTask._preview(task, [{"number": 1, "name": "料理铺"}], ["recipe"])
        task._pick.assert_called_once()
        task._send.assert_not_called()
        task._collect.assert_not_called()
        self.assertIn("玉米煎饼", task.preview_status)

    def test_skips_shortage_in_one_visit(self):
        task = Mock()
        task.tr = str
        task._product.side_effect = lambda key: ("磨坊", key)
        task._free.return_value = {0}
        task._ready.side_effect = [OrderReadError("缺料"), ((3, 3),)]
        HomeHubTask._preview(task, [{"number": 2, "name": "磨坊"}], ["A", "B"])
        task._enter_cached.assert_called_once()
        task._leave_cached.assert_called_once()
        self.assertIn("缺料", task.preview_status)
        self.assertIn("B #2", task.preview_status)
        task._send.assert_not_called()
