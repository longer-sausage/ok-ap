import unittest
from itertools import pairwise
from unittest.mock import Mock, call, patch

import numpy as np

from src.data.page import page_home, page_home_building, page_main, page_menu
from src.tasks.onetime import home_recipe_task as recipe
from src.tasks.onetime import home_scan_task as scan


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.task = Mock(tr=str, current_account_id="")
        device = self.task.executor.device_manager
        device.capture_method = Mock(spec=scan.WindowsGraphicsCaptureMethod)
        device.capture_method.hwnd_window = device.hwnd_window
        device.uses_child_session.return_value = False
        self.ui = scan.BuildingList(self.task)
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.item = {"name": "磨坊", "page": 0, "x": 310, "y": 310, "number": 1}

    def test_standalone_scan_rejects_child_and_non_wgc_before_navigation(self):
        device = self.task.executor.device_manager
        device.uses_child_session.return_value = True
        with self.assertRaisesRegex(RuntimeError, "WGC"):
            scan.HomeScanTask.run(self.task)
        device.uses_child_session.return_value = False
        device.capture_method = object()
        with self.assertRaisesRegex(RuntimeError, "WGC"):
            scan.HomeScanTask.run(self.task)
        self.task.loop.assert_not_called()
        self.task._ui_execute_action.assert_not_called()

    def test_main_menu_home_list_use_native_actions(self):
        route = [page_main, page_menu, page_home, page_home_building]
        self.task.loop.return_value = [self.frame] * 8
        with patch.object(self.ui, "_page", side_effect=[p for p in route for _ in range(2)]):
            self.assertIs(self.ui.ensure_list(), self.frame)
        self.assertEqual(
            self.task._ui_execute_action.call_args_list,
            [call(p.links[q]) for p, q in pairwise(route)],
        )
        self.task.send_key.assert_not_called()

    def test_unknown_and_ambiguous_frames_no_input(self):
        self.task.loop.return_value = [self.frame] * 3
        for result in (True, False):
            self.task._ui_page_appear_in_frame.return_value = result
            with self.assertRaises(ValueError):
                self.ui.ensure_list()
        self.task._ui_execute_action.assert_not_called()
        self.task.send_key.assert_not_called()
        self.task.click.assert_not_called()

    def test_interrupted_capture_cannot_advance(self):
        self.task.loop.return_value = [self.frame, None, self.frame]
        with patch.object(self.ui, "_page", return_value=page_main), self.assertRaises(ValueError):
            self.ui.ensure_list()
        self.task._ui_execute_action.assert_not_called()

    def test_home_submenu_returns_to_home(self):
        self.task.loop.return_value = [self.frame] * 6
        route = [scan.page_home_order, page_home, page_home_building]
        with patch.object(self.ui, "_page", side_effect=[p for p in route for _ in range(2)]):
            self.ui.ensure_list()
        self.assertEqual(self.task._ui_execute_action.call_args_list, [call(p.links[q]) for p, q in pairwise(route)])

    def test_wrong_destination_does_not_retry_esc(self):
        self.task.loop.return_value = [self.frame] * 6
        with patch.object(self.ui, "_page", return_value=page_main), self.assertRaises(ValueError):
            self.ui.ensure_list()
        self.task._ui_execute_action.assert_called_once_with(page_main.links[page_menu])

    def test_known_workshop_exit(self):
        self.task.loop.return_value = [self.frame] * 4
        with patch.object(
            self.ui, "_page", side_effect=["workshop", "workshop", page_home_building, page_home_building]
        ):
            self.ui.ensure_list()
        self.task.send_key.assert_called_once_with("esc")

    def prepare_entry(self):
        self.enterContext(patch.object(scan.locations, "locate", return_value=(310, 310)))
        self.enterContext(patch.object(self.ui, "check_list", return_value=self.frame))
        self.enterContext(patch.object(scan, "is_workshop", return_value=True))
        self.task._workshop_names.return_value = ("磨坊", "盐")

    def test_second_click_only_if_list_persisted(self):
        self.prepare_entry()
        self.task.loop.side_effect = [[self.frame, self.frame], [self.frame]]
        self.task._ui_page_appear_in_frame.side_effect = [True, True, False]
        self.assertIs(self.ui.open_item(self.item), self.frame)
        self.assertEqual(self.task.click.call_count, 2)

    def test_unrecognized_transition_blocks_retry(self):
        self.prepare_entry()
        self.task.loop.return_value = [self.frame, None, self.frame]
        self.task._ui_page_appear_in_frame.return_value = True
        with self.assertRaises(ValueError):
            self.ui.open_item(self.item)
        self.task.click.assert_called_once()

    def test_wrong_facility_blocks_retry(self):
        self.prepare_entry()
        self.task.loop.return_value = [self.frame]
        self.task._ui_page_appear_in_frame.return_value = False
        self.task._workshop_names.return_value = ("工作台", "木雕")
        with self.assertRaises(ValueError):
            self.ui.open_item(self.item)
        self.task.click.assert_called_once()

    def test_changed_list_after_click_blocks_retry(self):
        self.prepare_entry()
        self.ui.list_view = Mock()
        self.ui.list_view.verify.side_effect = ValueError("list moved")
        self.task.loop.return_value = [self.frame]
        self.task._ui_page_appear_in_frame.return_value = True
        with self.assertRaisesRegex(ValueError, "list moved"):
            self.ui.open_item(self.item)
        self.task.click.assert_called_once()
        self.assertIsNone(self.ui.list_view)

    def test_missing_list_invalidates_view(self):
        self.ui.list_view = Mock()
        self.task.loop.return_value = [None, self.frame]
        self.task._ui_page_appear_in_frame.return_value = False
        with self.assertRaises(ValueError):
            self.ui.check_list()
        self.assertIsNone(self.ui.list_view)
        self.task.click.assert_not_called()

    def test_recipe_count_only_after_save(self):
        with (
            patch.object(recipe.locations, "load", return_value=[self.item]),
            patch.object(recipe, "BuildingList") as ui,
            patch.object(recipe.recipe_grid, "discover", side_effect=lambda _, __, book: book.update({"salt": 1})),
            patch.object(recipe.recipe_book, "save") as save,
        ):
            recipe.HomeRecipeTask.run(self.task)
            ui.return_value.ensure_list.assert_called_once()
            ui.return_value.open_item.assert_called_once_with(self.item)
            self.assertEqual(self.task.scan_count, 1)
            save.side_effect = OSError
            with self.assertRaises(OSError):
                recipe.HomeRecipeTask.run(self.task)
            self.assertEqual(self.task.scan_count, 0)
