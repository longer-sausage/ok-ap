import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import numpy as np

from src.config import config
from src.data.feature_list import FeatureList
from src.data.lang import get_lang_accessor
from src.tasks.home_orders import locations
from src.tasks.onetime.home_building_task import HomeBuildingTask
from src.tasks.onetime.home_scan_task import BuildingList, HomeScanTask


def grid(offset=0, width=4):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for y, n in [(310, 4), (617, width)]:
        for x in (310, 658, 1005, 1353)[:n]:
            frame[y + 52 + offset : y + 92 + offset, x - 100 : x + 100] = (225, 247, 255)
    return frame


class LocationTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(locations, "USER_DATA", Path(directory)))
        self.path = locations.location_path()
        self.mill = {"number": 1, "name": "磨坊", "x": 310, "y": 310, "page": 0}

    def test_scan_button_registered_and_saves(self):
        self.assertIn(["src.tasks.onetime.home_scan_task", "HomeScanTask"], config["onetime_tasks"])
        task = Mock(current_account_id="")
        with (
            patch.object(BuildingList, "ensure_list") as ensure,
            patch.object(locations, "scan", return_value=[self.mill]),
        ):
            HomeScanTask.run(task)
        ensure.assert_called_once()
        self.assertEqual(task.scan_count, 1)
        self.assertEqual(locations.load(self.path), [self.mill])
        task.click.assert_not_called()

    def test_failed_scan_keeps_cache(self):
        locations.save(self.path, [self.mill])
        task = Mock(current_account_id="", tr=str, scan_count=5)
        with (
            patch.object(BuildingList, "ensure_list"),
            patch.object(locations, "scan", side_effect=ValueError),
            self.assertRaises(RuntimeError),
        ):
            HomeScanTask.run(task)
        self.assertEqual(task.scan_count, 0)
        self.assertEqual(locations.load(self.path), [self.mill])

    def test_inventory_overlap_and_masked_names(self):
        ui = Mock()
        top, last = grid(), grid(5, 2)
        ui.check_list.side_effect = [top, top, last, last, last, top]
        ui.name_at.side_effect = [""] + ["熔炉"] * 9
        ui.inspect_title.return_value = "工作室"
        rows = locations.scan(ui)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0]["name"], "工作室")
        self.assertEqual(rows[-1]["page"], 1)
        ui.inspect_title.assert_called_once_with(310, 310)

    def test_cached_replay_does_not_scan(self):
        ui = Mock()
        ui.check_list.side_effect = [grid(), grid(5), grid(10, 3)]
        self.assertEqual(locations.locate(ui, {"page": 2, "x": 1005, "y": 627}), (1005, 627))
        self.assertEqual(ui.scroll.call_args_list, [call(144), call(-9), call(-9)])
        ui.name_at.assert_not_called()
        ui.inspect_title.assert_not_called()

    def test_reuse_page_then_move_one_row_and_reuse_overlap(self):
        ui = BuildingList(Mock())
        ui.scroll = Mock()
        ui.check_list = Mock(side_effect=[grid(), grid(), grid(), grid(5), grid(5), grid(5), grid(10)])
        self.assertEqual(locations.locate(ui, self.mill), (310, 310))
        row1 = {"page": 0, "x": 658, "y": 617}
        self.assertEqual(locations.locate(ui, row1), (658, 617))
        self.assertEqual(locations.locate(ui, {"page": 1, "x": 310, "y": 622}), (310, 622))
        self.assertEqual(locations.locate(ui, row1), (658, 315))
        self.assertEqual(locations.locate(ui, {"page": 2, "x": 1005, "y": 627}), (1005, 627))
        self.assertEqual(ui.scroll.call_args_list, [call(144), call(-9), call(-9)])
        ui.task.ocr.assert_not_called()

    def test_reverse_outside_visible_rows_resets_once(self):
        ui = Mock()
        ui.check_list.side_effect = [grid(), grid(5), grid(10), grid(10), grid()]
        locations.locate(ui, {"page": 2, "x": 1005, "y": 627})
        self.assertEqual(locations.locate(ui, self.mill), (310, 310))
        self.assertEqual(ui.scroll.call_args_list, [call(144), call(-9), call(-9), call(144)])

    def test_replay_detects_changed_row_and_never_scrolls_blindly(self):
        ui = Mock()
        wrong = grid()
        wrong[258:358, 205:1490] = np.random.default_rng(22).integers(0, 255, (100, 1285, 3))
        ui.check_list.side_effect = [grid(), wrong]
        locations.locate(ui, self.mill)
        with self.assertRaisesRegex(ValueError, "list moved"):
            locations.locate(ui, self.mill)
        ui.scroll.assert_called_once_with(144)
        self.assertIsNone(ui.list_view)

    def test_replay_rejects_missing_column_and_scroll_jump(self):
        for last in (grid(5, 2), grid(17)):
            ui = Mock()
            ui.check_list.side_effect = [grid(), last]
            with self.assertRaisesRegex(ValueError, "position changed"):
                locations.locate(ui, {"page": 1, "x": 1005, "y": 622})
            self.assertIsNone(ui.list_view)

    def test_status_change_does_not_force_another_top_scroll(self):
        ui = Mock()
        changed = grid()
        changed[170:230, 210:265] = 255
        changed[370:395, 297:326] = 127
        ui.check_list.side_effect = [grid(), changed]
        locations.locate(ui, self.mill)
        locations.locate(ui, self.mill)
        ui.scroll.assert_called_once_with(144)

    def test_cached_replay_aborts_on_stalled_scroll(self):
        ui = Mock()
        ui.check_list.return_value = grid()
        with self.assertRaisesRegex(ValueError, "failed to scroll"):
            locations.locate(ui, {"page": 2, "x": 1005, "y": 627})
        self.assertEqual(ui.scroll.call_count, 2)

    def test_account_separation_and_bounds(self):
        ui = Mock()
        for bad in (dict(self.mill, page=8000), dict(self.mill, x=1574), dict(self.mill, y=906)):
            with self.assertRaises(ValueError):
                locations.locate(ui, bad)
        ui.scroll.assert_not_called()
        self.assertNotEqual(locations.location_path("one"), locations.location_path("two"))
        with self.assertRaises(ValueError):
            locations.save(self.path, [dict(self.mill, x=0)])

    def test_other_resolutions_use_normal_building_search(self):
        locations.save(self.path, [self.mill])
        for feature in (FeatureList.home_building_mill, FeatureList.home_hatch_station):
            task = Mock(current_account_id="", building_feature=feature)
            task.next_frame.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)
            with patch.object(locations, "locate") as locate:
                self.assertFalse(HomeBuildingTask._use_locations(task))
                locate.assert_not_called()
            task.click.assert_not_called()

    def test_wrong_detail_blocks_processing(self):
        task = Mock(
            current_account_id="",
            MAX_BUILDINGS=1,
            lang=get_lang_accessor("zh_CN"),
            building_feature=FeatureList.home_building_mill,
            tr=str,
        )
        task.next_frame.return_value = grid()
        self.assertFalse(HomeBuildingTask._use_locations(task))
        locations.save(self.path, [self.mill])
        with patch.object(locations, "locate", return_value=(310, 310)):
            task.wait_building_open.side_effect = ValueError
            with self.assertRaises(RuntimeError):
                HomeBuildingTask._use_locations(task)
            task.process_building.assert_not_called()
            task.wait_building_open.side_effect = None
            self.assertTrue(HomeBuildingTask._use_locations(task))
            task.process_building.assert_called_once()
        task._find_row_buildings.assert_not_called()

    def test_untrusted_grid_does_not_replace_cache(self):
        locations.save(self.path, [self.mill])
        invalid = [
            dict(self.mill, number=True),
            dict(self.mill, y=617),
            dict(self.mill, page=0.0),
            dict(self.mill, name=None),
            dict(self.mill, x=310.0),
            None,
            {},
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValueError):
                locations.save(self.path, [item])
        self.assertEqual(locations.load(self.path), [self.mill])

    def test_stalled_scroll_before_last_page(self):
        ui = Mock()
        top = grid()
        top[878:910, 270:340] = (70, 190, 100)
        ui.check_list.return_value = top
        ui.name_at.return_value = "工作室"
        with self.assertRaisesRegex(ValueError, "Unconfirmed bottom"):
            locations.scan(ui)

    def test_reject_unmatched_overlap_despite_same_columns(self):
        ui = Mock()
        top, last = grid(), grid(5, 2)
        last[269:360, 225:383] = np.random.default_rng(21).integers(0, 255, (91, 158, 3))
        ui.check_list.side_effect = [top, last]
        ui.name_at.return_value = "工作室"
        with self.assertRaisesRegex(ValueError, "overlap"):
            locations.scan(ui)

    def test_wait_for_stable_title_without_second_click(self):
        task = Mock()
        frame = grid()
        task.loop.side_effect = [[None, frame], [frame] * 4]
        task._ui_page_appear_in_frame.side_effect = [True, True, False, False, False]
        ui = BuildingList(task)
        ui.text = Mock(side_effect=["烹饪锅", "工作室", "工作室"])
        self.assertEqual(ui.inspect_title(310, 310), "工作室")
        task.click.assert_called_once()
        task.send_key.assert_called_once()

    def test_atomic_replace_failure_preserves_original(self):
        locations.save(self.path, [self.mill])
        with patch.object(locations.os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            locations.save(self.path, [dict(self.mill, name="工作室")])
        self.assertEqual(locations.load(self.path), [self.mill])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
