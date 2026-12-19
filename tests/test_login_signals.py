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

    def test_each_icon_still_works_when_prompt_is_hidden(self):
        frame = screen("20261201_194738")
        for y in (466, 704):
            with self.subTest(y=y):
                isolated = np.zeros_like(frame)
                isolated[y : y + 40, 1810:1880] = frame[y : y + 40, 1810:1880]
                self.assertTrue(_is_page_login_visible(isolated, self.features))

    def test_shifted_toolbar_without_journey_prompt(self):
        lower = screen("20260915_200549")
        shifted = np.zeros_like(lower)
        shifted[570:600, 1825:1864] = screen("20261201_194738")[466:496, 1825:1864]
        # The lower toolbar has its exit button around y=931 instead of y=704.
        lower[:, :1800] = 0
        lower[:910, :] = 0
        for frame in (lower, shifted):
            self.assertTrue(_is_page_login_visible(frame, self.features))
            self.assertTrue(self.task._ui_page_appear_in_frame(page_login, frame))
            self.assertEqual(_title_point(self.task, frame), (963, 963))
            self.assertFalse(_is_page_login_visible(np.roll(frame, -900, axis=1), self.features))

    def test_popups_main_and_blank_do_not_trigger_navigation(self):
        for stamp in ("20260915_215005", "20260916_022346", "20260918_224930", None):
            with self.subTest(stamp=stamp):
                frame = screen(stamp) if stamp else np.zeros((1080, 1920, 3), np.uint8)
                self.assertFalse(_is_page_login_visible(frame, self.features))
                self.assertIsNone(_title_point(self.task, frame))
                self.task._logged_in = False
                self.assertFalse(self.task.handle_login(frame))
        self.click.assert_not_called()
