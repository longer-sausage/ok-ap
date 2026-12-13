import unittest
from pathlib import Path

import cv2
import numpy as np

from src.image.flower_festival import focus_action, preparation_action

SAMPLES = Path(__file__).parent / "fixtures" / "flower_festival"
GUIDE = (("guide_courage", 587, 524), ("courage_seal", 1010, 805))
HELP = (("team_prompt", 964, 239), ("team_tip", 894, 336), ("team_dim", 746, 831))
CARDS = ((795, 692), (1032, 756), (1270, 692), (1507, 742), (1745, 692))


def _frame(*parts):
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    for name, x, y in parts:
        sample = cv2.imread(str(SAMPLES / f"{name}.png"))
        assert sample is not None, name
        h, w = sample.shape[:2]
        frame[y : y + h, x : x + w] = sample
    return frame


def _focus():
    return _frame(*((f"focus_{i}", x - 52, y - 73) for i, (x, y) in enumerate(CARDS, 1)))


def _team(count, *buttons, opened=True, offset=0):
    shift = -238 if opened else offset
    parts = [
        ("team_emblem", 52, 121),
        ("team_confirm", 724 + shift, 826),
        ("team_edit", 970 + shift, 256),
        (f"team_{count}", 816 + shift, 257),
        ("team_close", 1801, 80) if opened else ("close", 1846, 23),
        *((name, 1600, y) for name, y in buttons),
    ]
    return _frame(*parts)


