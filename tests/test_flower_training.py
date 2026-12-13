"""离线核对花会训练加成区域及 OCR 结果的归属。"""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np

from src.image.flower_festival import training_preview


def _numbers(percent="295%", mana="+42", courage="+5", bonds="+10", insight="+6"):
    # 同一行的两个增量可能因 OCR 框高度不同而乱序返回。
    return [
        SimpleNamespace(name=text, x=x, y=y, width=40, height=22)
        for text, x, y in ((percent, 85, 30), (courage, 145, 96), (mana, 35, 98), (insight, 145, 152), (bonds, 35, 154))
    ]


class TrainingPreviewTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.frame[210:290, 1632:1852] = 80
        for (x, y), shade in zip(
            ((1632, 344), (1813, 344), (1632, 528), (1813, 528)), (210, 220, 230, 240), strict=True
        ):
            self.frame[y - 14 : y + 14, x - 28 : x + 28] = shade

    def test_one_ocr_call_preserves_preview_order(self):
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                ocr = Mock(return_value=_numbers())
                frame = cv2.resize(self.frame, (width, width * 9 // 16))
                self.assertEqual(training_preview(frame, ocr), (295, (42, 5, 10, 6)))
                ocr.assert_called_once()
                packed = ocr.call_args.kwargs["frame"]
                self.assertEqual(packed.shape, (192, 220, 3))
                self.assertEqual(packed[40, 104, 0], 80)
                self.assertEqual(packed[108::56, 55::110, 0].tolist(), [[210, 220], [230, 240]])

    def test_missing_gain_never_shifts_other_values(self):
        ocr = Mock(return_value=_numbers(percent="1030％", courage="5"))
        self.assertEqual(training_preview(self.frame, ocr), (1030, None))
        ocr.return_value = _numbers(percent="263", mana="+190")
        self.assertIsNone(training_preview(self.frame, ocr))
        ocr.return_value = _numbers(courage="＋11", mana="+190")
        self.assertEqual(training_preview(self.frame, ocr), (295, (190, 11, 10, 6)))
        ocr.return_value.append(ocr.return_value[-1])
        self.assertIsNone(training_preview(self.frame, ocr))

    def test_only_a_visually_absent_bubble_is_zero(self):
        path = Path(__file__).parent / "fixtures" / "flower_festival" / "preview_three_gains.png"
        self.frame[210:556, 1577:1868] = cv2.imread(str(path))
        boxes = _numbers(percent="119%", mana="+5", bonds="+17", insight="+3")
        del boxes[1]  # 勇气没有增量，右上角不显示白色气泡。
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                frame = cv2.resize(self.frame, (width, width * 9 // 16))
                self.assertEqual(training_preview(frame, Mock(return_value=boxes)), (119, (5, 0, 17, 3)))
                self.assertEqual(training_preview(frame, Mock(return_value=boxes[:-1])), (119, None))

    def test_invalid_frame_or_faded_bubble_skips_ocr(self):
        ocr = Mock()
        self.frame[514:542, 1785:1841] = 120
        for frame in (None, self.frame[:, :1000], self.frame[:, :, 0], self.frame):
            self.assertIsNone(training_preview(frame, ocr))
        ocr.assert_not_called()
