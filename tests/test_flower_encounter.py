import unittest
from pathlib import Path

import cv2
import numpy as np

from src.image.flower_festival import encounter_action

SAMPLES = Path(__file__).parent / "fixtures" / "flower_festival"
ORIGINS = {
    "heading": (1535, 80),
    "energy": (1732, 322),
    "start": (1340, 842),
    "next": (1566, 980),
    "answers": (1348, 604),
    "selected": (1348, 676),
    "pale": (1348, 806),
    "confirm": (1340, 932),
    "finish": (1340, 962),
}


def _panel(*parts):
    frame = np.full((1080, 1920, 3), 235, np.uint8)
    for part in ("heading", *parts):
        x, y = ORIGINS[part]
        sample = cv2.imread(str(SAMPLES / f"encounter_{part}.png"))
        assert sample is not None, part
        h, w = sample.shape[:2]
        frame[y : y + h, x : x + w] = sample
    return frame


class FlowerEncounterTests(unittest.TestCase):
    def test_encounter_states_at_different_resolutions(self):
        for parts, expected in (
            (("energy", "start"), ("encounter_start", 1530, 875)),
            (("next",), ("encounter_next", 1584, 1000)),
            (("answers",), ("encounter_choose", 1430, 696)),
            (("answers", "selected", "confirm"), ("encounter_confirm", 1530, 965)),
            (("finish",), ("encounter_finish", 1530, 997)),
        ):
            panel = _panel(*parts)
            for width in (1280, 1920, 2560, 3840):
                with self.subTest(parts=parts, width=width):
                    action = encounter_action(cv2.resize(panel, (width, width * 9 // 16)))
                    self.assertIsNotNone(action)
                    assert action is not None
                    self.assertEqual(action[:2], expected[:2])
                    self.assertAlmostEqual(action[2], expected[2], delta=1)
            panel[225:254, 1538:1561] = 255
            self.assertIsNone(encounter_action(panel))

    def test_pale_selection_on_warm_background(self):
        self.assertIsNone(encounter_action(_panel("pale")))
        panel = _panel("pale", "confirm")
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(width=width):
                resized = cv2.resize(panel, (width, width * 9 // 16))
                self.assertEqual(encounter_action(resized), ("encounter_confirm", 1530, 965))

    def test_only_start_for_one_action_point(self):
        self.assertIsNone(encounter_action(_panel("start")))
        for left, right in ((1734, 1759), (1765, 1777), (1780, 1794)):
            with self.subTest(left=left):
                panel = _panel("energy", "start")
                panel[856:894, left:right] = (193, 147, 120)
                self.assertIsNone(encounter_action(panel))
        panel = _panel("energy", "start")
        panel[848:903] = 230
        self.assertIsNone(encounter_action(panel), "只剩下绿色离开按钮时不应点击")

    def test_answer_must_be_active_then_selected_before_confirm(self):
        panel = _panel("answers")
        panel[680:711, 1380:1825] = 234
        step = encounter_action(panel)
        assert step is not None
        self.assertEqual(step[0], "encounter_choose")
        self.assertAlmostEqual(step[2], 633, delta=1)
        self.assertIsNone(encounter_action(_panel("answers", "confirm")))
        self.assertIsNone(encounter_action(_panel("answers", "selected")))
        panel = _panel("answers", "selected", "confirm")
        panel[950:978, 1760:1820] = (193, 147, 120)
        self.assertIsNone(encounter_action(panel))

    def test_no_action_on_partial_or_obscured_panel(self):
        for panel in (_panel(), _panel("next") // 2, _panel("finish")[:, :1500], np.zeros((0, 0, 3), np.uint8)):
            self.assertIsNone(encounter_action(panel))
        panel = _panel("next")
        panel[1000:1018, 1570:1598] = 230
        self.assertIsNone(encounter_action(panel))