class FlowerPreparationTests(unittest.TestCase):
    def test_focus_honors_available_target_and_replay_setting(self):
        # 实测壹、贰已选，伍仍锁定。
        for width in (960, 1280, 1920, 2560):
            with self.subTest(width=width):
                frame = cv2.resize(_focus(), (width, width * 9 // 16))
                for target in (0, 1, 2):
                    self.assertEqual(focus_action(frame, target, True), ("focus_2", 1270, 692))
                self.assertEqual(focus_action(frame, 3, True), ("focus_3", 1507, 742))
                self.assertEqual(focus_action(frame, 1, False), ("focus_1", 1032, 756))
                self.assertIsNone(preparation_action(frame))

    def test_focus_fifth_needs_four_previous_selections_and_unlock(self):
        frame = _focus()
        badge = frame[656:678, 769:821].copy()
        frame[656:678, 1244:1296] = badge
        self.assertEqual(focus_action(frame, 2, True), ("focus_3", 1507, 742))
        frame[706:728, 1481:1533] = badge
        self.assertIsNone(focus_action(frame, 0, True))
        frame[622:679, 1694:1796] = 255
        self.assertEqual(focus_action(frame, 2, True), ("focus_0", 1745, 692))
        frame[656:678, 1719:1771] = badge
        self.assertIsNone(focus_action(frame, 2, True))
        self.assertEqual(focus_action(frame, 0, False), ("focus_0", 1745, 692))
        frame[656:678, 769:821] = 255
        self.assertEqual(focus_action(frame, 0, True), ("focus_2", 795, 692))

    def test_focus_requires_all_five_titles_and_seals(self):
        frame = _focus()
        self.assertIsNone(focus_action(frame, -1, True))
        for x, y in CARDS:
            for start in (-5, 52):
                with self.subTest(x=x, start=start):
                    partial = frame.copy()
                    partial[y + start : y + start + 45, x - 45 : x + 45] = 255
                    self.assertIsNone(focus_action(partial, 2, True))
        self.assertIsNone(focus_action(_frame(*GUIDE), 1, True))

    def test_guides_need_both_highlight_and_context(self):
        for parts, expected in ((GUIDE, ("guide_courage", 1032, 615)), (HELP, ("team_help", 1029, 271))):
            for width in (960, 1280, 1920, 2560):
                with self.subTest(expected=expected, width=width):
                    self.assertEqual(preparation_action(cv2.resize(_frame(*parts), (width, width * 9 // 16))), expected)
            for missing in parts:
                with self.subTest(missing=missing):
                    self.assertIsNone(preparation_action(_frame(*(part for part in parts if part != missing))))

    def test_team_selection_and_confirmation_at_different_resolutions(self):
        first = ("helper_blue", 645)
        second = ("helper_blue", 814)
        selected = ("helper_white", 645)
        cases = (
            (_team("two", opened=False), ("edit_team", 1029, 271)),
            (_team("two", first, second), ("add_helper", 1706, 669)),
            (_team("three", selected, second), ("add_helper", 1706, 838)),
            (_team("four", selected, ("helper_white", 814)), ("scroll_team", 1620, 712)),
            (_team("four", ("helper_white", 714), ("helper_bottom", 883)), ("add_helper", 1706, 903)),
            (_team("full", first, second), ("close_team", 1820, 99)),
            (_team("full", opened=False), ("confirm_team", 871, 849)),
        )
        for frame, expected in cases:
            for width in (960, 1280, 1920, 2560, 3840):
                with self.subTest(expected=expected, width=width):
                    result = preparation_action(cv2.resize(frame, (width, width * 9 // 16)))
                    assert result is not None
                    self.assertEqual(result[:2], expected[:2])
                    self.assertAlmostEqual(result[2], expected[2], delta=1)

    def test_six_helpers_need_three_scrolls_then_choose_and_confirm(self):
        def selected(*rows):
            return [("helper_white", y) for y in rows]

        scroll = ("scroll_team", 1620, 712)
        cases = (
            (_team("two_of_six", opened=False, offset=714), ("edit_team", 1743, 271)),
            (_team("five_of_six", *selected(645, 814)), scroll),
            (_team("five_of_six", *selected(544, 714), ("helper_white_bottom", 883)), scroll),
            (_team("five_of_six", *selected(444, 613, 782)), scroll),
            (_team("five_of_six", *selected(308, 477, 646), ("helper_blue", 814)), ("add_helper", 1706, 838)),
            (_team("six_of_six", *selected(308, 477, 646, 815)), ("close_team", 1820, 99)),
            (_team("six_confirm", opened=False, offset=714), ("confirm_team", 1585, 849)),
        )
        for frame, expected in cases:
            for width in (960, 1152, 1280, 1920, 2560):
                with self.subTest(expected=expected, width=width):
                    result = preparation_action(cv2.resize(frame, (width, width * 9 // 16)))
                    assert result is not None
                    self.assertEqual(result[:2], expected[:2])
                    self.assertAlmostEqual(result[2], expected[2], delta=1)

    def test_scroll_requires_adjacent_white_buttons_and_no_pending_blue_action(self):
        self.assertIsNone(preparation_action(_team("four", ("helper_white", 645))))
        self.assertIsNone(preparation_action(_team("four", ("helper_white", 444), ("helper_white", 782))))
        shifted = _team("four", ("helper_white", 552), ("helper_white", 721))
        self.assertEqual(preparation_action(shifted), ("scroll_team", 1620, 712))
        shifted[876:914, 1609:1810] = (198, 151, 123)
        self.assertIsNone(preparation_action(shifted))

    def test_closed_team_panel_tracks_chosen_card(self):
        for offset in (-238, 0, 238, 476, 714):
            with self.subTest(offset=offset):
                need_edit = _team("two", opened=False, offset=offset)
                ready = _team("full", opened=False, offset=offset)
                self.assertEqual(preparation_action(need_edit), ("edit_team", 1029 + offset, 271))
                self.assertEqual(preparation_action(ready), ("confirm_team", 871 + offset, 849))
                self.assertIsNone(focus_action(ready, 2, False))

    def test_partial_team_screen_never_confirms_or_selects(self):
        for opened in (True, False):
            frame = _team("full", ("helper_blue", 645), opened=opened)
            shift = 238 if opened else 0
            for left, right in ((826, 840), (840, 849), (849, 863)):
                with self.subTest(opened=opened, left=left):
                    hidden = frame.copy()
                    hidden[260:283, left - shift : right - shift] = 255
                    self.assertIsNone(preparation_action(hidden))
        frame = _team("two", ("helper_blue", 645))
        frame[80:118, 1801:1839] = 0
        self.assertIsNone(preparation_action(frame))

    def test_rejects_unsupported_frames(self):
        frame = _frame(*GUIDE)
        for invalid in (None, frame[:, :, 0], frame[:, :1550], cv2.resize(frame, (640, 360))):
            self.assertIsNone(preparation_action(invalid))
            self.assertIsNone(focus_action(invalid, 2, True))
