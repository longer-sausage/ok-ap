import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
from ok.feature.FeatureSet import FeatureSet

from cloud.stream_recovery import _title_point
from src.config import config
from src.core.base_game_task import BaseGameTask
from src.data.page import page_login
from src.patches.start_login_page_patch import _is_page_login_visible

SOURCE = Path(__file__).resolve().parents[1] / "ok_templates"


def screen(stamp):
    frame = cv2.imread(str(SOURCE / f"screenshot_{stamp}.png"))
    assert frame is not None
    return frame


class TestLoginSignals(unittest.TestCase):
    def setUp(self):
        self.features = FeatureSet(debug=False, coco_json="", **config["template_matching"])
        executor = Mock(feature_set=self.features, pause_start=None)
        executor.method.width, executor.method.height = 1920, 1080
        executor.device_manager.supported_ratio = 16 / 9
        self.task = BaseGameTask(executor, SimpleNamespace(tr=str))
        self.click = Mock()
        self.task.click = self.click

    def test_journey_text_without_right_toolbar(self):
        for stamp in ("20260915_200549", "20261201_194738"):
            with self.subTest(stamp=stamp):
                frame = screen(stamp)
                frame[:, 1760:] = 0
                self.assertTrue(_is_page_login_visible(frame, self.features))
                self.assertTrue(self.task._ui_page_appear_in_frame(page_login, frame))
                self.assertEqual(_title_point(self.task, frame), (963, 963))
                self.assertFalse(self.task._has_login_out_button(frame))
                self.click.reset_mock()
                self.task._logged_in = False
                self.assertTrue(self.task.handle_login(frame))
                self.task._logged_in = True
                self.assertFalse(self.task.handle_login(frame))
                self.click.assert_called_once()
                self.assertEqual(self.click.call_args.args[0].center(), (963, 964))

    def test_compressed_720p_title_and_wrong_location(self):
        frame = screen("20260915_200549")
        frame[:, 1760:] = 0
        shifted = np.roll(frame, (5, -6), axis=(0, 1))
        scaled = cv2.resize(shifted, (1280, 720), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", scaled, [cv2.IMWRITE_JPEG_QUALITY, 65])
        self.assertTrue(ok)
        self.assertTrue(_is_page_login_visible(cv2.imdecode(encoded, cv2.IMREAD_COLOR), self.features))
        self.assertFalse(_is_page_login_visible(np.roll(frame, -300, axis=0), self.features))

    def test_toolbar_requires_two_distinct_icons_without_journey_text(self):
        first = screen("20261201_194738")
        second = screen("20260915_200549")
        icons = (
            first[466:496, 1825:1864],
            first[619:656, 1828:1860],
            second[1014:1038, 1850:1880],
        )
        for mask in range(8):
            with self.subTest(mask=mask):
                frame = np.zeros_like(first)
                for i, icon in enumerate(icons):
                    if mask & (1 << i):
                        h, w = icon.shape[:2]
                        y = 545 + 80 * i
                        frame[y : y + h, 1844 - w // 2 : 1844 - w // 2 + w] = icon
                expected = mask.bit_count() >= 2
                self.assertEqual(_is_page_login_visible(frame, self.features), expected)
                self.assertEqual(self.task._ui_page_appear_in_frame(page_login, frame), expected)
                self.assertEqual(_title_point(self.task, frame), (963, 963) if expected else None)
                scaled = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
                _, encoded = cv2.imencode(".jpg", scaled, [cv2.IMWRITE_JPEG_QUALITY, 45])
                compressed = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
                self.assertEqual(_is_page_login_visible(compressed, self.features), expected)
                self.assertFalse(_is_page_login_visible(np.roll(frame, -900, axis=1), self.features))

    def test_toolbar_at_right_strip_edges_without_prompt(self):
        source = screen("20261201_194738")
        settings = source[466:496, 1825:1864]
        bell = source[619:656, 1828:1860]
        for x, y, expected in ((1734, 222, True), (1876, 958, True), (1660, 550, False), (1825, 60, False)):
            with self.subTest(x=x, y=y):
                frame = np.zeros_like(source)
                frame[y : y + 30, x : x + 39] = settings
                frame[y + 80 : y + 117, x + 4 : x + 36] = bell
                for width in (1280, 1600, 1920, 2560):
                    height = width * 9 // 16
                    scaled = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
                    self.task.executor.method.width, self.task.executor.method.height = width, height
                    self.assertEqual(_is_page_login_visible(scaled, self.features), expected, width)
                    self.assertEqual(self.task._ui_page_appear_in_frame(page_login, scaled), expected, width)
                    self.assertEqual(_title_point(self.task, scaled) is not None, expected, width)

    def test_two_copies_of_the_same_icon_do_not_count_twice(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        bell = screen("20261201_194738")[619:656, 1828:1860]
        frame[619:656, 1828:1860] = bell
        frame[699:736, 1828:1860] = bell
        self.assertFalse(_is_page_login_visible(frame, self.features))

    def test_exit_icon_stays_separate_from_page_detection(self):
        frame = screen("20260915_200549")
        frame[:, :1800] = 0
        frame[:910, :] = 0
        self.assertTrue(self.task._has_login_out_button(frame))
        self.assertFalse(_is_page_login_visible(frame, self.features))
        self.assertIsNone(_title_point(self.task, frame))
        self.task._logged_in = False
        self.assertFalse(self.task.handle_login(frame))
        self.click.assert_not_called()

    def test_popups_main_and_blank_do_not_trigger_navigation(self):
        for stamp in ("20260915_215005", "20260916_022346", "20260918_224930", None):
            with self.subTest(stamp=stamp):
                frame = screen(stamp) if stamp else np.zeros((1080, 1920, 3), np.uint8)
                self.assertFalse(_is_page_login_visible(frame, self.features))
                self.assertIsNone(_title_point(self.task, frame))
                self.task._logged_in = False
                self.assertFalse(self.task.handle_login(frame))
        self.click.assert_not_called()
